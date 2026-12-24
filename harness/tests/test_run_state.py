import os
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from harness.artifacts import capture_files
from harness.execution import ExecutionResult, ExecutionStatus, execution_evidence
from harness.planning import Plan, build_plan
from harness.run_state import (
    SCHEMA_VERSION,
    InterruptedAttemptError,
    ProjectBusyError,
    RunStateError,
    RunStore,
    StageStatus,
)
from harness.workflow import Stage, load_workflow
from harness.tests.state_fixtures import bindings, init_git, insert_record, writer_ownership


_CHILD = """
import os
import sys
from pathlib import Path
from harness.run_state import RunStore, StageStatus
from harness.execution import ExecutionResult, ExecutionStatus, execution_evidence

with RunStore(Path(sys.argv[1])).execution(sys.argv[2]) as execution:
    attempt_id = execution.start("requirements")
    if sys.argv[3] == "crash":
        os._exit(0)
    print(attempt_id, flush=True)
    sys.stdin.readline()
    for name in ("proposal", "spec", "criteria"):
        (Path(sys.argv[1]) / "docs" / f"{name}.md").write_text("Produced " + name)
    execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(ExecutionResult(ExecutionStatus.SUCCESS, 1))})
    print("committed", flush=True)
    sys.stdin.readline()
"""


@unittest.skipUnless(os.name == "posix", "run state requires POSIX project locks")
class RunStateTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary, "project")
        self.root.mkdir()
        self.store = RunStore(self.root)
        self.plan = build_plan(load_workflow(), "opencode", {"ui-design"})

    def create(self, store=None):
        store = store or self.store
        project = store.project_root
        if not (project / ".git").is_dir():
            init_git(project)
        (project / "docs").mkdir(exist_ok=True)
        (project / "request.md").write_text("Request", encoding="utf-8")
        (project / "docs/proposal.md").write_text("Proposal", encoding="utf-8")
        (project / "docs/spec.md").write_text("Specification", encoding="utf-8")
        (project / "docs/criteria.md").write_text("Criteria", encoding="utf-8")
        return store.create(
            self.plan,
            artifact_mapping={
                **bindings(self.plan),
                "change-request": {"kind": "files", "paths": ["request.md"]},
                "proposal": {"kind": "files", "paths": ["docs/proposal.md"]},
                "specifications": {"kind": "files", "paths": ["docs/spec.md"]},
                "acceptance-criteria": {"kind": "files", "paths": ["docs/criteria.md"]},
            },
            change_refs=("openspec/changes/example",), ownership=writer_ownership(self.plan),
        )

    def test_schema_creation_and_reopen_preserve_run_snapshot(self):
        created = self.create()
        restored = RunStore(self.root).inspect(created.id)
        self.assertEqual(restored, created)
        self.assertEqual(restored.project_root, self.root.resolve())
        self.assertEqual(restored.change_refs, ("openspec/changes/example",))
        self.assertIn("backend-implementation", restored.skipped)
        frontend = next(stage for stage in restored.plan if stage.id == "frontend-implementation")
        self.assertIn("ux-ui-design", frontend.dependencies)
        self.assertIn("ui-specification", frontend.required_artifacts)
        self.assertIs(restored.stages["requirements"].status, StageStatus.PENDING)
        self.assertEqual(restored.artifact_mapping["proposal"]["paths"], ["docs/proposal.md"])
        with closing(sqlite3.connect(self.store.database_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertEqual(self.store.database_path.stat().st_mode & 0o777, 0o600)

    def test_rejects_database_copied_to_another_project(self):
        created = self.create()
        other = self.other_store()
        other.database_path.parent.mkdir(mode=0o700)
        (other.database_path.parent / "project.lock").touch(mode=0o600)
        shutil.copyfile(self.store.database_path, other.database_path)
        other.database_path.chmod(0o600)
        before = other.database_path.read_bytes()
        with self.assertRaisesRegex(RunStateError, "different or missing project root"):
            other.inspect(created.id)
        with self.assertRaises(RunStateError):
            self.create(other)
        self.assertEqual(other.database_path.read_bytes(), before)

    def test_reopening_missing_state_does_not_create_database(self):
        with self.assertRaisesRegex(RunStateError, "runs.sqlite3|.harness"):
            self.store.inspect("missing")
        self.assertFalse(self.store.database_path.parent.exists())

    def test_missing_database_with_recovery_files_blocks_initialization(self):
        self.store.database_path.parent.mkdir(mode=0o700)
        journal = self.store.database_path.with_name("runs.sqlite3-journal")
        journal.write_bytes(b"recovery evidence")
        with self.assertRaisesRegex(RunStateError, "recovery files"):
            self.create()
        self.assertFalse(self.store.database_path.exists())
        self.assertEqual(journal.read_bytes(), b"recovery evidence")

    def test_rejects_unsupported_versions_without_rewriting_state(self):
        run = self.create()
        for version in (0, SCHEMA_VERSION + 1):
            with self.subTest(version=version):
                with closing(sqlite3.connect(self.store.database_path)) as db:
                    db.execute(f"PRAGMA user_version = {version}")
                before = self.store.database_path.read_bytes()
                with self.assertRaisesRegex(RunStateError, rf"version {version}; expected {SCHEMA_VERSION}"):
                    self.store.inspect(run.id)
                with self.assertRaises(RunStateError):
                    self.create()
                self.assertEqual(self.store.database_path.read_bytes(), before)

    def test_corrupt_database_and_corrupt_records_block_mutations(self):
        run = self.create()
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute("INSERT INTO history VALUES (?, 1, 'attempt_outcome', 0, 'foreign', 'missing', '{}')", (run.id,))
        for data in (self.store.database_path.read_bytes(), b"not a database"):
            with self.subTest(sqlite_header=data.startswith(b"SQLite")):
                self.store.database_path.write_bytes(data)
                with self.assertRaisesRegex(RunStateError, "runs.sqlite3"):
                    self.store.inspect(run.id)
                with self.assertRaises(RunStateError):
                    self.create()
                with self.assertRaises(RunStateError):
                    with self.store.execution(run.id):
                        self.fail("invalid state reached execution")
                self.assertEqual(self.store.database_path.read_bytes(), data)

    def test_schema_version_alone_does_not_make_database_valid(self):
        run = self.create()
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute("DROP TABLE history")
        before = self.store.database_path.read_bytes()
        with self.assertRaisesRegex(RunStateError, "invalid run state schema"):
            self.store.inspect(run.id)
        self.assertEqual(self.store.database_path.read_bytes(), before)

    def test_store_rejects_early_starts_and_approval_after_terminal_outcome(self):
        run = self.create()
        with self.store.execution(run.id) as execution:
            with self.assertRaisesRegex(RunStateError, "next in run"):
                execution.start("architecture")
            with self.assertRaisesRegex(RunStateError, "next in run"):
                execution.record_approval("requirements-approval", approved=True, operator="reviewer",
                                          review_id="test")
        self.assertEqual(self.store.inspect(run.id), run)
        with self.store.execution(run.id) as execution:
            execution.start("requirements")
            execution.finish(StageStatus.TIMED_OUT, {})
        restarted = RunStore(self.root)
        terminal = restarted.inspect(run.id)
        self.assertEqual(terminal.stages["requirements"].status, StageStatus.TIMED_OUT)
        with self.assertRaises(InterruptedAttemptError), restarted.execution(run.id):
            self.fail("unknown effects authorized another stage")
        self.assertEqual(restarted.inspect(run.id), terminal)

    def test_conflicting_adapter_outcomes_are_rejected_by_finish_and_reopen(self):
        first = Stage("first", "agent", "fixture-author", (), (), {}, (), (), False)
        later = Stage("later", "agent", "fixture-author", (), ("first",), {}, (), (), False)
        run = self.store.create(Plan(((first,), (later,)), ()), artifact_mapping={})
        conflicts = (
            (StageStatus.SUCCEEDED, ExecutionStatus.TIMEOUT),
            (StageStatus.SUCCEEDED, ExecutionStatus.EXECUTION_FAILURE),
            (StageStatus.SUCCEEDED, ExecutionStatus.INVALID_RESPONSE),
            (StageStatus.TIMED_OUT, ExecutionStatus.EXECUTION_FAILURE),
            (StageStatus.FAILED, ExecutionStatus.SUCCESS),
        )
        with self.store.execution(run.id) as execution:
            execution.start("first")
            for final_status, adapter_status in conflicts:
                with self.subTest(boundary="finish", status=final_status, adapter=adapter_status):
                    with self.assertRaisesRegex(RunStateError, "conflicts with"):
                        execution.finish(final_status, {"execution": asdict(ExecutionResult(adapter_status, 1))})
                    self.assertIs(self.store.inspect(run.id).stages["first"].status, StageStatus.IN_PROGRESS)

        for final_status, adapter_status in conflicts:
            with self.subTest(boundary="reopen", status=final_status, adapter=adapter_status):
                root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                store = RunStore(root)
                injected = store.create(Plan(((first,), (later,)), ()), artifact_mapping={})
                with store.execution(injected.id) as execution:
                    attempt = execution.start("first")
                evidence = {"execution": asdict(ExecutionResult(adapter_status, 1))}
                if final_status is StageStatus.SUCCEEDED:
                    evidence["artifacts"] = {}
                insert_record(store, injected, "attempt_outcome", "first", attempt, status=final_status,
                              evidence=evidence, resolution=None, failure_kind="terminal")
                before = store.database_path.read_bytes()
                with self.assertRaisesRegex(RunStateError, "conflicts with"):
                    store.inspect(injected.id)
                self.assertEqual(store.database_path.read_bytes(), before)

    def other_store(self):
        root = self.root.with_name("other-project")
        root.mkdir()
        return RunStore(root)

    @contextmanager
    def child(self, run_id, mode):
        process = subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(self.root), run_id, mode],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def receive(self, process):
        ready, _, _ = select.select([process.stdout], [], [], 5)
        self.assertTrue(ready, "child did not report its state")
        line = process.stdout.readline().strip()
        self.assertTrue(line, "child stopped without reporting its state")
        return line

    def test_project_lock_spans_external_work_and_commit_across_runs(self):
        first, second = self.create(), self.create()
        alias = self.root.with_name("alias")
        alias.symlink_to(self.root, target_is_directory=True)
        alias_store = RunStore(alias)
        other = self.other_store()
        isolated = self.create(other)
        with self.child(first.id, "hold") as process:
            attempt_id = self.receive(process)
            self.assertTrue(attempt_id)
            with self.assertRaises(ProjectBusyError):
                self.store.inspect(first.id)
            with self.assertRaisesRegex(ProjectBusyError, "Project is busy"):
                with alias_store.execution(second.id):
                    self.fail("second run acquired the same project lock")
            with other.execution(isolated.id) as execution:
                execution.start("requirements")
                for name in ("proposal", "spec", "criteria"):
                    (other.project_root / "docs" / f"{name}.md").write_text("Isolated run " + name)
                execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(ExecutionResult(ExecutionStatus.SUCCESS, 1))})
            process.stdin.write("\n")
            process.stdin.flush()
            self.assertEqual(self.receive(process), "committed")
            with self.assertRaises(ProjectBusyError):
                self.store.inspect(first.id)
            with self.assertRaises(ProjectBusyError):
                self.create(alias_store)
            process.stdin.write("\n")
            process.stdin.flush()
            self.assertEqual(process.wait(timeout=5), 0)
        with alias_store.execution(second.id) as execution:
            execution.start("requirements")
            for name in ("proposal", "spec", "criteria"):
                (self.root / "docs" / f"{name}.md").write_text("Second run " + name)
            execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(ExecutionResult(ExecutionStatus.SUCCESS, 1))})

    def test_crash_releases_lock_but_unverified_resolution_cannot_clear_hold(self):
        first, second = self.create(), self.create()
        with self.child(first.id, "crash") as process:
            self.assertEqual(process.wait(timeout=5), 0)
        stage = self.store.inspect(first.id).stages["requirements"]
        self.assertIs(stage.status, StageStatus.IN_PROGRESS)
        for run in (first, second):
            with self.assertRaisesRegex(InterruptedAttemptError, stage.attempt_id):
                with self.store.execution(run.id):
                    self.fail("unresolved attempt did not block the project")
        with self.assertRaisesRegex(RunStateError, "confirm"):
            self.store.resolve_interrupted(
                first.id, "requirements", attempt_id=stage.attempt_id, operator="reviewer",
                prior_work_stopped=False, evidence={"proposal": "proposal.md"},
            )
        with self.assertRaisesRegex(RunStateError, "No matching"):
            self.store.resolve_interrupted(
                first.id, "requirements", attempt_id="wrong", operator="reviewer",
                prior_work_stopped=True, evidence={"proposal": "proposal.md"},
            )
        for name in ("proposal", "spec", "criteria"):
            (self.root / "docs" / f"{name}.md").write_text("Recovered " + name)
        artifacts = {
            name: asdict(capture_files(self.root, name, (self.root / first.artifact_mapping[name]["paths"][0],)))
            for name in first.plan[0].outputs
        }
        with self.assertRaisesRegex(RunStateError, "effect evidence"):
            self.store.resolve_interrupted(
                first.id, "requirements", attempt_id=stage.attempt_id, operator="reviewer",
                prior_work_stopped=True, evidence={"artifacts": artifacts},
            )
        with self.assertRaises(InterruptedAttemptError), self.store.execution(second.id):
            self.fail("unverified completion cleared the project hold")

    def test_operator_can_stop_an_interrupted_run(self):
        run = self.create()
        with self.store.execution(run.id) as execution:
            attempt_id = execution.start("requirements")
        resolved = self.store.resolve_interrupted(
            run.id, "requirements", attempt_id=attempt_id, operator="reviewer",
            prior_work_stopped=True, stop_run=True,
        )
        self.assertTrue(resolved.stopped)
        self.assertIs(resolved.stages["requirements"].status, StageStatus.STOPPED)
        with self.assertRaisesRegex(InterruptedAttemptError, "unresolved effects"):
            with self.store.execution(run.id):
                self.fail("stopped run could execute")

    def test_failed_attempt_persists_and_cannot_be_restarted(self):
        run = self.create()
        with self.store.execution(run.id) as execution:
            execution.start("requirements")
            execution.finish(StageStatus.FAILED, {"diagnostics": "failed"})
            with self.assertRaisesRegex(RunStateError, "already started"):
                execution.start("planning")
        stage = self.store.inspect(run.id).stages["requirements"]
        self.assertIs(stage.status, StageStatus.FAILED)
        self.assertEqual(stage.evidence["diagnostics"], "failed")
        with self.assertRaises(InterruptedAttemptError), self.store.execution(run.id):
            self.fail("failed attempt cleared unknown effects")
