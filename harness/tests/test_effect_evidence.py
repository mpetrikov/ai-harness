"""Offline regressions for typed boundary evidence and retained project holds."""

import errno
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch

from harness.effect_evidence import Fact, Phase, digest, intent, observation
from harness.execution import ExecutionCost, ExecutionResult, ExecutionStatus, TokenUsage, execution_evidence
from harness.lifecycle import _replay
from harness.plan_authority import PlanAuthority, PlannedStage
from harness.opencode import OpenCodeAdapter
from harness.orchestration import AdvanceStatus, SequentialOrchestrator
from harness.run_state import RunStateError, RunStore, StageStatus

from .state_fixtures import offline_workers, replace_record, tamper
from .test_opencode import completed
from .test_orchestration import plan, stage


@unittest.skipUnless(os.name == "posix", "supervised state requires POSIX project locks")
class EffectEvidenceTests(unittest.TestCase):
    def setUp(self):
        offline_workers(self, OpenCodeAdapter)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.run = self.store.create(plan(stage("author")), artifact_mapping={})
        self.local_cli = self.root / "fixture-cli"
        self.local_cli.touch()

    def advance(self, runner, **options):
        adapter = OpenCodeAdapter(self.local_cli, runner=runner, **options)
        with patch("harness.opencode.shutil.which", return_value=str(self.local_cli)):
            outcome = SequentialOrchestrator(self.store, adapter).advance(self.run.id)
        return outcome, RunStore(self.root).inspect(self.run.id)

    def observation(self, state, phase):
        return state.stages["author"].evidence["phases"][phase]["observation"]

    def phase_fact(self, state, phase):
        return self.observation(state, phase)["terminal_evidence"]["kind"]

    def test_temporary_failure_before_any_launch_excludes_all_domains(self):
        commands = Mock()
        with patch("harness.opencode._executable_identity", side_effect=OSError(errno.EAGAIN, "busy")):
            outcome, state = self.advance(commands)
        self.assertIs(outcome.status, AdvanceStatus.FAILED)
        commands.assert_not_called()
        self.assertEqual(state.holds, ())
        self.assertEqual(state.stages["author"].failure_kind, "technical")
        self.assertEqual(self.phase_fact(state, Phase.PREFLIGHT), Fact.PRECALL_TEMPORARY_FAILURE)
        self.assertEqual(self.phase_fact(state, Phase.WORKER_COMPLETION), Fact.NO_INVOCATION)
        self.assertEqual(set(self.observation(state, Phase.PREFLIGHT)["domains"].values()), {"excluded"})
        self.assertNotIn(Phase.PROMPT, state.stages["author"].evidence["phases"])

    def test_permanent_missing_cli_does_not_become_technical_from_diagnostics(self):
        commands = Mock()
        with patch("harness.opencode._executable_identity", side_effect=OSError(errno.ENOENT, "temporary retry-safe")):
            outcome, state = self.advance(commands)
        self.assertIs(outcome.status, AdvanceStatus.FAILED)
        commands.assert_not_called()
        self.assertEqual(state.holds, ())
        self.assertEqual(state.stages["author"].failure_kind, "terminal")
        self.assertEqual(self.phase_fact(state, Phase.PREFLIGHT), Fact.PRECALL_REJECTED)

    def test_deadline_before_preflight_launch_has_eligible_empty_result(self):
        commands = Mock()
        outcome, state = self.advance(commands, clock=Mock(side_effect=[0, 60, 61]))
        commands.assert_not_called()
        self.assertIs(outcome.status, AdvanceStatus.TIMED_OUT)
        self.assertEqual(self.phase_fact(state, Phase.PREFLIGHT), Fact.PRECALL_TIMEOUT)
        self.assertEqual(self.phase_fact(state, Phase.WORKER_COMPLETION), Fact.NO_INVOCATION)
        self.assertEqual(state.holds, ())
        self.assertEqual(self.store.inspect_retry(self.run.id).reason, "eligible")

    def test_completed_listing_can_supply_its_own_exit_code(self):
        cases = (
            (completed(returncode=4), ExecutionStatus.EXECUTION_FAILURE, 4),
            (completed(b"unrecognized listing"), ExecutionStatus.INVALID_RESPONSE, 0),
            (completed(b"other-author (primary)\n"), ExecutionStatus.ROLE_UNAVAILABLE, 0),
        )
        for listing, status, exit_code in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                store = RunStore(Path(directory))
                run = store.create(plan(stage("author")), artifact_mapping={}).id
                commands = Mock(return_value=listing)
                adapter = OpenCodeAdapter(self.local_cli, runner=commands)
                with patch("harness.opencode.shutil.which", return_value=str(self.local_cli)):
                    outcome = SequentialOrchestrator(store, adapter).advance(run)
                self.assertIs(outcome.status, AdvanceStatus.FAILED)
                state = store.inspect(run)
                result = state.stages["author"].evidence["execution"]
                self.assertEqual(result["status"], status)
                self.assertEqual(result["exit_code"], exit_code)
                self.assertEqual(result["text"], "")
                self.assertIsNone(result["session_id"])
                self.assertNotIn(Phase.PROMPT, state.stages["author"].evidence["phases"])
                self.assertEqual(self.phase_fact(state, Phase.PREFLIGHT), Fact.CLI_RETURN)
                self.assertEqual(state.holds, (outcome.attempt_id,))
                commands.assert_called_once()

    def test_precall_result_conflicts_are_rejected_before_worker_observation(self):
        variants = (
            {"status": ExecutionStatus.LAUNCH_FAILURE},
            {"exit_code": 0},
            {"text": "partial"},
            {"text": " \t"},
            {"session_id": "ses_partial"},
            {"text": "partial", "session_id": "ses_partial"},
            {"actual_model": "fixture/author"},
            {"token_usage": TokenUsage(input=0)},
            {"cost": ExecutionCost(0, "USD")},
        )
        for fields in variants:
            with self.subTest(fields=fields), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                store = RunStore(root)
                run = store.create(plan(stage("author")), artifact_mapping={}).id
                commands = Mock()
                adapter = OpenCodeAdapter(self.local_cli, runner=commands, clock=Mock(side_effect=[0, 60, 61]))
                execute = adapter._execute
                with (patch.object(adapter, "_execute", side_effect=lambda *args: replace(execute(*args), **fields)),
                      patch("harness.opencode.shutil.which", return_value=str(self.local_cli))):
                    outcome = SequentialOrchestrator(store, adapter).advance(run)
                self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED)
                self.assertIn("conflicts with the pre-call phase observation", outcome.diagnostics)
                state = store.inspect(run)
                evidence = state.stages["author"].evidence
                self.assertEqual(state.holds, (outcome.attempt_id,))
                self.assertNotIn("observation", evidence["phases"][Phase.WORKER_COMPLETION])
                self.assertNotIn("execution", evidence)
                self.assertNotIn("artifacts", evidence)
                commands.assert_not_called()

    def test_precall_replay_checks_payload_even_with_matching_worker_digest(self):
        commands = Mock()
        with patch("harness.opencode._executable_identity", side_effect=OSError(errno.EAGAIN, "busy")):
            _, state = self.advance(commands)
        record = state.stages["author"]
        worker = record.evidence["phases"][Phase.WORKER_COMPLETION]["intent"]
        saved = {**record.evidence["execution"], "duration_seconds": 5, "diagnostics": "prompt completed"}
        variants = (
            ({}, True),
            ({"status": ExecutionStatus.INVALID_REQUEST}, False),
            ({"exit_code": 1}, False),
            ({"text": " \t"}, False),
            ({"session_id": "ses_partial"}, False),
            ({"text": "partial", "session_id": "ses_partial"}, False),
            ({"actual_model": "fixture/author"}, False),
            ({"token_usage": asdict(TokenUsage(input=0))}, False),
            ({"cost": {"amount": 0, "currency": "USD"}}, False),
        )
        for fields, compatible in variants:
            with self.subTest(fields=fields):
                execution = {**saved, **fields}
                proof = observation(worker, Fact.NO_INVOCATION, "runner-v1", digest(execution))
                with tamper(self.store, "history") as db:
                    db.execute(
                        "UPDATE history SET payload = ? WHERE run_id = ? AND kind = 'effect_observation' "
                        "AND json_extract(payload, '$.operation') = ?",
                        (json.dumps(proof), state.id, worker["operation"]),
                    )
                    db.execute(
                        "UPDATE history SET payload = json_set(payload, '$.evidence.execution', json(?)) "
                        "WHERE run_id = ? AND kind = 'attempt_outcome'", (json.dumps(execution), state.id),
                    )
                if compatible:
                    self.assertEqual(self.store.inspect_retry(state.id).reason, "eligible")
                else:
                    with self.assertRaisesRegex(RunStateError, "conflicts with the pre-call phase observation"):
                        self.store.inspect(state.id)
        commands.assert_not_called()

    def test_prompt_result_conflicts_are_rejected_before_worker_observation(self):
        cases = (
            (Fact.CLI_RETURN, ExecutionStatus.TIMEOUT, None),
            (Fact.CLI_RETURN, ExecutionStatus.LAUNCH_FAILURE, 0),
            (Fact.CLI_RETURN, ExecutionStatus.INVALID_RESPONSE, 1),
            (Fact.INVOCATION_ERROR, ExecutionStatus.TIMEOUT, 0),
            (Fact.INVOCATION_ERROR, ExecutionStatus.LAUNCH_FAILURE, None),
        )
        for fact, status, exit_code in cases:
            with self.subTest(fact=fact, status=status, exit_code=exit_code), tempfile.TemporaryDirectory() as directory:
                store = RunStore(Path(directory))
                run = store.create(plan(stage("author")), artifact_mapping={}).id
                prompt = (completed(returncode=1) if fact is Fact.CLI_RETURN
                          else subprocess.TimeoutExpired(["fixture-cli", "run"], 30))
                commands = Mock(side_effect=[completed(b"fixture-author (primary)\n"), prompt])
                adapter = OpenCodeAdapter(self.local_cli, runner=commands)
                execute = adapter._execute

                def conflicting_result(*args):
                    return replace(execute(*args), status=status, exit_code=exit_code, text="Partial response")

                with (patch.object(adapter, "_execute", side_effect=conflicting_result),
                      patch("harness.opencode.shutil.which", return_value=str(self.local_cli))):
                    outcome = SequentialOrchestrator(store, adapter).advance(run)
                self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED, outcome)
                self.assertIn("conflicts with the prompt phase observation", outcome.diagnostics)
                snapshot = store.inspect(run)
                evidence = snapshot.stages["author"].evidence
                self.assertEqual(snapshot.holds, (outcome.attempt_id,))
                phases = evidence["phases"]
                self.assertEqual(phases[Phase.PROMPT]["observation"]["terminal_evidence"]["kind"], fact)
                self.assertNotIn("observation", phases[Phase.WORKER_COMPLETION])
                self.assertNotIn("execution", evidence)
                self.assertEqual(commands.call_count, 2)

    def test_preflight_runs_before_proven_no_prompt_and_preserves_plugin_uncertainty(self):
        def listing(*args, **kwargs):
            saved = self.store.inspect(self.run.id).stages["author"].evidence["phases"]
            self.assertNotIn("observation", saved[Phase.PREFLIGHT])
            self.assertNotIn(Phase.PROMPT, saved)
            (self.root / "plugin-effect").write_text("stopped=true")
            return completed(b"fixture-author (primary)\n")

        commands = Mock(side_effect=listing)
        # Timeout is checked before either launch and again after preflight.
        outcome, state = self.advance(commands, clock=Mock(side_effect=[0, 1, 2, 60, 61]))
        self.assertIs(outcome.status, AdvanceStatus.TIMED_OUT)
        commands.assert_called_once()
        self.assertEqual(self.phase_fact(state, Phase.PROMPT), Fact.PRECALL_TIMEOUT)
        self.assertEqual(self.phase_fact(state, Phase.PREFLIGHT), Fact.CLI_RETURN)
        self.assertEqual(self.observation(state, Phase.PREFLIGHT)["domains"]["provider_operation"], "unknown")
        self.assertEqual(state.holds, (outcome.attempt_id,))
        self.assertTrue((self.root / "plugin-effect").is_file())

    def test_network_failure_and_uncertain_delivery_cannot_clear_effects(self):
        def invoke(argv, **kwargs):
            if argv[1] == "agent":
                return completed(b"fixture-author (primary)\n")
            stages = self.store.inspect(self.run.id).stages
            self.assertNotIn("observation", stages["author"].evidence["phases"][Phase.PROMPT])
            return completed(stderr=b"network failure after submission: release delivery unknown", returncode=1)

        outcome, state = self.advance(invoke)
        self.assertIs(outcome.status, AdvanceStatus.FAILED)
        self.assertEqual(state.stages["author"].failure_kind, "technical")
        self.assertEqual(state.holds, (outcome.attempt_id,))
        proof = self.observation(state, Phase.PROMPT)
        self.assertEqual(proof["domains"]["external_release"], "unknown")
        self.assertEqual(proof["domains"]["provider_operation"], "unknown")
        (self.root / "release-receipt").write_text("delivery verified")
        other = self.store.create(plan(stage("next")), artifact_mapping={})
        never = Mock()
        self.assertIs(SequentialOrchestrator(RunStore(self.root), never).advance(other.id).status,
                      AdvanceStatus.INTERRUPTED)
        never.execute.assert_not_called()

    def test_release_outcome_requires_the_hold_for_uncertain_delivery(self):
        # Exercise replay directly with a Release stage. Plan and dispatch authorization
        # have their own gates and this probe must not start Release.
        release = PlannedStage("release", "agent", "release-engineer", (), (), (), False)
        authority = PlanAuthority((release,), (), "sdlc", (), None, {}, {})
        attempt = "1" * 32
        worker = "2" * 64
        start = {"inputs": {}, "links": {}, "starting_outputs": {}, "checkout": None, "destinations": {}, "claim": None,
                 "originals": {}, "reused_originals": {}}
        dispatch = {"operation": attempt, "worker": worker, "acquisition": "workspace",
                    "workspace": {"inputs": worker, "unit": f"harness-worker-{attempt}.service", "intent": worker}}
        phase = intent(self.run.id, release.id, 0, attempt, Phase.WORKER_COMPLETION)
        execution = execution_evidence(ExecutionResult(ExecutionStatus.EXECUTION_FAILURE, 1, exit_code=1))
        proof = observation(phase, Fact.ADAPTER_RESULT, "runner-v1", digest(execution))
        outcome = {"status": "failed", "evidence": {"execution": execution}, "resolution": None,
                   "failure_kind": "technical"}
        history = [
            ("attempt_started", start), ("worker_dispatch", dispatch), ("phase_intent", phase),
            ("effect_observation", proof),
        ]

        def replay(entries):
            rows = [
                {"sequence": sequence, "kind": kind, "iteration": 0, "stage_id": release.id,
                 "attempt_id": attempt, "payload": json.dumps(payload)}
                for sequence, (kind, payload) in enumerate(entries, 1)
            ]
            return _replay(self.run.id, self.root, authority, {}, (), rows)

        with self.assertRaisesRegex(ValueError, "require a project hold"):
            replay([*history, ("attempt_outcome", outcome)])
        state = replay([*history, ("effect_hold", {"reason": "Uncertain delivery"}), ("attempt_outcome", outcome)])
        self.assertEqual(state.holds, (attempt,))
        self.assertEqual(proof["domains"]["external_release"], "unknown")

    def test_late_successful_cli_exit_still_records_timeout_and_unknown_processes(self):
        commands = Mock(side_effect=[completed(b"fixture-author (primary)\n"), completed()])
        outcome, state = self.advance(commands, clock=Mock(side_effect=[0, 1, 2, 3, 60, 61]))
        record = state.stages["author"]
        self.assertIs(outcome.status, AdvanceStatus.TIMED_OUT)
        self.assertEqual(record.evidence["execution"]["status"], ExecutionStatus.TIMEOUT)
        self.assertEqual(self.phase_fact(state, Phase.PROMPT), Fact.CLI_RETURN)
        self.assertEqual(self.observation(state, Phase.PROMPT)["domains"]["worker_processes"], "unknown")
        self.assertEqual(state.holds, (outcome.attempt_id,))

    def test_injected_timeout_cannot_assert_that_no_child_survived(self):
        commands = Mock(side_effect=[completed(b"fixture-author (primary)\n"),
                                     subprocess.TimeoutExpired("fixture-cli", 1)])
        outcome, state = self.advance(commands)
        self.assertIs(outcome.status, AdvanceStatus.TIMED_OUT)
        self.assertEqual(self.phase_fact(state, Phase.PROMPT), Fact.INVOCATION_ERROR)
        self.assertEqual(state.holds, (outcome.attempt_id,))
        self.assertIs(state.stages["author"].status, StageStatus.TIMED_OUT)
        self.assertEqual(RunStore(self.root).inspect(self.run.id).holds, state.holds)

    def test_invalid_adapter_result_leaves_bound_worker_intent_open_after_stop(self):
        adapter = Mock()
        adapter.execute.return_value = {"status": "success", "stopped": True, "effects": "excluded"}
        outcome = SequentialOrchestrator(self.store, adapter).advance(self.run.id)
        self.assertIs(outcome.status, AdvanceStatus.INTERRUPTED)
        state = self.store.inspect(self.run.id)
        intent = state.stages["author"].evidence["phases"][Phase.WORKER_COMPLETION]
        self.assertNotIn("observation", intent)
        self.store.resolve_interrupted(self.run.id, "author", attempt_id=outcome.attempt_id, operator="fixture",
                                       prior_work_stopped=True, stop_run=True)
        closed = RunStore(self.root).inspect(self.run.id)
        self.assertEqual(closed.holds, (outcome.attempt_id,))
        self.assertIs(closed.stages["author"].status, StageStatus.STOPPED)

    def test_replay_rejects_foreign_operation_and_caller_asserted_domain(self):
        # The first observation belongs to preflight, before any child process exists.
        with patch("harness.opencode._executable_identity", side_effect=OSError(errno.EAGAIN, "busy")):
            self.advance(Mock())
        for field, value in (("operation", "f" * 32), ("domains", {"provider_operation": "settled"})):
            with self.subTest(field=field):
                # Restoring the original observation between probes leaves the binding independent.
                self._check_invalid_observation(field, value)

    def _check_invalid_observation(self, field, value):
        original = {}

        def mutate(payload):
            if payload["phase"] == Phase.PREFLIGHT:
                original.update(payload)
                return {**payload, field: value}
            return payload

        replace_record(self.store, self.run.id, "author", "effect_observation", mutate)
        self.assertTrue(original)
        try:
            with self.assertRaisesRegex(RunStateError, "Invalid phase observation"):
                self.store.inspect(self.run.id)
        finally:
            replace_record(self.store, self.run.id, "author", "effect_observation", lambda _: original)
