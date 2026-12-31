import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from itertools import combinations
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from harness.artifacts import capture_files
from harness.execution import ExecutionResult, ExecutionStatus
from harness.lifecycle import GATE_PASS_VERSION
from harness.orchestration import AdvanceStatus, SequentialOrchestrator
from harness.planning import MODES, Plan, build_plan
from harness.project_state import open_sqlite, private_copy
from harness.run_state import SCHEMA_VERSION, ProjectBusyError, RunStateError, RunStore, StageStatus
from harness.tests.state_fixtures import (
    bindings, finish_offline_agent, init_git, insert_record, offline_workers, replace_record, tamper, writer_ownership,
)
from harness.workflow import SCOPE_FLAGS, Stage, load_workflow


def stage(name="first", kind="agent", *, inputs=(), outputs=(), dependencies=(), **options):
    return Stage(name, kind, "fixture-author" if kind == "agent" else None,
                 (), dependencies, {}, inputs, outputs, False, **options)


def generic(*stages):
    return Plan(tuple((item,) for item in stages), (), "generic")


def files_in(directory):
    return {path.relative_to(directory): path.read_bytes() if path.is_file() else None
            for path in directory.rglob("*")}


@unittest.skipUnless(os.name == "posix", "project locks require POSIX")
class PlanAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.baseline = init_git(self.root)
        self.store = RunStore(self.root)
        self.workflow = load_workflow()
        self.adapter = Mock()

    def test_both_scope_matrices_and_persisted_authority(self):
        for size in range(len(SCOPE_FLAGS) + 1):
            for scope in combinations(SCOPE_FLAGS, size):
                with self.subTest(scope=scope):
                    seq, parallel = [build_plan(self.workflow, mode, scope) for mode in MODES]
                    self.assertEqual(seq.scope, parallel.scope)
                    self.assertEqual(seq.skipped, parallel.skipped)
                    ownership = writer_ownership(seq)
                    run = self.store.create(seq, artifact_mapping=bindings(seq), ownership=ownership)
                    reloaded = self.store.inspect(run.id)
                    self.assertEqual(reloaded.baseline, self.baseline)
                    self.assertEqual(reloaded.ownership, ownership)
                    self.assertEqual(set(reloaded.policy["routes"]), set(ownership))
                    self.assertEqual(reloaded.scope, seq.scope)
                    if "ui-design" in scope:
                        self.assertIn("frontend", reloaded.scope)
                        self.assertIn("ux-ui-approval", reloaded.ownership["frontend-implementation"]["approvals"])
                    self.assertEqual(reloaded, run)

    def test_release_identity_is_reserved_independently_in_active_and_skipped_stages(self):
        candidates = (
            replace(stage(), id="release"),
            replace(stage(), role="release-engineer"),
            replace(stage(), outputs=("rollout-and-rollback-instructions",)),
            replace(stage(), required_artifacts=("verified-release-candidate",)),
            replace(stage(dependencies=()), conditional_dependencies={"first": ("release-notes",)}),
            replace(stage(), id="release", role="release-engineer"),
        )
        valid = generic(stage("control"))
        allowed = self.store.create(valid, artifact_mapping={})
        for item in candidates:
            for skipped in (False, True):
                with self.subTest(item=item, skipped=skipped):
                    item = replace(item, applies_when_any=("frontend",) if skipped else ())
                    candidate = Plan(valid.groups if skipped else ((item,),), (item,) if skipped else (), "generic")
                    before = files_in(self.store.database_path.parent)
                    with self.assertRaisesRegex(RunStateError, "reserved SDLC"):
                        self.store.create(candidate, artifact_mapping={})
                    self.assertEqual(files_in(self.store.database_path.parent), before)
                    with tamper(self.store, "runs") as db:
                        original = db.execute("SELECT plan FROM runs WHERE id = ?", (allowed.id,)).fetchone()[0]
                        raw = json.loads(original)
                        raw["skipped" if skipped else "active"] = [asdict(item)]
                        db.execute("UPDATE runs SET plan = ? WHERE id = ?", (json.dumps(raw), allowed.id))
                    self.assert_refused(allowed, "reserved SDLC")
                    with tamper(self.store, "runs") as db:
                        db.execute("UPDATE runs SET plan = ? WHERE id = ?", (original, allowed.id))

    def test_controlled_review_outputs_require_one_generated_file_on_create_and_reload(self):
        plan = build_plan(self.workflow, "opencode")
        mapping = bindings(plan)
        for name in ("code-review-result", "code-review-findings"):
            for override in ({"reuse_original": True}, {"paths": ["first.txt", "second.txt"]}):
                with self.subTest(create=name, override=override):
                    invalid = {**mapping, name: {**mapping[name], **override}}
                    with self.assertRaisesRegex(RunStateError, "one generated file"):
                        self.store.create(plan, artifact_mapping=invalid)
                    self.assertFalse(self.store.database_path.parent.exists())

        request = self.root / mapping["change-request"]["paths"][0]
        request.parent.mkdir(exist_ok=True)
        request.write_text("Original request")
        run = self.store.create(plan, artifact_mapping=mapping)
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.EXECUTION_FAILURE, 0.1)
        for name in ("code-review-result", "code-review-findings"):
            for override in ({"reuse_original": True}, {"paths": ["first.txt", "second.txt"]}):
                with self.subTest(reload=name, override=override):
                    invalid = {**mapping, name: {**mapping[name], **override}}
                    with tamper(self.store, "runs") as db:
                        db.execute("UPDATE runs SET artifact_mapping = ? WHERE id = ?", (json.dumps(invalid), run.id))
                    self.assert_refused(run, "one generated file")

    def assert_refused(self, run, reason):
        before = files_in(self.store.database_path.parent)
        with self.assertRaisesRegex(RunStateError, reason):
            self.store.inspect(run.id)
        result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn(reason, result.diagnostics)
        self.adapter.execute.assert_not_called()
        self.assertEqual(files_in(self.store.database_path.parent), before)

    def test_rejects_weakened_sdlc_before_create_and_on_reload(self):
        full = build_plan(self.workflow, "opencode", set(SCOPE_FLAGS))
        mapping, ownership = bindings(full), writer_ownership(full)
        active = [group[0] for group in full.groups]
        release = next(item for item in active if item.id == "release")
        malformed = [
            [replace(item, output_contract=None) if item.id == "code-review" else item for item in active],
            [replace(item, check_id="substitute") if item.id == "quality-gate" else item for item in active],
            [replace(item, outputs=("code-review-diff",)) if item.id == "release" else item for item in active],
            [item for item in active if item.id != "security-review"],
            [release, *(item for item in active if item is not release)],
        ]
        for steps in malformed:
            candidate = replace(full, groups=tuple((item,) for item in steps))
            with self.subTest(steps=[item.id for item in steps]):
                with self.assertRaisesRegex(RunStateError, "SDLC contract|execution order"):
                    self.store.create(candidate, artifact_mapping=mapping, ownership=ownership)
                self.assertFalse(self.store.database_path.parent.exists())
        run = self.store.create(full, artifact_mapping=mapping, ownership=ownership)
        with closing(sqlite3.connect(self.store.database_path)) as db:
            original = json.loads(db.execute("SELECT plan FROM runs WHERE id = ?", (run.id,)).fetchone()[0])
        variants = [{**original, "active": [asdict(item) for item in steps]} for steps in malformed]
        for limit in (True, 0, -1, 2**64):
            raw = copy.deepcopy(original)
            raw["policy"]["technical_per_stage_iteration"] = limit
            variants.append(raw)
        raw = copy.deepcopy(original)
        raw["policy"]["routes"]["frontend-implementation"]["recheck"].remove("security-review")
        variants.append(raw)
        overlap = copy.deepcopy(original)
        overlap["ownership"]["frontend-implementation"]["source"] = overlap["ownership"]["backend-implementation"]["source"]
        variants.append(overlap)
        for raw in variants:
            with tamper(self.store, "runs") as db:
                db.execute("UPDATE runs SET plan = ? WHERE id = ?", (json.dumps(raw), run.id))
            before = files_in(self.store.database_path.parent)
            result = SequentialOrchestrator(self.store, self.adapter).advance(run.id)
            self.assertIs(result.status, AdvanceStatus.BLOCKED)
            self.assertEqual(files_in(self.store.database_path.parent), before)
        self.adapter.execute.assert_not_called()

    def test_generic_graph_has_unique_producers_and_explicit_edges(self):
        offline_workers(self)
        first = stage(outputs=("draft",))
        for plan in (generic(first, stage("later", outputs=("draft",))),
                     generic(first, stage("later", inputs=("draft",)))):
            with self.assertRaises(RunStateError):
                self.store.create(plan, artifact_mapping=bindings(plan))
            self.assertFalse(self.store.database_path.parent.exists())
        run = self.store.create(generic(stage()), artifact_mapping={})
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        runner = SequentialOrchestrator(self.store, self.adapter)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.COMPLETED)
        self.assertIs(runner.advance(run.id).status, AdvanceStatus.RUN_COMPLETE)
        self.adapter.execute.assert_called_once()
        self.assertEqual(run.policy["routes"], {})


_CHILD = """
import os
import sys
from pathlib import Path
from harness.project_state import open_sqlite, project_lock
from harness.run_state import RunStore, StageStatus

store = RunStore(Path(sys.argv[1]))
if sys.argv[2] == "hold":
    with store.execution(sys.argv[3]) as execution:
        execution._db.execute("PRAGMA wal_autocheckpoint = 0")
        execution.start("first")
        execution.finish(StageStatus.TIMED_OUT, {"diagnostics": "unconfirmed external effects"})
        os._exit(0)
else:
    path = store.database_path
    with project_lock(path.parent, create=False), open_sqlite(path) as db:
        db.execute("PRAGMA wal_autocheckpoint = 0")
        db.execute(f"PRAGMA user_version = {int(sys.argv[3])}")
        os._exit(0)
"""


@unittest.skipUnless(os.name == "posix", "project locks require POSIX")
class WalAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.plan = generic(stage())
        self.run = self.store.create(self.plan, artifact_mapping={})
        self.directory = self.store.database_path.parent
        self.wal = self.directory / "runs.sqlite3-wal"
        self.shm = self.directory / "runs.sqlite3-shm"
        self.adapter = Mock()

    def crash(self, operation, argument, *, remove_shm=True):
        subprocess.run([sys.executable, "-c", _CHILD, str(self.root), operation, str(argument)],
                       check=True, capture_output=True, timeout=10)
        self.assertGreater(self.wal.stat().st_size, 32)
        self.assertTrue(self.shm.exists())
        if remove_shm:
            self.shm.unlink()

    def test_recovers_uncheckpointed_closed_hold_without_shm_under_one_lock(self):
        other = self.store.create(self.plan, artifact_mapping={})
        main = self.store.database_path
        checkpointed = main.read_bytes()
        self.crash("hold", self.run.id)
        self.assertFalse(self.shm.exists())
        self.assertEqual(main.read_bytes(), checkpointed)
        alias = self.root.parent / f"{self.root.name}-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(alias.unlink)
        seen = []

        def competitor():
            with self.assertRaises(ProjectBusyError):
                RunStore(alias).inspect(other.id)

        @contextmanager
        def probe(*args):
            with private_copy(*args) as db:
                seen.append("copy")
                competitor()
                yield db

        @contextmanager
        def original(path):
            self.assertEqual(path, main)
            seen.append("original")
            competitor()
            with open_sqlite(path) as db:
                yield db
            competitor()

        with patch("harness.run_state.private_copy", side_effect=probe), patch(
            "harness.run_state.open_sqlite", side_effect=original,
        ):
            result = SequentialOrchestrator(RunStore(alias), self.adapter).advance(other.id)
        self.assertEqual(seen, ["copy", "original"])
        self.assertIs(result.status, AdvanceStatus.INTERRUPTED)
        self.assertIn("unresolved effects", result.diagnostics)
        restored = self.store.inspect(self.run.id)
        record = restored.stages["first"]
        self.assertIs(record.status, StageStatus.TIMED_OUT)
        self.assertEqual(restored.holds, (record.attempt_id,))
        self.assertIn(record.attempt_id, result.diagnostics)
        self.assertTrue(self.shm.exists() or not self.wal.exists())
        self.adapter.execute.assert_not_called()

    def assert_recovery_refusal(self, diagnostic):
        before = files_in(self.directory)
        with patch("harness.run_state.open_sqlite") as original:
            result = SequentialOrchestrator(self.store, self.adapter).advance(self.run.id)
            self.assertIs(result.status, AdvanceStatus.BLOCKED)
            self.assertIn(diagnostic, result.diagnostics)
            self.assertIn(str(self.store.database_path), result.diagnostics)
            self.assertIn(str(SCHEMA_VERSION), result.diagnostics)
            original.assert_not_called()
        self.assertEqual(files_in(self.directory), before)
        self.adapter.execute.assert_not_called()

    def test_effective_unsupported_wal_version_without_shm_preserves_exact_files(self):
        supported_main = self.store.database_path.read_bytes()
        self.assertEqual(int.from_bytes(supported_main[60:64], "big"), SCHEMA_VERSION)
        self.crash("version", SCHEMA_VERSION + 19)
        self.assertEqual(self.store.database_path.read_bytes(), supported_main)
        self.assertFalse(self.shm.exists())
        self.assert_recovery_refusal(f"unsupported schema version {SCHEMA_VERSION + 19}; expected {SCHEMA_VERSION}")
        self.assertFalse(self.shm.exists())

    def test_unsupported_version_preserves_existing_wal_and_shm(self):
        self.crash("version", SCHEMA_VERSION + 7, remove_shm=False)
        self.assert_recovery_refusal(f"unsupported schema version {SCHEMA_VERSION + 7}; expected {SCHEMA_VERSION}")

    def test_unsupported_wal_mode_main_without_recovery_files_preserved(self):
        with open_sqlite(self.store.database_path) as db:
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 7}")
        self.assertFalse(self.wal.exists())
        self.assertFalse(self.shm.exists())
        self.assert_recovery_refusal(f"unsupported schema version {SCHEMA_VERSION + 7}; expected {SCHEMA_VERSION}")

    def test_rejects_ambiguous_recovery_set_before_original_access(self):
        self.wal.write_bytes(b"unverifiable recovery bytes")
        self.wal.chmod(0o600)
        self.assert_recovery_refusal("invalid WAL header")

    def test_refuses_file_replacement_between_copy_and_original_open(self):
        main = self.store.database_path

        @contextmanager
        def replace_after_copy(*args):
            with private_copy(*args) as db:
                yield db
            candidate = self.directory / "replacement"
            candidate.write_bytes(main.read_bytes())
            candidate.chmod(0o600)
            candidate.replace(main)

        with patch("harness.run_state.private_copy", side_effect=replace_after_copy):
            self.assert_recovery_refusal("SQLite source set changed")

    def test_refuses_changed_recovery_file_membership_before_original_open(self):
        @contextmanager
        def add_sidecar_after_copy(*args):
            with private_copy(*args) as db:
                yield db
            self.shm.touch(mode=0o600)

        with patch("harness.run_state.private_copy", side_effect=add_sidecar_after_copy), patch(
            "harness.run_state.open_sqlite",
        ) as original:
            result = SequentialOrchestrator(self.store, self.adapter).advance(self.run.id)
        self.assertIs(result.status, AdvanceStatus.BLOCKED)
        self.assertIn("conflicting SQLite recovery files", result.diagnostics)
        original.assert_not_called()
        self.adapter.execute.assert_not_called()

    def test_refuses_linked_store_or_lock_before_original_open(self):
        for name in ("runs.sqlite3", "project.lock"):
            with self.subTest(name=name):
                original = self.directory / name
                alias = self.root / "hard-link"
                os.link(original, alias)
                try:
                    self.assert_recovery_refusal("Expected a private runner-owned file")
                finally:
                    alias.unlink()

    def test_recovers_current_commits_with_incomplete_wal_tail(self):
        self.crash("hold", self.run.id)
        with self.wal.open("ab") as wal:
            wal.write(b"incomplete frame")
        self.assertTrue(self.store.inspect(self.run.id).holds)


@unittest.skipUnless(os.name == "posix", "project locks require POSIX")
class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RunStore(self.root)
        self.adapter = Mock()

    def assert_history_refused(self, store, run, reason, *other_runs):
        before = files_in(store.database_path.parent)
        self.adapter.execute.return_value = ExecutionResult(ExecutionStatus.SUCCESS, 0.1)
        with patch("harness.run_state.open_sqlite", wraps=open_sqlite) as original:
            with self.assertRaisesRegex(RunStateError, reason):
                store.inspect(run.id)
            runner = SequentialOrchestrator(store, self.adapter)
            for candidate in (run, *other_runs):
                result = runner.advance(candidate.id)
                self.assertIs(result.status, AdvanceStatus.BLOCKED)
                self.assertIn(reason, result.diagnostics)
            original.assert_not_called()
        self.assertEqual(files_in(store.database_path.parent), before)
        self.adapter.execute.assert_not_called()

    def test_replayed_agent_recovery_cannot_clear_project_hold(self):
        plan = generic(stage())
        first = self.store.create(plan, artifact_mapping={})
        other = self.store.create(plan, artifact_mapping={})
        with self.store.execution(first.id) as execution:
            attempt = execution.start("first")
        runner = SequentialOrchestrator(self.store, self.adapter)
        self.assertEqual(self.store.inspect(first.id).holds, (attempt,))
        self.assertIs(runner.advance(other.id).status, AdvanceStatus.INTERRUPTED)
        with self.assertRaisesRegex(RunStateError, "Agent recovery"):
            self.store.resolve_interrupted(first.id, "first", attempt_id=attempt, operator="op",
                                           prior_work_stopped=True, evidence={"artifacts": {}})
        insert_record(
            self.store, first, "attempt_outcome", "first", attempt, status="succeeded", failure_kind=None,
            evidence={"artifacts": {}, "execution": asdict(ExecutionResult(ExecutionStatus.SUCCESS, 0.1))},
            resolution={"operator": "op", "prior_work_stopped": True, "recorded_at": "2026-12-23T10:00:00+00:00"},
        )
        insert_record(self.store, first, "run_completed")
        self.assert_history_refused(self.store, first, "bound worker completion observation", other)

    def test_checkpoint_and_outcome_cannot_substitute_file_paths(self):
        for kind in ("gate_pass", "attempt_outcome", "both", "starting_outputs", "starting_path"):
            with self.subTest(record=kind), tempfile.TemporaryDirectory(dir=self.root) as project:
                root = Path(project)
                store = RunStore(root)
                plan = generic(stage("check", "deterministic_gate", outputs=("proof",)), stage("other"))
                run = store.create(plan, artifact_mapping={"proof": {"kind": "files", "paths": ["proof.txt"]}})
                with store.execution(run.id) as execution:
                    execution.start("check")
                    execution.output_paths["proof"][0].write_text("Original proof")
                    execution._record_gate_pass({}, {"proof": capture_files(root, "proof", execution.output_paths["proof"])})
                    execution.finish(StageStatus.SUCCEEDED, {})
                self.assertEqual(store.inspect(run.id).next_stage().id, "other")

                def substitute(files):
                    [canonical] = files
                    files["different.txt"] = files.pop(canonical)

                def change_checkpoint(payload):
                    substitute(payload["artifacts"]["proof"]["files"])
                    return payload

                def change_outcome(payload):
                    substitute(payload["evidence"]["artifacts"]["proof"]["files"])
                    return payload

                def change_start(payload):
                    if kind == "starting_outputs":
                        payload["starting_outputs"] = {}
                    else:
                        substitute(payload["starting_outputs"]["proof"])
                    return payload

                if kind in ("gate_pass", "both"):
                    replace_record(store, run.id, "check", "gate_pass", change_checkpoint)
                if kind in ("attempt_outcome", "both"):
                    replace_record(store, run.id, "check", "attempt_outcome", change_outcome)
                if kind in ("starting_outputs", "starting_path"):
                    replace_record(store, run.id, "check", "attempt_started", change_start)
                self.assert_history_refused(store, run, {
                    "gate_pass": "checkpoint output paths",
                    "attempt_outcome": "outcome output paths",
                    "both": "checkpoint output paths",
                    "starting_outputs": "starting output evidence",
                    "starting_path": "starting output paths",
                }[kind])

    def test_rejects_illegal_history_before_dispatch(self):
        bad_records = (
            ("attempt_started", "later", "early", 0, {"inputs": {}, "links": {}, "starting_outputs": {}, "claim": None}),
            ("attempt_started", "first", "future", 1, {"inputs": {}, "links": {}, "starting_outputs": {}, "claim": None}),
            ("attempt_started", "other-run-stage", "foreign", 0, {"inputs": {}, "links": {}, "starting_outputs": {}, "claim": None}),
            ("attempt_started", "first", "unclaimed", 0, {"inputs": {}, "links": {}, "starting_outputs": {}, "claim": 2}),
            ("retry_authorized", "first", "orphan", 0, {}),
            ("remediation_authorized", "first", "orphan", 0, {"target": "first", "child": 2}),
            ("attempt_outcome", "first", "orphan", 0, {"status": "succeeded", "evidence": {}}),
        )
        for kind, name, attempt, iteration, payload in bad_records:
            with self.subTest(kind=kind, name=name, attempt=attempt), tempfile.TemporaryDirectory(dir=self.root) as project:
                store = RunStore(Path(project))
                run = store.create(generic(stage(), stage("later", dependencies=("first",))), artifact_mapping={})
                insert_record(store, run, kind, name, attempt, iteration=iteration, **payload)
                before = files_in(store.database_path.parent)
                result = SequentialOrchestrator(store, self.adapter).advance(run.id)
                self.assertIs(result.status, AdvanceStatus.BLOCKED)
                self.assertEqual(files_in(store.database_path.parent), before)
        self.adapter.execute.assert_not_called()

    def test_rejects_overlapping_attempt_and_post_terminal_start(self):
        for terminal in (False, True):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory(dir=self.root) as project:
                store = RunStore(Path(project))
                run = store.create(generic(stage("first", "deterministic_gate"), stage("later", dependencies=("first",))),
                                   artifact_mapping={})
                with store.execution(run.id) as execution:
                    execution.start("first")
                    if terminal:
                        execution.finish(StageStatus.FAILED, {})
                insert_record(store, run, "attempt_started", "later", "next", inputs={}, links={},
                              starting_outputs={}, claim=None)
                self.assert_history_refused(store, run, "terminal outcome" if terminal else "overlapping attempt")

    def test_append_only_schema_and_foreign_producer_refusal(self):
        offline_workers(self)
        plan = generic(stage(outputs=("draft",)), stage("later", inputs=("draft",), dependencies=("first",)))
        run = self.store.create(plan, artifact_mapping=bindings(plan))
        (self.root / "records").mkdir()
        with self.store.execution(run.id) as execution:
            attempt = execution.start("first")
            finish_offline_agent(execution)
        with open_sqlite(self.store.database_path) as db:
            for statement in (
                "UPDATE history SET payload = '{}'", "DELETE FROM history", "DELETE FROM runs",
                "INSERT OR REPLACE INTO history SELECT * FROM history", "INSERT OR REPLACE INTO runs SELECT * FROM runs",
            ):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                    db.execute(statement)
        reloaded = self.store.inspect(run.id)
        self.assertEqual(reloaded.stages["first"].attempt_id, attempt)
        insert_record(self.store, run, "attempt_started", "later", "second", claim=None, starting_outputs={},
                      inputs=reloaded.stages["first"].evidence["artifacts"], links={"draft": 999})
        with self.assertRaisesRegex(RunStateError, "producer links"):
            self.store.inspect(run.id)


class LifecycleReplayTests(unittest.TestCase):
    run_id = "a" * 32

    def replay(self, planned, entries):
        from harness.lifecycle import _replay

        rows = (
            {"sequence": sequence, "kind": kind, "iteration": iteration, "stage_id": stage_id,
             "attempt_id": attempt_id, "payload": json.dumps(payload)}
            for sequence, (kind, iteration, stage_id, attempt_id, payload) in enumerate(entries, 1)
        )
        return _replay(self.run_id, Path("/project"), planned, {}, (), rows)

    def test_failure_category_alone_does_not_prove_retry_safety(self):
        from harness.lifecycle import _retry_token
        from harness.plan_authority import PlanAuthority, PlannedStage

        gate = PlannedStage("check", "deterministic_gate", None, (), (), (), False)
        policy = {"technical_per_stage_iteration": 1, "technical_per_run": 8}
        authority = PlanAuthority((gate,), (), "generic", (), None, {}, policy)
        start = {"inputs": {}, "links": {}, "starting_outputs": {}, "checkout": None, "destinations": {}, "claim": None,
                 "originals": {}, "reused_originals": {}}
        first = uuid4().hex
        failed = {"status": "failed", "evidence": {}, "resolution": None, "failure_kind": "technical"}
        history = [
            ("attempt_started", 0, "check", first, start),
            ("attempt_outcome", 0, "check", first, failed),
        ]
        state = self.replay(authority, history)
        request = {"operator": "operator", "request_key": "request", "instructions": "",
                   "token": _retry_token(state, gate, state.stages["check"], state.history_version)}
        with self.assertRaisesRegex(ValueError, "unsafe_effects"):
            self.replay(authority, [*history, ("retry_authorized", 0, "check", first, request)])

    def test_remediation_is_linear_and_approval_use_survives_a_superseded_attempt(self):
        from harness.effect_evidence import Fact, Phase, digest, intent, observation
        from harness.approval_evidence import receipt_content, review_id
        from harness.execution import ExecutionResult, ExecutionStatus, execution_evidence
        from harness.plan_authority import PlanAuthority, PlannedStage

        approval = PlannedStage("approved", "approval", None, (), (), (), False)
        writer = PlannedStage("writer", "agent", "fixture-writer", ("approved",), (), (), True)
        gate = PlannedStage("quality-gate", "deterministic_gate", None, ("writer",), (), (), False)
        policy = {"remediation_iterations": 2, "routes": {"writer": {"recheck": ["quality-gate"]}}}
        authority = PlanAuthority((approval, writer, gate), (), "sdlc", (), None, {}, policy)
        review = review_id(self.run_id, "approved", {})
        decision = {"operator": "fixture", "decision": "approve", "review_id": review,
                    "recorded_at": "2026-01-01T00:00:00+00:00"}
        approved = {"approval": decision, "inputs": {}, "artifacts": {}, "receipt_id": uuid4().hex, "originals": {}}
        pending = {**approved, "receipt": receipt_content(self.run_id, "approved", review, {}, "fixture")}
        start = {"inputs": {}, "links": {}, "starting_outputs": {}, "checkout": None, "destinations": {}, "claim": None,
                 "originals": {}, "reused_originals": {}}
        first, check, next_attempt = uuid4().hex, uuid4().hex, uuid4().hex
        success = {"status": "succeeded", "evidence": {
            "artifacts": {}, "execution": execution_evidence(ExecutionResult(ExecutionStatus.SUCCESS, 1)),
        }, "resolution": None, "failure_kind": None}
        checkpoint = {
            "version": GATE_PASS_VERSION, "run_id": self.run_id, "stage_id": "writer", "attempt_id": first, "iteration": 0,
            "operation": first, "outcome": "succeeded", "owner": "a" * 64,
            "handoff": {"capture": "b" * 64, "source_delta": {}},
            **success["evidence"],
            **{key: start[key] for key in ("inputs", "originals", "links", "checkout", "destinations", "reused_originals")},
        }
        completion = intent(self.run_id, "writer", 0, first, Phase.WORKER_COMPLETION)
        publication = intent(self.run_id, "writer", 0, first, Phase.PUBLICATION)
        failure = {"status": "failed", "evidence": {}, "resolution": None, "failure_kind": "product"}
        prefix = [
            ("approval_pending", 0, "approved", None, {"evidence": pending, "links": {}}),
            ("approval_decided", 0, "approved", None, {"evidence": approved, "links": {}}),
            ("attempt_started", 0, "writer", first, start),
            ("worker_dispatch", 0, "writer", first, {
                "operation": first, "worker": "a" * 64, "acquisition": "workspace",
                "workspace": {"inputs": "c" * 64, "unit": f"harness-worker-{first}.service", "intent": "d" * 64},
            }),
            ("phase_intent", 0, "writer", first, completion),
            ("effect_observation", 0, "writer", first,
             observation(completion, Fact.VERIFIED_COMPLETION, "a" * 64, digest(success["evidence"]["execution"]))),
            ("phase_intent", 0, "writer", first, publication),
            ("effect_observation", 0, "writer", first,
             observation(publication, Fact.PUBLICATION_SEALED, "runner-v1", digest(checkpoint))),
            ("artifact_publication", 0, "writer", first, checkpoint),
            ("attempt_outcome", 0, "writer", first, success),
            ("attempt_started", 0, "quality-gate", check, start),
            ("gate_negative", 0, "quality-gate", check, {"version": GATE_PASS_VERSION, "inputs": {}, "links": {}}),
            ("attempt_outcome", 0, "quality-gate", check, failure),
        ]
        for parent, child in ((1, 2), (0, 2), (0, True), (0, 0)):
            with self.subTest(parent=parent, child=child), self.assertRaisesRegex(ValueError, "iteration"):
                self.replay(authority, [*prefix, ("remediation_authorized", parent, "quality-gate", check,
                                                 {"target": "writer", "child": child})])
        child = ("remediation_authorized", 0, "quality-gate", check, {"target": "writer", "child": 1})
        state = self.replay(authority, [*prefix, child])
        self.assertEqual(state.iteration, 1)
        self.assertEqual(state.next_stage(), writer)
        self.assertEqual(state.approval_uses, ("approved",))
        self.assertEqual(state.stages["approved"].evidence["approval"], decision)
        replacement = ("approval_pending", 1, "approved", None, {"evidence": pending, "links": {}})
        with self.assertRaisesRegex(ValueError, "already used approval"):
            self.replay(authority, [*prefix, child, replacement])
        second = ("attempt_started", 1, "writer", next_attempt, {**start, "claim": len(prefix) + 1})
        state = self.replay(authority, [*prefix, child, second])
        self.assertEqual(state.holds, (next_attempt,))
        with self.assertRaisesRegex(ValueError, "foreign or future iteration"):
            self.replay(authority, [*prefix, child, child])
