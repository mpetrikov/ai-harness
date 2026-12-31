"""Offline tests for retry eligibility, journal authorization and claim."""

import errno
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from harness.effect_evidence import Fact, Phase, digest, intent, observation
from harness.execution import ExecutionRequest, ExecutionResult, ExecutionStatus, execution_evidence
from harness.lifecycle import FailureKind, PendingRetry, RecordKind, RetryAuthorization, StageRecord
from harness.opencode import OpenCodeAdapter
from harness.orchestration import AdvanceStatus, SequentialOrchestrator, decide_approval, inspect_approval
from harness.plan_authority import PlannedStage
from harness.project_state import ProjectBusyError, open_sqlite
from harness.run_state import (
    RetryRefused, RunExecution, RunStateError, RunStore, StageStatus, _append, _retry_eligibility, _verified_transition,
)

from .state_fixtures import git, init_git, offline_workers, replace_record, tamper
from .test_opencode import completed
from .test_orchestration import files, plan, stage


CRASH = """
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from harness.run_state import RunStore

root, run_id, request, boundary = sys.argv[1:]
store = RunStore(Path(root))
database = store._database

@contextmanager
def crash_after_commit():
    with database() as db:
        db.execute("PRAGMA wal_autocheckpoint = 0")
        yield db
        os._exit(41)

if boundary == "before":
    with patch("harness.run_state._verified_transition", side_effect=lambda *args: os._exit(40)):
        store.authorize_retry(run_id, **json.loads(request))
else:
    with patch.object(store, "_database", crash_after_commit):
        store.authorize_retry(run_id, **json.loads(request))
"""

RETRY_CRASH = """
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from harness.execution import ExecutionResult, ExecutionStatus
from harness.orchestration import SequentialOrchestrator
from harness.run_state import RunExecution, RunStore
from harness.tests.state_fixtures import offline_workers

root, run, boundary = sys.argv[1:]
store = RunStore(Path(root))
case = unittest.TestCase()
offline_workers(case)
adapter = Mock()

def launch(request):
    with (Path(root) / "fixture-launches").open("a") as stream:
        stream.write("launched\\n")
    if boundary == "launch":
        os._exit(43)
    return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

adapter.execute.side_effect = launch
if boundary == "start":
    patch.object(RunExecution, "_dispatch_agent", side_effect=lambda *a: os._exit(42)).start()
if boundary == "seal":
    patch.object(RunExecution, "_write_outcome", side_effect=lambda *a: os._exit(44)).start()
SequentialOrchestrator(store, adapter).advance(run)
os._exit(99)
"""

CLEARANCE_CRASH = """
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from harness.run_state import RunStore

root, run, attempt, boundary = sys.argv[1:]
store = RunStore(Path(root))
database = store._database

@contextmanager
def crash_after_commit():
    with database() as db:
        db.execute("PRAGMA wal_autocheckpoint = 0")
        yield db
        os._exit(46)

if boundary == "before":
    patch("harness.run_state._verified_transition", side_effect=lambda *a: os._exit(45)).start()
else:
    patch.object(store, "_database", crash_after_commit).start()
store.resolve_effects(run, "author", attempt_id=attempt, operation_id=attempt, operator="operator")
os._exit(99)
"""


@unittest.skipUnless(os.name == "posix", "supervised state requires POSIX project locks")
class RetryTests(unittest.TestCase):
    def setUp(self):
        offline_workers(self, OpenCodeAdapter)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.cli = self.root / "fixture-cli"
        self.cli.touch()
        self.runner = Mock()

    def create(self, *stages, mapping=None):
        return self.store.create(plan(*stages), artifact_mapping=mapping or {}).id

    def temporary_failure(self, run_id, error=errno.EAGAIN):
        adapter = OpenCodeAdapter(self.cli, runner=self.runner)
        with (patch("harness.opencode.shutil.which", return_value=str(self.cli)),
              patch("harness.opencode._executable_identity", side_effect=OSError(error, "fixture"))):
            outcome = SequentialOrchestrator(self.store, adapter).advance(run_id)
        self.assertIs(outcome.status, AdvanceStatus.FAILED)
        self.runner.assert_not_called()
        return outcome.attempt_id

    def request(self, run_id, **overrides):
        eligible = self.store.inspect_retry(run_id)
        self.assertEqual(eligible.reason, "eligible")
        return {"stage_id": eligible.stage_id, "predecessor": eligible.predecessor, "token": eligible.token,
                "operator": "operator", "request_key": "retry-1", **overrides}

    def history(self, run_id):
        with open_sqlite(self.store.database_path) as db:
            return [tuple(row) for row in db.execute(
                "SELECT sequence, kind, attempt_id, payload FROM history WHERE run_id = ? ORDER BY sequence",
                (run_id,),
            )]

    def store_bytes(self):
        return {p.name: p.read_bytes() for p in self.store.database_path.parent.iterdir() if p.is_file()}

    def crash_child(self, script, expected, *args):
        child = subprocess.run(
            [sys.executable, "-B", "-c", script, str(self.root), *args],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(child.returncode, expected, child.stderr)

    def stop_attempt(self, run_id, attempt_id):
        return self.store.resolve_interrupted(
            run_id, "author", attempt_id=attempt_id, operator="operator", prior_work_stopped=True, stop_run=True,
        )

    def test_observed_launch_failure_requires_its_execution_result(self):
        for stop in (True, False):
            with self.subTest(stop=stop):
                run_id = self.create(stage("author"))
                adapter = OpenCodeAdapter(self.cli, runner=self.runner)
                with self.store.execution(run_id) as execution:
                    attempt = execution.start("author")
                    with (patch("harness.opencode.shutil.which", return_value=str(self.cli)),
                          patch("harness.opencode._executable_identity", side_effect=OSError(errno.EAGAIN, "fixture"))):
                        result = execution._dispatch_agent(adapter, ExecutionRequest("author", "run", self.root, 1))
                    self.assertIs(result.status, ExecutionStatus.LAUNCH_FAILURE)
                    saved = {"execution": execution_evidence(result)}
                    before = self.store.inspect(run_id)
                    for status, evidence, error in (
                        (StageStatus.TIMED_OUT, {}, "observed adapter result"),
                        (StageStatus.FAILED, {}, "observed adapter result"),
                        (StageStatus.TIMED_OUT, saved, "conflicts with the recorded execution outcome"),
                    ):
                        with self.assertRaisesRegex(RunStateError, error):
                            execution.finish(status, evidence)
                        self.assertEqual(self.store.inspect(run_id), before)
                    if not stop:
                        execution.finish(StageStatus.FAILED, saved)
                reopened = RunStore(self.root)
                if stop:
                    self.stop_attempt(run_id, attempt)
                    stopped = reopened.inspect(run_id)
                    self.assertEqual(stopped.holds, (attempt,))
                    self.assertIs(stopped.stages["author"].status, StageStatus.STOPPED)
                    self.assertNotIn("execution", stopped.stages["author"].evidence)
                    phases = stopped.stages["author"].evidence["phases"]
                    self.store.resolve_effects(run_id, "author", attempt_id=attempt, operator="operator",
                                               operation_id=phases[Phase.WORKER_COMPLETION]["intent"]["operation"])
                else:
                    self.assertEqual(reopened.inspect(run_id).stages["author"].evidence["execution"], saved["execution"])
                    self.assertEqual(reopened.inspect_retry(run_id).reason, "eligible")
                    replace_record(self.store, run_id, "author", "attempt_outcome", lambda outcome: {
                        **outcome, "status": StageStatus.TIMED_OUT, "evidence": {}, "failure_kind": "terminal",
                    })
                    with self.assertRaisesRegex(RunStateError, "requires its observed execution result"):
                        reopened.inspect(run_id)
        self.runner.assert_not_called()

    def test_verified_completion_rejects_prelaunch_failure_before_retry_authority(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        request = self.request(run_id)
        evidence = self.store.inspect(run_id).stages["author"].evidence
        worker = evidence["phases"][Phase.WORKER_COMPLETION]
        forged = observation(worker["intent"], Fact.VERIFIED_COMPLETION,
                             evidence["dispatch"]["worker"], digest(evidence["execution"]))
        with tamper(self.store, "history") as db:
            db.execute(
                "UPDATE history SET payload = ? WHERE run_id = ? AND kind = 'effect_observation' "
                "AND json_extract(payload, '$.operation') = ?",
                (json.dumps(forged), run_id, worker["intent"]["operation"]),
            )
        before = self.store_bytes()
        reopened = RunStore(self.root)
        for action in (lambda: reopened.inspect(run_id), lambda: reopened.inspect_retry(run_id),
                       lambda: reopened.authorize_retry(run_id, **request)):
            with self.assertRaisesRegex(RunStateError, "Verified completion requires verified invocations"):
                action()
            self.assertEqual(self.store_bytes(), before)
        self.runner.assert_not_called()

    def test_verified_completion_rejects_bound_failure_without_opencode_phases(self):
        run_id = self.create(stage("author"))
        adapter = Mock()
        adapter.execute.return_value = ExecutionResult(ExecutionStatus.LAUNCH_FAILURE, 0.1)
        self.assertIs(SequentialOrchestrator(self.store, adapter).advance(run_id).status, AdvanceStatus.FAILED)
        evidence = self.store.inspect(run_id).stages["author"].evidence
        phases = evidence["phases"]
        self.assertEqual(set(phases), {Phase.WORKER_COMPLETION})
        worker = phases[Phase.WORKER_COMPLETION]
        forged = observation(worker["intent"], Fact.VERIFIED_COMPLETION,
                             evidence["dispatch"]["worker"], digest(evidence["execution"]))
        replace_record(self.store, run_id, "author", "effect_observation", lambda _: forged)
        before = self.store_bytes()
        with self.assertRaisesRegex(RunStateError, "Verified completion requires successful execution"):
            RunStore(self.root).inspect(run_id)
        self.assertEqual(self.store_bytes(), before)
        adapter.execute.assert_called_once()

    def test_retry_crash_before_dispatch_consumes_claim_and_clearance_is_atomic(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        request = self.request(run_id)
        receipt = self.store.authorize_retry(run_id, **request)
        other = self.create(stage("author"))
        self.crash_child(RETRY_CRASH, 42, run_id, "start")
        reopened = RunStore(self.root)
        current = reopened.inspect(run_id)
        attempt = current.stages["author"].attempt_id
        self.assertIsNone(current.pending_retry)
        self.assertEqual(current.retry_authorizations, (receipt,))
        self.assertNotEqual(attempt, receipt.predecessor)
        adapter = Mock()
        runner = SequentialOrchestrator(reopened, adapter)
        self.assertIs(runner.advance(other).status, AdvanceStatus.INTERRUPTED)
        with self.assertRaisesRegex(RunStateError, "finished attempt"):
            reopened.resolve_effects(run_id, "author", attempt_id=attempt, operation_id=attempt, operator="operator")
        stopped = self.stop_attempt(run_id, attempt)
        history = self.history(run_id)
        self.crash_child(CLEARANCE_CRASH, 45, run_id, attempt, "before")
        self.assertEqual(reopened.inspect(run_id).holds, (attempt,))
        self.assertEqual(self.history(run_id), history)
        self.crash_child(CLEARANCE_CRASH, 46, run_id, attempt, "after")
        for _ in range(2):
            closed = reopened.resolve_effects(
                run_id, "author", attempt_id=attempt, operation_id=attempt, operator="operator",
            )
            self.assertEqual(closed.holds, ())
            self.assertTrue(closed.stopped)
            self.assertEqual(closed.authorized_retries, 1)
            self.assertIs(closed.stages["author"].status, StageStatus.STOPPED)
            self.assertEqual(closed.stages["author"].resolution, stopped.stages["author"].resolution)
        self.assertEqual(reopened.authorize_retry(run_id, **request), receipt)
        self.assertEqual(self.history(run_id)[:-1], history)
        self.assertEqual(self.history(run_id)[-1][1], "effect_clearance")
        self.assertIs(runner.advance(run_id).status, AdvanceStatus.BLOCKED)
        with reopened.execution(other):
            pass
        adapter.execute.assert_not_called()
        self.assertFalse((self.root / "fixture-launches").exists())

    def test_retry_crash_after_launch_keeps_exhausted_hold_across_root_alias(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        receipt = self.store.authorize_retry(run_id, **self.request(run_id))
        other = self.create(stage("author"))
        self.crash_child(RETRY_CRASH, 43, run_id, "launch")
        current = self.store.inspect(run_id)
        record = current.stages["author"]
        operation = record.evidence["phases"][Phase.WORKER_COMPLETION]["intent"]["operation"]
        self.assertEqual(current.retry_authorizations, (receipt,))
        self.assertEqual(self.store.inspect_retry(run_id).stage_remaining, 0)
        self.stop_attempt(run_id, record.attempt_id)
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        reopened = RunStore(alias)
        history = self.history(run_id)
        for candidate, reason in ((operation, "remain unverified"), (record.attempt_id, "differs")):
            with self.assertRaisesRegex(RunStateError, reason):
                reopened.resolve_effects(
                    run_id, "author", attempt_id=record.attempt_id, operation_id=candidate, operator="operator",
                )
        adapter = Mock()
        runner = SequentialOrchestrator(reopened, adapter)
        for candidate in (run_id, other):
            self.assertIs(runner.advance(candidate).status, AdvanceStatus.INTERRUPTED)
        self.assertEqual(self.history(run_id), history)
        self.assertEqual((self.root / "fixture-launches").read_text().splitlines(), ["launched"])
        adapter.execute.assert_not_called()

    def test_hold_and_outcome_roll_back_together(self):
        run_id = self.create(stage("author"))
        self.runner.side_effect = [completed(b"author (primary)\n"), subprocess.TimeoutExpired("fixture-cli", 1)]
        adapter = OpenCodeAdapter(self.cli, runner=self.runner)
        with self.store.execution(run_id) as execution:
            attempt = execution.start("author")
            with patch("harness.opencode.shutil.which", return_value=str(self.cli)):
                result = execution._dispatch_agent(adapter, ExecutionRequest("author", "run", self.root, 10))
            before = self.history(run_id)

            def fail_before_outcome(db, run, kind, *args, **kwargs):
                if kind is RecordKind.OUTCOME:
                    [hold] = db.execute("SELECT attempt_id FROM history WHERE kind = 'effect_hold'").fetchall()
                    self.assertEqual(hold[0], attempt)
                    raise sqlite3.OperationalError("fixture: outcome write interrupted")
                return _append(db, run, kind, *args, **kwargs)

            with (patch("harness.run_state._append", side_effect=fail_before_outcome),
                  self.assertRaisesRegex(RunStateError, "outcome write interrupted")):
                execution.finish(StageStatus.TIMED_OUT, {"execution": execution_evidence(result)})
        reopened = RunStore(self.root)
        state = reopened.inspect(run_id)
        self.assertEqual(self.history(run_id), before)
        self.assertEqual(state.holds, (attempt,))
        self.assertIs(state.stages["author"].status, StageStatus.IN_PROGRESS)
        self.assertEqual(self.runner.call_count, 2)

    def test_retry_crash_after_seal_recovers_original_outcome_once(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        receipt = self.store.authorize_retry(run_id, **self.request(run_id))
        self.crash_child(RETRY_CRASH, 44, run_id, "seal")
        reopened = RunStore(self.root)
        saved = reopened.inspect(run_id)
        attempt = saved.stages["author"].attempt_id
        self.assertIn("artifact_publication", saved.stages["author"].evidence)
        history = self.history(run_id)
        sequence, _, _, checkpoint = history[-1]
        with tamper(self.store, "history") as db:
            db.execute("DELETE FROM history WHERE run_id = ? AND sequence = ?", (run_id, sequence))
        with self.assertRaisesRegex(RunStateError, "requires its matching checkpoint"):
            reopened.inspect(run_id)
        with tamper(self.store, "history") as db:
            db.execute("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (run_id, sequence, "effect_hold", 0, "author", attempt, '{"reason":"intervening fact"}'))
        with self.assertRaisesRegex(RunStateError, "requires its matching checkpoint"):
            reopened.inspect(run_id)
        seal_sequence, _, _, seal = history[-2]
        with tamper(self.store, "history") as db:
            db.execute("DELETE FROM history WHERE run_id = ? AND sequence = ?", (run_id, sequence))
            db.execute("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (run_id, sequence, "artifact_publication", 0, "author", attempt, checkpoint))
            wrong = json.loads(seal)
            wrong["terminal_evidence"]["digest"] = "0" * 64
            db.execute("UPDATE history SET payload = ? WHERE run_id = ? AND sequence = ?",
                       (json.dumps(wrong), run_id, seal_sequence))
        with self.assertRaisesRegex(RunStateError, "requires a bound publication observation"):
            reopened.resolve_interrupted(run_id, "author", attempt_id=attempt, operator="operator",
                                         prior_work_stopped=True)
        with tamper(self.store, "history") as db:
            db.execute("UPDATE history SET payload = ? WHERE run_id = ? AND sequence = ?",
                       (seal, run_id, seal_sequence))
        with self.assertRaisesRegex(RunStateError, "No matching"):
            reopened.resolve_interrupted(run_id, "author", attempt_id=receipt.predecessor, operator="operator",
                                         prior_work_stopped=True)
        resolved = reopened.resolve_interrupted(
            run_id, "author", attempt_id=attempt, operator="operator", prior_work_stopped=True,
        )
        self.assertTrue(resolved.complete)
        self.assertEqual(resolved.holds, ())
        self.assertEqual(resolved.retry_authorizations, (receipt,))
        with self.assertRaisesRegex(RunStateError, "No matching"):
            reopened.resolve_interrupted(run_id, "author", attempt_id=attempt, operator="operator",
                                         prior_work_stopped=True)
        self.assertEqual(self.history(run_id)[:-2], history)
        self.assertEqual((self.root / "fixture-launches").read_text().splitlines(), ["launched"])

    def test_retry_checks_input_again_after_claim_before_dispatch(self):
        source = self.root / "input"
        source.write_text("original")
        run_id = self.create(stage("author", inputs=("input",)), mapping={"input": files("input")})
        self.temporary_failure(run_id)
        request = self.request(run_id)
        receipt = self.store.authorize_retry(run_id, **request)
        prepare = RunExecution._prepare_workspace_handoff

        def drift(execution, *args):
            handoff = prepare(execution, *args)
            source.write_text("changed after claim")
            return handoff

        adapter = Mock()
        with patch.object(RunExecution, "_prepare_workspace_handoff", drift):
            result = SequentialOrchestrator(self.store, adapter).advance(run_id)
        self.assertIs(result.status, AdvanceStatus.INTERRUPTED)
        self.assertIn("stale_retry_bindings", result.diagnostics)
        self.assertNotIn("dispatch", self.store.inspect(run_id).stages["author"].evidence)
        self.assertEqual(self.store.authorize_retry(run_id, **request), receipt)
        adapter.execute.assert_not_called()

    def test_reload_refuses_forged_clearance(self):
        run_id = self.create(stage("author"))
        with self.store.execution(run_id) as execution:
            attempt = execution.start("author")
        self.stop_attempt(run_id, attempt)
        self.store.resolve_effects(run_id, "author", attempt_id=attempt, operation_id=attempt, operator="operator")
        replace_record(self.store, run_id, "author", "effect_clearance",
                       lambda payload: {**payload, "proof": {**payload["proof"], "operation": "foreign"}})
        with self.assertRaisesRegex(RunStateError, "operation differs"):
            RunStore(self.root).inspect(run_id)

    def test_repeat_after_progress_and_conflicting_keys(self):
        run_id = self.create(stage("author"), stage("later", dependencies=("author",)))
        first = self.temporary_failure(run_id)
        saved = self.history(run_id)
        before = self.store_bytes()
        request = self.request(run_id, instructions="Keep the original scope")
        self.assertEqual(self.store_bytes(), before)
        with self.assertRaisesRegex(RetryRefused, "stale_retry_token"):
            self.store.authorize_retry(run_id, **{**request, "token": "expired"})
        self.assertEqual(self.history(run_id), saved)
        receipt = self.store.authorize_retry(run_id, **request)
        self.assertEqual(self.store.inspect_retry(run_id).reason, "retry_already_reserved")
        with self.assertRaisesRegex(RetryRefused, "retry_already_reserved"):
            self.store.authorize_retry(run_id, **{**request, "operator": "other"})
        self.assertEqual(self.history(run_id)[-1][1], "retry_authorized")
        self.runner.assert_not_called()

        adapter = Mock()
        adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        orchestrator = SequentialOrchestrator(RunStore(self.root), adapter)
        invalid = orchestrator.advance(run_id, timeout_seconds=0)
        self.assertIs(invalid.status, AdvanceStatus.BLOCKED)
        adapter.execute.assert_not_called()
        result = orchestrator.advance(run_id)
        self.assertIs(result.status, AdvanceStatus.COMPLETED)
        self.assertNotEqual(result.attempt_id, first)
        start = next(row for row in self.history(run_id) if row[1:3] == ("attempt_started", result.attempt_id))
        self.assertEqual(json.loads(start[3])["claim"], receipt.sequence)
        self.assertEqual(self.history(run_id)[:len(saved)], saved)
        self.assertEqual(RunStore(self.root).authorize_retry(run_id, **request), receipt)
        for field, altered in (("instructions", "Changed"), ("token", "changed"), ("stage_id", "later"),
                               ("predecessor", result.attempt_id)):
            with self.subTest(field=field), self.assertRaisesRegex(RetryRefused, "conflicting_retry_request"):
                self.store.authorize_retry(run_id, **{**request, field: altered})
        adapter.execute.assert_called_once()
        self.assertEqual(self.store.inspect(run_id).authorized_retries, 1)

    def test_stale_input_and_checkout_refuse_before_authorization_and_claim(self):
        self.cli.unlink()
        init_git(self.root)
        self.cli = self.root / "records/fixture-cli"
        self.cli.parent.mkdir()
        self.cli.touch()
        source = self.root / "input"
        source.write_text("original")
        git(self.root, "add", "input")
        git(self.root, "commit", "-qm", "Input")
        run_id = self.create(stage("author", inputs=("input",)), mapping={"input": files("input")})
        self.temporary_failure(run_id)
        request = self.request(run_id)
        source.write_text("changed")
        self.assertEqual(self.store.inspect_retry(run_id).reason, "stale_retry_bindings")
        with self.assertRaisesRegex(RetryRefused, "stale_retry_bindings"):
            self.store.authorize_retry(run_id, **request)
        source.write_text("original")
        receipt = self.store.authorize_retry(run_id, **request)
        before = self.history(run_id)
        git(self.root, "commit", "--allow-empty", "-qm", "Checkout drift")
        never = Mock()
        result = SequentialOrchestrator(self.store, never).advance(run_id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("stale_retry_bindings", result.diagnostics)
        self.assertEqual(before, self.history(run_id))
        self.assertEqual(self.store.authorize_retry(run_id, **request), receipt)
        never.execute.assert_not_called()

    def test_competing_authorizations_and_advances_under_project_lock(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        request = self.request(run_id)
        entered, release = Event(), Event()
        def pause(db, run, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return _verified_transition(db, run, **kwargs)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch("harness.run_state._verified_transition", side_effect=pause):
                first = pool.submit(self.store.authorize_retry, run_id, **request)
                try:
                    self.assertTrue(entered.wait(5))
                    with self.assertRaises(ProjectBusyError):
                        RunStore(self.root).authorize_retry(run_id, **{**request, "request_key": "competing"})
                finally:
                    release.set()
                receipt = first.result(timeout=5)

            entered.clear()
            release.clear()

            def execute(_):
                entered.set()
                self.assertTrue(release.wait(5))
                return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

            adapter = Mock()
            adapter.execute.side_effect = execute
            orchestrator = SequentialOrchestrator(self.store, adapter)
            first = pool.submit(orchestrator.advance, run_id)
            try:
                self.assertTrue(entered.wait(5))
                self.assertIs(orchestrator.advance(run_id).status, AdvanceStatus.BUSY)
            finally:
                release.set()
            self.assertIs(first.result(timeout=5).status, AdvanceStatus.COMPLETED)
            adapter.execute.assert_called_once()
        self.assertEqual(self.store.authorize_retry(run_id, **request), receipt)

    def test_authorization_records_stale_approval_and_inspection_leaves_it_untouched(self):
        evidence = self.root / "design"
        evidence.write_text("approved")
        run_id = self.create(
            stage("review", "approval", inputs=("design",), outputs=("decision",)),
            stage("author", inputs=("decision",), dependencies=("review",)),
            mapping={"design": files("design"), "decision": files("receipts/decision.json")},
        )
        review = inspect_approval(self.store, run_id, "review")
        decide_approval(self.store, run_id, "review", approved=True, review_id=review.review_id)
        self.temporary_failure(run_id)
        request = self.request(run_id)
        evidence.write_text("changed")
        before = self.store_bytes()
        self.assertEqual(self.store.inspect_retry(run_id).reason, "stale_retry_bindings")
        self.assertEqual(self.store_bytes(), before)
        with self.assertRaisesRegex(RetryRefused, "stale_retry_bindings"):
            self.store.authorize_retry(run_id, **request)
        evidence.write_text("approved")
        saved = self.store.inspect(run_id)
        self.assertIn("approval_invalidation", saved.stages["review"].evidence)
        self.assertEqual(saved.authorized_retries, 0)
        self.assertEqual(self.store.inspect_retry(run_id).reason, "stale_retry_bindings")

    def test_stage_and_run_caps_are_charged_at_authorization(self):
        stages = [stage(f"stage-{i}") for i in range(9)]
        run_id = self.create(*stages)
        adapter = Mock()
        adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        orchestrator = SequentialOrchestrator(self.store, adapter)
        for i in range(8):
            self.temporary_failure(run_id)
            self.store.authorize_retry(run_id, **self.request(run_id, request_key=f"stage-{i}"))
            self.assertIs(orchestrator.advance(run_id).status, AdvanceStatus.COMPLETED)
        self.temporary_failure(run_id)
        result = self.store.inspect_retry(run_id)
        self.assertEqual((result.reason, result.stage_remaining, result.run_remaining),
                         ("run_allowance_exhausted", 1, 0))
        before = self.history(run_id)
        request = {"stage_id": result.stage_id, "predecessor": result.predecessor,
                   "operator": "operator", "request_key": "over-cap", "token": "expired"}
        with self.assertRaisesRegex(RetryRefused, "run_allowance_exhausted"):
            self.store.authorize_retry(run_id, **request)
        self.assertEqual(before, self.history(run_id))
        self.assertIs(orchestrator.advance(run_id).status, AdvanceStatus.BLOCKED)
        self.assertEqual(adapter.execute.call_count, 8)

        run_id = self.create(stage("another"))
        self.temporary_failure(run_id)
        self.store.authorize_retry(run_id, **self.request(run_id))
        self.temporary_failure(run_id)
        result = self.store.inspect_retry(run_id)
        self.assertEqual((result.reason, result.stage_remaining, result.run_remaining),
                         ("stage_allowance_exhausted", 0, 7))
        with self.assertRaisesRegex(RetryRefused, "stage_allowance_exhausted"):
            self.store.authorize_retry(run_id, **{**request, "stage_id": result.stage_id,
                                                 "predecessor": result.predecessor})

    def test_permanent_failure_and_cross_run_hold_refuse_without_spending(self):
        permanent = self.create(stage("permanent"))
        self.temporary_failure(permanent, errno.ENOENT)
        self.assertEqual(self.store.inspect_retry(permanent).reason, "not_technical_failure")

        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        request = self.request(run_id)
        unrelated = self.create(stage("unrelated"))
        adapter = OpenCodeAdapter(self.cli, runner=Mock(side_effect=[
            completed(b"fixture-author (primary)\n"), completed(returncode=1),
        ]))
        with patch("harness.opencode.shutil.which", return_value=str(self.cli)):
            held = SequentialOrchestrator(self.store, adapter).advance(unrelated)
        self.assertIs(held.status, AdvanceStatus.FAILED)
        self.assertEqual(self.store.inspect_retry(run_id).holds, (held.attempt_id,))
        with self.assertRaisesRegex(RetryRefused, "project_effect_hold"):
            self.store.authorize_retry(run_id, **request)
        self.assertEqual(self.store.inspect(run_id).authorized_retries, 0)
        self.assertEqual(self.store.inspect(unrelated).holds, (held.attempt_id,))

    def test_authorization_crash_before_commit_and_lost_acknowledgment(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        request = self.request(run_id)
        command = [sys.executable, "-B", "-c", CRASH, str(self.root), run_id, json.dumps(request)]
        crash = subprocess.run([*command, "before"], capture_output=True, timeout=10)
        self.assertEqual(crash.returncode, 40, crash.stderr)
        self.assertEqual(self.store.inspect_retry(run_id).token, request["token"])
        crash = subprocess.run([*command, "after"], capture_output=True, timeout=10)
        self.assertEqual(crash.returncode, 41, crash.stderr)
        self.assertGreater(self.store.database_path.with_suffix(".sqlite3-wal").stat().st_size, 32)
        self.store.database_path.with_suffix(".sqlite3-shm").unlink()
        before = self.store_bytes()
        self.assertEqual(self.store.inspect_retry(run_id).reason, "retry_already_reserved")
        self.assertEqual(self.store_bytes(), before)
        receipt = RunStore(self.root).authorize_retry(run_id, **request)
        self.assertEqual(self.store.inspect(run_id).authorized_retries, 1)
        self.assertEqual(receipt, self.store.authorize_retry(run_id, **request))

    def test_corrupt_claim_cannot_be_recovered_as_unclaimed(self):
        run_id = self.create(stage("author"))
        self.temporary_failure(run_id)
        receipt = self.store.authorize_retry(run_id, **self.request(run_id))
        with self.store.execution(run_id) as execution:
            successor = execution.start("author")
        blocked = self.store.inspect_retry(run_id)
        self.assertEqual(blocked.holds, (successor,))
        self.assertEqual(self.store.authorize_retry(run_id, **{
            "stage_id": receipt.stage_id, "predecessor": receipt.predecessor, "operator": receipt.operator,
            "request_key": receipt.request_key, "token": receipt.token,
        }), receipt)
        with open_sqlite(self.store.database_path) as db:
            row = db.execute("SELECT payload FROM history WHERE attempt_id = ? AND kind = 'attempt_started'",
                             (successor,)).fetchone()
        for invalid in (None, True, receipt.sequence - 1, receipt.sequence + 1):
            with tamper(self.store, "history") as db:
                db.execute("UPDATE history SET payload = ? WHERE attempt_id = ? AND kind = 'attempt_started'",
                           (json.dumps({**json.loads(row[0]), "claim": invalid}), successor))
            with self.subTest(claim=invalid), self.assertRaisesRegex(RunStateError, "authorization claim"):
                self.store.inspect_retry(run_id)

    def test_settled_hazards_do_not_qualify_at_inspection_or_claim(self):
        # These synthetic finality facts isolate the retry predicate from the
        # current producer set. They grant no clearance or dispatch authority.
        run_id = self.create(stage("author"))
        attempt = self.temporary_failure(run_id)
        base = self.store.inspect(run_id)
        starting = base.stages["author"]
        execution = execution_evidence(ExecutionResult(ExecutionStatus.SUCCESS, 0.1))
        for external_action in (True, False):
            name = "release" if external_action else "writer"
            target = PlannedStage(name, "agent", name, (), (), (), not external_action)
            phases = {}
            worker = "a" * 64
            for phase, fact in ((Phase.WORKER_COMPLETION, Fact.VERIFIED_COMPLETION),
                                (Phase.PREFLIGHT, Fact.RESTRICTED_RETURN), (Phase.PROMPT, Fact.RESTRICTED_RETURN),
                                (Phase.PUBLICATION, Fact.PUBLICATION_FAILED)):
                boundary = intent(run_id, name, 0, attempt, phase)
                proof = observation(boundary, fact, worker, digest(execution)
                                    if phase is Phase.WORKER_COMPLETION else None)
                if phase is Phase.PUBLICATION:
                    proof["domains"]["local_staged_source_and_files"] = "settled"
                if phase is Phase.PROMPT and external_action:
                    proof["domains"]["external_release"] = "settled"
                phases[phase] = {"intent": boundary, "observation": proof}
            failed = replace(starting, failure_kind=FailureKind.TECHNICAL,
                             evidence={**starting.evidence, "phases": phases, "execution": execution,
                                       "completion_error": "fixture: local publication failed"})
            run = replace(base, plan=(target,), stages={name: failed})
            with self.subTest(stage=name):
                self.assertEqual(_retry_eligibility(run, {}).reason, "unsafe_effects")
                with (patch.object(self.store, "_run", return_value=run),
                      patch("harness.run_state._append") as append,
                      self.assertRaisesRegex(RetryRefused, "unsafe_effects")):
                    self.store.authorize_retry(run_id, name, predecessor=attempt, operator="operator",
                                               request_key="request", token="token")
                append.assert_not_called()
                receipt = RetryAuthorization(run_id, name, 0, attempt, 10, "operator", "request", "token", "")
                reserved = replace(run, stages={name: StageRecord(StageStatus.PENDING, None, {})},
                                   pending_retry=PendingRetry(receipt, failed), retry_authorizations=(receipt,),
                                   authorized_retries=1)
                db = Mock()
                with self.assertRaisesRegex(RetryRefused, "unsafe_effects"):
                    RunExecution(db, reserved).start(name)
                db.execute.assert_not_called()
