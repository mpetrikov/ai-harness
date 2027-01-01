"""Offline acceptance of attempt originals and publication authority."""

import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

from harness.artifacts import ArtifactError, ArtifactEvidence, GitRevisions, publish_new_file
from harness.attempt_artifacts import attempt_directory, canonical_path, receipt_directory
from harness.checks import SDLC_CHECKS
from harness.execution import ExecutionResult, ExecutionStatus
from harness.orchestration import AdvanceStatus, CheckResult, SequentialOrchestrator, decide_approval, inspect_approval
from harness.stage_evidence import report_template
from harness.run_state import RunExecution, RunStateError, RunStore, StageStatus

from .state_fixtures import component_run, git, init_git, offline_workers, replace_record, staged_file
from .test_orchestration import files, plan, stage


class CanonicalPathTests(unittest.TestCase):
    def test_rejects_path_aliases_and_reserved_names(self):
        for path in ("./proof", "reports//proof", "reports/../proof", "reports/proof/",
                     "reports\\proof", "/proof", "C:/proof", ".Git/config", ".harness/artifacts/a"):
            with self.subTest(path=path), self.assertRaises(ArtifactError):
                canonical_path(path)
        self.assertEqual(canonical_path("reports/proof").as_posix(), "reports/proof")


@unittest.skipUnless(os.name == "posix", "attempt storage requires POSIX project locks")
class AttemptArtifactTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.adapter = Mock()

    def create(self, *stages, **mapping):
        return self.store.create(plan(*stages), artifact_mapping=mapping)

    def test_unqualified_adapter_has_no_authority_even_with_self_declared_capabilities(self):
        self.adapter.qualified = True
        self.adapter.requires_worker_qualification = False
        run = self.create(stage("author", outputs=("note",)), note=files("note.txt"))
        result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
        self.assertEqual(result.status, AdvanceStatus.BLOCKED)
        self.assertEqual(self.store.inspect(run.id), run)
        self.assertFalse((self.root / ".harness/artifacts").exists())
        self.adapter.execute.assert_not_called()

    def test_admitted_adapter_cannot_dispatch_an_agent_without_workspace_handoff(self):
        from harness.execution import ExecutionRequest

        run = self.create(stage("author", outputs=("report",)), report=files("report"))
        with self.store.execution(run.id) as execution:
            attempt = execution.start("author")
            with (patch("harness.attempt_artifacts.admitted_worker_identity", return_value="a" * 64),
                  self.assertRaisesRegex(RunStateError, "prepared workspace handoff")):
                execution._dispatch_agent(self.adapter, ExecutionRequest("fixture", "", self.root, 1))
        self.adapter.execute.assert_not_called()
        self.assertNotIn("dispatch", self.store.inspect(run.id).stages["author"].evidence)
        self.assertEqual(self.store.inspect(run.id).holds, (attempt,))

    def test_check_refuses_incomplete_or_inexact_claims_before_first_publication(self):
        for violation in ("missing", "extra", "path", "digest"):
            with self.subTest(violation=violation):
                run = self.create(stage("gate", "deterministic_gate", outputs=("a", "b")), a=files("a"), b=files("b"))

                def handler(context):
                    claims = {}
                    for name in ("a", "b"):
                        [path] = context.output_paths[name]
                        content = name.encode()
                        if name == "a" or violation != "missing":
                            path.write_bytes(content)
                        relative = path.relative_to(self.root).as_posix()
                        claims[name] = ArtifactEvidence("files", files={relative: sha256(content).hexdigest()})
                    if violation == "missing":
                        del claims["b"]
                    elif violation == "extra":
                        claims["extra"] = claims["b"]
                    elif violation == "path":
                        claims["b"] = claims["a"]
                    else:
                        [relative] = claims["b"].files
                        claims["b"] = ArtifactEvidence("files", files={relative: "0" * 64})
                    return CheckResult(True, published=claims)

                record_gate_pass = RunExecution._record_gate_pass

                def checkpoint(execution, revisions, claims):
                    if violation == "missing":
                        execution.output_paths["b"][0].write_bytes(b"unclaimed fixture bytes")
                    return record_gate_pass(execution, revisions, claims)

                runner = SequentialOrchestrator(self.store, self.adapter, checks={"gate": handler})
                with (patch.object(RunExecution, "_record_gate_pass", checkpoint),
                      patch.object(RunExecution, "finish", side_effect=RunStateError("interrupted outcome"))):
                    result = runner.advance(run.id)
                self.assertIs(result.status, AdvanceStatus.INTERRUPTED)
                record = self.store.inspect(run.id).stages["gate"]
                self.assertNotIn("gate_pass", record.evidence)
                for [path] in record.evidence["destinations"].values():
                    self.assertFalse((self.root / path).exists())
                with self.assertRaisesRegex(RunStateError, "No trusted passing result"):
                    self.store.resolve_interrupted(run.id, "gate", attempt_id=result.attempt_id, operator="fixture",
                                                   prior_work_stopped=True)
                self.store.resolve_interrupted(run.id, "gate", attempt_id=result.attempt_id, operator="fixture",
                                               prior_work_stopped=True, stop_run=True)

    def test_distinct_run_originals_and_stale_ambient_path(self):
        offline_workers(self)
        (self.root / "input.txt").write_text("First input")
        first, second = (
            self.create(stage("author", inputs=("request",), outputs=("note",)),
                        stage("consumer", inputs=("note",), dependencies=("author",)),
                        request=files("input.txt"), note=files("note.txt"))
            for _ in range(2)
        )
        output = b"first"

        def produce(request):
            if request.role == "fixture-author" and '"expected_file_outputs": {}' not in request.prompt:
                staged_file(request, "note").write_bytes(output)
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

        self.adapter.execute.side_effect = produce
        runner = SequentialOrchestrator(self.store, self.adapter)
        first_result = runner.advance(first.id)
        self.assertIs(first_result.status, AdvanceStatus.COMPLETED, first_result)
        (self.root / "input.txt").write_text("Second input")
        output = b"second"
        second_result = runner.advance(second.id)
        self.assertIs(second_result.status, AdvanceStatus.COMPLETED, second_result)
        original = self.store.read_attempt_original(first.id, first_result.attempt_id, purpose="input",
                                                    artifact="request", path="input.txt")
        self.assertEqual(original.content, b"First input")
        retained = [self.store.read_attempt_original(run.id, result.attempt_id, purpose="output",
                                                     artifact="note", path="note.txt")
                    for run, result in ((first, first_result), (second, second_result))]
        self.assertEqual([item.content for item in retained], [b"first", b"second"])
        self.assertNotEqual(retained[0].retained_path, retained[1].retained_path)
        (self.root / "note.txt").write_text("Ambient substitution")
        for wrong_path in ("../note.txt", retained[1].retained_path):
            with self.assertRaises(ArtifactError):
                self.store.read_attempt_original(first.id, first_result.attempt_id, purpose="output",
                                                 artifact="note", path=wrong_path)
        self.assertIs(runner.advance(first.id).status, AdvanceStatus.COMPLETED)
        prompt = json.loads(self.adapter.execute.call_args.args[0].prompt.split("\n\n", 1)[1])
        self.assertEqual(prompt["original_inputs"]["note"], [retained[0].retained_path])

    def test_retained_checkout_supplies_source_and_tests_after_git_collection(self):
        init_git(self.root)
        for path in ("source.py", "test_source.py"):
            (self.root / path).write_text(f"original {path}")
        git(self.root, "add", "source.py", "test_source.py")
        git(self.root, "commit", "-qm", "Source and test")
        saved_head = git(self.root, "rev-parse", "HEAD")
        run = self.create(stage("check", "deterministic_gate"))
        outcome = SequentialOrchestrator(self.store, self.adapter, checks={
            "check": lambda _: CheckResult(True),
        }).advance(run.id)
        self.assertIs(outcome.status, AdvanceStatus.COMPLETED, outcome)
        git(self.root, "reset", "--hard", "HEAD^")
        git(self.root, "reflog", "expire", "--expire=now", "--all")
        git(self.root, "gc", "--prune=now")
        reopened = RunStore(self.root)
        self.assertEqual(git(self.root, "rev-parse", f"refs/harness/{run.id}/{saved_head}"), saved_head)
        for path in ("source.py", "test_source.py"):
            self.assertFalse((self.root / path).exists())
            self.assertEqual(reopened.read_attempt_source(run.id, outcome.attempt_id, path),
                             f"original {path}".encode())
        git(self.root, "update-ref", "-d", f"refs/harness/{run.id}/{saved_head}")
        with self.assertRaisesRegex(ArtifactError, "retained Git object"):
            reopened.read_attempt_source(run.id, outcome.attempt_id, "test_source.py")

    def test_packed_retention_ref_requires_the_exact_name_and_direct_target(self):
        revision = init_git(self.root)
        run = self.create(stage("gate", "deterministic_gate"))
        git_revisions = GitRevisions(self.root)
        ref = f"refs/harness/{run.id}/{revision}"
        git_revisions.retain(run.id, revision)
        git(self.root, "pack-refs", "--all", "--prune")
        self.assertFalse((self.root / ".git" / ref).exists())
        git_revisions.verify_retained(run.id, revision)
        git(self.root, "update-ref", "-d", ref)
        git(self.root, "update-ref", ref + "/child", revision)
        git(self.root, "pack-refs", "--all", "--prune")
        self.assertEqual(git(self.root, "for-each-ref", "--format=%(refname)", ref), ref + "/child")
        with self.assertRaisesRegex(ArtifactError, "retained Git object"):
            git_revisions.verify_retained(run.id, revision)
        git(self.root, "update-ref", "-d", ref + "/child")
        git(self.root, "symbolic-ref", ref, "HEAD")
        with self.assertRaisesRegex(ArtifactError, "retained Git object"):
            git_revisions.verify_retained(run.id, revision)

    def test_tracked_physical_output_is_refused_at_reservation_and_at_write(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                self._tracked_physical_output(nested)

    def _publication_checkout(self, nested):
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        init_git(checkout)
        self.root = checkout / "nested [project]" if nested else checkout
        self.root.mkdir(exist_ok=True)
        self.store = RunStore(self.root)
        return checkout

    def _tracked_physical_output(self, nested):
        checkout = self._publication_checkout(nested)
        blob = git(checkout, "rev-parse", "HEAD:.gitignore")
        for late in (False, True):
            with self.subTest(late=late):
                run = self.create(stage("gate", "deterministic_gate", outputs=("report",)), report=files("report"))
                identifier = UUID(int=1)
                destination = attempt_directory(run.id, identifier.hex) / "published/report"
                indexed = (self.root / destination).relative_to(checkout).as_posix()

                def track_destination():
                    git(checkout, "update-index", "--add", "--cacheinfo", "100644", blob, indexed)

                def write(root, path, content):
                    track_destination()
                    publish_new_file(root, path, content)

                def handler(context):
                    [path] = context.output_paths["report"]
                    path.write_bytes(b"verified fixture")
                    evidence = ArtifactEvidence("files", files={path.relative_to(self.root).as_posix():
                                                               sha256(b"verified fixture").hexdigest()})
                    return CheckResult(True, published={"report": evidence})

                check = Mock(side_effect=handler)
                runner = SequentialOrchestrator(self.store, self.adapter, checks={"gate": check})
                if not late:
                    track_destination()
                with (patch("harness.run_state.uuid4", return_value=identifier),
                      patch("harness.stage_evidence.publish_new_file", side_effect=write)):
                    result = runner.advance(run.id)
                self.assertIs(result.status, AdvanceStatus.BLOCKED, result)
                self.assertIn("overlaps a tracked path", result.diagnostics)
                self.assertEqual(check.call_count, int(late))
                self.assertFalse((self.root / destination).exists())
                self.assertEqual(git(checkout, "ls-files", "--", f":(literal){indexed}"), indexed)
                self.assertNotIn("gate_pass", self.store.inspect(run.id).stages["gate"].evidence)
                self.assertEqual(self.store.inspect(run.id).producer_records, {})
                git(checkout, "update-index", "--force-remove", "--", indexed)

    def test_tracked_physical_receipt_is_refused_on_reservation_and_reconciliation(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                self._tracked_physical_receipt(nested)

    def _tracked_physical_receipt(self, nested):
        checkout = self._publication_checkout(nested)
        run = self.create(stage("review", "approval", outputs=("decision",)), decision=files("decision"))
        review = inspect_approval(self.store, run.id, "review")
        identifier = UUID(int=1)
        destination = receipt_directory(run.id, identifier.hex) / "decision"
        indexed = (self.root / destination).relative_to(checkout).as_posix()
        blob = git(checkout, "rev-parse", "HEAD:.gitignore")

        def decide():
            return decide_approval(self.store, run.id, "review", approved=True, review_id=review.review_id)

        def track_destination():
            git(checkout, "update-index", "--add", "--cacheinfo", "100644", blob, indexed)

        with patch("harness.run_state.uuid4", return_value=identifier):
            track_destination()
            with self.assertRaisesRegex(ArtifactError, "overlaps a tracked path"):
                decide()
            self.assertNotIn("pending_approval", self.store.inspect(run.id).stages["review"].evidence)
            git(checkout, "update-index", "--force-remove", "--", indexed)
            with (patch("harness.run_state.publish_new_file", side_effect=KeyboardInterrupt),
                  self.assertRaises(KeyboardInterrupt)):
                decide()
            track_destination()
            with self.assertRaisesRegex(ArtifactError, "overlaps a tracked path"):
                decide()
        self.assertFalse((self.root / destination).exists())
        saved = self.store.inspect(run.id)
        self.assertIs(saved.stages["review"].status, StageStatus.PENDING)
        self.assertIn("pending_approval", saved.stages["review"].evidence)
        self.assertEqual(saved.producer_records, {})
        git(checkout, "update-index", "--force-remove", "--", indexed)
        self.assertEqual(decide()["decision"], "approve")

    def test_nested_logical_destinations_and_unverifiable_git_are_refused(self):
        checkout = self._publication_checkout(nested=True)
        blob = git(checkout, "rev-parse", "HEAD:.gitignore")
        for kind in ("deterministic_gate", "approval"):
            with self.subTest(kind=kind):
                logical = f"{kind}.txt"
                indexed = (self.root / logical).relative_to(checkout).as_posix()
                run = self.create(stage("gate", kind, outputs=("report",)), report=files(logical))
                git(checkout, "update-index", "--add", "--cacheinfo", "100644", blob, indexed)
                if kind == "approval":
                    review = inspect_approval(self.store, run.id, "gate")
                    with self.assertRaisesRegex(ArtifactError, "overlaps a tracked path"):
                        decide_approval(self.store, run.id, "gate", approved=True, review_id=review.review_id)
                else:
                    check = Mock()
                    result = SequentialOrchestrator(self.store, self.adapter, checks={"gate": check}).advance(run.id)
                    self.assertIs(result.status, AdvanceStatus.BLOCKED)
                    self.assertIn("overlaps a tracked path", result.diagnostics)
                    check.assert_not_called()
                self.assertEqual(self.store.inspect(run.id), run)
                git(checkout, "update-index", "--force-remove", "--", indexed)

        (checkout / ".git/index").write_bytes(b"unverifiable index")
        destination = Path(".harness/artifacts/fresh")
        with self.assertRaisesRegex(ArtifactError, "Git revision check failed"):
            publish_new_file(self.root, destination, b"unpublished")
        self.assertFalse((self.root / destination).exists())

    def test_staged_symlink_hardlink_and_unowned_modes_cannot_publish(self):
        offline_workers(self)
        original = self.root / "original.txt"
        original.write_bytes(b"protected")
        for variant in ("symlink", "hardlink", "mode"):
            with self.subTest(variant=variant):
                project = self.root / variant
                project.mkdir()
                store = RunStore(project)
                run = store.create(plan(stage("author", outputs=("note",))),
                                   artifact_mapping={"note": files("note.txt")})

                def produce(request):
                    target = staged_file(request, "note")
                    if variant == "symlink":
                        target.symlink_to(original)
                    elif variant == "hardlink":
                        os.link(original, target)
                    else:
                        target.write_bytes(b"untrusted")
                        target.chmod(0o666)
                    return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

                self.adapter.execute.side_effect = produce
                result = SequentialOrchestrator(store, self.adapter).advance(run.id)
                self.assertIs(result.status, AdvanceStatus.BLOCKED, result)
                record = store.inspect(run.id).stages["author"]
                self.assertNotIn("artifact_publication", record.evidence)
                self.assertFalse((project / record.evidence["destinations"]["note"][0]).exists())
                self.assertEqual(original.read_bytes(), b"protected")

    def test_no_dispatch_crash_and_forged_files_cannot_recover(self):
        run = self.create(stage("author", outputs=("report",)), report=files("report.json"))
        with self.store.execution(run.id) as execution:
            attempt = execution.start("author")
            staging = execution.output_paths["report"][0]
        published = attempt_directory(run.id, attempt) / "published/report.json"
        content = json.dumps({"attempt_id": attempt, "passed": True}).encode()
        staging.write_bytes(content)
        publish_new_file(self.root, published, content)
        with self.assertRaisesRegex(RunStateError, "effect evidence"):
            RunStore(self.root).resolve_interrupted(run.id, "author", attempt_id=attempt, operator="fixture",
                                                   prior_work_stopped=True)
        self.assertEqual(self.store.inspect(run.id).holds, (attempt,))
        self.assertEqual((self.root / published).read_bytes(), content)

    def test_valid_qa_identity_written_after_no_dispatch_crash_cannot_recover(self):
        revision = init_git(self.root)
        run = component_run(self, self.store, (
            stage("integration", "deterministic_gate", inputs=("source-baseline",), outputs=("integrated-revision",)),
            stage("testing", inputs=("integrated-revision",), outputs=("test-results", "defect-reports"),
                  dependencies=("integration",)),
        ), {"source-baseline": {"kind": "revision"}, "integrated-revision": {"kind": "revision"},
            "test-results": files("records/qa.json"), "defect-reports": files("records/qa.md")})
        runner = SequentialOrchestrator(self.store, self.adapter, checks=SDLC_CHECKS)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        with self.store.execution(run.id) as execution:
            attempt = execution.start("testing")
        record = self.store.inspect(run.id).stages["testing"]
        [destination] = record.evidence["destinations"]["test-results"]
        content = json.dumps({
            **report_template("test-results", "testing", attempt, revision, run_id=run.id, iteration=0),
            "passed": True, "disposition": "pass",
        }).encode()
        publish_new_file(self.root, Path(destination), content)
        [findings] = record.evidence["destinations"]["defect-reports"]
        publish_new_file(self.root, Path(findings), b"No defects")
        with self.assertRaisesRegex(RunStateError, "effect evidence"):
            self.store.resolve_interrupted(run.id, "testing", attempt_id=attempt, operator="fixture",
                                           prior_work_stopped=True)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
        self.adapter.execute.assert_not_called()

    def test_sealed_group_recovers_after_outcome_crash_and_rechecks_originals(self):
        offline_workers(self)
        source = self.root / "input.txt"
        source.write_text("start input")
        run = self.create(stage("author", inputs=("request",), outputs=("report", "findings")),
                          request=files("input.txt"), report=files("report.json"), findings=files("findings.md"))

        def produce(request):
            staged_file(request, "report").write_bytes(b"report")
            staged_file(request, "findings").write_bytes(b"findings")
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

        self.adapter.execute.side_effect = produce
        with patch.object(RunExecution, "finish", side_effect=RunStateError("outcome commit interrupted")):
            result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
        self.assertIs(result.status, AdvanceStatus.INTERRUPTED, result)
        store = RunStore(self.root)
        record = store.inspect(run.id).stages["author"]
        self.assertNotIn("artifacts", record.evidence)
        checkpoint = record.evidence["artifact_publication"]
        self.assertEqual(set(checkpoint["artifacts"]), {"report", "findings"})

        def recover():
            return store.resolve_interrupted(run.id, "author", attempt_id=result.attempt_id, operator="fixture",
                                             prior_work_stopped=True)

        source.rename(source.with_suffix(".missing"))
        with self.assertRaises(RunStateError):
            recover()
        source.with_suffix(".missing").rename(source)
        findings = self.root / record.evidence["destinations"]["findings"][0]
        findings.rename(findings.with_suffix(".missing"))
        with self.assertRaises(RunStateError):
            recover()
        findings.with_suffix(".missing").rename(findings)
        self.assertIs(recover().stages["author"].status, StageStatus.SUCCEEDED)
        self.assertEqual(store.inspect(run.id).holds, ())
        with self.assertRaisesRegex(RunStateError, "No matching interrupted"):
            recover()
        self.adapter.execute.assert_called_once()

    def test_forged_checkpoint_owner_cannot_activate_output(self):
        offline_workers(self)
        run = self.create(stage("author"))
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
        self.assertIs(result.status, AdvanceStatus.COMPLETED, result)
        replace_record(self.store, run.id, "author", "artifact_publication",
                       lambda evidence: {**evidence, "owner": "foreign-worker"})
        with self.assertRaisesRegex(RunStateError, "checkpoint differs"):
            RunStore(self.root).inspect(run.id)

    def test_unknown_completion_verifier_blocks_other_runs_before_original_sqlite_open(self):
        offline_workers(self)
        run = self.create(stage("author"))
        next_run = self.create(stage("check", "deterministic_gate"))
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        check = Mock(return_value=CheckResult(True))
        runner = SequentialOrchestrator(self.store, self.adapter, checks={"check": check})
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        before = self.store.database_path.read_bytes()
        with (patch("harness.attempt_artifacts.verified_worker_effects", return_value=False),
              patch("harness.run_state.open_sqlite") as original):
            blocked = runner.advance(next_run.id)
        self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
        self.assertIn("verified worker", blocked.diagnostics)
        self.assertEqual(self.store.database_path.read_bytes(), before)
        original.assert_not_called()
        check.assert_not_called()

    def test_change_to_first_published_member_during_group_write_refuses_entire_group(self):
        offline_workers(self)
        run = self.create(stage("author", outputs=("first", "second")),
                          first=files("first.txt"), second=files("second.txt"))

        def produce(request):
            for name in ("first", "second"):
                staged_file(request, name).write_text(f"verified {name}")
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

        def substitute(root, relative, content):
            publish_new_file(root, relative, content)
            if relative.name == "second.txt":
                first = root / relative.with_name("first.txt")
                first.chmod(0o600)
                first.write_text("changed during publication")

        self.adapter.execute.side_effect = produce
        with patch("harness.stage_evidence.publish_new_file", side_effect=substitute):
            result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED, result)
        record = self.store.inspect(run.id).stages["author"]
        self.assertNotIn("artifact_publication", record.evidence)
        self.assertNotIn("artifacts", record.evidence)
        first = self.root / record.evidence["destinations"]["first"][0]
        self.assertEqual(first.read_text(), "changed during publication")
