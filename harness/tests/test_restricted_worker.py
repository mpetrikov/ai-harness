"""Exercise the real offline launcher using only disposable WSL fixtures."""

import concurrent.futures
import dataclasses
import hashlib
import json
import multiprocessing
import os
import platform
import select
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from harness.artifacts import ArtifactError, GitRevisions
from harness.attempt_artifacts import attempt_directory
from harness.checks import SDLC_CHECKS
from harness.effect_evidence import Phase
from harness.execution import ExecutionRequest, ExecutionResult, ExecutionStatus, execution_evidence
from harness.opencode import OpenCodeAdapter
from harness.orchestration import AdvanceStatus, SequentialOrchestrator, decide_approval
from harness.planning import build_plan
from harness.restricted_worker import (
    BWRAP, HOST_PINS, KERNEL, PYTHON, SYSTEMD_RUN, ContainmentUnknown, OfflineProfile, RestrictedWorker, RuntimeFile,
    WorkerCancelled, WorkerError, WorkerLimits, opencode_offline_profile, trusted_input_identity,
)
from harness.worker_supervisor import WORKER_ENV, cgroup_empty, unit_cgroup, verify_cgroup
from harness.run_state import RunStateError, RunStore, StageStatus
from harness.stage_evidence import verify_saved_production
from harness.workflow import load_workflow

from .state_fixtures import bindings, git, init_git, offline_workers, replace_record, writer_ownership
from .test_orchestration import files, plan, stage


LIMITS = WorkerLimits(2 * 1024 * 1024, 64, 32 * 1024, 14, 96 * 1024 * 1024, 50)
PROBE = Path(__file__).with_name("fixtures") / "restricted_worker_probe.py"
OPEN = Path.home() / ".nvm/versions/node/v24.24.0/lib/node_modules/opencode-ai/bin/opencode.exe"


def _pin(source, destination):
    path = source.resolve(strict=True)
    with path.open("rb") as stream:
        return RuntimeFile(path, destination, hashlib.file_digest(stream, "sha256").hexdigest())


def python_fixture_libraries(runtime):
    lib = Path("/usr/lib/x86_64-linux-gnu")
    stdlib = Path("/usr/lib/python3.12")
    archive = runtime / "python312.zip"
    # Include pure Python and the native extensions used by the isolation probes.
    with zipfile.ZipFile(archive, "w") as package:
        for path in sorted(stdlib.rglob("*.py")):
            package.write(path, path.relative_to(stdlib))
    libraries = tuple(_pin(lib / name, str(lib / name)) for name in ("libffi.so.8", "libz.so.1", "libexpat.so.1"))
    extensions = tuple(next((stdlib / "lib-dynload").glob(f"{name}.*.so")) for name in ("_ctypes", "mmap"))
    prefix_marker = stdlib / "os.py"
    return (*libraries, *(_pin(path, str(path)) for path in extensions), _pin(archive, "/usr/lib/python312.zip"),
            _pin(prefix_marker, str(prefix_marker)))


def _wait(observe, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := observe():
            return result
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for the disposable worker observation")


def _checked_staging(scope: Path, allocated: Path, candidate: Path) -> Path:
    if (candidate != allocated or allocated.parent != scope or not allocated.is_dir()
            or allocated.resolve(strict=True) != allocated):
        raise ValueError("Expected the staging directory allocated to this test")
    return allocated


class StagingCleanupTests(unittest.TestCase):
    def test_only_the_allocated_directory_can_be_used_for_worker_cleanup(self):
        scope = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        allocated = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scope)))
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        sibling = scope / "sibling"
        sibling.mkdir()
        sentinel = other / "keep"
        sentinel.write_bytes(b"disposable")
        self.assertEqual(_checked_staging(scope, allocated, allocated), allocated)
        for candidate in (Path("/"), Path("/tmp"), scope, other, sibling, allocated / "child",
                          allocated / ".." / allocated.name):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                _checked_staging(scope, allocated, candidate)
        self.assertEqual(sentinel.read_bytes(), b"disposable")

    @unittest.skipUnless(os.name == "posix", "requires directory symlinks")
    def test_rejects_symlink_replacing_allocated_directory(self):
        scope = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        allocated = scope / "staging"
        allocated.mkdir()
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        sentinel = other / "keep"
        sentinel.write_bytes(b"disposable")
        allocated.rename(scope / "original-staging")
        allocated.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            _checked_staging(scope, allocated, allocated)
        self.assertEqual(sentinel.read_bytes(), b"disposable")


@unittest.skipUnless(platform.system() == "Linux" and platform.release() == KERNEL and BWRAP.is_file(),
                     "requires the qualified Bubblewrap WSL2 runtime")
class RestrictedWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir="/tmp")))
        libraries = opencode_offline_profile(OPEN).dependencies + python_fixture_libraries(runtime)
        cls.profile = OfflineProfile(
            RuntimeFile(PYTHON, "/bin/worker", HOST_PINS[PYTHON]),
            libraries,
            LIMITS,
        )

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.project = self.root / "project"
        self.project.mkdir()
        self.inputs = {"original": b"original", "probe.py": PROBE.read_bytes()}

    def _worker(self, *, profile=None, expected_profile=None, expected_inputs=None, cancelled=None,
                handoff=None, inputs=None):
        profile = self.profile if profile is None else profile
        inputs = self.inputs if inputs is None else inputs
        return RestrictedWorker(
            profile, expected_profile=profile.identity if expected_profile is None else expected_profile,
            cwd=self.project, inputs=inputs,
            expected_inputs=trusted_input_identity(inputs) if expected_inputs is None else expected_inputs,
            cancelled=cancelled, handoff=handoff,
        )

    def _run(self, worker, *args, timeout=12, data=None):
        return worker([str(PYTHON), "-I", "-B", "-S", "/inputs/probe.py", *args], cwd=self.project,
                      env={"HOME": str(self.root), "AMBIENT_FIXTURE": "synthetic"}, timeout=timeout, input=data)

    def _checked(self, *args, data=None):
        result = self._run(self._worker(), *args, data=data)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout

    def _observe_unit(self, worker, *, directory=None):
        units = []
        command = worker._service_command

        def observe(root, unit, deadline):
            if directory is not None:
                directory.append(root)
            units.append(unit_cgroup(unit))
            return command(root, unit, deadline)

        self.enterContext(patch.object(worker, "_service_command", side_effect=observe))
        return units

    def _members(self, units, token, count):
        def find():
            for cgroup in units:
                try:
                    pids = (cgroup / "cgroup.procs").read_text().splitlines()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                members = []
                for pid in pids:
                    try:
                        argv = (Path("/proc") / pid / "cmdline").read_bytes().split(b"\0")
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    if argv[0] == b"/bin/worker" and token.encode() in argv:
                        members.append(int(pid))
                if len(members) == count:
                    return cgroup, members
            return None

        return _wait(find)

    def _pidfds(self, stack, members):
        handles = [os.pidfd_open(pid) for pid in members]
        for handle in handles:
            stack.callback(os.close, handle)
        return handles

    def _exited(self, cgroup, handles):
        for handle in handles:
            self.assertEqual(select.select([handle], [], [], 3)[0], [handle], "disposable PID survived")
        _wait(lambda: cgroup_empty(cgroup))

    def test_profile_runtime_and_input_mismatch_refuse_before_start(self):
        wrong_binary = dataclasses.replace(self.profile, program=dataclasses.replace(self.profile.program, sha256="0" * 64))
        for worker, message in (
            (self._worker(expected_profile="0" * 64), "profile identity mismatch"),
            (self._worker(expected_inputs="0" * 64), "input identity mismatch"),
            (self._worker(profile=wrong_binary), "Runtime identity mismatch"),
        ):
            with self.subTest(message=message), patch.object(worker, "_service_command") as start:
                with self.assertRaisesRegex(WorkerError, message):
                    self._run(worker, "stdin")
                start.assert_not_called()

    def test_refuses_unverified_containment(self):
        worker = self._worker()
        command = worker._service_command
        units = []

        def changed(root, unit, deadline):
            units.append(unit_cgroup(unit))
            return [arg.replace("TasksMax=14", "TasksMax=15") for arg in command(root, unit, deadline)]

        with patch.object(worker, "_service_command", side_effect=changed):
            with self.assertRaisesRegex(WorkerError, "constraint mismatch: pids.max"):
                self._run(worker, "detached", "success", uuid.uuid4().hex)
        self.assertEqual(len(units), 1)
        self.assertTrue(cgroup_empty(units[0]))

    def test_unknown_process_state_blocks_capture_and_a_later_invocation(self):
        worker = self._worker()
        units = self._observe_unit(worker)
        with (patch("harness.worker_supervisor.cgroup_empty", return_value=False),
              patch.object(worker, "_result") as capture):
            with self.assertRaisesRegex(ContainmentUnknown, "cgroup is empty"):
                self._run(worker, "stdin", data=b"disposable\nprompt")
            capture.assert_not_called()
        with self.assertRaisesRegex(ContainmentUnknown, "previous invocation"):
            self._run(worker, "stdin")
        self.assertEqual(len(units), 1)
        self.assertTrue(cgroup_empty(units[0]))

    def _import_run(self, *, existing_project=False):
        if not existing_project:
            self.project = self.root / uuid.uuid4().hex
            self.project.mkdir()
        (self.project / "records").mkdir(exist_ok=True)
        (self.project / "records/input").write_bytes(b"original input")
        store = RunStore(self.project)
        run = store.create(plan(stage("author", inputs=("original",), outputs=("report", "findings"))),
                           artifact_mapping={"original": files("records/input"), "report": files("report"),
                                             "findings": files("findings")})
        return store, run.id

    def _begin_import(self, execution, mode, *, pause=None):
        attempt = execution.start("author")
        profile = self.profile.identity
        handoff, inputs = execution._prepare_workspace_handoff(profile, self.inputs)
        worker = self._worker(handoff=handoff, inputs=inputs)

        def execute(_):
            if pause:
                pause(worker)
            result = self._run(worker, "handoff", mode, data=b"disposable\nprompt")
            self.assertEqual(result.returncode, 0, result.stderr)
            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

        adapter = Mock()
        adapter.execute.side_effect = execute
        result = execution._dispatch_agent(adapter, ExecutionRequest("fixture", "fixture", self.project, 12))
        return worker, handoff, execution_evidence(result), attempt

    def _offline_import_proof(self):
        profile = self.profile.identity
        self.enterContext(patch("harness.attempt_artifacts.admitted_worker_identity", return_value=profile))
        self.enterContext(patch("harness.attempt_artifacts.verified_worker_effects",
                                side_effect=lambda worker, *_: worker == profile))

    def test_real_workspace_group_publishes_and_recovers_only_from_the_existing_seal(self):
        self._offline_import_proof()
        for outcome_crash in (False, True):
            with self.subTest(outcome_crash=outcome_crash):
                store, run = self._import_run()
                with store.execution(run) as execution:
                    worker, handoff, observed, attempt = self._begin_import(execution, "complete")
                    execution._seal_agent(worker)
                    with self.assertRaisesRegex(ArtifactError, "attributable"):
                        execution._seal_agent(worker)
                    if not outcome_crash:
                        execution.finish(StageStatus.SUCCEEDED, {"execution": observed})
                record = store.inspect(run).stages["author"]
                self.assertEqual(record.evidence["dispatch"]["worker"], handoff.profile)
                self.assertEqual(record.evidence["dispatch"]["workspace"], handoff.dispatch_identity())
                if outcome_crash:
                    self.assertNotIn("artifacts", record.evidence)
                    artifact = handoff.directory / "blob-0"
                    prior = artifact.read_bytes()
                    artifact.chmod(0o600)
                    artifact.write_bytes(b"substituted")
                    with self.assertRaises(RunStateError):
                        store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                                  prior_work_stopped=True)
                    artifact.write_bytes(prior)
                    store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                              prior_work_stopped=True)
                record = store.inspect(run).stages["author"]
                self.assertIs(record.status, StageStatus.SUCCEEDED)
                for name in ("report", "findings"):
                    self.assertEqual((self.project / record.evidence["destinations"][name][0]).read_bytes(), name.encode())
                    self.assertFalse((self.project / name).exists())

    def test_late_tracked_handoff_paths_remain_absent(self):
        self._offline_import_proof()
        self._late_tracked_handoff_paths(nested=False)
        init_git(self.root)
        self._late_tracked_handoff_paths(nested=True)

    def _late_tracked_handoff_paths(self, *, nested):
        for leaf in ("intent.json", "blob-0", "capture.json"):
            with self.subTest(leaf=leaf, nested=nested):
                store, run = self._import_run()
                checkout = self.root if nested else self.project
                if not nested:
                    init_git(checkout)
                blob = git(checkout, "rev-parse", "HEAD:.gitignore")
                with store.execution(run) as execution:
                    def pause(worker):
                        relative = attempt_directory(run, execution._attempt_id) / "workspace-handoff" / leaf
                        indexed = (self.project / relative).relative_to(checkout).as_posix()

                        def track():
                            self.assertFalse((self.project / relative).exists())
                            git(checkout, "update-index", "--add", "--cacheinfo", "100644", blob, indexed)
                            self.assertEqual(git(checkout, "ls-files", "--", indexed), indexed)

                        if leaf == "intent.json":
                            track()
                        else:
                            supervise = worker._supervise

                            def collide_before_launch(*args):
                                track()
                                return supervise(*args)

                            self.enterContext(patch.object(worker, "_supervise", side_effect=collide_before_launch))

                    error = ((ArtifactError, "overlaps a tracked path") if leaf == "intent.json"
                             else (WorkerError, "retained workspace capture is incomplete"))
                    with self.assertRaisesRegex(*error):
                        self._begin_import(execution, "complete", pause=pause)
                    handoff = execution._workspace
                    self.assertFalse((handoff.directory / leaf).exists())
                    self.assertFalse((handoff.directory / "capture.json").exists())
                    if leaf != "intent.json":
                        self.assertEqual((handoff.directory / "intent.json").read_bytes(), handoff.intent_bytes())
                saved = RunStore(self.project).inspect(run)
                self.assertEqual(saved.holds, (handoff.attempt,))
                self.assertEqual(saved.producer_records, {})
                with self.assertRaises(RunStateError):
                    store.resolve_interrupted(run, "author", attempt_id=handoff.attempt, operator="fixture",
                                              prior_work_stopped=True)
                indexed = (handoff.directory / leaf).relative_to(checkout).as_posix()
                git(checkout, "update-index", "--force-remove", "--", indexed)

    def test_parent_index_conflict_after_seal_blocks_finish_recovery_and_reuse(self):
        init_git(self.root)
        self._offline_import_proof()
        store, run = self._import_run(existing_project=True)
        with store.execution(run) as execution:
            worker, handoff, observed, attempt = self._begin_import(execution, "complete")
            execution._seal_agent(worker)
            captured = {path: path.read_bytes() for path in handoff.directory.iterdir()}
            indexed = (handoff.directory / "blob-0").relative_to(self.root).as_posix()
            blob = git(self.root, "rev-parse", "HEAD:.gitignore")

            def track_capture():
                git(self.root, "update-index", "--add", "--cacheinfo", "100644", blob, indexed)

            track_capture()
            with self.assertRaisesRegex(ArtifactError, "overlaps a tracked path"):
                execution.finish(StageStatus.SUCCEEDED, {"execution": observed})

        def recover():
            return RunStore(self.project).resolve_interrupted(
                run, "author", attempt_id=attempt, operator="fixture", prior_work_stopped=True,
            )

        with self.assertRaisesRegex(RunStateError, "overlaps a tracked path"):
            recover()
        held = RunStore(self.project).inspect(run)
        self.assertFalse(held.complete)
        self.assertEqual(held.holds, (attempt,))
        self.assertEqual(held.producer_records, {})
        self.assertEqual({path: path.read_bytes() for path in captured}, captured)

        git(self.root, "update-index", "--force-remove", "--", indexed)
        self.assertTrue(recover().complete)
        track_capture()
        saved = RunStore(self.project)
        historical = saved.inspect(run)
        self.assertTrue(historical.complete)
        with self.assertRaisesRegex(ArtifactError, "overlaps a tracked path"):
            verify_saved_production(historical, historical.plan[0])
        original = saved.read_attempt_original(run, attempt, purpose="output", artifact="report", path="report")
        self.assertEqual(original.content, b"report")
        self.assertEqual({path: path.read_bytes() for path in captured}, captured)

    def test_holder_does_not_recreate_a_removed_quarantine(self):
        self._offline_import_proof()
        store, run = self._import_run()
        with store.execution(run) as execution:
            def pause(worker):
                supervise = worker._supervise

                def move_before_launch(*args):
                    # The parent owns both paths inside the disposable attempt.
                    directory = execution._workspace.directory
                    directory.rename(directory.with_name("retained-fixture"))
                    return supervise(*args)

                self.enterContext(patch.object(worker, "_supervise", side_effect=move_before_launch))

            with self.assertRaisesRegex(WorkerError, "retained workspace capture is incomplete"):
                self._begin_import(execution, "complete", pause=pause)
            handoff = execution._workspace
            self.assertFalse(handoff.directory.exists())
            self.assertEqual((handoff.directory.with_name("retained-fixture") / "intent.json").read_bytes(),
                             handoff.intent_bytes())
        saved = store.inspect(run)
        self.assertEqual(saved.holds, (handoff.attempt,))
        self.assertEqual(saved.producer_records, {})

    def test_workspace_seal_cannot_drop_dispatch_required_handoff(self):
        self._offline_import_proof()
        store, run = self._import_run()
        with store.execution(run) as execution:
            worker, handoff, _, attempt = self._begin_import(execution, "complete")
            execution._seal_agent(worker)
        blob = handoff.directory / "blob-0"
        content = blob.read_bytes()
        blob.chmod(0o600)
        blob.write_bytes(bytes([content[0] ^ 1]) + content[1:])
        with self.assertRaisesRegex(RunStateError, "Workspace capture differs"):
            store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture", prior_work_stopped=True)
        replace_record(store, run, "author", "artifact_publication",
                       lambda record: {key: value for key, value in record.items() if key != "handoff"})
        with self.assertRaisesRegex(RunStateError, "required output acquisition"):
            RunStore(self.project).inspect(run)
        with self.assertRaisesRegex(RunStateError, "required output acquisition"):
            store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture", prior_work_stopped=True)

    def test_workspace_intent_unit_is_bound_on_seal_finish_recovery_and_reload(self):
        self._offline_import_proof()
        store, run = self._import_run()
        with store.execution(run) as execution:
            worker, handoff, observed, attempt = self._begin_import(execution, "complete")
            intent = handoff.directory / "intent.json"
            original = intent.read_bytes()
            other_unit = f"harness-worker-{uuid.uuid4().hex}.service"
            replacement = original.replace(handoff.unit.encode(), other_unit.encode())
            self.assertTrue(cgroup_empty(unit_cgroup(other_unit)))
            intent.chmod(0o600)
            intent.write_bytes(replacement)
            with self.assertRaisesRegex(ArtifactError, "handoff identity"):
                execution._seal_agent(worker)
            intent.write_bytes(original)
            execution._seal_agent(worker)
            intent.write_bytes(replacement)
            with self.assertRaisesRegex(ArtifactError, "handoff identity"):
                execution.finish(StageStatus.SUCCEEDED, {"execution": observed})
        held = store.inspect(run)
        self.assertEqual(held.holds, (attempt,))
        self.assertEqual(held.producer_records, {})
        with self.assertRaisesRegex(RunStateError, "handoff identity"):
            store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture", prior_work_stopped=True)
        intent.write_bytes(original)
        self.assertTrue(store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                                  prior_work_stopped=True).complete)
        self.assertTrue(RunStore(self.project).inspect(run).complete)
        intent.write_bytes(replacement)
        with self.assertRaisesRegex(RunStateError, "handoff identity"):
            RunStore(self.project).inspect(run)

    def test_partial_extra_link_alias_special_mode_and_sparse_outputs_do_not_publish(self):
        self._offline_import_proof()
        for mode in ("partial", "extra", "case", "link", "hardlink", "fifo", "mode", "sparse"):
            with self.subTest(mode=mode):
                store, run = self._import_run()
                with store.execution(run) as execution:
                    worker, handoff, _, _ = self._begin_import(execution, mode)
                    with self.assertRaises(ArtifactError):
                        execution._seal_agent(worker)
                record = store.inspect(run).stages["author"]
                self.assertNotIn("artifact_publication", record.evidence)
                self.assertTrue((handoff.directory / "capture.json").exists())
                self.assertTrue(all(not (self.project / paths[0]).exists()
                                    for paths in record.evidence["destinations"].values()))

    def test_import_interruption_and_orphaned_capture_cannot_recover_without_seal(self):
        from harness.trusted_import import publish_new_file

        self._offline_import_proof()
        for point in ("after-capture", "during-import", "before-seal", "foreign-attempt", "foreign-profile",
                      "changed-capture", "changed-input"):
            with self.subTest(point=point):
                store, run = self._import_run()
                with store.execution(run) as execution:
                    worker, handoff, _, attempt = self._begin_import(execution, "complete")
                    if point in {"foreign-attempt", "foreign-profile"}:
                        field = "attempt" if point == "foreign-attempt" else "profile"
                        replaced = dataclasses.replace(handoff, **{field: "0" * len(getattr(handoff, field))})
                        completion = dataclasses.replace(worker.completed_handoff, handoff=replaced)
                        with (patch.object(worker, "_completed_handoff", completion),
                              self.assertRaisesRegex(ArtifactError, "runner-owned")):
                            execution._seal_agent(worker)
                    elif point == "during-import":
                        written = []

                        def interrupt(root, relative, content):
                            if written:
                                raise RuntimeError("Interrupted partway through import")
                            publish_new_file(root, relative, content)
                            written.append(root / relative)
                        with patch("harness.trusted_import.publish_new_file", side_effect=interrupt):
                            with self.assertRaisesRegex(RuntimeError, "partway"):
                                execution._seal_agent(worker)
                        self.assertTrue(written[0].is_file())
                        with self.assertRaisesRegex(ArtifactError, "fresh"):
                            execution._seal_agent(worker)
                    elif point == "before-seal":
                        with patch.object(execution, "_write_checkpoint", side_effect=RuntimeError("Lost seal")):
                            with self.assertRaisesRegex(RuntimeError, "Lost seal"):
                                execution._seal_agent(worker)
                    elif point == "changed-capture":
                        record = handoff.directory / "capture.json"
                        record.chmod(0o600)
                        record.write_bytes(record.read_bytes() + b"\n")
                        with self.assertRaisesRegex(ArtifactError, "changed after"):
                            execution._seal_agent(worker)
                    elif point == "changed-input":
                        (self.project / "records/input").write_text("different")
                        with self.assertRaisesRegex(ArtifactError, "changed after the attempt started"):
                            execution._seal_agent(worker)
                self.assertTrue((handoff.directory / "capture.json").is_file())
                self.assertNotIn("artifact_publication", store.inspect(run).stages["author"].evidence)
                with self.assertRaises(RunStateError):
                    store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                              prior_work_stopped=True)

    def test_unknown_worker_termination_leaves_the_attempt_unsealed(self):
        self._offline_import_proof()
        store, run = self._import_run()
        with store.execution(run) as execution:
            attempt = execution.start("author")
            handoff, inputs = execution._prepare_workspace_handoff(self.profile.identity, self.inputs)
            worker = self._worker(handoff=handoff, inputs=inputs)
            adapter = Mock()
            adapter.execute.side_effect = lambda _: self._run(
                worker, "handoff", "complete", data=b"disposable\nprompt")
            with patch("harness.worker_supervisor.cgroup_empty", return_value=False):
                with self.assertRaises(ContainmentUnknown):
                    execution._dispatch_agent(adapter, ExecutionRequest("fixture", "fixture", self.project, 12))
            self.assertIsNone(worker.completed_handoff)
            pending = store.inspect(run).stages["author"].evidence["phases"][Phase.WORKER_COMPLETION]
            self.assertNotIn("observation", pending)
            with self.assertRaises(ArtifactError):
                execution._seal_agent(worker)
        self.assertTrue((handoff.directory / "intent.json").is_file())
        self.assertNotIn("artifact_publication", store.inspect(run).stages["author"].evidence)
        with self.assertRaises(RunStateError):
            store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture", prior_work_stopped=True)

    def test_runner_or_supervisor_sigkill_before_capture_preserves_quarantined_bytes(self):
        self._offline_import_proof()
        context = multiprocessing.get_context("fork")
        for victim in ("runner before launch", "runner", "supervisor"):
            with self.subTest(victim=victim), ExitStack() as stack:
                store, run = self._import_run()
                reader, writer = context.Pipe(duplex=False)
                stack.callback(reader.close)
                stack.callback(writer.close)
                token = uuid.uuid4().hex

                def dispatch():
                    reader.close()
                    with store.execution(run) as execution:
                        attempt = execution.start("author")
                        handoff, inputs = execution._prepare_workspace_handoff(self.profile.identity, self.inputs)
                        worker = self._worker(handoff=handoff, inputs=inputs)
                        writer.send((attempt, str(handoff.directory)))
                        adapter = Mock()
                        adapter.execute.side_effect = lambda _: self._run(
                            worker, "handoff", "wait", token, timeout=25, data=b"disposable\nprompt")

                        def wait_before_launch(cgroup, limits):
                            verify_cgroup(cgroup, limits)
                            writer.send("mount retained before authorisation")
                            signal.pause()

                        try:
                            with ExitStack() as child_stack:
                                if victim == "runner before launch":
                                    child_stack.enter_context(patch("harness.worker_supervisor.verify_cgroup",
                                                                    side_effect=wait_before_launch))
                                execution._dispatch_agent(adapter, ExecutionRequest("fixture", "fixture", self.project, 25))
                        except WorkerError:
                            pass

                runner = context.Process(target=dispatch)
                runner.start()
                writer.close()
                try:
                    self.assertTrue(reader.poll(6))
                    attempt, raw = reader.recv()
                    quarantine = Path(raw)
                    intent = quarantine / "intent.json"
                    _wait(lambda: intent.exists() and intent.stat().st_size)
                    cgroup = unit_cgroup(json.loads(intent.read_bytes())["unit"])
                    if victim == "runner before launch":
                        self.assertTrue(reader.poll(6))
                        self.assertEqual(reader.recv(), "mount retained before authorisation")
                        [pid] = map(int, (cgroup / "cgroup.procs").read_text().splitlines())
                    else:
                        _, [pid] = self._members([cgroup], token, 1)
                        _wait(lambda: "nanosleep" in (Path("/proc") / str(pid) / "wchan").read_text())
                    handles = self._pidfds(stack, [pid])
                    self.assertFalse((quarantine / "capture.json").exists())
                    if victim != "supervisor":
                        runner.kill()
                    else:
                        supervisor = next(int(raw) for raw in (cgroup / "cgroup.procs").read_text().splitlines()
                                          if b"/supervisor.py" in (Path("/proc") / raw / "cmdline").read_bytes())
                        os.kill(supervisor, signal.SIGKILL)
                    runner.join(8)
                    self.assertEqual(runner.exitcode, 0 if victim == "supervisor" else -signal.SIGKILL)
                    self._exited(cgroup, handles)
                    manifest = quarantine / "capture.json"
                    _wait(lambda: manifest.exists() and manifest.stat().st_size)
                    retained = json.loads(manifest.read_bytes())["files"]
                    if victim == "runner before launch":
                        self.assertEqual(retained, {})
                    else:
                        blob = retained["output/report"]["blob"]
                        self.assertEqual((quarantine / blob).read_bytes(), b"report")
                    self.assertNotIn("artifact_publication", store.inspect(run).stages["author"].evidence)
                    with self.assertRaises(RunStateError):
                        store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                                  prior_work_stopped=True)
                finally:
                    if runner.is_alive():
                        runner.kill()
                    runner.join(3)
                    runner.close()

    def test_writer_delta_uses_retained_checkout_and_checks_all_paths(self):
        from harness.trusted_import import import_outputs, prepare

        for unowned in (False, True):
            with self.subTest(unowned=unowned):
                self.project = self.root / uuid.uuid4().hex
                self.project.mkdir()
                init_git(self.project)
                (self.project / "src").mkdir()
                (self.project / "src/owned.py").write_text("before")
                (self.project / "src/deleted.py").write_text("delete")
                git(self.project, "add", "src")
                git(self.project, "commit", "-qm", "Disposable source")
                store, run_id = self._import_run(existing_project=True)
                with store.execution(run_id) as execution:
                    attempt = execution.start("author")
                    run = execution.snapshot
                    author = dataclasses.replace(run.plan[0], modifies_source=True)
                    run = dataclasses.replace(run, plan=(author,), ownership={
                        "author": {"owner": author.role, "source": ["src"], "tests": ["tests"],
                                   "operations": ["add", "edit", "delete"]},
                    })
                    profile = self.profile.identity
                    handoff, inputs = prepare(run, author, attempt, execution._evidence, profile, self.inputs)
                    started = {**execution._evidence, "dispatch": {"worker": profile,
                                                                     "workspace": handoff.dispatch_identity()}}
                    worker = self._worker(handoff=handoff, inputs=inputs)
                    extra = ("unowned",) if unowned else ()
                    result = self._run(worker, "handoff", "writer", *extra, data=b"disposable\nprompt")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if unowned:
                        with self.assertRaisesRegex(ArtifactError, "Unowned"):
                            import_outputs(run, author, attempt, started, handoff, execution.output_paths,
                                           expected_capture=worker.completed_handoff.capture_digest)
                        self.assertFalse(execution.output_paths["report"][0].exists())
                    else:
                        _, receipt = import_outputs(run, author, attempt, started, handoff, execution.output_paths,
                                                    expected_capture=worker.completed_handoff.capture_digest)
                        self.assertEqual(receipt["source_delta"], {"src/owned.py": "edit", "src/deleted.py": "delete",
                                                                  "src/added.py": "add"})
                    self.assertEqual(GitRevisions(self.project).head(clean=True), started["checkout"])

    def test_saved_sdlc_writer_publishes_only_from_the_verified_owned_tree(self):
        from harness import attempt_artifacts

        offline_workers(self)
        admit_fixture = attempt_artifacts.admitted_worker_identity
        verify_fixture = attempt_artifacts.verified_worker_effects
        profile = self.profile.identity
        writer = "backend-implementation"
        workflow = build_plan(load_workflow(), "opencode", {"backend"})
        mapping = bindings(workflow)
        [source_path] = mapping["backend-changes"]["paths"]
        [test_path] = mapping["backend-unit-tests"]["paths"]
        [report_path] = mapping["backend-check-results"]["paths"]

        for mode, error in (("verified", None), ("duplicate", "undeclared files"),
                            ("output-only", "verified owned source tree delta"),
                            ("outside-ownership", "Unowned or prohibited"), ("wrong-category", "approved source ownership")):
            with self.subTest(mode=mode):
                self.project = self.root / uuid.uuid4().hex
                self.project.mkdir()
                init_git(self.project)
                for path, content in ((source_path, b"starting source"), (test_path, b"starting test")):
                    target = self.project / path
                    target.parent.mkdir(parents=True)
                    target.write_bytes(content)
                git(self.project, "add", "src", "tests")
                git(self.project, "commit", "-qm", "Tracked owned source and test")
                for name in ("change-request", "design-system", "test-environment"):
                    if name in mapping:
                        [path] = mapping[name]["paths"]
                        target = self.project / path
                        target.parent.mkdir(exist_ok=True)
                        target.write_text(f"Original {name}")
                actual_mapping = dict(mapping)
                if mode == "wrong-category":
                    actual_mapping["backend-changes"] = files("tests/backend/wrong.py")
                store = RunStore(self.project)
                run = store.create(workflow, artifact_mapping=actual_mapping, ownership=writer_ownership(workflow))
                adapter = Mock()

                def produce(request):
                    message = json.loads(request.prompt.split("\n\n", 1)[1])
                    for paths in message["expected_file_outputs"].values():
                        for path in paths:
                            (request.cwd / path).write_bytes(b"approved fixture input")
                    return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

                adapter.execute.side_effect = produce
                runner = SequentialOrchestrator(store, adapter, checks=SDLC_CHECKS)
                for stage in run.plan:
                    if stage.id == writer:
                        break
                    result = runner.advance(run.id)
                    if stage.kind == "approval":
                        self.assertIs(result.status, AdvanceStatus.WAITING_APPROVAL, result)
                        decide_approval(store, run.id, stage.id, approved=True, review_id=result.approval.review_id)
                    else:
                        self.assertIs(result.status, AdvanceStatus.COMPLETED, result)

                writer_adapter = Mock()

                def verify(profile_id, run_id, stage_id, attempt_id, observed):
                    if profile_id != profile:
                        return verify_fixture(profile_id, run_id, stage_id, attempt_id, observed)
                    return (run_id, stage_id, attempt_id, observed["status"]) == (
                        run.id, writer, attempt, ExecutionStatus.SUCCESS,
                    )

                with (patch("harness.attempt_artifacts.admitted_worker_identity", side_effect=lambda candidate:
                            profile if candidate is writer_adapter else admit_fixture(candidate)),
                      patch("harness.attempt_artifacts.verified_worker_effects", side_effect=verify)):
                    with store.execution(run.id) as execution:
                        if mode == "wrong-category":
                            with self.assertRaisesRegex(ArtifactError, error):
                                execution.start(writer)
                            self.assertIs(store.inspect(run.id).stages[writer].status, StageStatus.PENDING)
                            continue
                        attempt = execution.start(writer)
                        checkout = execution._evidence["checkout"]
                        handoff, inputs = execution._prepare_workspace_handoff(profile, self.inputs)
                        worker = self._worker(handoff=handoff, inputs=inputs)

                        def invoke(_):
                            result = self._run(worker, "sdlc-writer", mode, source_path, test_path, report_path,
                                               data=b"disposable\nprompt")
                            self.assertEqual(result.returncode, 0, result.stderr)
                            return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

                        writer_adapter.execute.side_effect = invoke
                        observed = execution._dispatch_agent(writer_adapter, ExecutionRequest("fixture", "", self.project, 12))
                        if error is not None:
                            with self.assertRaisesRegex(ArtifactError, error):
                                execution._seal_agent(worker)
                            self.assertNotIn("artifact_publication", store.inspect(run.id).stages[writer].evidence)
                            self.assertTrue(all(not path.exists() for paths in execution.output_paths.values() for path in paths))
                            continue
                        execution._seal_agent(worker)
                        execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(observed)})
                    saved = RunStore(self.project).inspect(run.id).stages[writer]
                    self.assertEqual(saved.evidence["artifact_publication"]["handoff"]["source_delta"], {source_path: "edit"})
                    for artifact, logical, content in (("backend-changes", source_path, b"verified edit"),
                                                       ("backend-unit-tests", test_path, b"starting test"),
                                                       ("backend-check-results", report_path, b"fresh check report")):
                        original = store.read_attempt_original(run.id, attempt, purpose="output", artifact=artifact, path=logical)
                        self.assertEqual(original.content, content)
                    self.assertEqual(store.read_attempt_source(run.id, attempt, source_path), b"starting source")
                    self.assertEqual(GitRevisions(self.project).head(clean=True), checkout)
                    self.assertEqual((self.project / source_path).read_bytes(), b"starting source")

    def test_read_only_inputs_and_protected_state_denials(self):
        import fcntl

        state = self.project / ".harness"
        state.mkdir()
        db = self.enterContext(closing(sqlite3.connect(state / "runs.sqlite3")))
        db.execute("pragma journal_mode=wal")
        db.execute("create table fixture (value text)")
        db.execute("insert into fixture values ('disposable')")
        db.commit()
        git_env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "GIT_CONFIG_GLOBAL": "/dev/null",
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "fixture", "GIT_COMMITTER_NAME": "fixture",
                   "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

        def git(*args):
            return subprocess.check_output(["/usr/bin/git", "-C", str(self.project), *args], env=git_env).strip()

        git("init", "-q")
        git("commit", "-qm", "fixture", "--allow-empty")
        git("update-ref", "refs/harness/fixture/retained", "HEAD")
        ref = git("rev-parse", "refs/harness/fixture/retained")
        canaries = ("project.lock", "runs.sqlite3-journal", "history/original", "receipts/decision", "completion.seal")
        for name in canaries:
            path = state / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"synthetic")
        all_state = [state / name for name in (*canaries, "runs.sqlite3", "runs.sqlite3-wal", "runs.sqlite3-shm")]
        canary = self.root / "synthetic-home"
        canary.write_bytes(b"no-real-credentials")
        listener = self.enterContext(socket.socket(socket.AF_UNIX))
        pathname = self.root / "host.sock"
        listener.bind(str(pathname))
        lock = self.enterContext((state / "project.lock").open("rb"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fds = [lock.fileno(), listener.fileno()]
        for fd in fds:
            os.set_inheritable(fd, True)
        self.inputs["fixture.json"] = json.dumps({
            "protected": [str(path) for path in (
                *all_state, self.project, state, canary, pathname,
                self.project / ".git/objects", self.project / ".git/refs/harness/fixture/retained",
                f"/proc/{os.getpid()}/fd/{lock.fileno()}", "/mnt/c", "/mnt/d", "/mnt/e",
                "/usr/lib/wsl/drivers", "/init", "/run/WSL", "/sys/fs/cgroup", "/var/run/docker.sock",
                f"/run/user/{os.getuid()}/bus", "/proc/sys/fs/binfmt_misc/WSLInterop",
            )],
            "fds": fds, "env": WORKER_ENV,
            "namespaces": {name: os.readlink(f"/proc/self/ns/{name}")
                           for name in ("user", "mnt", "pid", "ipc", "uts", "net", "cgroup")},
        }).encode()
        before = {path: (path.stat().st_ino, path.read_bytes()) for path in all_state}
        self.assertIn(b"isolation verified", self._checked("isolation"))
        self.assertEqual({path: (path.stat().st_ino, path.read_bytes()) for path in all_state}, before)
        self.assertEqual(git("rev-parse", "refs/harness/fixture/retained"), ref)
        with (state / "project.lock").open("rb") as contender:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_offline_network_and_alternate_socket_interfaces(self):
        with ExitStack() as stack:
            listeners = [stack.enter_context(socket.socket(family))
                         for family in (socket.AF_UNIX, socket.AF_UNIX, socket.AF_INET)]
            pathname = str(self.root / "host.sock")
            abstract = "harness-fixture-" + uuid.uuid4().hex
            for listener, address in zip(listeners, (pathname, "\0" + abstract, ("127.0.0.1", 0))):
                listener.bind(address)
                listener.listen()
            self.inputs["fixture.json"] = json.dumps({
                "socket": pathname, "abstract": abstract, "port": listeners[-1].getsockname()[1],
            }).encode()
            self.assertIn(b"network verified", self._checked("network"))

    def test_workspace_byte_and_inode_exhaustion(self):
        for mode in ("bytes", "files"):
            with self.subTest(mode=mode):
                self.assertIn(f"workspace {mode} verified".encode(), self._checked(mode))

    def test_prompt_is_passed_as_stdin_bytes(self):
        self.assertIn(b"stdin verified", self._checked("stdin", data=b"disposable\nprompt"))

    def test_prompt_is_immutable_through_inherited_and_reopened_stdin(self):
        self.assertEqual(self._checked("immutable-stdin", data=b"disposable\nprompt"), b"immutable stdin verified\n")

    def test_runner_sigkill_before_service_reaps_holder_and_removes_only_staging(self):
        store, run = self._import_run()
        context = multiprocessing.get_context("fork")
        with ExitStack() as stack:
            reader, writer = context.Pipe(duplex=False)
            stack.callback(reader.close)
            stack.callback(writer.close)
            observer, carrier = socket.socketpair()
            stack.enter_context(observer)
            stack.enter_context(carrier)
            observer.settimeout(6)

            def run_worker():
                reader.close()
                observer.close()
                with store.execution(run) as execution:
                    attempt = execution.start("author")
                    handoff, inputs = execution._prepare_workspace_handoff(self.profile.identity, self.inputs)
                    worker = self._worker(handoff=handoff, inputs=inputs)
                    retain, popen = worker._retain_workspace, subprocess.Popen
                    holders = []

                    def observe(*args):
                        holder = retain(*args)
                        holders.append(holder)
                        return holder

                    def stop_before_service(command, **kwargs):
                        if command[0] == str(SYSTEMD_RUN):
                            staging = Path(command[-2])
                            holder, = holders
                            # Keep a lease writer open after the runner dies to exercise pidfd cleanup.
                            socket.send_fds(carrier, [b"1"], [holder.stdin.fileno()])
                            writer.send((attempt, str(staging), command[-1], holder.pid, str(handoff.directory)))
                            signal.pause()
                        return popen(command, **kwargs)

                    with (patch.object(worker, "_retain_workspace", side_effect=observe),
                          patch("harness.restricted_worker.subprocess.Popen", side_effect=stop_before_service)):
                        self._run(worker, "handoff", "complete", timeout=30, data=b"disposable\nprompt")

            runner = context.Process(target=run_worker)
            runner.start()
            writer.close()
            carrier.close()
            try:
                self.assertTrue(reader.poll(6))
                attempt, raw, unit, holder_pid, destination = reader.recv()
                staging, quarantine = Path(raw), Path(destination)
                self.assertEqual(staging.parent, Path("/tmp"))
                self.assertTrue(staging.name.startswith("harness-worker-"))
                _, lease, _, _ = socket.recv_fds(observer, 1, 1)
                self.assertEqual(len(lease), 1)
                stack.callback(os.close, lease[0])
                [holder] = self._pidfds(stack, [holder_pid])
                self.assertEqual((staging / "prompt").read_bytes(), b"disposable\nprompt")
                self.assertEqual((staging / "inputs/original").read_bytes(), b"original")
                self.assertFalse(unit_cgroup(unit).exists())
                runner.kill()
                runner.join(3)
                self.assertEqual(runner.exitcode, -signal.SIGKILL)
                self.assertEqual(select.select([holder], [], [], 2)[0], [holder])
                self.assertFalse(staging.exists())
                self.assertFalse(unit_cgroup(unit).exists())
                self.assertEqual({entry.name for entry in quarantine.iterdir()}, {"intent.json"})
                self.assertEqual((self.project / "records/input").read_bytes(), b"original input")
                self.assertTrue(store.inspect(run).holds)
                with self.assertRaises(RunStateError):
                    store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                              prior_work_stopped=True)
            finally:
                if runner.is_alive():
                    runner.kill()
                runner.join(3)
                runner.close()

    def test_holder_setup_is_bounded_when_peer_connects_without_sending_mount(self):
        store, run = self._import_run()
        with store.execution(run) as execution:
            execution.start("author")
            handoff, inputs = execution._prepare_workspace_handoff(self.profile.identity, self.inputs)
            worker = self._worker(handoff=handoff, inputs=inputs)
            popen = subprocess.Popen

            def connect_without_mount(command, **kwargs):
                if command[0] != str(SYSTEMD_RUN):
                    return popen(command, **kwargs)
                staging = Path(command[-2])
                with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
                    connection.settimeout(4)
                    connection.connect(str(staging / "handoff.sock"))
                    self.assertEqual(connection.recv(1), b"")
                _wait(lambda: not staging.exists(), timeout=2)
                raise WorkerError("fixture withheld the mount")

            with (patch("harness.worker_supervisor.HANDOFF_SETUP_SECONDS", 1.5),
                  patch("harness.restricted_worker.subprocess.Popen", side_effect=connect_without_mount)):
                with self.assertRaisesRegex(WorkerError, "fixture withheld the mount"):
                    self._run(worker, "handoff", "complete", timeout=20, data=b"disposable\nprompt")
            self.assertIsNone(worker.completed_handoff)
            self.assertEqual({entry.name for entry in handoff.directory.iterdir()}, {"intent.json"})
        self.assertTrue(store.inspect(run).holds)

    def test_cancelling_handoff_before_offer_and_before_prompt_read_preserves_attempt(self):
        for phase in ("before offer", "before read"):
            with self.subTest(phase=phase), ExitStack() as stack:
                store, run = self._import_run()
                execution = stack.enter_context(store.execution(run))
                execution.start("author")
                handoff, inputs = execution._prepare_workspace_handoff(self.profile.identity, self.inputs)
                cancel = threading.Event()
                worker = self._worker(handoff=handoff, inputs=inputs, cancelled=cancel)
                directories = []
                units = self._observe_unit(worker, directory=directories)
                if phase == "before offer":
                    retain = worker._retain_workspace
                    holders = []

                    def cancel_after_listen(*args):
                        holder = retain(*args)
                        holders.append(holder)
                        cancel.set()
                        return holder

                    with patch.object(worker, "_retain_workspace", side_effect=cancel_after_listen):
                        with self.assertRaises(WorkerCancelled):
                            self._run(worker, "handoff", "wait", data=b"disposable\nprompt")
                    self.assertEqual([holder.poll() for holder in holders], [0])
                    self.assertEqual({entry.name for entry in handoff.directory.iterdir()}, {"intent.json"})
                else:
                    token = uuid.uuid4().hex
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(self._run, worker, "handoff", "wait", token, data=b"disposable\nprompt")
                        cgroup, [pid] = self._members(units, token, 1)
                        handles = self._pidfds(stack, [pid])
                        _wait(lambda: "nanosleep" in (Path("/proc") / str(pid) / "wchan").read_text())
                        cancel.set()
                        with self.assertRaises(WorkerCancelled):
                            future.result(8)
                        self._exited(cgroup, handles)
                    capture = json.loads((handoff.directory / "capture.json").read_bytes())
                    blob = capture["files"]["output/report"]["blob"]
                    self.assertEqual((handoff.directory / blob).read_bytes(), b"report")
                self.assertEqual(len(units), 1)
                self.assertTrue(cgroup_empty(units[0]))
                self.assertFalse(directories[0].exists())
                self.assertIsNone(worker.completed_handoff)
            self.assertTrue(store.inspect(run).holds)

    def test_combined_output_exhaustion(self):
        worker = self._worker()
        units = self._observe_unit(worker)
        with self.assertRaisesRegex(WorkerError, "combined stdout and stderr limit"):
            self._run(worker, "output")
        self.assertEqual(len(units), 1)
        self.assertTrue(cgroup_empty(units[0]))

    def test_detached_descendants_on_success_failure_timeout_and_cancellation(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            for mode in ("success", "failure", "timeout", "cancel", "closed"):
                with self.subTest(mode=mode), ExitStack() as stack:
                    cancel = threading.Event()
                    worker = self._worker(cancelled=cancel)
                    units = self._observe_unit(worker)
                    token = uuid.uuid4().hex
                    future = executor.submit(self._run, worker, "detached", mode, token,
                                             timeout=2 if mode in {"timeout", "closed"} else 8)
                    cgroup, pids = self._members(units, token, 2)
                    handles = self._pidfds(stack, pids)
                    if mode == "cancel":
                        cancel.set()
                        with self.assertRaises(WorkerCancelled):
                            future.result(8)
                    elif mode in {"timeout", "closed"}:
                        with self.assertRaises(subprocess.TimeoutExpired) as captured:
                            future.result(8)
                        self.assertIn(b"detached ready", captured.exception.output)
                    else:
                        result = future.result(8)
                        self.assertEqual(result.returncode, 17 if mode == "failure" else 0, result.stderr)
                    self._exited(cgroup, handles)

    def test_runner_sigkill_before_and_after_readiness(self):
        context = multiprocessing.get_context("fork")
        for phase in ("before", "after"):
            with self.subTest(phase=phase), ExitStack() as stack:
                scope = self.root.resolve(strict=True)
                staging = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=scope)))
                reader, writer = context.Pipe(duplex=False)
                stack.callback(reader.close)
                stack.callback(writer.close)
                observer, carrier = socket.socketpair()
                stack.enter_context(observer)
                stack.enter_context(carrier)
                observer.settimeout(6)
                token = uuid.uuid4().hex
                worker = self._worker()
                command = worker._service_command
                supervise = worker._supervise

                def run():
                    reader.close()
                    observer.close()

                    def notify(root, unit, deadline):
                        _checked_staging(scope, staging, root)
                        writer.send(unit)
                        return command(root, unit, deadline)

                    def wait_before_launch(cgroup, limits):
                        verify_cgroup(cgroup, limits)
                        writer.send("ready without launch authorisation")
                        signal.pause()

                    def pass_control_fd(process, *args):
                        # Keep another writer open in the test to prove SIGKILL cleanup
                        # does not depend on receiving EOF on the launch pipe.
                        socket.send_fds(carrier, [b"1"], [process.stdin.fileno()])
                        supervise(process, *args)

                    # Give the no-handoff supervisor only this test-owned staging.
                    # The parent owns the TemporaryDirectory even if the runner dies.
                    with (patch("harness.restricted_worker.tempfile", Mock(
                              TemporaryDirectory=lambda **_: nullcontext(staging))),
                          patch.object(worker, "_service_command", side_effect=notify),
                          patch.object(worker, "_supervise", side_effect=pass_control_fd)):
                        if phase == "before":
                            with patch("harness.worker_supervisor.verify_cgroup", side_effect=wait_before_launch):
                                self._run(worker, "detached", "crash", token, timeout=30)
                        else:
                            self._run(worker, "detached", "crash", token, timeout=30)

                runner = context.Process(target=run)
                runner.start()
                writer.close()
                carrier.close()
                try:
                    self.assertTrue(reader.poll(6))
                    unit = reader.recv()
                    _, inherited, _, _ = socket.recv_fds(observer, 1, 1)
                    self.assertEqual(len(inherited), 1)
                    stack.callback(os.close, inherited[0])
                    cgroup = unit_cgroup(unit)
                    if phase == "before":
                        self.assertTrue(reader.poll(6))
                        self.assertEqual(reader.recv(), "ready without launch authorisation")
                        self.assertEqual((cgroup / "cgroup.procs").read_text().count("\n"), 1)
                        pids = [int((cgroup / "cgroup.procs").read_text())]
                    else:
                        _, pids = self._members([cgroup], token, 2)
                    handles = self._pidfds(stack, pids)
                    runner.kill()
                    runner.join(3)
                    self.assertEqual(runner.exitcode, -signal.SIGKILL)
                    self._exited(cgroup, handles)
                    self.assertFalse(staging.exists())
                finally:
                    if runner.is_alive():
                        runner.kill()
                    runner.join(3)
                    runner.close()

    def test_cgroup_task_memory_and_cpu_enforcement(self):
        worker = self._worker()
        units = self._observe_unit(worker)
        token = uuid.uuid4().hex
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self._run, worker, "resources", token)
            cgroup, _ = self._members(units, token, 1)

            def hits():
                try:
                    return tuple(int(dict(line.split() for line in (cgroup / file).read_text().splitlines())[field])
                                 for file, field in (("pids.events", "max"), ("memory.events", "oom_kill"),
                                                     ("cpu.stat", "nr_throttled")))
                except FileNotFoundError:
                    return (0, 0, 0)

            throttled = _wait(lambda: all(hits()))
            self.assertTrue(throttled)
            result = future.result(12)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"resource limits verified", result.stdout)
        self.assertTrue(cgroup_empty(cgroup))

    def test_rejects_opencode_plugin_provider_and_mcp_configuration(self):
        for option in ("plugin", "provider", "mcp"):
            self.inputs["opencode.json"] = json.dumps({"agent": {}, option: []}).encode()
            worker = self._worker(profile=opencode_offline_profile(OPEN))
            with self.subTest(option=option), patch.object(worker, "_service_command") as start:
                with self.assertRaisesRegex(WorkerError, "Unsupported settings"):
                    worker([str(OPEN), "agent", "list"], cwd=self.project, env={}, timeout=15)
                start.assert_not_called()

    @unittest.skipUnless(OPEN.is_file(), "requires the qualified Linux OpenCode ELF")
    def test_opencode_version_and_role_preflight_with_existing_adapter(self):
        self.inputs["opencode.json"] = json.dumps({
            "autoupdate": False, "permission": {"task": "deny"},
            "agent": {"qualification": {"mode": "primary", "prompt": "Disposable role"}},
        }).encode()
        ambient = '{"agent":{"ambient-only":{"mode":"primary"}}}'
        (self.project / "opencode.json").write_text(ambient)
        self.inputs["project/opencode.json"] = ambient.encode()
        self.inputs["project/.opencode/plugins/fixture.js"] = (
            b'export const fixture = async () => { console.error("ambient plugin loaded"); return {}; };'
        )
        worker = self._worker(profile=opencode_offline_profile(OPEN))

        def invoke(*args):
            result = worker([str(OPEN), *args], cwd=self.project, env={}, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

        self.assertEqual(invoke("--version").strip(), b"1.19.6")
        listing = invoke("agent", "list")
        self.assertIn(b"qualification (primary)", listing)
        role_rules = json.JSONDecoder().raw_decode(listing.split(b"qualification (primary)", 1)[1].decode().lstrip())[0]
        self.assertIn({"permission": "task", "action": "deny", "pattern": "*"}, role_rules)
        with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": ambient}):
            units = self._observe_unit(worker)
            result = OpenCodeAdapter(OPEN, runner=worker).execute(
                ExecutionRequest("ambient-only", "Disposable canary prompt", self.project, 15))
        self.assertEqual(result.status, ExecutionStatus.ROLE_UNAVAILABLE, result.diagnostics)
        self.assertNotIn("ambient plugin loaded", result.diagnostics)
        self.assertEqual(len(units), 1)
