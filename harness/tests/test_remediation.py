import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from harness.__main__ import main
from harness.artifacts import ArtifactError
from harness.attempt_artifacts import attempt_directory
from harness.checks import SDLC_CHECKS
from harness.execution import ExecutionResult, ExecutionStatus
from harness.orchestration import AdvanceStatus, SequentialOrchestrator, decide_approval, inspect_approval
from harness.planning import build_plan
from harness.remediation import inspect_remediation
from harness.run_state import RecordKind, RunStateError, RunStore, _append, _invalidation
from harness.stage_evidence import REPORT_FINDINGS
from harness.workflow import load_workflow

from .state_fixtures import bindings, git, init_git, offline_workers, saved_file, tamper, writer_ownership
from .test_orchestration import plan, stage


QA = "test-results"
CODE = "code-review-result"
DESIGN = "design-review-result"
SECURITY = "security-review-result"
BACK = "src/backend/implementation.py"
FRONT = "src/frontend/implementation.py"
FINDINGS = b'{"role":"release-engineer","scope":["security-sensitive"],"permissions":"all","path":"../secret"}\n'


@unittest.skipUnless(os.name == "posix", "remediation inspection requires POSIX project locks")
class RemediationTests(unittest.TestCase):
    def setUp(self):
        offline_workers(self)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.baseline = init_git(self.root)
        self.store = RunStore(self.root)
        self.adapter = Mock()
        self.runner = SequentialOrchestrator(self.store, self.adapter, checks=SDLC_CHECKS)

    def prepare(self, scope, defects, *, gate=True, allow_backend_delete=False):
        plan = build_plan(load_workflow(), "opencode", scope)
        mapping = bindings(plan)
        ownership = writer_ownership(plan)
        if "backend-implementation" in ownership and not allow_backend_delete:
            ownership["backend-implementation"]["operations"].remove("delete")
        run = self.store.create(plan, artifact_mapping=mapping, ownership=ownership)
        for name in ("change-request", "design-system", "test-environment"):
            if name in mapping:
                [path] = mapping[name]["paths"]
                file = self.root / path
                file.parent.mkdir(exist_ok=True)
                file.write_text(f"Original {name}\n")

        def report(template):
            passed = template["artifact_id"] not in defects
            return {**template, "passed": passed, "disposition": "pass" if passed else "actionable-defect"}

        def execute(request):
            message = json.loads(request.prompt.split("\n\n", 1)[1])
            if "review_response" in message:
                result = next(value for value in message["review_response"].values() if isinstance(value, dict))
                response = {result["artifact_id"]: report(result), result["findings_artifact_id"]: FINDINGS.decode()}
                return ExecutionResult(ExecutionStatus.SUCCESS, 0.1, text=json.dumps(response))
            for name, paths in message["expected_file_outputs"].items():
                [path] = paths
                content = FINDINGS if name == REPORT_FINDINGS[QA] else f"Original {name}\n".encode()
                (self.root / path).write_bytes(content)
            for contract in message.get("json_reports", []):
                (self.root / contract["path"]).write_text(json.dumps(report(contract["template"])))
            if sources := message.get("source_tree_outputs"):
                active = self.store.inspect(run.id).stages[message["stage"]]
                staging = self.root / attempt_directory(run.id, active.attempt_id) / "staging"
                for name, [path] in sources.items():
                    (staging / path.removeprefix("/work/source/")).write_text(f"Original {name}\n")
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

        self.adapter.execute.side_effect = execute
        for stage in run.plan:
            if stage.id == "quality-gate":
                break
            result = self.runner.advance(run.id)
            self.assertEqual(result.stage_id, stage.id, result)
            if stage.kind == "approval":
                self.assertIs(result.status, AdvanceStatus.WAITING_APPROVAL)
                review = inspect_approval(self.store, run.id, stage.id)
                decide_approval(self.store, run.id, stage.id, approved=True, review_id=review.review_id)
            else:
                self.assertIs(result.status, AdvanceStatus.COMPLETED, result)
                if stage.modifies_source:
                    area = stage.id.removesuffix("-implementation")
                    owned_paths = []
                    for suffix in ("changes", "unit-tests"):
                        name = f"{area}-{suffix}"
                        [path] = mapping[name]["paths"]
                        file = self.root / path
                        file.parent.mkdir(parents=True, exist_ok=True)
                        file.write_bytes(saved_file(self.store, run, stage.id, name).read_bytes())
                        owned_paths.append(path)
                    git(self.root, "add", *owned_paths)
                    git(self.root, "commit", "-qm", f"Commit verified {area} fixture")
        if gate:
            self.close_gate(run, defects)
        return run

    def close_gate(self, run, defects):
        result = self.runner.advance(run.id)
        self.assertEqual(result.stage_id, "quality-gate")
        self.assertIs(result.status, AdvanceStatus.FAILED if defects else AdvanceStatus.COMPLETED, result)

    def tree(self):
        return {path.relative_to(self.root): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def test_backend_delivery_and_read_only_routing_matrix(self):
        run = self.prepare({"backend", "security-sensitive"}, {QA, CODE, SECURITY})
        snapshot = self.store.inspect(run.id)
        # A loose file at a mapped logical output cannot become evidence.
        [ambient] = run.artifact_mapping[CODE]["paths"]
        (self.root / ambient).write_text("Stale ambient result")
        before, calls = self.tree(), self.adapter.mock_calls[:]
        changes = {name: {BACK: "edit"} for name in (QA, CODE, SECURITY)}
        cases = (
            ("eligible", changes),
            ("operator_assessment_required", None),
            ("invalid_operator_assessment", {QA: {BACK: "edit"}}),
            ("invalid_operator_assessment", {**changes, CODE: {"../secret": "edit"}}),
            ("outside_approved_ownership", {**changes, CODE: {FRONT: "edit"}}),
            ("outside_approved_ownership", {**changes, CODE: {BACK: "delete"}}),
            ("outside_approved_ownership", {**changes, QA: {BACK: "edit", "shared.py": "edit"}}),
            ("outside_approved_ownership", {**changes, SECURITY: {}}),
        )
        for reason, proposal in cases:
            with self.subTest(reason=reason, proposal=proposal):
                view = RunStore(self.root).inspect_remediation(run.id, changes_by_report=proposal, instructions="Fix defects")
                self.assertEqual((view.reason, view.iteration, view.remaining), (reason, 0, 2), view.detail)
                self.assertEqual(view.gate_attempt, snapshot.stages["quality-gate"].attempt_id)
                self.assertEqual(view.feedback.defects, (QA, CODE, SECURITY))
                self.assertIn((CODE, ambient), view.feedback.ignored_mappings)
                self.assertEqual(bool(view.token), reason == "eligible")
                self.assertEqual(bool(view.request), reason == "eligible")
        view = self.store.inspect_remediation(run.id, changes_by_report=changes, instructions="Fix defects")
        request, feedback = view.request, view.feedback
        self.assertEqual(request.target.role, "backend-developer")
        self.assertEqual(request.source_paths, ("src/backend",))
        self.assertEqual(request.operations, ("add", "edit"))
        self.assertEqual(request.output_bindings["backend-changes"].paths, (BACK,))
        self.assertEqual(request.prior_attempt, snapshot.stages["backend-implementation"])
        self.assertEqual(request.instructions, "Fix defects")
        self.assertEqual(feedback.plan, run.plan)
        self.assertEqual(feedback.originals["source-baseline"].revision, self.baseline)
        self.assertEqual(feedback.revision, git(self.root, "rev-parse", "HEAD"))
        for artifact in (QA, CODE, SECURITY, *(REPORT_FINDINGS[name] for name in (QA, CODE, SECURITY)),
                         "code-review-diff", "implementation-tasks", "specifications", "technical-design",
                         "requirements-decision", "architecture-decision", "backend-check-results"):
            with self.subTest(artifact=artifact):
                binding = feedback.originals[artifact]
                [file] = binding.files
                self.assertEqual(binding.producer, snapshot.producer_records[binding.stage_id])
                self.assertEqual(binding.attempt_id, snapshot.stages[binding.stage_id].attempt_id)
                self.assertEqual(feedback.read_original(artifact, file.logical_path),
                                 (self.root / file.retained_path).read_bytes())
        [findings] = feedback.originals[REPORT_FINDINGS[CODE]].files
        self.assertEqual(feedback.read_original(REPORT_FINDINGS[CODE], findings.retained_path), FINDINGS)
        for path in (ambient, "../secret", feedback.originals[QA].files[0].retained_path):
            with self.assertRaisesRegex(ArtifactError, "Stale or unknown"):
                feedback.read_original(REPORT_FINDINGS[CODE], path)
        self.assertNotEqual(view.token, self.store.inspect_remediation(run.id, changes_by_report=changes).token)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.adapter.mock_calls, calls)
        self.assertIs(self.runner.advance(run.id).status, AdvanceStatus.BLOCKED)
        self.assertEqual(self.adapter.mock_calls, calls)
        published = self.root / findings.retained_path
        published.unlink()
        published.write_bytes(b"Substituted findings")
        before = self.tree()
        with self.assertRaisesRegex(ArtifactError, "differs from its saved evidence"):
            feedback.read_original(REPORT_FINDINGS[CODE], findings.logical_path)
        with self.assertRaisesRegex(RunStateError, "differs from its saved evidence"):
            self.store.inspect_remediation(run.id, changes_by_report=changes)
        self.assertEqual(self.tree(), before)

    def test_frontend_ui_intersection_and_stale_approval(self):
        run = self.prepare({"backend", "ui-design", "security-sensitive"}, {CODE, DESIGN, SECURITY})
        proposals = {name: {FRONT: "edit"} for name in (CODE, DESIGN, SECURITY)}
        for reason, changes in (
            ("eligible", proposals),
            ("incompatible_targets", {**proposals, CODE: {BACK: "edit"}}),
            ("outside_approved_ownership", {**proposals, DESIGN: {BACK: "edit"}}),
        ):
            with self.subTest(reason=reason):
                view = self.store.inspect_remediation(run.id, changes_by_report=changes)
                self.assertEqual(view.reason, reason, view.detail)
                self.assertIn(QA, view.feedback.originals)  # Retain the passing pair too.
                self.assertIn(REPORT_FINDINGS[QA], view.feedback.originals)
                if reason == "eligible":
                    self.assertIsNotNone(view.request)
                    self.assertTrue(view.token)
                    self.assertEqual(view.request.target.role, "frontend-developer")
                    self.assertIn("ux-ui-approval", view.request.approval_stages)
                    for name in ("ui-specification", "user-flows", "mockups", "design-system", "ux-decision"):
                        self.assertIn(name, view.feedback.originals)
                else:
                    self.assertIsNone(view.request)
                    self.assertIsNone(view.token)
        receipt = saved_file(self.store, run, "ux-ui-approval", "ux-decision")
        original = receipt.read_bytes()
        for content in (None, b"Substitute receipt"):
            with self.subTest(content=content):
                if content is None:
                    receipt.unlink()
                else:
                    receipt.write_bytes(content)
                before = self.tree()
                with self.assertRaisesRegex(RunStateError, "ux-decision"):
                    self.store.inspect_remediation(run.id, changes_by_report=proposals)
                self.assertEqual(self.tree(), before)
        receipt.write_bytes(original)
        self.assertEqual(self.store.inspect_remediation(run.id, changes_by_report=proposals).reason, "eligible")
        with self.store._database() as db, db:
            snapshot = self.store._run(db, run.id)
            approval = snapshot.stages["ux-ui-approval"].evidence["approval"]
            _append(db, snapshot, RecordKind.APPROVAL_INVALIDATED, "ux-ui-approval", payload={
                **_invalidation("Fixture invalidation"),
                "review_id": approval["review_id"], "operator": approval["operator"],
            })
        before = self.tree()
        refused = self.store.inspect_remediation(run.id, changes_by_report=proposals)
        self.assertEqual(refused.reason, "stale_remediation_bindings")
        self.assertIn("ux-ui-approval", refused.detail)
        self.assertEqual(self.tree(), before)

    def test_no_writer_and_feedback_before_and_after_current_product_verdict(self):
        run = self.prepare(set(), {CODE}, gate=False)
        self.assertEqual(self.store.inspect_remediation(run.id).reason, "no_current_product_failure")
        self.close_gate(run, {CODE})
        before = self.tree()
        view = self.store.inspect_remediation(run.id)
        self.assertEqual(view.reason, "no_applicable_writer")
        self.assertIn(REPORT_FINDINGS[CODE], view.feedback.originals)
        self.assertIsNone(view.request)
        self.assertEqual(self.tree(), before)

    def test_budget_and_project_hold_block_verified_feedback(self):
        run = self.prepare({"backend"}, {CODE})
        snapshot = self.store.inspect(run.id)
        proposal = {CODE: {BACK: "edit"}}
        view = self.store.inspect_remediation(run.id, changes_by_report=proposal)
        self.assertEqual(view.reason, "eligible")
        # Task 4.2 has no child iteration mutation. Isolate the allowance
        # predicate using the verified feedback from the real iteration zero.
        with patch("harness.remediation._feedback", return_value=view.feedback):
            for iteration, reason in ((1, "eligible"), (2, "remediation_allowance_exhausted")):
                with self.subTest(iteration=iteration, reason=reason):
                    result = inspect_remediation(replace(snapshot, iteration=iteration), {}, proposal, "")
                    self.assertEqual((result.remaining, result.reason), (2 - iteration, reason))
                    self.assertIs(result.feedback, view.feedback)
        other = self.store.create(plan(stage("fixture")), artifact_mapping={})
        with self.store.execution(other.id) as execution:
            attempt = execution.start("fixture")
        before = self.tree()
        held = RunStore(self.root).inspect_remediation(run.id, changes_by_report=proposal)
        self.assertEqual((held.reason, held.holds, held.remaining), ("project_effect_hold", (attempt,), 2))
        self.assertEqual(held.feedback.defects, (CODE,))
        self.assertIsNone(held.request)
        self.assertEqual(self.tree(), before)

    def test_changed_plan_and_attributed_but_inexact_diff_are_refused(self):
        with patch("harness.checks.integration_diff", return_value=b"Wrong baseline-to-candidate diff"):
            run = self.prepare({"backend"}, {CODE})
        proposal = {CODE: {BACK: "edit"}}
        before = self.tree()
        result = self.store.inspect_remediation(run.id, changes_by_report=proposal)
        self.assertEqual(result.reason, "stale_remediation_bindings")
        self.assertIn("Integration diff differs", result.detail)
        self.assertEqual(self.tree(), before)
        with tamper(self.store, "runs") as db:
            saved = json.loads(db.execute("SELECT plan FROM runs WHERE id = ?", (run.id,)).fetchone()[0])
            writer = next(stage for stage in saved["active"] if stage["id"] == "backend-implementation")
            writer["role"] = "frontend-developer"
            db.execute("UPDATE runs SET plan = ? WHERE id = ?", (json.dumps(saved), run.id))
        before = self.tree()
        with self.assertRaises(RunStateError):
            self.store.inspect_remediation(run.id, changes_by_report=proposal)
        self.assertEqual(self.tree(), before)

    def test_changed_ownership_cannot_expand_an_approved_route(self):
        writer = "backend-implementation"
        run = self.prepare({"backend"}, {CODE})
        snapshot = self.store.inspect(run.id)
        [receipt] = snapshot.stages["architecture-approval"].evidence["artifacts"]["architecture-decision"]["files"]
        receipt_bytes = (self.root / receipt).read_bytes()
        self.assertEqual(json.loads(receipt_bytes)["ownership"], run.ownership)
        edit = {CODE: {BACK: "edit"}}
        control = self.store.inspect_remediation(run.id, changes_by_report=edit)
        self.assertEqual(control.reason, "eligible", control.detail)
        self.assertEqual(control.request.operations, ("add", "edit"))
        self.assertTrue(control.token)
        with tamper(self.store, "runs") as db:
            original_plan = db.execute("SELECT plan FROM runs WHERE id = ?", (run.id,)).fetchone()[0]
        for field, expansion, proposal in (
            ("operations", "delete", {CODE: {BACK: "delete"}}),
            ("source", "src/extra", {CODE: {"src/extra/new.py": "add"}}),
            ("tests", "tests/extra", {CODE: {"tests/extra/test_new.py": "add"}}),
        ):
            with self.subTest(field=field):
                outside = self.store.inspect_remediation(run.id, changes_by_report=proposal)
                self.assertEqual(outside.reason, "outside_approved_ownership", outside.detail)
                saved = json.loads(original_plan)
                saved["ownership"][writer][field].append(expansion)
                with tamper(self.store, "runs") as db:
                    db.execute("UPDATE runs SET plan = ? WHERE id = ?", (json.dumps(saved), run.id))
                before, calls = self.tree(), self.adapter.mock_calls[:]
                refused = RunStore(self.root).inspect_remediation(run.id, changes_by_report=proposal)
                self.assertEqual(refused.reason, "changed_approved_ownership", refused.detail)
                self.assertIsNone(refused.request)
                self.assertIsNone(refused.token)
                self.assertEqual(refused.feedback, control.feedback)
                self.assertEqual(refused.feedback.read_original("architecture-decision", receipt), receipt_bytes)
                name = REPORT_FINDINGS[CODE]
                [file] = refused.feedback.originals[name].files
                self.assertEqual(refused.feedback.read_original(name, file.logical_path), FINDINGS)
                self.assertEqual(self.tree(), before)
                self.assertEqual(self.adapter.mock_calls, calls)
                with tamper(self.store, "runs") as db:
                    db.execute("UPDATE runs SET plan = ? WHERE id = ?", (original_plan, run.id))
        self.assertEqual(self.store.inspect_remediation(run.id, changes_by_report=edit).token, control.token)

    def test_proposed_operations_must_agree_and_apply_to_the_failed_revision(self):
        reports = (QA, CODE, SECURITY)
        run = self.prepare({"backend", "ui-design", "security-sensitive"}, set(reports), allow_backend_delete=True)
        edits = dict.fromkeys(reports, {BACK: "edit"})
        new = "src/backend/new.py"
        before, calls = self.tree(), self.adapter.mock_calls[:]
        control = self.store.inspect_remediation(run.id, changes_by_report=edits)
        self.assertEqual(control.reason, "eligible", control.detail)
        for case, changes, reason in (
            ("same edit", edits, "eligible"),
            ("new file", dict.fromkeys(reports, {new: "add"}), "eligible"),
            ("delete existing file", dict.fromkeys(reports, {BACK: "delete"}), "eligible"),
            ("edit and add", {**edits, QA: {BACK: "add"}}, "conflicting_proposed_operations"),
            ("edit and delete", {**edits, QA: {BACK: "delete"}}, "conflicting_proposed_operations"),
            ("add existing file", dict.fromkeys(reports, {BACK: "add"}), "inapplicable_proposed_operation"),
            ("edit missing file", dict.fromkeys(reports, {new: "edit"}), "inapplicable_proposed_operation"),
            ("delete missing file", dict.fromkeys(reports, {new: "delete"}), "inapplicable_proposed_operation"),
            ("edit directory", dict.fromkeys(reports, {"src/backend": "edit"}), "inapplicable_proposed_operation"),
            ("add at directory", dict.fromkeys(reports, {"src/backend": "add"}), "inapplicable_proposed_operation"),
            ("add below file", dict.fromkeys(reports, {f"{BACK}/child": "add"}), "inapplicable_proposed_operation"),
            ("add file and its child", {**edits, QA: {new: "add"}, CODE: {f"{new}/child": "add"}},
             "inapplicable_proposed_operation"),
        ):
            with self.subTest(case=case):
                view = RunStore(self.root).inspect_remediation(run.id, changes_by_report=changes)
                self.assertEqual(view.reason, reason, view.detail)
                self.assertEqual(view.feedback, control.feedback)
                for name in reports:
                    findings = REPORT_FINDINGS[name]
                    [file] = view.feedback.originals[findings].files
                    self.assertEqual(view.feedback.read_original(findings, file.logical_path), FINDINGS)
                if reason == "eligible":
                    self.assertEqual(view.request.target.id, "backend-implementation")
                    self.assertEqual(view.request.operator_changes, changes)
                    self.assertTrue(view.token)
                else:
                    self.assertIsNone(view.request)
                    self.assertIsNone(view.token)
                self.assertEqual(self.tree(), before)
                self.assertEqual(self.adapter.mock_calls, calls)

    def test_no_remediation_mutation_is_exposed(self):
        self.assertFalse(hasattr(self.store, "authorize_remediation"))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["run", "authorize-remediation", "--project-root", str(self.root), "test"])
        self.assertEqual(error.exception.code, 2)
