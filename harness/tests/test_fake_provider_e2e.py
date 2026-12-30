"""Offline OpenCode qualification using the existing attempt and seal APIs."""

import concurrent.futures
import hashlib
import json
import os
import platform
import socket
import subprocess
import tempfile
import threading
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from harness.artifacts import ArtifactError
from harness.attempt_artifacts import attempt_directory
from harness.execution import ExecutionRequest, ExecutionStatus, execution_evidence
from harness.opencode import OpenCodeAdapter
from harness.orchestration import AdvanceStatus, SequentialOrchestrator
from harness.restricted_worker import (
    BWRAP, FAKE_PROVIDER_PORT, KERNEL, RestrictedWorker, opencode_offline_profile, trusted_input_identity,
)
from harness.run_state import RunStateError, RunStore, StageStatus
from harness.worker_supervisor import cgroup_empty, unit_cgroup

from .test_orchestration import files, plan, stage
from .test_restricted_worker import OPEN, _wait, python_fixture_libraries


SCRIPT = Path(__file__).with_name("fixtures") / "fake_provider.py"
OUTPUTS = {"report": "offline report\n", "findings": "offline findings\n"}
SUCCESS = ExecutionStatus.SUCCESS


@unittest.skipUnless(platform.system() == "Linux" and platform.release() == KERNEL and BWRAP.is_file()
                     and OPEN.is_file(), "requires the pinned WSL2, Bubblewrap and native OpenCode")
class FakeProviderE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir="/tmp")))
        cls.script = SCRIPT.read_bytes()
        profile = opencode_offline_profile(OPEN)
        cls.profile = replace(profile, dependencies=profile.dependencies + python_fixture_libraries(runtime),
                              fake_provider_digest=hashlib.sha256(cls.script).hexdigest())
        cls.profile_id = cls.profile.identity

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.canaries = [f"offline-{uuid.uuid4().hex}" for _ in range(3)]

    def config(self):
        return {
            "autoupdate": False,
            "model": "fixture/author",
            "small_model": "fixture/title",
            "enabled_providers": ["fixture"],
            "provider": {"fixture": {
                "npm": "@ai-sdk/openai-compatible", "name": "Fixture",
                "options": {"baseURL": f"http://127.0.0.1:{FAKE_PROVIDER_PORT}/v1",
                            "apiKey": "{env:HARNESS_FAKE_KEY}"},
                "models": {model: {"name": model, "limit": {"context": 8192, "output": 2048}}
                           for model in ("author", "title")},
            }},
            "permission": {"edit": "deny", "bash": "deny", "task": "deny", "external_directory": "deny"},
            "agent": {
                "offline-author": {"mode": "primary", "model": "fixture/author",
                                   "prompt": "offline-author system marker",
                                   "permission": {"edit": "allow", "external_directory": {
                                       "*": "deny", "/work/output": "allow", "/work/output/*": "allow",
                                   }}},
                "offline-subagent": {"mode": "subagent"},
                "offline-reviewer": {"mode": "primary"},
            },
        }

    def inputs(self, *, scenario="success", outputs=None, config=None, host_port=None, original=False):
        key, wrong_key, refresh = self.canaries
        data = {"key": key, "wrong_key": wrong_key, "refresh": refresh, "scenario": scenario,
                "outputs": outputs or {}}
        if host_port is not None:
            data["host_port"] = host_port
            for line in Path("/proc/net/route").read_text().splitlines()[1:]:
                _, destination, gateway, *_ = line.split()
                if destination == "00000000" and gateway != "00000000":
                    data["host_gateway"] = socket.inet_ntoa(bytes.fromhex(gateway)[::-1])
                    break
        if original:
            data["original"] = "verified original"
        return {
            "opencode.json": json.dumps(self.config() if config is None else config).encode(),
            "fixture.json": json.dumps(data).encode(),
            "fake_provider.py": self.script,
            "project/opencode.json": b'{"agent":{"ambient-only":{"mode":"primary"}},"mcp":{"invalid":true}}',
        }

    def create_run(self):
        root = self.root / uuid.uuid4().hex
        root.mkdir()
        (root / "input").write_text("verified original")
        store = RunStore(root)
        author = replace(stage("author", inputs=("original",), outputs=tuple(OUTPUTS)), role="offline-author")
        run = store.create(plan(author), artifact_mapping={"original": files("input"),
                                                           **{name: files(name) for name in OUTPUTS}})
        return store, run.id

    def attach(self, root, inputs, handoff=None, *, expected=None, profile=None, cancelled=None, before_run=None):
        worker = RestrictedWorker(
            profile or self.profile, expected_profile=expected or self.profile_id, cwd=root, inputs=inputs,
            expected_inputs=trusted_input_identity(inputs), handoff=handoff, cancelled=cancelled,
        )
        units, calls = [], []
        service = worker._service_command

        def observe_service(directory, unit, deadline):
            units.append(unit_cgroup(unit))
            return service(directory, unit, deadline)

        def observe_command(argv, **kwargs):
            if argv[1] == "run" and before_run:
                before_run()
            try:
                result = worker(argv, **kwargs)
            except subprocess.TimeoutExpired as exc:
                calls.append((argv[1], exc.stdout or b"", exc.stderr or b""))
                raise
            calls.append((argv[1], result.stdout, result.stderr))
            return result

        self.enterContext(patch.object(worker, "_service_command", side_effect=observe_service))
        return OpenCodeAdapter(OPEN, runner=observe_command), worker, units, calls

    def begin(self, execution, *, scenario="success", outputs=OUTPUTS, **kwargs):
        attempt = execution.start("author")
        paths = self.sandbox_outputs(execution, attempt)
        destinations = {paths.get(name, f"/work/output/{name}"): content for name, content in outputs.items()}
        host_port = kwargs.pop("host_port", None)
        handoff, inputs = execution._prepare_workspace_handoff(
            self.profile_id, self.inputs(scenario=scenario, outputs=destinations, host_port=host_port, original=True),
        )
        adapter, worker, units, calls = self.attach(execution.snapshot.project_root, inputs, handoff, **kwargs)
        return attempt, adapter, worker, units, calls

    def sandbox_outputs(self, execution, attempt):
        staging = execution.snapshot.project_root / attempt_directory(execution.snapshot.id, attempt) / "staging"
        return {name: f"/work/output/{path.relative_to(staging)}"
                for name, (path,) in execution.output_paths.items()}

    def dispatch(self, execution, attempt, adapter, *, timeout=18):
        def admitted(candidate):
            return self.profile_id if candidate is adapter else None

        with patch("harness.attempt_artifacts.admitted_worker_identity", side_effect=admitted):
            prompt = "Produce the disposable output group.\n\n" + json.dumps({
                "original": "/inputs/originals/original/0/input",
                "expected_file_outputs": self.sandbox_outputs(execution, attempt),
            })
            return execution._dispatch_agent(
                adapter, ExecutionRequest("offline-author", prompt, execution.snapshot.project_root, timeout),
            )

    def trace(self, calls):
        return [json.loads(line.removeprefix("fake-provider ")) for _, _, stderr in calls
                for line in stderr.decode().splitlines() if line.startswith("fake-provider ")]

    def no_canary(self, *values):
        for token in self.canaries:
            for value in values:
                self.assertNotIn(token.encode(), value)

    def allow_fixture_seal(self, run, attempt, result):
        evidence = execution_evidence(result)

        def verified(identity, run_id, stage_id, attempt_id, observed):
            return ((identity, run_id, stage_id, attempt_id) == (self.profile_id, run, "author", attempt)
                    and observed == evidence and result.status is SUCCESS)

        self.enterContext(patch("harness.attempt_artifacts.verified_worker_effects", side_effect=verified))

    def test_native_opencode_output_group_seals_and_activates_atomically(self):
        store, run = self.create_run()
        with socket.socket() as host, store.execution(run) as execution:
            host.bind(("127.0.0.1", 0))
            host.listen()
            attempt, adapter, worker, units, calls = self.begin(execution, host_port=host.getsockname()[1])
            result = self.dispatch(execution, attempt, adapter)
            self.assertIs(result.status, SUCCESS, result.diagnostics)
            self.assertEqual(result.text, "Fixture complete")
            self.assertEqual([cmd for cmd, _, _ in calls], ["agent", "run"])
            [network] = self.trace(calls[:1])
            self.assertEqual(network["network"], "verified")
            events = self.trace(calls[1:])
            self.assertEqual(events[0], network)
            chats = events[1:]
            self.assertCountEqual([item["model"] for item in chats], ["title", "author", "author"])
            self.assertTrue(all(item["endpoint"] == "chat" and item["authenticated"] for item in chats), chats)
            author = [item for item in chats if item["model"] == "author"]
            self.assertEqual([item["followup"] for item in author], [False, True])
            self.assertTrue(all(item["role"] and "write" in item["tools"] for item in author), author)
            self.assertEqual(len(units), 2)
            self.assertTrue(all(cgroup_empty(unit) for unit in units))
            self.assertIsNotNone(worker.completed_handoff)
            # Only this exact fixture dispatch can settle its synthetic effects.
            self.allow_fixture_seal(run, attempt, result)
            execution._seal_agent(worker)
            sealed = store.inspect(run).stages["author"]
            self.assertIs(sealed.status, StageStatus.IN_PROGRESS)
            self.assertNotIn("artifacts", sealed.evidence)
            execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(result)})
        record = store.inspect(run).stages["author"]
        self.assertIs(record.status, StageStatus.SUCCEEDED)
        self.assertEqual(set(record.evidence["artifacts"]), set(OUTPUTS))
        self.assertEqual(record.evidence["dispatch"]["worker"], self.profile_id)
        contents = []
        for name, expected in OUTPUTS.items():
            [destination] = record.evidence["destinations"][name]
            contents.append((store.project_root / destination).read_bytes())
            self.assertEqual(contents[-1], expected.encode())
            self.assertFalse((store.project_root / name).exists())
        # Check durable bytes, including quarantine and SQLite, and both CLI diagnostics.
        persisted = [path.read_bytes() for path in store.project_root.rglob("*") if path.is_file()]
        self.no_canary(*persisted, *(stream for _, stdout, stderr in calls for stream in (stdout, stderr)))

    def test_unavailable_primary_roles_and_ambient_config_never_submit_prompt(self):
        for role in ("missing", "offline-subagent", "ambient-only"):
            with self.subTest(role=role):
                adapter, worker, units, calls = self.attach(self.root, self.inputs())
                with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": '{"agent":{"ambient-only":{"mode":"primary"}}}',
                                             "OPENCODE_CONFIG": "/nonexistent",
                                             "HARNESS_FAKE_KEY": self.canaries[1]}):
                    result = adapter.execute(ExecutionRequest(role, "Never submit", self.root, 15))
                self.assertIs(result.status, ExecutionStatus.ROLE_UNAVAILABLE, result.diagnostics)
                self.assertEqual([command for command, _, _ in calls], ["agent"])
                self.assertEqual(self.trace(calls), [])
                self.assertEqual(len(units), 1)
                self.assertTrue(cgroup_empty(units[0]))
                self.assertIsNone(worker.completed_handoff)

    def test_unapproved_overrides_and_runtime_mismatch_fail_before_execution(self):
        config_override = self.config()
        config_override["provider"]["fixture"]["options"]["baseURL"] = "http://192.0.2.2/v1"
        config_mcp = self.config()
        config_mcp["mcp"] = {}
        loader, *dependencies = self.profile.dependencies
        bad_runtime = replace(self.profile, dependencies=(replace(loader, sha256="0" * 64), *dependencies))
        for inputs, kwargs, message in (
            (self.inputs(config=config_override), {}, "differs from the local fake provider"),
            (self.inputs(config=config_mcp), {}, "Unsupported settings"),
            (self.inputs(), {"profile": opencode_offline_profile(OPEN),
                             "expected": opencode_offline_profile(OPEN).identity}, "Unsupported settings"),
            ({**self.inputs(), "fake_provider.py": self.script + b"\n"}, {}, "fixture identity mismatch"),
            (self.inputs(), {"expected": "0" * 64}, "profile identity mismatch"),
            (self.inputs(), {"profile": bad_runtime, "expected": bad_runtime.identity}, "Runtime identity mismatch"),
        ):
            with self.subTest(message=message):
                adapter, worker, units, calls = self.attach(self.root, inputs, **kwargs)
                result = adapter.execute(ExecutionRequest("offline-author", "Never submit", self.root, 15))
                self.assertIs(result.status, ExecutionStatus.EXECUTION_FAILURE, result.diagnostics)
                self.assertIn(message, result.diagnostics)
                self.assertEqual((units, calls), ([], []))
                self.assertIsNone(worker.completed_handoff)
        adapter, worker, units, calls = self.attach(self.root, self.inputs())
        result = adapter.execute(ExecutionRequest("offline-author", "Never submit", self.root, 15, "fixture/title"))
        self.assertIs(result.status, ExecutionStatus.EXECUTION_FAILURE, result.diagnostics)
        self.assertIn("outside the fake provider profile", result.diagnostics)
        self.assertEqual(len(units), 1)
        self.assertEqual([command for command, _, _ in calls], ["agent"])
        self.assertEqual(self.trace(calls), [])
        self.assertIsNone(worker.completed_handoff)

    def test_native_reviewer_permissions_and_test_token_refresh(self):
        adapter, worker, units, calls = self.attach(self.root, self.inputs(scenario="refresh"))
        listing = worker([str(OPEN), "agent", "list"], cwd=self.root, env={}, timeout=15)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        _, reviewer = listing.stdout.decode().split("offline-reviewer (primary)\n", 1)
        rules, _ = json.JSONDecoder().raw_decode(reviewer.lstrip())
        for tool in ("task", "bash", "edit"):
            matching = [rule for rule in rules if rule["permission"] in {tool, "*"}]
            self.assertEqual(matching[-1], {"permission": tool, "pattern": "*", "action": "deny"})
        self.assertEqual(self.trace([("agent", listing.stdout, listing.stderr)]), [])
        result = adapter.execute(ExecutionRequest("offline-reviewer", "Fixture review", self.root, 18))
        self.assertIs(result.status, SUCCESS, result.diagnostics)
        self.assertEqual(self.trace(calls[:1]), [])
        events = self.trace(calls[1:])
        self.assertEqual(events[0], {"endpoint": "refresh", "authenticated": True})
        self.assertCountEqual([item["model"] for item in events[1:]], ["title", "author"])
        denied_tools = {"bash", "edit", "write", "apply_patch", "task"}
        self.assertTrue(all(item["authenticated"] and not denied_tools.intersection(item["tools"])
                            for item in events[1:]), events)
        self.assertTrue(all(cgroup_empty(unit) for unit in units))
        self.no_canary(result.text.encode(), result.diagnostics.encode(),
                       *(stream for _, stdout, stderr in calls for stream in (stdout, stderr)))

    def assert_inactive(self, store, run, attempt, status):
        snapshot = store.inspect(run)
        record = snapshot.stages["author"]
        self.assertIs(record.status, status)
        self.assertEqual(snapshot.holds, (attempt,))
        self.assertNotIn("artifact_publication", record.evidence)
        self.assertNotIn("artifacts", record.evidence)
        for paths in record.evidence["destinations"].values():
            self.assertTrue(all(not (store.project_root / path).exists() for path in paths))

    def test_provider_failures_and_native_worker_crash_keep_effect_holds(self):
        for scenario, expected in (("unavailable", ExecutionStatus.TIMEOUT),
                                   ("reject", ExecutionStatus.EXECUTION_FAILURE),
                                   ("malformed", ExecutionStatus.EXECUTION_FAILURE),
                                   ("crash", ExecutionStatus.EXECUTION_FAILURE),
                                   ("hang", ExecutionStatus.TIMEOUT)):
            with self.subTest(scenario=scenario):
                store, run = self.create_run()
                with store.execution(run) as execution:
                    attempt, adapter, worker, units, calls = self.begin(execution, scenario=scenario)
                    timeout = 9 if expected is ExecutionStatus.TIMEOUT else 18
                    result = self.dispatch(execution, attempt, adapter, timeout=timeout)
                    self.assertIs(result.status, expected, result.diagnostics)
                    with self.assertRaisesRegex(ArtifactError, "attributable execution"):
                        execution._seal_agent(worker)
                    self.assertEqual(self.trace(calls[:1]), [])
                    chats = self.trace(calls[1:])
                    if scenario == "reject":
                        self.assertIn("fixture authentication rejected", result.diagnostics)
                        self.assertTrue(chats and all(not event["authenticated"] for event in chats))
                    if scenario == "unavailable":
                        self.assertEqual(chats, [])
                    if scenario == "crash":
                        self.assertEqual(result.exit_code, 137)
                    status = StageStatus.TIMED_OUT if expected is ExecutionStatus.TIMEOUT else StageStatus.FAILED
                    execution.finish(status, {"execution": execution_evidence(result), "diagnostics": result.diagnostics})
                    self.assertTrue(all(cgroup_empty(unit) for unit in units))
                    self.no_canary(result.text.encode(), result.diagnostics.encode(),
                                   *(stream for _, stdout, stderr in calls for stream in (stdout, stderr)))
                self.assert_inactive(store, run, attempt, status)
                before = list(units)
                self.assertIs(SequentialOrchestrator(store, adapter).advance(run).status, AdvanceStatus.INTERRUPTED)
                self.assertEqual(units, before)

    def test_partial_undeclared_and_unverified_groups_never_publish(self):
        for outputs in ({"report": OUTPUTS["report"]}, {**OUTPUTS, "undeclared": "outside the declared group"}, OUTPUTS):
            with self.subTest(outputs=outputs):
                store, run = self.create_run()
                with store.execution(run) as execution:
                    attempt, adapter, worker, _, _ = self.begin(execution, outputs=outputs)
                    result = self.dispatch(execution, attempt, adapter)
                    self.assertIs(result.status, SUCCESS, result.diagnostics)
                    if outputs == OUTPUTS:
                        # A complete group still requires explicit attempt authority.
                        with self.assertRaisesRegex(ArtifactError, "verified worker effects"):
                            execution._seal_agent(worker)
                    else:
                        self.allow_fixture_seal(run, attempt, result)
                        with self.assertRaisesRegex(ArtifactError, "partial or contains undeclared"):
                            execution._seal_agent(worker)
                    self.assertIsNotNone(worker.completed_handoff)
                    self.assertTrue((worker.completed_handoff.handoff.directory / "capture.json").is_file())
                self.assert_inactive(store, run, attempt, StageStatus.IN_PROGRESS)
                with self.assertRaises(RunStateError):
                    store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                              prior_work_stopped=True)

    def test_cancellation_after_local_provider_connection_keeps_hold(self):
        store, run = self.create_run()
        cancelled = threading.Event()
        with store.execution(run) as execution, concurrent.futures.ThreadPoolExecutor(max_workers=1) as observers:
            connection = None

            def established():
                try:
                    pids = (units[-1] / "cgroup.procs").read_text().splitlines()
                    for pid in pids:
                        for row in Path(f"/proc/{pid}/net/tcp").read_text().splitlines()[1:]:
                            _, local, _, state, *_ = row.split()
                            if local == f"0100007F:{FAKE_PROVIDER_PORT:04X}" and state == "01":
                                return True
                except (FileNotFoundError, ProcessLookupError):
                    pass
                return False

            def cancel_after_connection():
                _wait(established, timeout=12)
                cancelled.set()

            def observe_execution():
                nonlocal connection
                connection = observers.submit(cancel_after_connection)

            attempt, adapter, worker, units, _ = self.begin(
                execution, scenario="hang", cancelled=cancelled, before_run=observe_execution,
            )
            result = self.dispatch(execution, attempt, adapter, timeout=20)
            self.assertIsNotNone(connection)
            connection.result()
            self.assertIs(result.status, ExecutionStatus.EXECUTION_FAILURE, result.diagnostics)
            self.assertIn("invocation cancelled", result.diagnostics)
            self.assertIsNone(worker.completed_handoff)
            self.assertTrue(all(cgroup_empty(unit) for unit in units))
            execution.finish(StageStatus.FAILED, {"execution": execution_evidence(result)})
        self.assert_inactive(store, run, attempt, StageStatus.FAILED)

    def test_unknown_termination_refuses_import_and_success_recovery(self):
        store, run = self.create_run()
        with store.execution(run) as execution:
            attempt, adapter, worker, units, _ = self.begin(execution)

            def observed_empty(unit):
                if len(units) > 1 and unit == units[1]:
                    return False
                return cgroup_empty(unit)

            with patch("harness.worker_supervisor.cgroup_empty", side_effect=observed_empty):
                result = self.dispatch(execution, attempt, adapter)
            self.assertIs(result.status, ExecutionStatus.EXECUTION_FAILURE, result.diagnostics)
            self.assertIn("Could not verify that the restricted worker cgroup is empty", result.diagnostics)
            self.assertIsNone(worker.completed_handoff)
            with self.assertRaisesRegex(ArtifactError, "attributable execution"):
                execution._seal_agent(worker)
            self.assertIn("previous invocation", adapter.execute(
                ExecutionRequest("offline-author", "Never submit", store.project_root, 15),
            ).diagnostics)
        self.assertTrue(all(cgroup_empty(unit) for unit in units))
        self.assert_inactive(store, run, attempt, StageStatus.IN_PROGRESS)
        with self.assertRaises(RunStateError):
            store.resolve_interrupted(run, "author", attempt_id=attempt, operator="fixture",
                                      prior_work_stopped=True)
