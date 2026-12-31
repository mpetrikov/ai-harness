"""Offline process runner for the existing OpenCode adapter."""

import hashlib
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from .effect_evidence import restricted_returns
from . import artifacts
from . import worker_supervisor as supervisor


BWRAP = Path("/usr/bin/bwrap")
PYTHON = Path("/usr/bin/python3.12")
SYSTEMD_RUN = Path("/usr/bin/systemd-run")
SYSTEMCTL = Path("/usr/bin/systemctl")
KERNEL = "6.6.87.2-microsoft-standard-WSL2"
HOST_PINS = {
    BWRAP: "e318903862396f96de3df57264e0158682b952fd3fb53ac23d876413e7b30f71",
    PYTHON: "665275d9e92ca17f6d04903b20c235ff1071d121c0a920ce1e08b6f234c7091a",
    SYSTEMD_RUN: "de28cc5757d3789efa5f6fed5659893410469f68b42175d4531f5b34d3a09e16",
    SYSTEMCTL: "37ec607113f55f1b385b4fa75588a43402aec0de57927500763b267713f10f63",
}
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_INPUT_FILES = 1024
MAX_PROMPT_BYTES = 2 * 1024 * 1024
MAX_RUNTIME_BYTES = 384 * 1024 * 1024
POLL_SECONDS = 0.02
CLEANUP_SECONDS = 3
OPENCODE_SHA256 = "aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173"
OFFLINE_CONFIG_FIELDS = {"agent", "autoupdate", "default_agent", "model", "small_model", "permission"}
OFFLINE_ROLE_FIELDS = {"description", "mode", "model", "permission", "prompt", "temperature", "top_p", "variant"}
FAKE_PROVIDER_PORT = 18439
FAKE_MODELS = ("author", "title")
FAKE_PROVIDER_SCRIPT = "fake_provider.py"


class WorkerError(RuntimeError):
    """The restricted invocation did not produce a usable completion."""


class ContainmentUnknown(WorkerError):
    """There is no trusted proof that the invocation's processes have exited."""


class WorkerCancelled(WorkerError):
    """The caller cancelled the invocation and cleanup was verified."""


@dataclass(frozen=True)
class WorkspaceHandoff:
    directory: Path
    attempt: str
    profile: str
    inputs: str
    source: tuple[tuple[str, bytes, int], ...] = ()
    writer: bool = False
    unit: str = field(default_factory=lambda: f"harness-worker-{uuid.uuid4().hex}.service")

    def intent_bytes(self) -> bytes:
        return json.dumps({"attempt": self.attempt, "profile": self.profile, "inputs": self.inputs,
                           "unit": self.unit}, sort_keys=True).encode()

    def dispatch_identity(self) -> dict[str, str]:
        return {"inputs": self.inputs, "unit": self.unit,
                "intent": hashlib.sha256(self.intent_bytes()).hexdigest()}


@dataclass(frozen=True)
class WorkspaceCompletion:
    handoff: WorkspaceHandoff
    capture_digest: str


@dataclass(frozen=True)
class RuntimeFile:
    source: Path
    destination: str
    sha256: str


@dataclass(frozen=True)
class WorkerLimits:
    workspace_bytes: int = 8 * 1024 * 1024
    workspace_inodes: int = 512
    output_bytes: int = 128 * 1024
    tasks: int = 64
    memory_bytes: int = 512 * 1024 * 1024
    cpu_percent: int = 100

    def __post_init__(self) -> None:
        bounds = ((4096, 256 * 1024 * 1024), (32, 65536), (1, 8 * 1024 * 1024),
                  (8, 256), (32 * 1024 * 1024, 2 * 1024**3), (1, 100))
        if any(type(n) is not int or not low <= n <= high
               for n, (low, high) in zip(asdict(self).values(), bounds)):
            raise ValueError("Invalid restricted worker resource limits")
        if self.workspace_bytes % 4096:
            raise ValueError("The workspace size must be page aligned")


@dataclass(frozen=True)
class OfflineProfile:
    program: RuntimeFile
    dependencies: tuple[RuntimeFile, ...]
    limits: WorkerLimits = WorkerLimits()
    fake_provider_digest: str | None = None

    def __post_init__(self) -> None:
        paths = set()
        if self.program.destination != "/bin/worker":
            raise ValueError("Invalid worker executable destination")
        if self.fake_provider_digest is not None and (
            self.program.sha256 != OPENCODE_SHA256 or not re.fullmatch(r"[0-9a-f]{64}", self.fake_provider_digest)
        ):
            raise ValueError("The fake provider requires the pinned OpenCode and fixture script")
        for item in (self.program, *self.dependencies):
            path = PurePosixPath(item.destination)
            if (not item.source.is_absolute() or ".." in item.source.parts
                    or str(path) != item.destination or ".." in path.parts
                    or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)
                    or path in paths or paths.intersection(path.parents)
                    or any(path in previous.parents for previous in paths)):
                raise ValueError("Invalid restricted runtime file")
            if item is not self.program and not item.destination.startswith(("/lib64/", "/usr/lib/")):
                raise ValueError("Runtime libraries must use the sandbox library paths")
            paths.add(path)

    @property
    def identity(self) -> str:
        return self._identity(Path(supervisor.__file__).read_bytes(), Path(artifacts.__file__).read_bytes())

    def _identity(self, source: bytes, publisher: bytes) -> str:
        return _digest_json({
            "version": 1, "profile": asdict(self), "kernel": KERNEL,
            "host": {str(path): digest for path, digest in HOST_PINS.items()},
            "namespaces": supervisor.NAMESPACES, "env": supervisor.WORKER_ENV,
            "sandbox_options": supervisor.SANDBOX_OPTIONS, "seccomp": supervisor.seccomp_bytes().hex(),
            "launcher": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "supervisor": hashlib.sha256(source).hexdigest(),
            "publisher": hashlib.sha256(publisher).hexdigest(),
        })


def opencode_offline_profile(executable: Path) -> OfflineProfile:
    """Pin the OpenCode 1.19.6 ELF and the qualified Noble library set."""
    lib = Path("/usr/lib/x86_64-linux-gnu")
    loader = "ld-linux-x86-64.so.2"
    libraries = {
        loader: "f71b2e91eeb83b69f3ab1b68cb85e1092fcf7c722782f26c4621e6b4d1e0c978",
        "libc.so.6": "18840a43bdeaf17ca5ff5d8f05c1faf72eba59697d0f272594fd35aa6d3a8e8a",
        "libpthread.so.0": "675c84b191b4ea58c04d7b2d46a773bc34f14ee21f26a7e13c1c102e7f57c0db",
        "libdl.so.2": "455c4f8c3dd06592f4df04e95f8463e136952a8fba254b884769290fdbe80534",
        "libm.so.6": "9741a2484ff6349e54c4ad74eae707c59f8e3e8b1cc690154b0100bb04dc0bf4",
    }
    return OfflineProfile(
        RuntimeFile(executable, "/bin/worker", OPENCODE_SHA256),
        tuple(RuntimeFile(lib / name, f"/lib64/{name}" if name == loader else str(lib / name), digest)
              for name, digest in libraries.items()),
    )


def _digest_json(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def trusted_input_identity(files: Mapping[str, bytes]) -> str:
    """Identify an already verified, runner-owned input set."""
    return _digest_json({name: hashlib.sha256(data).hexdigest() for name, data in files.items()})


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate OpenCode configuration key")
    return result


def _verify_opencode_config(inputs: Mapping[str, bytes], fake_provider_digest: str | None) -> dict:
    try:
        config = json.loads(inputs["opencode.json"], object_pairs_hook=_unique_object)
    except (KeyError, ValueError, RecursionError) as exc:
        raise WorkerError("Expected a trusted offline OpenCode configuration in opencode.json") from exc
    fields = OFFLINE_CONFIG_FIELDS
    if fake_provider_digest is not None:
        # Only the digest-bound qualification fixture can configure a provider.
        if hashlib.sha256(inputs.get(FAKE_PROVIDER_SCRIPT, b"")).hexdigest() != fake_provider_digest:
            raise WorkerError("Fake provider fixture identity mismatch")
        fields = fields | {"provider", "enabled_providers"}
    if (not isinstance(config, dict) or config.keys() - fields
            or config.get("autoupdate", False) is not False or not isinstance(config.get("agent"), dict)
            or any(not isinstance(role, dict) or role.keys() - OFFLINE_ROLE_FIELDS
                   for role in config["agent"].values())):
        raise WorkerError("Unsupported settings in the offline OpenCode configuration")
    if fake_provider_digest is not None:
        models = {
            model: {"name": model, "limit": {"context": 8192, "output": 2048}}
            for model in FAKE_MODELS
        }
        provider = {"fixture": {
            "npm": "@ai-sdk/openai-compatible", "name": "Fixture",
            "options": {"baseURL": f"http://127.0.0.1:{FAKE_PROVIDER_PORT}/v1",
                        "apiKey": "{env:HARNESS_FAKE_KEY}"},
            "models": models,
        }}
        if ("default_agent" in config or config.get("enabled_providers") != ["fixture"]
                or config.get("provider") != provider
                or config.get("model") != "fixture/author" or config.get("small_model") != "fixture/title"
                or any(role.get("model", "fixture/author") != "fixture/author" for role in config["agent"].values())):
            raise WorkerError("OpenCode configuration differs from the local fake provider profile")
    return config["agent"]


def _pinned_file(path: Path, digest: str, *, copy_to: Path | None = None, executable: bool = False) -> None:
    if path.resolve(strict=True) != path:
        raise WorkerError(f"Runtime source must be a direct Linux path: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RUNTIME_BYTES:
            raise WorkerError(f"Unsupported runtime file: {path}")
        if executable and not info.st_mode & stat.S_IXUSR:
            raise WorkerError(f"Runtime file is not executable: {path}")
        if copy_to is None and (info.st_uid != 0 or info.st_mode & 0o6022):
            raise WorkerError(f"Untrusted host executable permissions: {path}")
        if source.read(6) != b"\x7fELF\x02\x01" and executable:
            raise WorkerError(f"Expected a native Linux ELF file: {path}")
        source.seek(0)
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise WorkerError(f"Runtime identity mismatch: {path}")
        if copy_to is not None:
            source.seek(0)
            with copy_to.open("xb") as target:
                shutil.copyfileobj(source, target)
            with copy_to.open("rb") as target:
                if hashlib.file_digest(target, "sha256").hexdigest() != digest:
                    raise WorkerError(f"Runtime changed during snapshot: {path}")
            copy_to.chmod(0o500 if executable else 0o400)


def _host_environment() -> dict[str, str]:
    uid = os.getuid()
    directory = Path(f"/run/user/{uid}")
    bus = directory / "bus"
    parent = directory.lstat()
    target = bus.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077
            or not stat.S_ISSOCK(target.st_mode) or target.st_uid != uid):
        raise WorkerError("The systemd user bus is unavailable or untrusted")
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "XDG_RUNTIME_DIR": str(directory),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}"}


class RestrictedWorker:
    """A fixed, offline subprocess runner. Use as OpenCodeAdapter's runner."""

    def __init__(
        self, profile: OfflineProfile, *, expected_profile: str,
        cwd: Path, inputs: Mapping[str, bytes], expected_inputs: str,
        cancelled: threading.Event | None = None,
        handoff: WorkspaceHandoff | None = None,
    ) -> None:
        self._profile = profile
        self._expected_profile = expected_profile
        self._cwd = cwd.resolve(strict=True)
        self._cwd_stat = self._cwd.stat()
        self._inputs = dict(inputs)
        self._expected_inputs = expected_inputs
        self._cancelled = cancelled
        self._handoff = handoff
        self._completed_handoff: WorkspaceCompletion | None = None
        self._lock = threading.Lock()
        self._unknown = False
        if not stat.S_ISDIR(self._cwd_stat.st_mode):
            raise ValueError("Expected a directory for the logical worker workspace")
        if len(self._inputs) > MAX_INPUT_FILES:
            raise ValueError("Too many worker inputs")
        for name, data in self._inputs.items():
            path = PurePosixPath(name)
            if (path.is_absolute() or str(path) != name or not path.parts or "\0" in name
                    or {"..", ".git", ".harness"}.intersection(path.parts) or type(data) is not bytes):
                raise ValueError("Expected normalized input paths and verified bytes")
        if sum(map(len, self._inputs.values())) > MAX_INPUT_BYTES:
            raise ValueError("Worker inputs exceed the byte budget")

    def __call__(
        self, argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float,
        stdin: int | None = None, input: bytes | None = None, capture_output: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        # The adapter supplies its local environment. The sandbox uses only its fixed env.
        del env
        if (type(timeout) not in (int, float) or not 0 < timeout <= 86_400
                or stdin not in (None, subprocess.DEVNULL) or not capture_output
                or (input is not None and (type(input) is not bytes or len(input) > MAX_PROMPT_BYTES))
                or not argv or argv[0] != str(self._profile.program.source)
                or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                or sum(len(arg.encode()) for arg in argv) > 64 * 1024
                or cwd.resolve(strict=True) != self._cwd or not os.path.samestat(cwd.stat(), self._cwd_stat)):
            raise WorkerError("Invocation does not match the restricted worker contract")
        deadline = time.monotonic() + timeout
        if not self._lock.acquire(blocking=False):
            raise WorkerError("The restricted worker is already in use")
        try:
            if self._unknown:
                raise ContainmentUnknown("A previous invocation has unknown process state")
            self._completed_handoff = None
            result = self._run(argv, input, timeout, deadline)
            measured = restricted_returns.get()
            if measured is not None:
                measured.append((self._expected_profile, result))
            return result
        except ContainmentUnknown:
            self._unknown = True
            raise
        finally:
            self._lock.release()

    def _check_cancelled(self) -> None:
        if self._cancelled is not None and self._cancelled.is_set():
            raise WorkerCancelled("Restricted worker invocation cancelled")

    @property
    def completed_handoff(self) -> WorkspaceCompletion | None:
        return self._completed_handoff

    def _run(
        self, argv: Sequence[str], data: bytes | None, timeout: float, deadline: float,
    ) -> subprocess.CompletedProcess[bytes]:
        if (platform.system(), platform.machine(), platform.release()) != ("Linux", "x86_64", KERNEL):
            raise WorkerError("Unsupported restricted worker platform")
        source = Path(supervisor.__file__).read_bytes()
        publisher = Path(artifacts.__file__).read_bytes()
        if self._profile._identity(source, publisher) != self._expected_profile:
            raise WorkerError("Restricted worker profile identity mismatch")
        if trusted_input_identity(self._inputs) != self._expected_inputs:
            raise WorkerError("Restricted worker input identity mismatch")
        if self._profile.program.sha256 == OPENCODE_SHA256:
            roles = _verify_opencode_config(self._inputs, self._profile.fake_provider_digest)
            if self._profile.fake_provider_digest is not None:
                self._verify_fixture_invocation(list(argv[1:]), data, roles)
        self._check_cancelled()
        for path, digest in HOST_PINS.items():
            _pinned_file(path, digest, executable=True)
        env = _host_environment()
        with tempfile.TemporaryDirectory(prefix="harness-worker-", dir="/tmp") as directory:
            root = Path(directory)
            self._prepare(root, argv, data is not None, deadline, source)
            self._check_cancelled()
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            handoff = self._handoff if data is not None else None
            if handoff:
                (root / "artifacts.py").write_bytes(publisher)
            unit = handoff.unit if handoff else f"harness-worker-{uuid.uuid4().hex}.service"
            command = self._service_command(root, unit, deadline)
            holder = self._retain_workspace(root, handoff, unit, deadline, env) if handoff else None
            try:
                for name, content in self._inputs.items():
                    with (root / "inputs" / name).open("xb") as target:
                        target.write(content)
                if data is not None:
                    with (root / "prompt").open("xb") as target:
                        target.write(data)
                self._check_cancelled()
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env=env, cwd="/", close_fds=True)
                self._supervise(process, root, unit, env, deadline, argv, timeout)
            finally:
                if holder is not None:
                    self._release_holder(holder, unit)
            self._check_cancelled()
            result = self._result(root, argv, timeout, deadline)
            if holder is not None:
                if holder.poll() != 0:
                    raise WorkerError("The retained workspace capture is incomplete")
                if result.returncode == 0:
                    from .attempt_artifacts import read_file
                    from .trusted_import import MAX_MANIFEST_BYTES

                    record = read_file(handoff.directory, "capture.json", max_bytes=MAX_MANIFEST_BYTES)
                    self._completed_handoff = WorkspaceCompletion(handoff, hashlib.sha256(record).hexdigest())
            return result

    @staticmethod
    def _verify_fixture_invocation(args: list[str], data: bytes | None, roles: dict) -> None:
        if data is None and args in (["agent", "list"], ["--version"]):
            return
        if (data is not None and len(args) == 4 and args[0] == "run" and args[1].startswith("--agent=")
                and args[2:] == ["--format", "json"]
                and roles.get(args[1].removeprefix("--agent="), {}).get("mode") in ("all", "primary")):
            return
        raise WorkerError("OpenCode arguments are outside the fake provider profile")

    def _retain_workspace(
        self, root: Path, handoff: WorkspaceHandoff, unit: str, deadline: float, env: dict[str, str],
    ) -> subprocess.Popen:
        if (handoff.profile, handoff.inputs) != (self._expected_profile, self._expected_inputs):
            raise WorkerError("Workspace handoff profile or input identity mismatch")
        if (not re.fullmatch(r"[0-9a-f]{32}", handoff.attempt) or handoff.directory.name != "workspace-handoff"
                or unit != handoff.unit or not re.fullmatch(r"harness-worker-[0-9a-f]{32}\.service", unit)
                or handoff.directory.parent.name != handoff.attempt):
            raise WorkerError("Invalid workspace handoff attempt")
        # Keep all worker bytes in tmpfs until writer termination. The holder
        # writes only to a fresh runner-owned quarantine and survives runner loss.
        from .attempt_artifacts import attempt_directory, canonical_path, inspect_path, path_key

        relative = handoff.directory.relative_to(self._cwd)
        if (relative.parts[:2] != (".harness", "artifacts") or len(relative.parts) != 6
                or relative != attempt_directory(relative.parts[2], handoff.attempt) / "workspace-handoff"):
            raise WorkerError("Invalid workspace handoff directory")
        intent = relative / "intent.json"
        artifacts.require_untracked_artifact_storage(self._cwd)
        inspect_path(self._cwd, intent.as_posix(), internal=True, fresh=True)

        seen = set()
        size = 0
        files = []
        if handoff.writer:
            (root / "source").mkdir(mode=0o700)
        for name, content, mode in handoff.source:
            validated = canonical_path(name)
            key = path_key(name)
            if key in seen or mode not in {0o644, 0o755}:
                raise WorkerError("Invalid source material for workspace handoff")
            seen.add(key)
            size += len(content)
            if size > self._profile.limits.workspace_bytes or len(seen) >= self._profile.limits.workspace_inodes:
                raise WorkerError("Source material exceeds the workspace budget")
            target = root / "source" / validated
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            files.append((target, content, mode))
        if handoff.directory.parent.resolve(strict=True) != handoff.directory.parent:
            raise WorkerError("Workspace handoff has an aliased parent")
        handoff.directory.mkdir(mode=0o700)
        artifacts.publish_new_file(self._cwd, intent, handoff.intent_bytes())
        request = root / "request.json"
        retention_deadline = min(deadline, time.monotonic() + supervisor.HANDOFF_SETUP_SECONDS)
        request.write_text(json.dumps({**json.loads(request.read_bytes()), "handoff_deadline": retention_deadline,
                                       "project_root": str(self._cwd)}), encoding="utf-8")
        holder = subprocess.Popen(
            [str(PYTHON), "-I", "-S", "-B", str(root / "supervisor.py"), "--hold", str(root),
             str(handoff.directory), unit],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True, env=env, cwd="/",
        )
        try:
            while not (root / "handoff-listening").is_file():
                self._check_cancelled()
                if holder.poll() is not None or time.monotonic() >= retention_deadline:
                    raise WorkerError("Workspace retention was not established before deadline")
                time.sleep(POLL_SECONDS)
            # Keep sensitive snapshots covered by the holder before the service exists.
            for target, content, mode in files:
                with target.open("xb") as stream:
                    stream.write(content)
                target.chmod(mode)
            return holder
        except BaseException:
            self._release_holder(holder, unit)
            raise

    @staticmethod
    def _release_holder(holder: subprocess.Popen, unit: str) -> None:
        # EOF cancels setup. After descriptor transfer, the holder owns capture
        # and ignores this pipe until the cgroup has drained.
        holder.stdin.close()
        if supervisor.cgroup_empty(supervisor.unit_cgroup(unit)):
            try:
                holder.wait(timeout=CLEANUP_SECONDS)
                return
            except subprocess.TimeoutExpired:
                pass
        threading.Thread(target=holder.wait, daemon=True).start()

    def _prepare(self, root: Path, argv: Sequence[str], has_prompt: bool, deadline: float, source: bytes) -> None:
        inputs = root / "inputs"
        (inputs / "project").mkdir(parents=True)
        for name in self._inputs:
            (inputs / name).parent.mkdir(parents=True, exist_ok=True)
        mounts = []
        for index, item in enumerate((self._profile.program, *self._profile.dependencies)):
            path = root / f"runtime-{index}"
            _pinned_file(item.source, item.sha256, copy_to=path,
                         executable=index == 0 or item.destination == "/lib64/ld-linux-x86-64.so.2")
            mounts.append((str(path), item.destination))
        command = [self._profile.program.destination, *argv[1:]]
        if self._profile.fake_provider_digest is not None:
            python = root / "fixture-python"
            _pinned_file(PYTHON, HOST_PINS[PYTHON], copy_to=python, executable=True)
            mounts.append((str(python), "/bin/fixture-python"))
            command = ["/bin/fixture-python", "-I", "-B", "-S", f"/inputs/{FAKE_PROVIDER_SCRIPT}",
                       str(FAKE_PROVIDER_PORT), *command]
        (root / "request.json").write_text(json.dumps({
            "argv": command, "mounts": mounts, "has_prompt": has_prompt,
            "deadline": deadline, "limits": asdict(self._profile.limits),
            "runner_pid": os.getpid(), "runner_started": supervisor.process_start_time(os.getpid()),
        }), encoding="utf-8")
        (root / "supervisor.py").write_bytes(source)

    def _service_command(self, root: Path, unit: str, deadline: float) -> list[str]:
        limits = self._profile.limits
        duration = max(1, math.ceil(deadline - time.monotonic()) + CLEANUP_SECONDS)
        return [
            str(SYSTEMD_RUN), "--user", "--quiet", "--wait", "--pipe", "--collect",
            f"--unit={unit}", "--slice=app.slice", "--service-type=exec",
            f"--property=TasksMax={limits.tasks}", f"--property=MemoryMax={limits.memory_bytes}",
            "--property=MemorySwapMax=0", f"--property=CPUQuota={limits.cpu_percent}%",
            "--property=CPUQuotaPeriodSec=100ms", "--property=OOMPolicy=continue",
            "--property=UMask=0022",
            "--property=KillMode=control-group", "--property=SendSIGKILL=yes",
            "--working-directory=/", f"--property=TimeoutStartSec={duration}s",
            "--property=TimeoutStopSec=1s", f"--property=RuntimeMaxSec={duration}s",
            "--property=UnsetEnvironment=LD_PRELOAD LD_AUDIT LD_LIBRARY_PATH GLIBC_TUNABLES",
            "--property=PrivateUsers=yes",
            "--property=TemporaryFileSystem=/var/tmp:rw,nosuid,nodev,noexec"
            f",size={limits.workspace_bytes},nr_inodes={limits.workspace_inodes}",
            str(PYTHON), "-I", "-S", "-B", str(root / "supervisor.py"), str(root), unit,
        ]

    def _supervise(
        self, process: subprocess.Popen, root: Path, unit: str, env: dict[str, str],
        deadline: float, argv: Sequence[str], timeout: float,
    ) -> None:
        cgroup = supervisor.unit_cgroup(unit)
        authorised = False
        try:
            while process.poll() is None:
                self._check_cancelled()
                if time.monotonic() >= deadline + (CLEANUP_SECONDS if authorised else 0):
                    raise subprocess.TimeoutExpired(argv, timeout)
                if not authorised and (root / "ready").is_file():
                    supervisor.verify_cgroup(cgroup, asdict(self._profile.limits))
                    authorised = True
                    process.stdin.write(b"1")
                    process.stdin.flush()
                time.sleep(POLL_SECONDS)
        finally:
            try:
                process.stdin.close()
            finally:
                self._finish_unit(process, cgroup, unit, env, authorised)
        if process.returncode != 0 or not authorised:
            failure = root / "setup-error"
            detail = failure.read_text(encoding="utf-8") if failure.is_file() else f"systemd-run exit {process.returncode}"
            raise WorkerError(f"Restricted worker did not return a trusted completion: {detail}")

    @staticmethod
    def _finish_unit(
        process: subprocess.Popen, cgroup: Path, unit: str, env: dict[str, str], authorised: bool,
    ) -> None:
        cleanup_error = None
        if process.poll() is None:
            try:
                process.wait(timeout=CLEANUP_SECONDS)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None or not supervisor.cgroup_empty(cgroup):
            try:
                subprocess.run([str(SYSTEMCTL), "--user", "stop", unit], env=env, cwd="/",
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=CLEANUP_SECONDS, check=False)
            except (OSError, subprocess.SubprocessError) as exc:
                cleanup_error = exc
            if process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=CLEANUP_SECONDS)
                except (OSError, subprocess.SubprocessError) as exc:
                    cleanup_error = exc
        deadline = time.monotonic() + CLEANUP_SECONDS
        # The manager can finish the stop job before cgroup.events reflects the last exit.
        while not supervisor.cgroup_empty(cgroup):
            if time.monotonic() >= deadline:
                error = ContainmentUnknown if authorised else WorkerError
                raise error("Could not verify that the restricted worker cgroup is empty") from cleanup_error
            time.sleep(POLL_SECONDS)
        if process.poll() is None:
            raise WorkerError("Could not reap the restricted worker service client") from cleanup_error

    def _result(
        self, root: Path, argv: Sequence[str], timeout: float, deadline: float,
    ) -> subprocess.CompletedProcess[bytes]:
        completion = root / "result.json"
        if not completion.is_file():
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            raise WorkerError("Restricted worker completion is unavailable")
        state = json.loads(completion.read_bytes())
        if state["status"] == "output":
            raise WorkerError("Restricted worker exceeded the combined stdout and stderr limit")
        if state["status"] not in {"exited", "timeout"} or type(state["returncode"]) is not int:
            raise WorkerError("Invalid restricted worker completion")
        output, stderr = root / "stdout", root / "stderr"
        if output.stat().st_size + stderr.stat().st_size > self._profile.limits.output_bytes:
            raise WorkerError("Restricted worker output exceeded the verified budget")
        stdout, diagnostics = output.read_bytes(), stderr.read_bytes()
        if state["status"] == "timeout" or time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(argv, timeout, output=stdout, stderr=diagnostics)
        return subprocess.CompletedProcess(argv, state["returncode"], stdout, diagnostics)
