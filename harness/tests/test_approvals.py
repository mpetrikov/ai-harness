import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from harness.__main__ import main
from harness.artifacts import publish_new_file
from harness.attempt_artifacts import attempt_directory
from harness.checks import SDLC_CHECKS
from harness.execution import ExecutionResult, ExecutionStatus
from harness.orchestration import AdvanceStatus, SequentialOrchestrator, decide_approval, inspect_approval
from harness.planning import build_plan
from harness.stage_evidence import report_template
from harness.run_state import ProjectBusyError, RunStateError, RunStore, StageStatus
from harness.tests.test_orchestration import files, plan, stage
from harness.workflow import load_workflow
from .state_fixtures import bindings as fixture_bindings, offline_workers, saved_file, writer_ownership


@unittest.skipUnless(os.name == "posix", "approval requires POSIX project locks")
class ApprovalTests(unittest.TestCase):
    def setUp(self):
        offline_workers(self)
        import pwd

        self.operator = pwd.getpwuid(os.geteuid()).pw_name
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = RunStore(self.root)
        self.adapter = Mock()
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        self.original = self.root / "original.md"
        self.original.write_text("Reviewed original", encoding="utf-8")

    def create(self, receipt_paths=("records/decision.json",)):
        return self.store.create(plan(
            stage("review-gate", "approval", inputs=("design",), outputs=("decision",)),
            stage("implementation", inputs=("decision",), dependencies=("review-gate",)),
            stage("later", dependencies=("implementation",)),
        ), artifact_mapping={"design": files("original.md"), "decision": files(*receipt_paths)})

    def cli(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            status = main(list(args))
        return status, json.loads(stdout.getvalue())

    def test_cli_inspects_and_approves_without_backend_then_reopens(self):
        run = self.create()
        project = ("--project-root", str(self.root))
        with patch("harness.opencode.OpenCodeAdapter", return_value=self.adapter) as factory:
            rv, review = self.cli("run", "inspect", *project, run.id, "--gate", "review-gate")
            self.assertEqual(rv, 0)
            self.assertEqual(list(review["inputs"]["design"]["files"]), ["original.md"])
            self.assertEqual(self.store.inspect(run.id), run)
            rv, decision = self.cli("run", "approve", *project, run.id, "review-gate",
                                    "--review-id", review["review_id"])
            self.assertEqual(rv, 0)
            self.assertEqual(decision["operator"], self.operator)
            self.assertIsNotNone(datetime.fromisoformat(decision["recorded_at"]).tzinfo)
            factory.assert_not_called()
            saved = RunStore(self.root).inspect(run.id)
            self.assertEqual(saved.stages["review-gate"].evidence["approval"], decision)
            self.assertEqual(saved.stages["review-gate"].evidence["inputs"], review["inputs"])
            self.assertIsNone(saved.stages["review-gate"].attempt_id)
            self.assertIs(saved.stages["implementation"].status, StageStatus.PENDING)
            _, advance = self.cli("run", "advance", *project, run.id)
            self.assertEqual(advance["stage_id"], "implementation")
        self.adapter.execute.assert_called_once()
        self.assertIn("records/decision.json", self.adapter.execute.call_args.args[0].prompt)

    def test_pending_and_rejected_approvals_block_without_dispatch(self):
        run = self.create()
        runner = SequentialOrchestrator(self.store, self.adapter)
        waiting = runner.advance(run.id)
        self.assertIs(waiting.status, AdvanceStatus.WAITING_APPROVAL)
        self.assertEqual(waiting.approval, inspect_approval(self.store, run.id, "review-gate"))
        with patch("harness.opencode.OpenCodeAdapter") as factory:
            rv, decision = self.cli("run", "reject", "--project-root", str(self.root), run.id, "review-gate",
                                    "--review-id", waiting.approval.review_id)
            self.assertEqual((rv, decision["decision"]), (0, "reject"))
            factory.assert_not_called()
        record = RunStore(self.root).inspect(run.id).stages["review-gate"]
        self.assertIs(record.status, StageStatus.REJECTED)
        self.assertFalse((self.root / "records/decision.json").exists())
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.BLOCKED)
        self.adapter.execute.assert_not_called()

    def test_invalid_approval_inputs_leave_decisions_and_receipts_untouched(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        runner = SequentialOrchestrator(self.store, self.adapter)
        for invalid in ("false", "", 1, 0, None, [], {"approved": False}):
            with self.subTest(approved=invalid):
                with self.assertRaisesRegex(RunStateError, "must be a boolean"):
                    decide_approval(self.store, run.id, "review-gate", approved=invalid, review_id=review.review_id)
                self.assertEqual(self.store.inspect(run.id), run)
                self.assertFalse((self.root / "records/decision.json").exists())
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        saved = self.store.inspect(run.id)
        receipt = saved_file(self.store, run, "review-gate", "decision")
        original_receipt = receipt.read_bytes()
        self.original.write_text("Changed since approval", encoding="utf-8")
        valid = {"stage_id": "review-gate", "operator": self.operator, "review_id": review.review_id,
                 "approved": True}
        for invalid in (
            {"operator": None}, {"operator": " "}, {"review_id": ["invalid"]}, {"review_id": " "},
            {"stage_id": 1}, {"approved": "false"},
        ):
            with self.subTest(invalid=invalid), self.store.execution(run.id) as execution:
                with self.assertRaises(RunStateError):
                    execution.record_approval(**{**valid, **invalid})
                self.assertEqual(self.store.inspect(run.id), saved)
                self.assertEqual(receipt.read_bytes(), original_receipt)
        self.adapter.execute.assert_not_called()
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.BLOCKED)

    def test_changed_evidence_requires_new_review_before_recording_or_dispatch(self):
        run = self.create()
        old = inspect_approval(self.store, run.id, "review-gate")
        self.original.write_text("First edit", encoding="utf-8")
        with self.assertRaisesRegex(RunStateError, "review has changed"):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=old.review_id)
        self.assertEqual(self.store.inspect(run.id), run)
        current = inspect_approval(self.store, run.id, "review-gate")
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=current.review_id)
        self.original.write_text("Second edit", encoding="utf-8")
        runner = SequentialOrchestrator(self.store, self.adapter)
        self.assertIn("Approval 'review-gate' is stale", runner.advance(run.id).diagnostics)
        self.adapter.execute.assert_not_called()
        previous_receipt = saved_file(self.store, run, "review-gate", "decision")
        fresh = inspect_approval(self.store, run.id, "review-gate")
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=fresh.review_id)
        self.assertTrue(previous_receipt.exists())
        self.assertNotEqual(previous_receipt, saved_file(self.store, run, "review-gate", "decision"))
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        self.adapter.execute.assert_called_once()

    def test_stale_approval_blocks_transitive_dependent(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        runner = SequentialOrchestrator(self.store, self.adapter)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        self.original.unlink()
        blocked = runner.advance(run.id)
        self.assertEqual(blocked.stage_id, "later")
        self.assertIn("Approval 'review-gate' is stale", blocked.diagnostics)
        self.adapter.execute.assert_called_once()
        self.original.write_text("Revised after implementation", encoding="utf-8")
        fresh = inspect_approval(self.store, run.id, "review-gate")
        with self.assertRaisesRegex(RunStateError, "already started"):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=fresh.review_id)

    def test_observed_staleness_survives_restart_and_restored_bytes(self):
        run = self.create()
        original = self.original.read_bytes()
        review = inspect_approval(self.store, run.id, "review-gate")
        decision = decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        approved = self.store.inspect(run.id)
        self.original.write_bytes(b"Revised evidence")
        self.assertIn("has changed", inspect_approval(self.store, run.id, "review-gate").stale_reason)
        self.assertEqual(self.store.inspect(run.id), approved)
        with self.assertRaisesRegex(RunStateError, "review has changed"):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)

        self.original.write_bytes(original)
        store = RunStore(self.root)
        runner = SequentialOrchestrator(store, self.adapter)
        self.assertIn("is stale", runner.advance(run.id).diagnostics)
        self.adapter.execute.assert_not_called()
        stale = inspect_approval(store, run.id, "review-gate")
        self.assertEqual(stale.review_id, review.review_id)
        self.assertIsNotNone(stale.stale_reason)
        invalidation = store.inspect(run.id).stages["review-gate"].evidence["approval_invalidation"]
        self.assertEqual(invalidation["review_id"], review.review_id)
        self.assertEqual(invalidation["operator"], self.operator)
        self.assertIsNotNone(datetime.fromisoformat(invalidation["recorded_at"]).tzinfo)
        decide_approval(store, run.id, "review-gate", approved=True, review_id=stale.review_id)
        saved = store.inspect(run.id).stages["review-gate"].evidence
        self.assertEqual(saved["approval_history"], [{
            **approved.stages["review-gate"].evidence, "approval_invalidation": invalidation,
        }])
        self.assertEqual(saved["approval_history"][0]["approval"], decision)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)

    def test_started_direct_and_indirect_work_freezes_the_decision(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        runner = SequentialOrchestrator(self.store, self.adapter)
        for stage_id in ("implementation", "later"):
            result = runner.advance(run.id)
            self.assertEqual((result.status, result.stage_id), (AdvanceStatus.COMPLETED, stage_id))
            saved = self.store.inspect(run.id)
            for replacement in (False, True):
                with self.subTest(stage=stage_id, approved=replacement):
                    with self.assertRaisesRegex(RunStateError, "already started"):
                        decide_approval(self.store, run.id, "review-gate", approved=replacement, review_id=review.review_id)
                    self.assertEqual(RunStore(self.root).inspect(run.id), saved)

    def test_fresh_decision_before_dependents_preserves_prior_record(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        original = self.store.inspect(run.id).stages["review-gate"].evidence
        rejection = decide_approval(self.store, run.id, "review-gate", approved=False, review_id=review.review_id)
        saved = RunStore(self.root).inspect(run.id).stages["review-gate"]
        self.assertIs(saved.status, StageStatus.REJECTED)
        self.assertEqual(saved.evidence["approval"], rejection)
        self.assertEqual(saved.evidence["approval_history"], [original])
        self.assertIs(SequentialOrchestrator(self.store, self.adapter).advance(run.id).status, AdvanceStatus.BLOCKED)
        self.adapter.execute.assert_not_called()

    def test_decision_cannot_overwrite_an_existing_file(self):
        run = self.create()
        receipt = self.root / "records/decision.json"
        receipt.parent.mkdir()
        receipt.write_text("existing content", encoding="utf-8")
        review = inspect_approval(self.store, run.id, "review-gate")
        with self.assertRaisesRegex(ValueError, "fresh artifact"):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.assertEqual(receipt.read_text(encoding="utf-8"), "existing content")
        pending = inspect_approval(self.store, run.id, "review-gate").pending_decision
        self.assertIsNone(pending)
        self.assertIs(self.store.inspect(run.id).stages["review-gate"].status, StageStatus.PENDING)

    def test_interrupted_receipt_publication_reuses_complete_receipts_and_preserves_conflicts(self):
        first, second = "records/decision.json", "records/copy.json"
        run = self.create((first, second))
        review = inspect_approval(self.store, run.id, "review-gate")
        def interrupt(root, relative, content):
            if relative.name == Path(second).name:
                raise KeyboardInterrupt
            publish_new_file(root, relative, content)

        with patch("harness.run_state.publish_new_file", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        store = RunStore(self.root)
        pending = store.inspect(run.id).stages["review-gate"].evidence["pending_approval"]
        second, first = sorted(pending["artifacts"]["decision"]["files"])
        self.assertEqual((self.root / first).read_bytes(), pending["receipt"].encode())
        self.assertFalse((self.root / second).exists())
        self.assertEqual(sorted(path.name for path in (self.root / first).parent.iterdir()), ["decision.json"])
        runner = SequentialOrchestrator(store, self.adapter)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.WAITING_APPROVAL)
        self.assertEqual(inspect_approval(store, run.id, "review-gate").pending_decision, pending["approval"])
        with self.assertRaisesRegex(RunStateError, "pending decision"):
            decide_approval(store, run.id, "review-gate", approved=False, review_id=review.review_id)

        conflict = self.root / second
        conflict.write_bytes(b"Other content")
        with self.assertRaisesRegex(ValueError, "differs from its saved evidence"):
            decide_approval(store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.assertEqual(conflict.read_bytes(), b"Other content")
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.WAITING_APPROVAL)
        conflict.rename(conflict.with_suffix(".old"))
        original_inode = (self.root / first).stat().st_ino
        decision = decide_approval(store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.assertEqual(decision, pending["approval"])
        self.assertEqual((self.root / first).stat().st_ino, original_inode)
        self.assertEqual(conflict.read_bytes(), pending["receipt"].encode())
        self.adapter.execute.assert_not_called()
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)

    def test_failed_final_sqlite_commit_keeps_decision_pending_until_explicit_reconciliation(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        with closing(sqlite3.connect(self.store.database_path)) as reader:
            def hold_read_lock(root, relative, content):
                publish_new_file(root, relative, content)
                reader.execute("BEGIN IMMEDIATE")
                reader.execute("SELECT * FROM history").fetchall()

            with patch("harness.run_state.publish_new_file", side_effect=hold_read_lock):
                with self.assertRaisesRegex(RunStateError, "database is locked"):
                    decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        store = RunStore(self.root)
        pending_record = store.inspect(run.id).stages["review-gate"].evidence["pending_approval"]
        [receipt] = pending_record["artifacts"]["decision"]["files"]
        self.assertTrue((self.root / receipt).is_file())
        pending = inspect_approval(store, run.id, "review-gate").pending_decision
        self.assertIsNotNone(pending)
        runner = SequentialOrchestrator(store, self.adapter)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.WAITING_APPROVAL)
        original = self.original.read_bytes()
        self.original.write_bytes(b"Drift before reconciliation")
        with self.assertRaisesRegex(RunStateError, "review has changed"):
            decide_approval(store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.original.write_bytes(original)
        self.assertEqual(decide_approval(store, run.id, "review-gate", approved=True, review_id=review.review_id), pending)
        self.adapter.execute.assert_not_called()
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)

    def test_pending_replacement_blocks_even_while_the_previous_decision_is_saved(self):
        run = self.create()
        review = inspect_approval(self.store, run.id, "review-gate")
        original = decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        with patch("harness.run_state.publish_new_file", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        store = RunStore(self.root)
        saved = store.inspect(run.id).stages["review-gate"]
        self.assertEqual(saved.evidence["approval"], original)
        self.assertIs(saved.status, StageStatus.SUCCEEDED)
        runner = SequentialOrchestrator(store, self.adapter)
        blocked = runner.advance(run.id)
        self.assertIs(blocked.status, AdvanceStatus.BLOCKED)
        self.assertIn("pending decision", blocked.diagnostics)
        reconciled = decide_approval(store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.assertEqual(reconciled, saved.evidence["pending_approval"]["approval"])
        self.adapter.execute.assert_not_called()
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)

    def test_decision_uses_project_lock_and_inspection_still_works(self):
        run = self.create()
        other = self.create()
        with self.store.execution(other.id):
            review = inspect_approval(self.store, run.id, "review-gate")
            with self.assertRaises(ProjectBusyError):
                decide_approval(self.store, run.id, "review-gate", approved=True, review_id=review.review_id)
        self.assertEqual(self.store.inspect(run.id), run)

    def test_full_sdlc_with_offline_original_handoffs(self):
        def git(*args):
            return subprocess.run(
                ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                cwd=self.root, capture_output=True, text=True, check=True, timeout=10,
            ).stdout.strip()

        git("init", "-q")
        (self.root / ".gitignore").write_text(".harness/\nrecords/\n", encoding="utf-8")
        git("add", ".gitignore", self.original.name)
        git("commit", "-qm", "Initial fixture")
        workflow = load_workflow()
        sequential = build_plan(workflow, "opencode", {"backend", "ui-design", "security-sensitive"})
        stages = [group[0] for group in sequential.groups]
        artifact_names = {"change-request", "design-system", "test-environment", "source-baseline"}
        artifact_names.update(name for item in stages for name in item.outputs)
        bindings = {name: files(f"records/{name}.json") for name in artifact_names}
        bindings["code-review-diff"] = files("records/code-review.diff")
        for name in ("source-baseline", "integrated-revision"):
            bindings[name] = {"kind": "revision"}
        source_outputs = ("backend-changes", "frontend-changes", "backend-unit-tests", "frontend-unit-tests")
        for name in source_outputs:
            bindings[name] = fixture_bindings(sequential)[name]
        (self.root / "records").mkdir()
        for name in ("change-request", "design-system", "test-environment"):
            (self.root / bindings[name]["paths"][0]).write_text(f"Original {name}", encoding="utf-8")
        run = self.store.create(sequential, artifact_mapping=bindings, change_refs=("openspec/changes/example",),
                                ownership=writer_ownership(sequential))
        calls = []
        reports = {
            "testing": "test-results",
            "code-review": "code-review-result",
            "design-review": "design-review-result",
            "security-review": "security-review-result",
        }
        integrated = None

        def execute(request):
            instructions, payload = request.prompt.split("\n\n", 1)
            message = json.loads(payload)
            name = message["stage"]
            calls.append(name)
            self.assertEqual(request.cwd, self.root)
            if name == "requirements":
                [original] = message["original_inputs"]["change-request"]
                self.assertTrue(original.endswith("/records/change-request.json"))
                self.assertEqual((request.cwd / original).read_text(), "Original change-request")
            if name == "architecture":
                [original] = message["original_inputs"]["specifications"]
                self.assertEqual((request.cwd / original).read_text(encoding="utf-8"), "Original specifications")
                [approved] = message["original_inputs"]["requirements-decision"]
                self.assertEqual(json.loads((request.cwd / approved).read_text(encoding="utf-8"))["decision"], "approve")
            if "integrated-revision" in message["original_inputs"]:
                self.assertEqual(message["original_inputs"]["integrated-revision"], integrated)
            if name == "planning":
                [original] = message["original_inputs"]["design-system"]
                self.assertTrue(original.endswith("/" + bindings["design-system"]["paths"][0]))
                self.assertEqual((request.cwd / original).read_text(encoding="utf-8"), "Original design-system")
            if name == "code-review":
                [original] = message["original_inputs"]["code-review-diff"]
                self.assertTrue(original.endswith("/published/" + bindings["code-review-diff"]["paths"][0]))
                self.assertIn(f"Candidate: {integrated}\n", (request.cwd / original).read_text(encoding="utf-8"))
            if "review_response" in message:
                artifact = reports[name]
                findings = f"{name}-findings"
                response = message["review_response"]
                attempt = self.store.inspect(run.id).stages[name].attempt_id
                self.assertEqual(response.keys(), {findings, artifact})
                self.assertEqual(response[artifact], report_template(
                    artifact, name, attempt, integrated, run_id=run.id, iteration=0,
                ))
                response[findings] = f"Original {findings}"
                response[artifact].update(passed=True, disposition="pass")
                return ExecutionResult(ExecutionStatus.SUCCESS, 0.1, text=json.dumps(response))
            if name == "testing":
                artifact = reports[name]
                [contract] = message["json_reports"]
                self.assertTrue(contract["path"].endswith("/staging/" + bindings[artifact]["paths"][0]))
                self.assertIn('disposition "pass" with passed true', instructions)
                self.assertIn("with passed false", instructions)
                attempt = self.store.inspect(run.id).stages[name].attempt_id
                self.assertIsNotNone(attempt)
                self.assertIs(contract["template"]["passed"], False)
                self.assertEqual(contract["template"], report_template(
                    artifact, name, attempt, integrated, run_id=run.id, iteration=0,
                ))
                report = {**contract["template"], "passed": True, "disposition": "pass"}
                (request.cwd / contract["path"]).write_text(json.dumps(report), encoding="utf-8")
            else:
                self.assertNotIn("json_reports", message)
            for artifact, paths in message["expected_file_outputs"].items():
                [path] = paths
                if artifact != reports.get(name):
                    (request.cwd / path).write_text(f"Original {artifact}", encoding="utf-8")
            if name.endswith("-implementation"):
                attempt_id = self.store.inspect(run.id).stages[name].attempt_id
                staging = request.cwd / attempt_directory(run.id, attempt_id) / "staging"
                for artifact, paths in message["source_tree_outputs"].items():
                    [path] = paths
                    self.assertIn(artifact, source_outputs)
                    (staging / path.removeprefix("/work/source/")).write_text(f"Original {artifact}", encoding="utf-8")
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1, text="Summary from the fake worker")

        self.adapter.execute.side_effect = execute
        runner = SequentialOrchestrator(self.store, self.adapter, checks=SDLC_CHECKS)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        store = RunStore(self.root)
        runner = SequentialOrchestrator(store, self.adapter, checks=SDLC_CHECKS)
        attempt = store.inspect(run.id).stages["requirements"]

        reviewed = []
        for item in stages[1:]:
            with self.subTest(stage=item.id):
                if item.id == "integration":
                    integrated = git("rev-parse", "HEAD")
                    self.assertEqual(git("status", "--porcelain=v1", "--untracked-files=all"), "")
                    ready = store.inspect(run.id)
                    substitute = Mock()
                    for checks in ({}, {"integration": substitute}):
                        denied = SequentialOrchestrator(store, self.adapter, checks=checks).advance(run.id)
                        self.assertIs(denied.status, AdvanceStatus.BLOCKED)
                        self.assertEqual(denied.stage_id, "integration")
                        self.assertEqual(store.inspect(run.id), ready)
                    substitute.assert_not_called()
                before = len(calls)
                result = runner.advance(run.id)
                self.assertEqual(result.stage_id, item.id)
                if item.kind == "approval":
                    self.assertIs(result.status, AdvanceStatus.WAITING_APPROVAL)
                    review = inspect_approval(store, run.id, item.id)
                    self.assertEqual(result.approval, review)
                    if item.id == "release-approval":
                        self.assertEqual(set(review.inputs), {
                            "integrated-revision", "quality-gate-evidence", "verified-release-candidate", "release-notes",
                        })
                        self.assertEqual(review.inputs["integrated-revision"].revision, integrated)
                    decide_approval(store, run.id, item.id, approved=True, review_id=review.review_id)
                    reviewed.append(item.id)
                else:
                    self.assertIs(result.status, AdvanceStatus.COMPLETED, result.diagnostics)
                    if item.modifies_source:
                        owned_paths = []
                        for name in set(item.outputs).intersection(source_outputs):
                            [path] = bindings[name]["paths"]
                            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
                            (self.root / path).write_bytes(saved_file(store, run, item.id, name).read_bytes())
                            owned_paths.append(path)
                        git("add", *owned_paths)
                        git("commit", "-qm", f"Commit verified fixture outputs for {item.id}")
                self.assertEqual(len(calls) - before, int(item.kind == "agent"))

        self.assertEqual(reviewed, [item.id for item in stages if item.kind == "approval"])
        self.assertEqual(calls, [item.id for item in stages if item.kind == "agent"])
        for producer, artifact in reports.items():
            self.assertIs(json.loads(saved_file(store, run, producer, artifact).read_text())["passed"], True)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)
        saved = store.inspect(run.id).stages
        self.assertTrue(all(record.status is StageStatus.SUCCEEDED for record in saved.values()))
        self.assertEqual(saved["requirements"].attempt_id, attempt.attempt_id)
