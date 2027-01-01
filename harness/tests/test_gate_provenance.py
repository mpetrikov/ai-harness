import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from harness.artifacts import ArtifactError, ArtifactEvidence, capture_files, publish_new_file
from harness.attempt_artifacts import attempt_directory
from harness.checks import SDLC_CHECKS
from harness.effect_evidence import FailureKind
from harness.execution import ExecutionResult, ExecutionStatus
from harness.orchestration import AdvanceStatus, CheckContext, SequentialOrchestrator, decide_approval, inspect_approval
from harness.run_state import RunExecution, RunStateError, RunStore, StageStatus
from harness.stage_evidence import REPORT_FINDINGS, report_template
from harness.tests.test_orchestration import files, plan, stage
from .state_fixtures import component_run, replace_record, offline_workers, saved_file, staged_file


REPORT_STAGES = {
    "testing": "test-results",
    "code-review": "code-review-result",
    "design-review": "design-review-result",
    "security-review": "security-review-result",
}
REVISION = {"kind": "revision"}


@unittest.skipUnless(os.name == "posix", "orchestration requires POSIX project locks")
class GateProvenanceTests(unittest.TestCase):
    def new_project(self):
        offline_workers(self)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = RunStore(self.root)
        self.adapter = Mock()
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        self.runner = SequentialOrchestrator(self.store, self.adapter, checks=SDLC_CHECKS)
        self.git("init", "-q")
        (self.root / ".gitignore").write_text(".harness/\nrecords/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "Baseline")
        self.baseline = self.git("rev-parse", "HEAD")
        (self.root / "records").mkdir()

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()

    def completed(self, run, name):
        result = self.runner.advance(run.id)
        self.assertEqual(result.stage_id, name)
        self.assertIs(result.status, AdvanceStatus.COMPLETED, result.diagnostics)

    def create_candidate_run(self, *, implementation=False, diff=None):
        stages = [stage("baseline", inputs=("source-baseline",))]
        mapping = {"source-baseline": REVISION, "integrated-revision": REVISION}
        inputs = ["source-baseline"]
        if implementation:
            for scope in ("backend", "frontend"):
                outputs = tuple(f"{scope}-{name}" for name in ("changes", "unit-tests", "check-results"))
                stages.append(stage(f"{scope}-implementation", inputs=("source-baseline",), outputs=outputs,
                                    dependencies=("baseline",)))
                mapping.update({name: files(f"records/{name}") for name in outputs})
                inputs.extend(outputs)
        outputs = ("integrated-revision",)
        if diff is not None:
            outputs += ("code-review-diff",)
            mapping["code-review-diff"] = files(diff)
        stages.append(stage("integration", "deterministic_gate", inputs=inputs, outputs=outputs,
                            dependencies=tuple(item.id for item in stages)))
        stages.append(stage("review", inputs=outputs, dependencies=("integration",)))
        stages.append(stage("qa", inputs=("integrated-revision",), dependencies=("integration", "review")))
        run = component_run(self, self.store, stages, mapping)
        self.completed(run, "baseline")
        if implementation:
            self.adapter.execute.side_effect = self.write_outputs
            self.completed(run, "backend-implementation")
            self.completed(run, "frontend-implementation")
            for scope in ("backend", "frontend"):
                for suffix in ("changes", "unit-tests"):
                    name = f"{scope}-{suffix}"
                    original = saved_file(self.store, run, f"{scope}-implementation", name)
                    (self.root / "records" / name).write_bytes(original.read_bytes())
        return run

    def test_indirect_dependent_recovery_and_completion_require_the_integrated_checkout(self):
        self.new_project()
        notes = self.root / "source-notes"
        notes.write_text("Candidate notes")
        self.git("add", "source-notes")
        self.git("commit", "-qm", "Record candidate notes")
        self.baseline = self.git("rev-parse", "HEAD")
        run = component_run(self, self.store, (
            stage("baseline", inputs=("source-baseline",)),
            stage("integration", "deterministic_gate", inputs=("source-baseline", "notes"),
                  outputs=("integrated-revision",), dependencies=("baseline",)),
            stage("review", inputs=("integrated-revision",), dependencies=("integration",)),
            stage("indirect", "deterministic_gate", dependencies=("review",)),
        ), {"source-baseline": REVISION, "integrated-revision": REVISION,
                             "notes": files("source-notes")})
        for name in ("baseline", "integration", "review"):
            self.completed(run, name)
        ready = self.store.inspect(run.id)
        self.adapter.execute.reset_mock()
        notes.write_text("Notes at another commit")
        self.git("commit", "-qam", "Different clean revision")
        drifted = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ArtifactError, "does not match the checked-out revision"):
            with self.store.execution(run.id) as execution:
                execution.start("indirect")
        self.assertEqual(self.store.inspect(run.id), ready)

        self.git("checkout", "-q", "--detach", self.baseline)
        with self.store.execution(run.id) as execution:
            attempt = execution.start("indirect")
            execution._record_gate_pass({})
        dirty = self.root / "untracked"
        dirty.touch()

        def recover():
            return self.store.resolve_interrupted(run.id, "indirect", attempt_id=attempt, operator="operator",
                                                  prior_work_stopped=True, evidence={"artifacts": {}})

        with self.assertRaisesRegex(RunStateError, "requires a clean Git checkout"):
            recover()
        self.assertIs(self.store.inspect(run.id).stages["indirect"].status, StageStatus.IN_PROGRESS)
        dirty.unlink()
        self.assertIs(recover().stages["indirect"].status, StageStatus.SUCCEEDED)
        completed = self.store.inspect(run.id)
        self.git("checkout", "-q", "--detach", drifted)
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
        self.assertEqual(self.store.inspect(run.id), completed)
        self.git("checkout", "-q", "--detach", self.baseline)
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)
        self.adapter.execute.assert_not_called()

    def write_outputs(self, request):
        message = json.loads(request.prompt.split("\n\n", 1)[1])
        for name, paths in message["expected_file_outputs"].items():
            for path in paths:
                (request.cwd / path).write_bytes(b"\x00" + name.encode() + b"\r\n")
        return self.adapter.execute.return_value

    def commit_implementation(self, *, include_frontend_tests=True):
        paths = ["backend-changes", "backend-unit-tests", "frontend-changes"]
        if include_frontend_tests:
            paths.append("frontend-unit-tests")
        self.git("add", "-f", *(f"records/{name}" for name in paths))
        self.git("commit", "-qm", "Candidate")
        return self.git("rev-parse", "HEAD")

    def test_baseline_only_integration_requires_the_original_checkout(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                self.new_project()
                run = self.create_candidate_run()
                if changed:
                    self.git("commit", "--allow-empty", "-qm", "Different clean commit")
                    result = self.runner.advance(run.id)
                    self.assertIs(result.status, AdvanceStatus.FAILED)
                    self.assertIn("equal the source baseline", result.diagnostics)
                    self.assertNotIn("artifacts", self.store.inspect(run.id).stages["integration"].evidence)
                else:
                    self.completed(run, "integration")
                    self.assertEqual(self.store.inspect(run.id).stages["integration"].evidence["artifacts"]
                                     ["integrated-revision"]["revision"], self.baseline)

    def test_integration_rejects_unrelated_commit_with_the_same_tree(self):
        self.new_project()
        run = self.create_candidate_run(implementation=True, diff="records/review.diff")
        self.commit_implementation()
        unrelated = self.git("commit-tree", "HEAD^{tree}", "-m", "Unrelated root")
        self.git("checkout", "-q", "--detach", unrelated)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.FAILED)
        self.assertIn("descend from the source baseline", result.diagnostics)
        self.assertFalse((self.root / "records/review.diff").exists())

    def test_integration_rejects_candidate_missing_one_scopes_tests(self):
        self.new_project()
        run = self.create_candidate_run(implementation=True)
        self.commit_implementation(include_frontend_tests=False)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.FAILED)
        self.assertIn("lacks committed file 'records/frontend-unit-tests'", result.diagnostics)
        self.assertTrue((self.root / "records/frontend-unit-tests").is_file())

    def test_integration_rejects_committed_source_different_from_worktree_evidence(self):
        self.new_project()
        run = self.create_candidate_run(implementation=True)
        source = self.root / "records/backend-changes"
        original = source.read_bytes()
        source.write_bytes(b"Not the recorded implementation")
        self.git("add", "-f", "records/backend-changes")
        self.commit_implementation()
        self.git("update-index", "--assume-unchanged", "records/backend-changes")
        source.write_bytes(original)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.FAILED)
        self.assertIn("differs from recorded 'backend-changes' evidence", result.diagnostics)

    def test_integration_passes_both_scopes_and_supplies_the_same_commit(self):
        self.new_project()
        run = self.create_candidate_run(implementation=True)
        revision = self.commit_implementation()
        self.completed(run, "integration")
        for name in ("review", "qa"):
            self.completed(run, name)
            message = json.loads(self.adapter.execute.call_args.args[0].prompt.split("\n\n", 1)[1])
            self.assertEqual(message["original_inputs"]["integrated-revision"], revision)

    def test_review_diff_covers_the_full_committed_range(self):
        self.new_project()
        for name in ("deleted.txt", "renamed.txt", "modified.txt"):
            (self.root / name).write_text(f"Baseline {name}\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Baseline sources")
        baseline = self.git("rev-parse", "HEAD")
        run = self.create_candidate_run(implementation=True, diff="records/review.diff")
        self.git("rm", "deleted.txt")
        self.git("mv", "renamed.txt", "moved.txt")
        (self.root / "modified.txt").write_text("Committed change\n")
        self.git("add", "modified.txt")
        self.git("commit", "-qm", "Update baseline sources")
        candidate = self.commit_implementation()
        self.git("config", "diff.renames", "true")
        self.git("config", "diff.noprefix", "true")
        self.git("config", "diff.external", "false")
        self.git("update-index", "--assume-unchanged", "modified.txt")
        (self.root / "modified.txt").write_text("Uncommitted change\n")
        self.completed(run, "integration")

        diff_path = saved_file(self.store, run, "integration", "code-review-diff")
        diff = diff_path.read_bytes()
        self.assertTrue(diff.startswith(f"Baseline: {baseline}\nCandidate: {candidate}\n\n".encode()))
        for line in (
            b"diff --git a/deleted.txt b/deleted.txt\ndeleted file mode",
            b"diff --git a/renamed.txt b/renamed.txt\ndeleted file mode",
            b"diff --git a/moved.txt b/moved.txt\nnew file mode",
            b"-Baseline modified.txt\n+Committed change",
            b"diff --git a/records/frontend-unit-tests b/records/frontend-unit-tests",
            b"GIT binary patch",
        ):
            self.assertIn(line, diff)
        self.assertNotIn(b"Uncommitted change", diff)
        self.completed(run, "review")
        message = json.loads(self.adapter.execute.call_args.args[0].prompt.split("\n\n", 1)[1])
        self.assertEqual(message["original_inputs"], {
            "integrated-revision": candidate, "code-review-diff": [diff_path.relative_to(self.root).as_posix()],
        })

    def test_review_diff_rejects_a_recorded_baseline_that_is_not_a_commit(self):
        self.new_project()
        run = self.create_candidate_run(diff="records/review.diff")
        def change_input(payload):
            payload["inputs"]["source-baseline"]["revision"] = self.git("rev-parse", "HEAD^{tree}")
            return payload
        replace_record(self.store, run.id, "baseline", "attempt_started", change_input)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("original source baseline", result.diagnostics)
        self.assertFalse((self.root / "records/review.diff").exists())

    def test_review_diff_requires_a_new_ignored_destination(self):
        for relative, existing in (("review.diff", False), ("records/review.diff", True)):
            with self.subTest(relative=relative):
                self.new_project()
                run = self.create_candidate_run(diff=relative)
                path = self.root / relative
                if existing:
                    path.write_text("Previous review diff")
                self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
                if existing:
                    self.assertEqual(path.read_text(), "Previous review diff")
                else:
                    self.assertFalse(path.exists())

    def test_changed_diff_invalidates_integration_even_after_restoring_bytes(self):
        self.new_project()
        run = self.create_candidate_run(diff="records/review.diff")
        self.completed(run, "integration")
        path = saved_file(self.store, run, "integration", "code-review-diff")
        path.chmod(0o600)
        original = path.read_bytes()
        self.assertEqual(
            original,
            f"Baseline: {self.baseline}\nCandidate: {self.baseline}\n\nNo committed tree differences.\n".encode(),
        )
        self.adapter.execute.reset_mock()
        path.write_bytes(original + b"Changed diff\n")
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("Gate 'integration' is stale", result.diagnostics)
        path.write_bytes(original)
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
        self.adapter.execute.assert_not_called()

    def test_candidate_revision_mismatch_blocks_review_with_an_intact_diff(self):
        self.new_project()
        run = self.create_candidate_run(diff="records/review.diff")
        self.completed(run, "integration")
        self.adapter.execute.reset_mock()
        self.git("commit", "--allow-empty", "-qm", "Different commit with the same tree")
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("does not match the checked-out revision", result.diagnostics)
        self.adapter.execute.assert_not_called()
        self.git("checkout", "-q", "--detach", self.baseline)
        self.completed(run, "review")

    def test_integration_recovers_only_the_saved_diff_and_revision_without_replay(self):
        self.new_project()
        run = self.create_candidate_run(diff="records/review.diff")
        with patch.object(RunExecution, "finish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.runner.advance(run.id)
        record = self.store.inspect(run.id).stages["integration"]
        self.assertIs(record.status, StageStatus.IN_PROGRESS)
        [path] = record.evidence["destinations"]["code-review-diff"]
        path = self.root / path
        path.chmod(0o600)
        original = path.read_bytes()
        store = RunStore(self.root)

        def recover():
            return store.resolve_interrupted(
                run.id, "integration", attempt_id=record.attempt_id, operator="operator", prior_work_stopped=True,
                evidence={"artifacts": record.evidence["gate_pass"]["artifacts"]},
            )

        path.write_bytes(original + b"Changed diff")
        with self.assertRaisesRegex(RunStateError, "Output evidence differs"):
            recover()
        path.write_bytes(original)
        self.assertIs(recover().stages["integration"].status, StageStatus.SUCCEEDED)
        self.adapter.execute.assert_called_once()

    def create_quality_run(self, *, output="records/quality.json", bindings=None, indirect=False, approval=False):
        stages = [
            stage("integration", "deterministic_gate", inputs=("source-baseline",),
                  outputs=("integrated-revision", "code-review-diff")),
            stage("testing", inputs=("integrated-revision",), outputs=(REPORT_STAGES["testing"], REPORT_FINDINGS[REPORT_STAGES["testing"]]),
                  dependencies=("integration",)),
            replace(stage("code-review", inputs=("integrated-revision", "code-review-diff"),
                          outputs=(REPORT_STAGES["code-review"], REPORT_FINDINGS[REPORT_STAGES["code-review"]]), dependencies=("integration",)),
                    role="code-reviewer"),
            *(stage(name, inputs=("integrated-revision",), outputs=(REPORT_STAGES[name], REPORT_FINDINGS[REPORT_STAGES[name]]),
                     dependencies=("integration",)) for name in ("design-review", "security-review")),
            stage("quality-gate", "deterministic_gate",
                  inputs=("integrated-revision", *REPORT_STAGES.values(), *REPORT_FINDINGS.values()), outputs=("quality-gate-evidence",),
                  dependencies=tuple(REPORT_STAGES)),
        ]
        if indirect:
            stages.append(stage("prepare-release", dependencies=("quality-gate",)))
        release_outputs = ("verified-release-candidate", "release-notes") if approval else ()
        stages.append(stage("release", inputs=("test-results",), dependencies=(stages[-1].id,), outputs=release_outputs))
        mapping = {
            "source-baseline": REVISION, "integrated-revision": REVISION,
            "quality-gate-evidence": files(output), "code-review-diff": files("records/review.diff"),
            **{artifact: files(f"records/{artifact}.json") for artifact in REPORT_STAGES.values()},
            **{artifact: files(f"records/{artifact}.md") for artifact in REPORT_FINDINGS.values()},
            **(bindings or {}),
        }
        if approval:
            stages.append(stage(
                "release-approval", "approval", dependencies=("release", "integration", "quality-gate"),
                inputs=(*release_outputs, "integrated-revision", "quality-gate-evidence"), outputs=("release-decision",),
            ))
            mapping.update({name: files(f"records/{name}") for name in (*release_outputs, "release-decision")})
        run = component_run(self, self.store, stages, mapping)
        self.completed(run, "integration")
        return run

    def write_report(self, run, name, request, **overrides):
        artifact = REPORT_STAGES[name]
        record = self.store.inspect(run.id).stages[name]
        report = report_template(artifact, name, record.attempt_id, self.baseline, run_id=run.id, iteration=0)
        report.update(passed=True, disposition="pass")
        report.update(overrides)
        if overrides.get("passed") is False and "disposition" not in overrides:
            report["disposition"] = "actionable-defect"
        staged_file(request, artifact).write_text(json.dumps(report))
        staged_file(request, REPORT_FINDINGS[artifact]).write_text("Fixture findings")
        return self.adapter.execute.return_value

    def produce_reports(self, run, *, qa_defect=False, **last_overrides):
        for name in REPORT_STAGES:
            overrides = last_overrides if name == "security-review" else {}
            if name == "testing" and qa_defect:
                overrides = {"passed": False}
            self.adapter.execute.side_effect = lambda request: self.write_report(run, name, request, **overrides)
            self.completed(run, name)
        self.adapter.execute.side_effect = None

    def test_release_review_decision_and_completion_block_checkout_or_quality_drift(self):
        for approved in (False, True):
            for drift, error in (
                ("HEAD", "does not match the checked-out revision"),
                ("dirty", "requires a clean Git checkout"),
                ("report", "Gate 'quality-gate' is stale"),
                ("quality", "Gate 'quality-gate' is stale"),
            ):
                with self.subTest(approved=approved, drift=drift):
                    self.new_project()
                    run = self.create_quality_run(approval=True)
                    self.produce_reports(run)
                    self.completed(run, "quality-gate")
                    self.adapter.execute.side_effect = self.write_outputs
                    self.completed(run, "release")
                    gate = "release-approval"
                    review = inspect_approval(self.store, run.id, gate)
                    if approved:
                        decide_approval(self.store, run.id, gate, approved=True, review_id=review.review_id)
                        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)
                    self.adapter.execute.reset_mock()
                    if drift == "HEAD":
                        self.git("commit", "--allow-empty", "-qm", "Unreviewed clean commit")
                    elif drift == "dirty":
                        (self.root / "untracked").touch()
                    else:
                        producer, artifact = (("security-review", "security-review-result") if drift == "report"
                                              else ("quality-gate", "quality-gate-evidence"))
                        path = saved_file(self.store, run, producer, artifact)
                        path.chmod(0o600)
                        original = path.read_bytes()
                        path.write_bytes(b"Revised quality evidence")
                    saved = self.store.inspect(run.id)
                    with self.assertRaisesRegex(ArtifactError, error):
                        inspect_approval(self.store, run.id, gate)
                    self.assertEqual(self.store.inspect(run.id), saved)
                    if approved:
                        result = self.runner.advance(run.id)
                        self.assertIs(result.status, AdvanceStatus.BLOCKED)
                        self.assertIn(error, result.diagnostics)
                        evidence = self.store.inspect(run.id).stages[gate].evidence
                        self.assertEqual("approval_invalidation" in evidence, drift in ("report", "quality"))
                    else:
                        with self.assertRaisesRegex(ArtifactError, error):
                            decide_approval(self.store, run.id, gate, approved=True, review_id=review.review_id)
                        self.assertIs(self.store.inspect(run.id).stages[gate].status, StageStatus.PENDING)
                        self.assertFalse((self.root / "records/release-decision").exists())
                    self.adapter.execute.assert_not_called()
                    if drift == "HEAD":
                        self.git("checkout", "-q", "--detach", self.baseline)
                    elif drift == "dirty":
                        (self.root / "untracked").unlink()
                    else:
                        path.write_bytes(original)
                        self.assertIn("Gate 'quality-gate' is stale", self.runner.advance(run.id).diagnostics)
                        continue
                    if not approved:
                        decide_approval(self.store, run.id, gate, approved=True, review_id=review.review_id)
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)

    def test_report_aliases_are_rejected_before_dispatch(self):
        for alias in ("path", "symlink", "hard-link"):
            with self.subTest(alias=alias):
                self.new_project()
                qa = "records/test-results.json"
                review = "records/code-review-result.json"
                if alias == "symlink":
                    (self.root / qa).symlink_to(Path(review).name)
                elif alias == "hard-link":
                    (self.root / qa).write_text("Original")
                    os.link(self.root / qa, self.root / review)
                run = self.create_quality_run(bindings={"code-review-result": files(qa if alias == "path" else review)})
                blocked = self.runner.advance(run.id)
                self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
                self.assertRegex(blocked.diagnostics, "overlaps|unaliased")
                self.adapter.execute.assert_not_called()

    def test_report_alias_is_rechecked_when_quality_consumes_evidence(self):
        self.new_project()
        run = self.create_quality_run()
        self.produce_reports(run)
        report = saved_file(self.store, run, "code-review", "code-review-result")
        report.unlink()
        os.link(saved_file(self.store, run, "testing", "test-results"), report)
        blocked = self.runner.advance(run.id)
        self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
        self.assertIn("unaliased", blocked.diagnostics)
        self.assertFalse((self.root / "records/quality.json").exists())

    def test_mismatched_report_identity_is_rejected(self):
        for overrides in (
            {"stage_id": "code-review"}, {"attempt_id": "different"}, {"artifact_id": "code-review-result"},
            {"revision": "a" * 40}, {"passed": "true"}, {"run_id": "another-run"}, {"iteration": 1},
            {"iteration": False}, {"version": 2}, {"version": True}, {"unexpected": "field"},
            {"findings_artifact_id": "elsewhere"}, {"disposition": "unknown"}, {"disposition": []},
            {"passed": True, "disposition": "actionable-defect"},
        ):
            with self.subTest(overrides=overrides):
                self.new_project()
                run = self.create_quality_run()
                self.adapter.execute.side_effect = lambda request: self.write_report(run, "testing", request, **overrides)
                blocked = self.runner.advance(run.id)
                self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
                self.assertIs(self.store.inspect(run.id).stages["testing"].status, StageStatus.FAILED)

    def test_qa_publication_rejects_duplicate_decisions_and_invalid_findings(self):
        for problem in ("true-then-false", "false-then-true", "missing", "blank", "alias"):
            with self.subTest(problem=problem):
                self.new_project()
                run = self.create_quality_run()

                def write(request):
                    result = self.write_report(run, "testing", request, passed=problem == "true-then-false")
                    report = staged_file(request, "test-results")
                    findings = staged_file(request, "defect-reports")
                    if problem in ("true-then-false", "false-then-true"):
                        duplicate = "false" if problem == "true-then-false" else "true"
                        report.write_text(report.read_text()[:-1] + f', "passed": {duplicate}}}')
                    elif problem == "blank":
                        findings.write_text("  \n")
                    else:
                        findings.unlink()
                        if problem == "alias":
                            os.link(report, findings)
                    return result

                self.adapter.execute.side_effect = write
                self.assertIn(self.runner.advance(run.id).status, (AdvanceStatus.BLOCKED, AdvanceStatus.FAILED))
                saved = self.store.inspect(run.id).stages["testing"]
                self.assertIs(saved.status, StageStatus.FAILED)
                self.assertNotIn("artifact_publication", saved.evidence)
                for [destination] in saved.evidence["destinations"].values():
                    self.assertFalse((self.root / destination).exists())

    def test_duplicate_qa_cannot_reload_or_recover_even_with_matching_seal(self):
        for interrupted in (False, True):
            for passed in (False, True):
                with self.subTest(interrupted=interrupted, passed=passed):
                    self.new_project()
                    run = self.create_quality_run()

                    def write(request):
                        result = self.write_report(run, "testing", request, passed=passed)
                        report = staged_file(request, "test-results")
                        first = "false" if passed else "true"
                        report.write_text(f'{{"passed": {first}, ' + report.read_text()[1:])
                        return result

                    self.adapter.execute.side_effect = write
                    # Seed a matching workspace capture and seal with the permissive predecessor parser.
                    with patch("harness.stage_evidence.strict_report_json", side_effect=json.loads):
                        if interrupted:
                            with patch.object(RunExecution, "finish", side_effect=RunStateError("Outcome interrupted")):
                                result = self.runner.advance(run.id)
                            self.assertIs(result.status, AdvanceStatus.INTERRUPTED)
                        else:
                            result = self.runner.advance(run.id)
                            self.assertIs(result.status, AdvanceStatus.COMPLETED)
                    store = RunStore(self.root)
                    with self.assertRaisesRegex(RunStateError, "duplicate JSON key"):
                        if interrupted:
                            store.resolve_interrupted(run.id, "testing", attempt_id=result.attempt_id,
                                                      operator="offline", prior_work_stopped=True)
                        else:
                            store.inspect(run.id)
                    self.adapter.execute.assert_called_once()

    def test_quality_declines_negative_qa_with_incomplete_or_invalid_last_pair(self):
        artifact = "security-review-result"
        for problem in ("malformed", "missing findings", "blocked", "unrun", "stale input", "duplicate link"):
            with self.subTest(problem=problem):
                self.new_project()
                run = self.create_quality_run()
                overrides = {"passed": False, "disposition": problem} if problem in ("blocked", "unrun") else {}
                self.produce_reports(run, qa_defect=True, **overrides)
                self.adapter.execute.reset_mock()

                if problem in ("blocked", "unrun"):
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
                    record = self.store.inspect(run.id).stages["quality-gate"]
                    self.assertIs(record.failure_kind, FailureKind.TERMINAL)
                    self.assertNotIn("gate_negative", record.evidence)
                else:
                    with self.store.execution(run.id) as execution:
                        attempt = execution.start("quality-gate")
                        current = execution.snapshot
                        inputs = dict(execution.inputs)
                        record = current.stages["security-review"]
                        if problem == "missing findings":
                            del inputs[REPORT_FINDINGS[artifact]]
                        elif problem == "stale input":
                            inputs[artifact] = inputs["code-review-result"]
                        elif problem == "duplicate link":
                            current.producer_records["security-review"] = current.producer_records["design-review"]
                        else:
                            [path] = record.evidence["artifacts"][artifact]["files"]
                            original = self.root / path
                            original.chmod(0o600)
                            # Supply matching claimed bytes to exercise the gate parser after the first defect.
                            content = b'{"passed": true, "passed": false}'
                            original.write_bytes(content)
                            inputs[artifact] = ArtifactEvidence("files", files={path: sha256(content).hexdigest()})
                            record.evidence["artifacts"][artifact] = asdict(inputs[artifact])
                        ctx = CheckContext(current, attempt, inputs, execution.output_paths)
                        with self.assertRaises(ArtifactError):
                            SDLC_CHECKS["quality-gate"](ctx)
                        persisted = self.store.inspect(run.id).stages["quality-gate"]
                        self.assertNotIn("gate_negative", persisted.evidence)
                        self.assertNotIn("gate_pass", persisted.evidence)
                        self.assertFalse(ctx.output_paths["quality-gate-evidence"][0].exists())
                self.adapter.execute.assert_not_called()

    def test_recover_verified_negative_only_as_product_failure(self):
        self.new_project()
        run = self.create_quality_run()
        self.produce_reports(run, qa_defect=True, passed=False)
        self.adapter.execute.reset_mock()
        with patch.object(RunExecution, "finish", side_effect=RunStateError("Outcome write interrupted")):
            once = self.runner.advance(run.id)
        self.assertIs(once.status, AdvanceStatus.INTERRUPTED)
        store = RunStore(self.root)
        before = store.inspect(run.id).stages["quality-gate"]
        self.assertIs(before.status, StageStatus.IN_PROGRESS)
        self.assertEqual(before.evidence["gate_negative"]["inputs"], before.evidence["inputs"])
        links = before.evidence["gate_negative"]["links"]
        for artifact, findings in REPORT_FINDINGS.items():
            self.assertEqual(links[artifact], links[findings])
        self.assertEqual(len({links[artifact] for artifact in REPORT_FINDINGS}), len(REPORT_FINDINGS))
        self.assertNotIn("gate_pass", before.evidence)

        def recover(**kwargs):
            return store.resolve_interrupted(
                run.id, "quality-gate", attempt_id=once.attempt_id, operator="offline", prior_work_stopped=True, **kwargs,
            )

        with self.assertRaisesRegex(RunStateError, "only as product failure"):
            recover(stop_run=True)
        with self.assertRaisesRegex(RunStateError, "cannot activate artifacts"):
            recover(evidence={"artifacts": {"quality-gate-evidence": {}}})
        last = saved_file(store, run, "security-review", "security-review-findings")
        original = last.read_bytes()
        last.chmod(0o600)
        last.write_bytes(b"Stale evidence")
        with self.assertRaisesRegex(RunStateError, "differs from its saved evidence"):
            recover()
        last.write_bytes(original)
        recovered = recover()
        failed = recovered.stages["quality-gate"]
        self.assertIs(failed.status, StageStatus.FAILED)
        self.assertIs(failed.failure_kind, FailureKind.PRODUCT)
        self.assertNotIn("artifacts", failed.evidence)
        self.assertIs(recovered.stages["release"].status, StageStatus.PENDING)
        self.assertEqual(failed, store.inspect(run.id).stages["quality-gate"])
        self.assertFalse((self.root / before.evidence["destinations"]["quality-gate-evidence"][0]).exists())
        with self.assertRaisesRegex(RunStateError, "No matching interrupted attempt"):
            recover()
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
        self.adapter.execute.assert_not_called()

    def test_distinct_reports_pass_for_one_commit_and_a_negative_report_fails_quality(self):
        for passed in (True, False):
            with self.subTest(passed=passed):
                self.new_project()
                run = self.create_quality_run()
                self.produce_reports(run, passed=passed)
                result = self.runner.advance(run.id)
                path = self.root / "records/quality.json"
                self.assertIs(result.status, AdvanceStatus.COMPLETED if passed else AdvanceStatus.FAILED)
                if passed:
                    path = saved_file(self.store, run, "quality-gate", "quality-gate-evidence")
                    self.assertEqual(json.loads(path.read_bytes())["revision"], self.baseline)
                else:
                    self.assertFalse(path.exists())
                    failed = self.store.inspect(run.id).stages["quality-gate"]
                    self.assertIs(failed.failure_kind, FailureKind.PRODUCT)
                    self.assertIn("gate_negative", failed.evidence)
                    self.assertNotIn("artifacts", failed.evidence)

    def test_changed_or_removed_reports_persistently_block_release(self):
        for artifact in REPORT_STAGES.values():
            for removed in (True, False):
                with self.subTest(artifact=artifact, removed=removed):
                    self.new_project()
                    run = self.create_quality_run()
                    self.produce_reports(run)
                    self.completed(run, "quality-gate")
                    original = self.store.inspect(run.id).stages["quality-gate"]
                    producer = next(name for name, output in REPORT_STAGES.items() if output == artifact)
                    report = saved_file(self.store, run, producer, artifact)
                    report.chmod(0o600)
                    content = report.read_bytes()
                    if removed:
                        report.unlink()
                    else:
                        report.write_bytes(content + b" ")
                    result = self.runner.advance(run.id)
                    self.assertEqual(result.stage_id, "release")
                    self.assertIs(result.status, AdvanceStatus.BLOCKED)
                    self.assertIn("Gate 'quality-gate' is stale", result.diagnostics)
                    self.assertIn(artifact, result.diagnostics)
                    report.write_bytes(content)
                    store = RunStore(self.root)
                    reopened = SequentialOrchestrator(store, self.adapter, checks=SDLC_CHECKS)
                    self.assertIs(reopened.advance(run.id).status, AdvanceStatus.BLOCKED)
                    saved = store.inspect(run.id).stages["quality-gate"]
                    self.assertEqual(saved.attempt_id, original.attempt_id)
                    self.assertEqual(saved.evidence["gate_pass"], original.evidence["gate_pass"])
                    self.assertIn("gate_invalidation", saved.evidence)
                    self.assertEqual(self.adapter.execute.call_count, len(REPORT_STAGES))

    def test_changed_gate_output_blocks_indirect_dependents_and_run_completion(self):
        for finished in (False, True):
            with self.subTest(finished=finished):
                self.new_project()
                run = self.create_quality_run(indirect=True)
                self.produce_reports(run)
                self.completed(run, "quality-gate")
                self.completed(run, "prepare-release")
                if finished:
                    self.completed(run, "release")
                file = saved_file(self.store, run, "quality-gate", "quality-gate-evidence")
                file.chmod(0o600)
                file.write_text("Different evidence")
                result = self.runner.advance(run.id)
                self.assertIs(result.status, AdvanceStatus.BLOCKED)
                self.assertEqual(result.stage_id, None if finished else "release")
                self.assertIn("Output evidence differs", result.diagnostics)

    def test_gate_pass_without_starting_evidence_cannot_authorize_work(self):
        self.new_project()
        run = self.create_candidate_run()
        self.completed(run, "integration")
        def remove_starting_outputs(payload):
            payload.pop("starting_outputs")
            return payload
        replace_record(self.store, run.id, "integration", "attempt_started", remove_starting_outputs)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("starting_outputs", result.diagnostics)
        self.adapter.execute.assert_called_once()

    def test_agent_output_provenance_is_required_for_approval_and_progression(self):
        for change in ("missing", "missing-artifact", "unchanged", "wrong-path", "valid-reuse", "changed-original"):
            with self.subTest(change=change):
                self.new_project()
                output = self.root / "records" / "draft"
                reuse = change in ("valid-reuse", "changed-original")
                if reuse:
                    output.write_text("Original")
                mapping = {"draft": {**files("records/draft"), "reuse_original": reuse}}
                run = self.store.create(plan(
                    stage("author", outputs=("draft",)),
                    stage("approve", "approval", inputs=("draft",), dependencies=("author",)),
                    stage("next", dependencies=("approve",)),
                ), artifact_mapping=mapping)
                if not reuse:
                    self.adapter.execute.side_effect = self.write_outputs
                self.completed(run, "author")
                self.adapter.execute.reset_mock()
                evidence = self.store.inspect(run.id).stages["author"].evidence
                if change == "missing":
                    del evidence["starting_outputs"]
                elif change == "missing-artifact":
                    evidence["starting_outputs"] = {}
                elif change == "unchanged":
                    evidence["starting_outputs"]["draft"] = evidence["artifacts"]["draft"]["files"]
                elif change == "wrong-path":
                    evidence["starting_outputs"]["draft"] = {"records/other": None}
                elif change == "changed-original":
                    evidence["reused_originals"]["draft"]["records/draft"] = "0" * 64
                def change_start(payload):
                    payload["reused_originals"] = evidence["reused_originals"]
                    if "starting_outputs" in evidence:
                        payload["starting_outputs"] = evidence["starting_outputs"]
                    else:
                        payload.pop("starting_outputs")
                    return payload
                replace_record(self.store, run.id, "author", "attempt_started", change_start)
                store = RunStore(self.root)
                if change != "valid-reuse":
                    reason = "starting_outputs|starting output|reused original"
                    with self.assertRaisesRegex(RunStateError, reason):
                        store.inspect(run.id)
                    denied = SequentialOrchestrator(store, self.adapter).advance(run.id)
                    self.assertIs(denied.status, AdvanceStatus.BLOCKED)
                    self.assertRegex(denied.diagnostics, reason)
                    self.adapter.execute.assert_not_called()
                    continue
                runner = SequentialOrchestrator(store, self.adapter)
                result = runner.advance(run.id)
                self.adapter.execute.assert_not_called()
                self.assertIs(result.status, AdvanceStatus.WAITING_APPROVAL)
                decide_approval(store, run.id, "approve", approved=True, review_id=result.approval.review_id)
                self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
                self.assertIs(runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)

    def test_agent_without_starting_evidence_blocks_completion(self):
        self.new_project()
        run = self.store.create(plan(stage("author", outputs=("draft",))),
                                artifact_mapping={"draft": files("records/draft")})
        self.adapter.execute.side_effect = self.write_outputs
        self.completed(run, "author")
        self.adapter.execute.reset_mock()
        def remove_starting_outputs(payload):
            payload.pop("starting_outputs")
            return payload
        replace_record(self.store, run.id, "author", "attempt_started", remove_starting_outputs)
        result = self.runner.advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("starting_outputs", result.diagnostics)
        self.adapter.execute.assert_not_called()

    def test_untouched_preexisting_report_fails_completion_and_recovery(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                self.new_project()
                run = self.create_quality_run()
                artifact = "test-results"
                path = self.root / f"records/{artifact}.json"
                if interrupted:
                    self.adapter.execute.side_effect = KeyboardInterrupt
                    with self.assertRaises(KeyboardInterrupt):
                        self.runner.advance(run.id)
                    record = self.store.inspect(run.id).stages["testing"]
                    path.write_text("Old report")
                    evidence = {artifact: asdict(capture_files(self.root, artifact, (path,)))}
                    with self.assertRaisesRegex(RunStateError, "effect evidence"):
                        self.store.resolve_interrupted(
                            run.id, "testing", attempt_id=record.attempt_id, operator="reviewer",
                            prior_work_stopped=True, evidence={"artifacts": evidence},
                        )
                    other = self.store.create(plan(replace(stage("other"), role="unrelated-fixture")), artifact_mapping={})
                    self.assertIs(self.runner.advance(other.id).status, AdvanceStatus.INTERRUPTED)
                else:
                    path.write_text("Old report")
                    blocked = self.runner.advance(run.id)
                    self.assertIn("fresh artifact", blocked.diagnostics)
                    self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
                    self.adapter.execute.assert_not_called()
                self.assertEqual(path.read_text(), "Old report")

    def test_original_reuse_requires_explicit_contract_and_exact_bytes(self):
        for edited in (False, True):
            with self.subTest(edited=edited):
                self.new_project()
                path = self.root / "records/original.md"
                path.write_text("Original document")
                run = self.store.create(
                    plan(stage("document", outputs=("original",))),
                    artifact_mapping={"original": {**files("records/original.md"), "reuse_original": True}},
                )
                if edited:
                    def edit_original(request):
                        path.write_text("Changed document")
                        return self.adapter.execute.return_value

                    self.adapter.execute.side_effect = edit_original
                    blocked = self.runner.advance(run.id)
                    self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
                    self.assertIn("changed after the attempt started", blocked.diagnostics)
                else:
                    self.completed(run, "document")
                    message = json.loads(self.adapter.execute.call_args.args[0].prompt.split("\n\n", 1)[1])
                    [path] = message["reused_original_outputs"]["original"]
                    self.assertTrue(path.endswith("/staging/records/original.md"))
                    self.assertEqual(message["expected_file_outputs"], {})
                    evidence = self.store.inspect(run.id).stages["document"].evidence
                    self.assertEqual(list(evidence["reused_originals"]["original"].values()),
                                     list(evidence["artifacts"]["original"]["files"].values()))

    def test_recovery_refuses_new_report_without_attributable_completion(self):
        self.new_project()
        run = self.create_quality_run()

        def interrupt(request):
            self.write_report(run, "testing", request)
            raise KeyboardInterrupt

        self.adapter.execute.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.runner.advance(run.id)
        record = self.store.inspect(run.id).stages["testing"]
        path = self.root / attempt_directory(run.id, record.attempt_id) / "staging/records/test-results.json"
        report = asdict(capture_files(self.root, "test-results", (path,)))
        with self.assertRaisesRegex(RunStateError, "effect evidence"):
            self.store.resolve_interrupted(
                run.id, "testing", attempt_id=record.attempt_id, operator="reviewer", prior_work_stopped=True,
                evidence={"artifacts": {"test-results": report}},
            )
        self.assertIs(self.store.inspect(run.id).stages["testing"].status, StageStatus.IN_PROGRESS)
        self.adapter.execute.assert_called_once()

    def test_quality_publication_preserves_input_and_unrelated_file(self):
        for conflict in ("input", "existing"):
            with self.subTest(conflict=conflict):
                self.new_project()
                output = "records/test-results.json" if conflict == "input" else "records/existing"
                if conflict == "existing":
                    (self.root / output).write_bytes(b"Unrelated content")
                run = self.create_quality_run(output=output)
                if conflict == "existing":
                    self.produce_reports(run)
                failure = self.runner.advance(run.id)
                expected = "overlaps" if conflict == "input" else "fresh artifact"
                self.assertIn(expected, failure.diagnostics)
                if conflict == "existing":
                    self.assertEqual((self.root / output).read_bytes(), b"Unrelated content")
                else:
                    self.assertFalse((self.root / output).exists())
                self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
                self.assertEqual(self.adapter.execute.call_count, 0 if conflict == "input" else len(REPORT_STAGES))

    def test_interrupted_atomic_publication_exposes_no_final_file(self):
        self.new_project()
        run = self.create_quality_run()
        self.produce_reports(run)

        def interrupt(source, destination, **kwargs):
            with self.assertRaises(FileNotFoundError):
                os.stat(destination, dir_fd=kwargs["dst_dir_fd"])
            raise KeyboardInterrupt

        with patch("harness.artifacts.os.link", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.runner.advance(run.id)
        self.assertFalse((self.root / "records/quality.json").exists())
        self.assertEqual(list((self.root / "records").glob(".harness-*")), [])
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
        self.assertEqual(self.adapter.execute.call_count, len(REPORT_STAGES))

    def test_quality_pass_requires_the_bytes_published_by_the_handler(self):
        self.new_project()
        run = self.create_quality_run()
        self.produce_reports(run)

        def replace_content(root, relative, content):
            publish_new_file(root, relative, content)
            path = root / relative
            path.chmod(0o600)
            path.write_bytes(b"Different bytes")

        with patch("harness.checks.publish_new_file", side_effect=replace_content):
            blocked = self.runner.advance(run.id)
        self.assertIn("differs from the trusted result", blocked.diagnostics)
        gate = self.store.inspect(run.id).stages["quality-gate"]
        self.assertIs(gate.status, StageStatus.FAILED)
        self.assertNotIn("gate_pass", gate.evidence)
