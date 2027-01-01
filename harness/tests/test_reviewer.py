import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from harness import attempt_artifacts
from harness.artifacts import ArtifactError, capture_files, publish_new_file
from harness.checks import SDLC_CHECKS
from harness.effect_evidence import Fact, Phase, digest, observation, restricted_returns
from harness.execution import ExecutionResult, ExecutionStatus, execution_evidence
from harness.opencode import OpenCodeAdapter
from harness.orchestration import AdvanceStatus, SequentialOrchestrator
from harness.reviewer import MalformedReviewResponse
from harness.run_state import RunExecution, RunStateError, RunStore, StageStatus
from harness.stage_evidence import REPORT_FINDINGS, report_template
from harness.workflow import REVIEW_RESPONSE, REVIEW_STAGES, load_workflow

from .state_fixtures import (
    assert_invalid_attempt_history, component_run, offline_workers, replace_record, staged_file, tamper,
)
from .test_opencode import records, text_event
from .test_orchestration import files, plan, stage


REVIEWERS = tuple(sorted(REVIEW_STAGES))
FINDINGS = "# Findings\n\nChecked the original evidence.\n"
REVISION = {"kind": "revision"}


@unittest.skipUnless(os.name == "posix", "orchestration requires POSIX project locks")
class ReviewerPublicationTests(unittest.TestCase):
    def setUp(self):
        offline_workers(self, OpenCodeAdapter)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.adapter = Mock()
        self.runner = SequentialOrchestrator(self.store, self.adapter, checks=SDLC_CHECKS)
        self.workflow = {item.id: item for item in load_workflow()}
        self.git("init", "-q")
        for path in ("source.py", "test_source.py", "approved.md"):
            (self.root / path).write_text(f"Original {path}\n")
        (self.root / ".gitignore").write_text(".harness/\nrecords/\nreview-diffs/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Baseline")
        self.baseline = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()

    def review_plan(self, *names, quality=False, bindings=None, producer=True, consumer=True, legacy=False):
        stages = [stage("integration", "deterministic_gate", inputs=("source-baseline",),
                        outputs=("integrated-revision", "code-review-diff") if producer else ("integrated-revision",))]
        mapping = {
            "source-baseline": REVISION, "integrated-revision": REVISION,
            "approved": files("approved.md"), "source": files("source.py"), "unit-tests": files("test_source.py"),
        }
        if producer:
            mapping["code-review-diff"] = files(f"review-diffs/{uuid4().hex}.diff")
        for name in (("testing",) if quality else ()) + names:
            original = self.workflow[name]
            inputs = ("integrated-revision", "approved")
            if name == "code-review" and consumer:
                inputs += ("code-review-diff",)
            # These fixtures can also exercise a reviewer in a standalone orchestration plan.
            stages.append(replace(original, dependencies=("integration",), conditional_dependencies={},
                                  required_artifacts=inputs, output_contract=None if legacy else original.output_contract,
                                  workflow_contract=None))
            for artifact in original.outputs:
                extension = "json" if artifact.endswith("-result") or artifact == "test-results" else "md"
                mapping[artifact] = files(f"records/{artifact}.{extension}")
        if quality:
            results = ("test-results", *(f"{name}-result" for name in names))
            reports = tuple(artifact for result in results for artifact in (result, REPORT_FINDINGS[result]))
            stages.append(stage("quality-gate", "deterministic_gate", inputs=("integrated-revision", *reports),
                                outputs=("quality-gate-evidence",), dependencies=("testing", *names)))
            mapping["quality-gate-evidence"] = files("records/quality.json")
        extra = ("another-review-result",) if bindings and "another-review-result" in bindings else ()
        stages.append(stage("next", dependencies=(stages[-1].id,), outputs=extra))
        return plan(*stages), {**mapping, **(bindings or {})}

    def create(self, *names, **options):
        review_plan, mapping = self.review_plan(*names, **options)
        run = component_run(self, self.store, [group[0] for group in review_plan.groups], mapping)
        result = self.runner.advance(run.id)
        self.assertEqual((result.status, result.stage_id), (AdvanceStatus.COMPLETED, "integration"), result)
        self.adapter.reset_mock(side_effect=True)
        return run

    def output(self, run, name):
        producer = next(stage.id for stage in run.plan if name in stage.outputs)
        saved = self.store.inspect(run.id).stages[producer].evidence
        if name in saved.get("destinations", {}):
            [path] = saved["destinations"][name]
            return self.root / path
        return self.root / run.artifact_mapping[name]["paths"][0]

    def response(self, run, name, request, *, passed=True, alter=json.dumps):
        record = self.store.inspect(run.id).stages[name]
        self.assertEqual(record.status, StageStatus.IN_PROGRESS)
        self.assertEqual(request.role, f"{name}er")
        message = json.loads(request.prompt.split("\n\n", 1)[1])
        expected_inputs = {"integrated-revision": self.baseline, "approved": list(record.evidence["originals"]["approved"]["files"])}
        if name == "code-review":
            expected_inputs["code-review-diff"] = list(record.evidence["originals"]["code-review-diff"]["files"])
        self.assertEqual(message["original_inputs"], expected_inputs)
        self.assertEqual(message["stage"], name)
        self.assertEqual(message.keys(), {"stage", "change_references", "original_inputs", "review_response"})
        findings, result = f"{name}-findings", f"{name}-result"
        for artifact in (findings, result):
            self.assertNotIn(run.artifact_mapping[artifact]["paths"][0], request.prompt)
        response = message["review_response"]
        self.assertEqual(response.keys(), {findings, result})
        self.assertEqual(response[result], report_template(
            result, name, record.attempt_id, self.baseline, run_id=run.id, iteration=0,
        ))
        response[findings] = FINDINGS
        response[result].update(passed=passed, disposition="pass" if passed else "actionable-defect")
        return ExecutionResult(ExecutionStatus.SUCCESS, 0.1, text=alter(response))

    def qa_response(self, run, request):
        self.assertEqual(request.role, "qa-engineer")
        prompt = json.loads(request.prompt.split("\n\n", 1)[1])
        self.assertNotIn("review_response", prompt)
        [report] = prompt["json_reports"]
        self.assertTrue(report["path"].endswith("/staging/records/test-results.json"))
        self.assertEqual(report["template"]["attempt_id"], self.store.inspect(run.id).stages["testing"].attempt_id)
        for name in ("test-results", "defect-reports"):
            path = staged_file(request, name)
            path.write_text(json.dumps({**report["template"], "passed": True, "disposition": "pass"}) if name == "test-results" else "None")
        return ExecutionResult(ExecutionStatus.SUCCESS, 0.1, text="QA summary")

    def test_all_reviewer_roles_publish_and_quality_uses_their_results_with_qa(self):
        run = self.create(*REVIEWERS, quality=True)
        self.adapter.execute.side_effect = lambda request: self.qa_response(run, request)
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        for name in REVIEWERS:
            self.assertEqual(next(item for item in run.plan if item.id == name).output_contract, REVIEW_RESPONSE)
            self.adapter.execute.side_effect = lambda request: self.response(run, name, request)
            outcome = self.runner.advance(run.id)
            self.assertEqual((outcome.status, outcome.stage_id), (AdvanceStatus.COMPLETED, name), outcome)
            record = RunStore(self.root).inspect(run.id).stages[name]
            self.assertEqual(record.evidence["artifact_publication"]["artifacts"], record.evidence["artifacts"])
            findings, result = f"{name}-findings", f"{name}-result"
            self.assertEqual(self.output(run, findings).read_text(), FINDINGS)
            self.assertEqual(json.loads(self.output(run, result).read_text()), {
                **report_template(result, name, outcome.attempt_id, self.baseline, run_id=run.id, iteration=0),
                "passed": True, "disposition": "pass",
            })
        gate = self.runner.advance(run.id)
        self.assertEqual((gate.status, gate.stage_id), (AdvanceStatus.COMPLETED, "quality-gate"), gate)
        self.assertEqual(self.adapter.execute.call_count, 4)

    def test_malformed_or_foreign_responses_publish_neither_file_for_each_role(self):
        for name in REVIEWERS:
            findings, result = f"{name}-findings", f"{name}-result"
            malformed = {
                "syntax": lambda _: "{",
                "fenced": lambda data: f"```json\n{json.dumps(data)}\n```",
                "array": lambda data: json.dumps([data]),
                "duplicate artifact": lambda data: json.dumps(data)[:-1] + f', "{findings}": "again"}}',
                "duplicate true then false": lambda data: json.dumps(data)[:-2] + ', "passed": false}}',
                "duplicate false then true": lambda data: json.dumps({
                    **data, result: {**data[result], "passed": False, "disposition": "actionable-defect"},
                })[:-2] + ', "passed": true}}',
                "missing artifact": lambda data: json.dumps({result: data[result]}),
                "foreign artifact": lambda data: json.dumps({**data, "test-results": data[result]}),
                "blank findings": lambda data: json.dumps({**data, findings: " \n"}),
                "bad unicode": lambda data: json.dumps({**data, findings: "\ud800"}),
                "findings object": lambda data: json.dumps({**data, findings: {"path": "source.py"}}),
                "result string": lambda data: json.dumps({**data, result: json.dumps(data[result])}),
                "missing field": lambda data: json.dumps({**data, result: {"passed": True}}),
            }
            for key, value in {"artifact_id": "test-results", "stage_id": "testing", "attempt_id": "past",
                               "revision": "0" * 40, "passed": 1, "path": "../source.py", "version": 2,
                               "run_id": "other", "iteration": 1, "findings_artifact_id": "other"}.items():
                malformed[key] = lambda data, key=key, value=value: json.dumps({
                    **data, result: {**data[result], key: value},
                })
            for problem, alter in malformed.items():
                with self.subTest(role=name, problem=problem):
                    self.setUp()
                    run = self.create(name)
                    self.adapter.execute.side_effect = lambda request: self.response(run, name, request, alter=alter)
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
                    saved = RunStore(self.root).inspect(run.id)
                    self.assertIn("completion_error", saved.stages[name].evidence)
                    proof = saved.stages[name].evidence["phases"][Phase.PUBLICATION]["observation"]
                    self.assertEqual(saved.stages[name].evidence["dispatch"]["acquisition"], "controlled-review")
                    self.assertEqual(proof["terminal_evidence"]["kind"], Fact.MALFORMED_REVIEW)
                    self.assertEqual(proof["domains"]["local_staged_source_and_files"], "excluded")
                    self.assertIs(saved.stages["next"].status, StageStatus.PENDING)
                    self.assertFalse(self.output(run, findings).exists())
                    self.assertFalse(self.output(run, result).exists())
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
                    self.adapter.execute.assert_called_once()

    def test_protected_or_aliased_mappings_are_rejected_before_dispatch_for_each_role(self):
        for name in REVIEWERS:
            self.setUp()
            records = self.root / "records"
            records.mkdir()
            (records / "occupied.md").write_text(FINDINGS)
            (records / "approved-link").symlink_to(self.root / "approved.md")
            (records / "dangling").symlink_to(records / "missing")
            (records / "nested-link").symlink_to(records, target_is_directory=True)
            (records / "outside-link").symlink_to(self.root.parent, target_is_directory=True)
            foreign = "records/other-review.json"
            run = self.create(name, bindings={"another-review-result": files(foreign)})
            findings, result = f"{name}-findings", f"{name}-result"
            cases = {
                "source": files("source.py"), "tests": files("test_source.py"), "approved": files("approved.md"),
                "traversal": files("records/../source.py"), "absolute": files(str(records / "new.md")),
                "symlink": files("records/approved-link"), "dangling": files("records/dangling"),
                "symlink parent": files("records/nested-link/new.md"), "outside": files("records/outside-link/new.md"),
                "hardlink": files("records/test-link"), "alias": files("records//aliased.md"),
                "dot alias": files("records/./aliased.md"), "reserved": files(".harness/new.md"),
                "same file": files(f"records/{result}.json"), "nested collision": files(f"records/{result}.json/new.md"),
                "case alias": files(f"records/{result.upper()}.JSON"),
                "foreign output": files(foreign), "foreign parent": files(f"{foreign}/new.md"),
                "preexisting": files("records/occupied.md"), "unignored": files("new.md"),
                "multiple files": files("records/a.md", "records/b.md"),
                "reused original": {**files("records/new.md"), "reuse_original": True},
            }
            for problem, binding in cases.items():
                with self.subTest(role=name, problem=problem):
                    if problem == "hardlink":
                        os.link(self.root / "test_source.py", records / "test-link")
                    mapping = {**run.artifact_mapping, findings: binding}
                    with tamper(self.store, "runs") as db:
                        db.execute("UPDATE runs SET artifact_mapping = ? WHERE id = ?", (json.dumps(mapping), run.id))
                    blocked = self.runner.advance(run.id)
                    self.assertIs(blocked.status, AdvanceStatus.BLOCKED, blocked)
                    self.assertIsNone(blocked.attempt_id)
                    self.adapter.execute.assert_not_called()
                    self.assertFalse((self.root / run.artifact_mapping[result]["paths"][0]).exists())
                    self.assertFalse((self.root / foreign).exists())
                    with tamper(self.store, "runs") as db:
                        db.execute("UPDATE runs SET artifact_mapping = ? WHERE id = ?", (json.dumps(run.artifact_mapping), run.id))
                    if problem == "hardlink":
                        (records / "test-link").unlink()
        self.assertEqual((records / "occupied.md").read_text(), FINDINGS)
        for path in ("source.py", "test_source.py", "approved.md"):
            self.assertEqual((self.root / path).read_text(), f"Original {path}\n")

    def test_each_reviewer_can_report_failure_and_block_the_quality_gate(self):
        for failed in REVIEWERS:
            with self.subTest(role=failed):
                self.setUp()
                root = f"records/{failed}"
                bindings = {artifact: files(f"{root}/{artifact}.out") for name in (*REVIEWERS, "testing")
                            for artifact in self.workflow[name].outputs}
                bindings["test-results"] = files("records/test-results.json")
                run = self.create(*REVIEWERS, quality=True, bindings=bindings)
                self.adapter.execute.side_effect = lambda request: self.qa_response(run, request)
                self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.COMPLETED)
                for name in REVIEWERS:
                    self.adapter.execute.side_effect = lambda request: self.response(run, name, request, passed=name != failed)
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.COMPLETED)
                gate = self.runner.advance(run.id)
                self.assertIs(gate.status, AdvanceStatus.FAILED, gate)
                self.assertIn(failed, gate.diagnostics)
                self.assertFalse(self.output(run, "quality-gate-evidence").exists())
                self.assertIs(self.store.inspect(run.id).stages["next"].status, StageStatus.PENDING)

    def test_partial_publication_blocks_completion_and_cannot_replay(self):
        for name in REVIEWERS:
            with self.subTest(role=name):
                self.setUp()
                run = self.create(name)
                self.adapter.execute.side_effect = lambda request: self.response(run, name, request)

                def fail_result(root, destination, content):
                    if destination.suffix == ".json":
                        raise OSError("Injected result publication failure")
                    publish_new_file(root, destination, content)

                with patch("harness.stage_evidence.publish_new_file", side_effect=fail_result):
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
                saved = self.store.inspect(run.id)
                self.assertIs(saved.stages[name].status, StageStatus.IN_PROGRESS)
                self.assertNotIn("artifact_publication", saved.stages[name].evidence)
                self.assertNotIn("artifacts", saved.stages[name].evidence)
                self.assertEqual(self.output(run, f"{name}-findings").read_text(), FINDINGS)
                self.assertFalse(self.output(run, f"{name}-result").exists())
                proof = saved.stages[name].evidence["phases"][Phase.PUBLICATION]["observation"]
                self.assertEqual(proof["terminal_evidence"]["kind"], Fact.PUBLICATION_FAILED)
                self.assertEqual(proof["domains"]["local_staged_source_and_files"], "unknown")
                self.assertIs(saved.stages["next"].status, StageStatus.PENDING)
                self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
                self.adapter.execute.assert_called_once()

    def _review_adapter(self, name, change_response=lambda response: None):
        executable = self.root / ".harness" / "fixture-cli"
        executable.touch(mode=0o700)
        calls = []

        def invoke(argv, *, input=None, **kwargs):
            calls.append(argv[1])
            if input is None:
                stdout = f"{name}er (primary)\n".encode()
            else:
                response = json.loads(input.split(b"\n\n", 1)[1])["review_response"]
                response[f"{name}-findings"] = FINDINGS
                change_response(response)
                stdout = records(text_event(json.dumps(response)))
            completed = subprocess.CompletedProcess(argv, 0, stdout, b"")
            measured = restricted_returns.get()
            self.assertIsNotNone(measured)
            measured.append((identity, completed))
            return completed

        adapter = OpenCodeAdapter(executable, runner=invoke)
        identity = attempt_artifacts.admitted_worker_identity(adapter)
        return adapter, calls

    def test_valid_review_cannot_reclassify_partial_publication_as_malformed(self):
        name = "code-review"
        run = self.create(name)
        other = self.store.create(plan(replace(stage("other"), role="fixture-other")), artifact_mapping={}).id
        alias = Path(self.enterContext(tempfile.TemporaryDirectory())) / "root-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        adapter, calls = self._review_adapter(name)
        runner = SequentialOrchestrator(self.store, adapter)

        def fail_result(root, destination, content):
            if destination.suffix == ".json":
                raise ArtifactError("Injected result publication failure")
            publish_new_file(root, destination, content)

        with patch("harness.stage_evidence.publish_new_file", side_effect=fail_result):
            outcome = runner.advance(run.id)
        self.assertIs(outcome.status, AdvanceStatus.FAILED, outcome)
        reopened = RunStore(self.root)
        saved = reopened.inspect(run.id)
        record = saved.stages[name]
        findings, result = (self.output(run, f"{name}-{suffix}") for suffix in ("findings", "result"))
        self.assertEqual(findings.read_text(), FINDINGS)
        self.assertFalse(result.exists())
        self.assertNotIn("artifacts", record.evidence)
        self.assertIn("completion_error", record.evidence)
        self.assertEqual(saved.holds, (outcome.attempt_id,))
        self.assertEqual(saved.authorized_retries, 0)
        self.assertEqual(reopened.inspect_retry(run.id).reason, "project_effect_hold")

        phases = record.evidence["phases"]
        operation = phases[Phase.WORKER_COMPLETION]["intent"]["operation"]
        publication = phases[Phase.PUBLICATION]
        intent = publication["intent"]
        self.assertEqual(publication["observation"]["terminal_evidence"]["kind"], Fact.PUBLICATION_FAILED)
        update = ("UPDATE history SET payload = ? WHERE run_id = ? AND kind = 'effect_observation' "
                  "AND json_extract(payload, '$.operation') = ?")
        with tamper(self.store, "history") as db:
            forged = observation(intent, Fact.MALFORMED_REVIEW, "runner-v1", None)
            db.execute(update, (json.dumps(forged), run.id, intent["operation"]))
        assert_invalid_attempt_history(
            self, self.store, run.id, name, record, alias=alias, other=other, adapter=adapter,
            error="conflicts with the malformed review observation",
        )
        with tamper(self.store, "history") as db:
            db.execute(update, (json.dumps(publication["observation"]), run.id, intent["operation"]))
        cleared = reopened.resolve_effects(run.id, name, attempt_id=outcome.attempt_id,
                                           operation_id=operation, operator="fixture")
        self.assertEqual(cleared.holds, saved.holds)
        self.assertEqual(reopened.inspect_retry(run.id).reason, "project_effect_hold")
        self.assertEqual(findings.read_text(), FINDINGS)
        self.assertFalse(result.exists())
        self.assertEqual(calls, ["agent", "run"])

    def test_malformed_review_uses_the_bound_response_before_write_and_on_replay(self):
        name = "code-review"
        for field in ("attempt_id", "revision"):
            with self.subTest(field=field):
                self.setUp()
                run = self.create(name)

                def mismatch(response):
                    response[f"{name}-result"][field] = "0" * len(response[f"{name}-result"][field])

                adapter, calls = self._review_adapter(name, mismatch)
                outcome = SequentialOrchestrator(self.store, adapter).advance(run.id)
                self.assertIs(outcome.status, AdvanceStatus.FAILED, outcome)
                reopened = RunStore(self.root)
                saved = reopened.inspect(run.id)
                self.assertEqual(saved.holds, ())
                proof = saved.stages[name].evidence["phases"][Phase.PUBLICATION]["observation"]
                self.assertEqual(proof["terminal_evidence"]["kind"], Fact.MALFORMED_REVIEW)
                for suffix in ("findings", "result"):
                    self.assertFalse(self.output(run, f"{name}-{suffix}").exists())
                self.assertEqual(reopened.inspect_retry(run.id).reason, "eligible")
                self.assertEqual(calls, ["agent", "run"])

    def test_false_malformed_review_is_rejected_before_observation_is_saved(self):
        name = "code-review"
        run = self.create(name)
        adapter, calls = self._review_adapter(name)
        with patch("harness.reviewer.publish_review_response",
                   side_effect=MalformedReviewResponse("Injected parser disagreement")):
            outcome = SequentialOrchestrator(self.store, adapter).advance(run.id)
        self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED, outcome)
        self.assertIn("conflicts with the malformed review observation", outcome.diagnostics)
        saved = RunStore(self.root).inspect(run.id)
        evidence = saved.stages[name].evidence
        self.assertNotIn("observation", evidence["phases"][Phase.PUBLICATION])
        self.assertEqual(saved.holds, (outcome.attempt_id,))
        self.assertEqual(calls, ["agent", "run"])

    def test_malformed_review_without_durable_response_cannot_clear_publication_hold(self):
        name = "code-review"
        run = self.create(name)
        adapter, calls = self._review_adapter(name, dict.clear)
        with patch.object(RunExecution, "finish", side_effect=RunStateError("Outcome write interrupted")):
            outcome = SequentialOrchestrator(self.store, adapter).advance(run.id)
        self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED, outcome)
        reopened = RunStore(self.root)
        stopped = reopened.resolve_interrupted(run.id, name, attempt_id=outcome.attempt_id, operator="fixture",
                                               prior_work_stopped=True, stop_run=True)
        evidence = stopped.stages[name].evidence
        self.assertNotIn("execution", evidence)
        phases = evidence["phases"]
        self.assertEqual(phases[Phase.PUBLICATION]["observation"]["terminal_evidence"]["kind"], Fact.MALFORMED_REVIEW)
        cleared_worker = reopened.resolve_effects(
            run.id, name, attempt_id=outcome.attempt_id, operator="fixture",
            operation_id=phases[Phase.WORKER_COMPLETION]["intent"]["operation"],
        )
        self.assertEqual(cleared_worker.holds, stopped.holds)
        self.assertIn("effect_clearance", cleared_worker.stages[name].evidence)
        self.assertEqual(reopened.inspect(run.id), cleared_worker)
        self.assertEqual(calls, ["agent", "run"])

    def test_existing_file_created_during_adapter_execution_blocks_both_publications(self):
        name = "code-review"
        run = self.create(name)
        def occupied(request):
            result_path = self.output(run, f"{name}-result")
            result_path.parent.mkdir(parents=True)
            result_path.write_text("Already owned")
            return self.response(run, name, request)

        self.adapter.execute.side_effect = occupied
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
        result_path = self.output(run, f"{name}-result")
        self.assertEqual(result_path.read_text(), "Already owned")
        self.assertFalse(self.output(run, f"{name}-findings").exists())

    def test_input_or_checkout_drift_during_review_blocks_publication(self):
        for drift in ("input", "checkout"):
            with self.subTest(drift=drift):
                self.setUp()
                (self.root / "records").mkdir()
                original = self.root / "records/original.md"
                original.write_text("Approved evidence")
                name = "code-review"
                run = self.create(name, bindings={"approved": files("records/original.md")})

                def change(request):
                    if drift == "input":
                        original.write_text("Changed evidence")
                    else:
                        self.git("commit", "--allow-empty", "-qm", "Checkout drift")
                    return self.response(run, name, request)

                self.adapter.execute.side_effect = change
                self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
                self.assertFalse(self.output(run, f"{name}-findings").exists())
                self.assertFalse(self.output(run, f"{name}-result").exists())

    def test_changed_published_bytes_do_not_establish_review_evidence(self):
        name = "design-review"
        run = self.create(name)
        self.adapter.execute.side_effect = lambda request: self.response(run, name, request)

        def substitute(root, path, content):
            publish_new_file(root, path, content)
            if path.suffix == ".json":
                findings = root / path.with_name(f"{name}-findings.md")
                findings.chmod(0o600)
                findings.write_text("Substituted findings")

        with patch("harness.reviewer.publish_new_file", side_effect=substitute):
            self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
        evidence = self.store.inspect(run.id).stages[name].evidence
        self.assertNotIn("artifact_publication", evidence)
        self.assertNotIn("artifacts", evidence)

    def test_publication_never_follows_a_parent_link_replaced_after_validation(self):
        name = "design-review"
        run = self.create(name)
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.adapter.execute.side_effect = lambda request: self.response(run, name, request)

        def swap_parent(root, path, content):
            directory = root / path.parent
            directory.rmdir()
            directory.symlink_to(outside, target_is_directory=True)
            publish_new_file(root, path, content)

        with patch("harness.reviewer.publish_new_file", side_effect=swap_parent):
            self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.FAILED)
        self.assertEqual(list(outside.iterdir()), [])

    def test_git_ignored_tracked_path_is_rejected_even_when_absent_from_the_worktree(self):
        name = "security-review"
        path = self.root / "records/source.py"
        path.parent.mkdir()
        path.write_text("Tracked source\n")
        self.git("add", "-f", "records/source.py")
        self.git("commit", "-qm", "Track ignored source")
        self.git("update-index", "--skip-worktree", "records/source.py")
        path.unlink()
        run = self.create(name, bindings={f"{name}-findings": files("records/source.py")})
        blocked = self.runner.advance(run.id)
        self.assertIs(blocked.status, AdvanceStatus.BLOCKED, blocked)
        self.assertIn("untracked, Git-ignored", blocked.diagnostics)
        self.adapter.execute.assert_not_called()
        self.assertFalse(path.exists())

    def test_interrupted_publication_keeps_hold_until_completion_and_effect_proof(self):
        for name in REVIEWERS:
            for checkpoint in (False, True):
                with self.subTest(role=name, checkpoint=checkpoint):
                    self.setUp()
                    folder = f"records/{name}/{checkpoint}"
                    run = self.create(name, bindings={artifact: files(f"{folder}/{artifact}")
                                                      for artifact in self.workflow[name].outputs})
                    self.adapter.execute.side_effect = lambda request: self.response(run, name, request)
                    findings, result = f"{name}-findings", f"{name}-result"

                    def interrupt(root, path, content):
                        if path.name == result:
                            raise RuntimeError("Process interrupted during publication")
                        publish_new_file(root, path, content)

                    failure = (patch.object(RunExecution, "finish", side_effect=RunStateError("Commit interrupted"))
                               if checkpoint else patch("harness.stage_evidence.publish_new_file", side_effect=interrupt))
                    with failure:
                        outcome = self.runner.advance(run.id)
                    self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED, outcome)
                    self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.INTERRUPTED)
                    store = RunStore(self.root)
                    saved = store.inspect(run.id).stages[name].evidence
                    self.assertEqual("artifact_publication" in saved, checkpoint)

                    def recover(artifacts):
                        return store.resolve_interrupted(run.id, name, attempt_id=outcome.attempt_id,
                                                         operator="fixture", prior_work_stopped=True,
                                                         evidence={"artifacts": artifacts})

                    def capture():
                        return {artifact: asdict(capture_files(self.root, artifact, (self.output(run, artifact),)))
                                for artifact in (findings, result)}

                    if checkpoint:
                        path = self.output(run, findings)
                        path.chmod(0o600)
                        path.write_text("Substituted findings")
                        with self.assertRaises(RunStateError):
                            recover(capture())
                        path.write_text(FINDINGS)
                        with patch("harness.attempt_artifacts.verified_worker_effects", return_value=False):
                            with self.assertRaisesRegex(RunStateError, "effect evidence"):
                                recover(saved["artifact_publication"]["artifacts"])
                        self.assertIs(recover(saved["artifact_publication"]["artifacts"]).stages[name].status,
                                      StageStatus.SUCCEEDED)
                    else:
                        self.assertFalse(self.output(run, result).exists())
                        self.output(run, result).write_text(json.dumps({
                            **report_template(result, name, outcome.attempt_id, self.baseline, run_id=run.id, iteration=0),
                            "passed": True, "disposition": "pass",
                        }))
                        with self.assertRaisesRegex(RunStateError, "effect evidence"):
                            recover(capture())
                        store.resolve_interrupted(run.id, name, attempt_id=outcome.attempt_id, operator="fixture",
                                                  prior_work_stopped=True, stop_run=True)
                    self.adapter.execute.assert_called_once()

    def test_new_sdlc_plan_rejects_incomplete_diff_handoff(self):
        for producer, consumer in ((False, True), (True, False), (False, False)):
            with self.subTest(producer=producer, consumer=consumer):
                review_plan, mapping = self.review_plan("code-review", producer=producer, consumer=consumer)
                with self.assertRaisesRegex(RunStateError, "SDLC contract|effective scope"):
                    self.store.create(review_plan, artifact_mapping=mapping)
                self.assertFalse(self.store.database_path.exists())

    def test_review_recovery_rejects_matching_seal_and_files_that_contradict_execution(self):
        name = "code-review"
        for passed, member in ((False, "result"), (True, "result"), (True, "findings")):
            with self.subTest(passed=passed, member=member):
                self.setUp()
                run = self.create(name)

                def respond(request):
                    result = self.response(run, name, request, passed=passed)
                    observed.append(execution_evidence(result))
                    return result

                observed = []
                self.adapter.execute.side_effect = respond
                with patch.object(RunExecution, "finish", side_effect=RunStateError("Commit interrupted")):
                    outcome = self.runner.advance(run.id)
                self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED)
                held = self.store.inspect(run.id)
                seal = held.stages[name].evidence["artifact_publication"]
                artifact = f"{name}-{member}"
                path = self.output(run, artifact)
                original = path.read_bytes()
                if member == "result":
                    report = json.loads(original)
                    report.update(passed=not passed, disposition="actionable-defect" if passed else "pass")
                    replacement = (json.dumps(report) + "\n").encode()
                else:
                    replacement = b"Unverified fixture findings"

                def set_bytes(content):
                    path.chmod(0o600)
                    path.write_bytes(content)
                    relative = path.relative_to(self.root).as_posix()

                    def update(payload):
                        payload["artifacts"][artifact]["files"][relative] = sha256(content).hexdigest()
                        return payload

                    replace_record(self.store, run.id, name, "artifact_publication", update)
                    replacement_seal = update({**seal, "artifacts": {
                        key: {**value, "files": dict(value["files"])} for key, value in seal["artifacts"].items()
                    }})
                    with tamper(self.store, "history") as db:
                        db.execute(
                            """UPDATE history SET payload = json_set(payload, '$.terminal_evidence.digest', ?)
                               WHERE run_id = ? AND stage_id = ? AND kind = 'effect_observation'
                                   AND json_extract(payload, '$.phase') = 'publication'""",
                            (digest(replacement_seal), run.id, name),
                        )
                    return update

                def recover():
                    return RunStore(self.root).resolve_interrupted(
                        run.id, name, attempt_id=outcome.attempt_id, operator="fixture", prior_work_stopped=True,
                    )

                expected = (seal["owner"], run.id, name, outcome.attempt_id, observed[0])
                with patch("harness.attempt_artifacts.verified_worker_effects", side_effect=lambda *args: args == expected):
                    set_bytes(replacement)
                    with self.assertRaisesRegex(RunStateError, "differs from the verified reviewer response"):
                        recover()
                    after = self.store.inspect(run.id)
                    self.assertEqual(after.holds, (outcome.attempt_id,))
                    self.assertNotIn(name, after.producer_records)
                    set_bytes(original)
                    self.assertIs(recover().stages[name].status, StageStatus.SUCCEEDED)
                    self.assertIs(self.store.inspect(run.id).stages[name].status, StageStatus.SUCCEEDED)

                    def update_outcome(payload):
                        update(payload["evidence"])
                        return payload

                    update = set_bytes(replacement)
                    replace_record(self.store, run.id, name, "attempt_outcome", update_outcome)
                    with self.assertRaisesRegex(RunStateError, "differs from the verified reviewer response"):
                        RunStore(self.root).inspect(run.id)

    def test_inconsistent_reviewer_identity_cannot_disable_sdlc_validation(self):
        for stage_id, role in (("code-reveiw", "code-reviewer"), ("code-review", "security-reviewer")):
            with self.subTest(stage_id=stage_id, role=role):
                review = stage(stage_id)
                malformed = replace(review, role=role)
                with self.assertRaisesRegex(RunStateError, "SDLC contract|effective scope"):
                    self.store.create(plan(malformed), artifact_mapping={})
                self.assertFalse(self.store.database_path.exists())

    def test_missing_or_skipped_code_review_is_rejected(self):
        ordinary = stage("next")
        review = replace(stage("code-review"), role="code-reviewer")
        for candidate in (
            replace(plan(ordinary), workflow_contract="sdlc"),
            replace(plan(ordinary), skipped=(review,)),
            plan(stage("quality-gate", "deterministic_gate")),
            plan(stage("finish", inputs=("code-review-result",))),
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(RunStateError, "SDLC contract|effective scope"):
                    self.store.create(candidate, artifact_mapping={})
                self.assertFalse(self.store.database_path.exists())

    def test_workflow_declarations_cannot_hide_sdlc_intent(self):
        renamed = stage("code-reveiw")
        stage_contract = replace(renamed, workflow_contract="sdlc")
        for candidate, error in (
            (replace(plan(renamed), workflow_contract="sdlc"), "SDLC contract|effective scope"),
            (plan(stage_contract), "SDLC contract|effective scope"),
            (replace(plan(stage_contract), workflow_contract="generic"), "conflicts"),
            (replace(plan(stage("code-review")), workflow_contract="generic"), "conflicts"),
            (plan(replace(stage("elsewhere"), role="code-reviewer", workflow_contract="generic")), "conflicts"),
            (replace(plan(stage("renamed", outputs=("code-review-result",))), workflow_contract="generic"), "conflicts"),
            (replace(plan(renamed), workflow_contract="unknown"), "Unknown workflow contract"),
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(RunStateError, error):
                    self.store.create(candidate, artifact_mapping={})
                self.assertFalse(self.store.database_path.exists())

    def test_canonical_review_does_not_hide_a_second_reviewer_identity(self):
        review_plan, mapping = self.review_plan("code-review")
        alias = replace(stage("alias"), role="code-reviewer")
        for candidate in (
            replace(review_plan, groups=(*review_plan.groups, (alias,))),
            replace(review_plan, skipped=(alias,)),
        ):
            with self.assertRaisesRegex(RunStateError, "SDLC contract|effective scope"):
                self.store.create(candidate, artifact_mapping=mapping)
            self.assertFalse(self.store.database_path.exists())

    def test_new_run_cannot_use_revision_only_legacy_plan(self):
        review_plan, mapping = self.review_plan("code-review", producer=False, consumer=False, legacy=True)
        with self.assertRaisesRegex(RunStateError, "SDLC contract|effective scope"):
            self.store.create(review_plan, artifact_mapping=mapping)
        self.assertFalse(self.store.database_path.exists())

    def test_generic_plan_can_use_its_own_revision_check(self):
        from harness.orchestration import CheckResult
        check = stage("commit-check", "deterministic_gate", outputs=("revision",))
        run = self.store.create(plan(check), artifact_mapping={"revision": REVISION})
        runner = SequentialOrchestrator(self.store, self.adapter, checks={
            "commit-check": lambda _: CheckResult(True, revisions={"revision": self.baseline}),
        })
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        self.adapter.execute.assert_not_called()


class ReviewerPermissionsTests(unittest.TestCase):
    def test_opencode_1_19_6_effective_reviewer_permissions(self):
        executable = shutil.which("opencode")
        if not executable or os.name != "posix":
            self.skipTest("OpenCode 1.19.6 on POSIX is required for the effective configuration check")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = root / "project"
        project.mkdir()
        repo = Path(__file__).resolve().parents[2]
        shutil.copyfile(repo / "opencode.jsonc", project / "opencode.jsonc")
        shutil.copytree(repo / "harness" / "roles", project / "harness" / "roles")
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(root / "home"),
            "TMPDIR": str(root / "tmp"),
            "XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": str(root / "data"),
            "XDG_CACHE_HOME": str(root / "cache"), "XDG_STATE_HOME": str(root / "state"),
            "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
        }
        (root / "home").mkdir()
        (root / "tmp").mkdir()

        def opencode(*args):
            return subprocess.run([executable, *args], cwd=project, env=env, check=True,
                                  capture_output=True, text=True, timeout=30).stdout

        if opencode("--version").strip() != "1.19.6":
            self.skipTest("Effective rules are qualified for OpenCode 1.19.6")
        listing = opencode("agent", "list")
        for name in REVIEWERS:
            with self.subTest(role=name):
                match = re.search(rf"^{name}er \((?:all|primary)\)\s*(\[.*?^\])", listing, re.MULTILINE | re.DOTALL)
                self.assertIsNotNone(match)
                rules = json.loads(match[1])
                for tool in ("edit", "bash", "task"):
                    matching = [rule for rule in rules if fnmatchcase(tool, rule["permission"])]
                    denial = {"permission": tool, "action": "deny", "pattern": "*"}
                    self.assertIn(denial, matching)
                    self.assertTrue(all(rule["action"] == "deny" for rule in matching[matching.index(denial):]),
                                    f"Effective {tool} permission permits an operation after its blanket denial")
