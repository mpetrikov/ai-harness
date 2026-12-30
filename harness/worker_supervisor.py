"""Trusted entry point inside the transient worker service."""

import errno
import hashlib
import json
import os
import runpy
import select
import selectors
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path


CGROUP_ROOT = Path("/sys/fs/cgroup")
WORKSPACE = Path("/var/tmp")
HANDOFF_SETUP_SECONDS = 5
NAMESPACES = ("user", "ipc", "pid", "net", "uts", "cgroup")
SANDBOX_OPTIONS = (
    "--disable-userns", "--assert-userns-disabled", "--hostname", "harness-worker",
    "--cap-drop", "ALL", "--new-session", "--die-with-parent", "--clearenv",
    "--proc", "/proc", "--dev", "/dev", "--remount-ro", "/dev",
)
WORKER_ENV = {
    "PATH": "/bin", "LC_ALL": "C.UTF-8", "HOME": "/work/home", "TMPDIR": "/tmp",
    "XDG_CONFIG_HOME": "/work/config", "XDG_DATA_HOME": "/work/data",
    "XDG_CACHE_HOME": "/work/cache", "XDG_STATE_HOME": "/work/state",
    "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true",
    "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
    "OPENCODE_DISABLE_PROJECT_CONFIG": "true", "OPENCODE_CONFIG": "/inputs/opencode.json",
}


def seccomp_bytes() -> bytes:
    # Linux x86-64 seccomp_data. Reject other ABIs and x32 syscall numbers.
    # socket/socketpair share the domain check. Block all io_uring entry points.
    kill, permit, refuse = 0x80000000, 0x7fff0000, 0x00050000 | errno.EAFNOSUPPORT
    program = [
        (0x20, 0, 0, 4), (0x15, 1, 0, 0xc000003e), (0x06, 0, 0, kill),
        (0x20, 0, 0, 0), (0x45, 0, 1, 0x40000000), (0x06, 0, 0, kill),
        (0x15, 5, 0, 41), (0x15, 4, 0, 53),
        (0x15, 7, 0, 425), (0x15, 6, 0, 426), (0x15, 5, 0, 427),
        (0x06, 0, 0, permit),
        (0x20, 0, 0, 16),
        (0x15, 3, 0, socket.AF_UNIX), (0x15, 2, 0, socket.AF_INET), (0x15, 1, 0, socket.AF_INET6),
        (0x06, 0, 0, refuse), (0x06, 0, 0, permit),
    ]
    return b"".join(struct.pack("=HBBI", *instruction) for instruction in program)


def unit_cgroup(unit: str) -> Path:
    uid = os.getuid()
    return CGROUP_ROOT / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice" / unit


def process_start_time(pid: int) -> str:
    # proc_pid_stat field 22. The bracketed comm field can itself contain spaces or ')'.
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def _open_runner(request: dict) -> int | None:
    pid = request["runner_pid"]
    try:
        owner = os.pidfd_open(pid)
    except ProcessLookupError:
        return None
    try:
        if process_start_time(pid) == request["runner_started"]:
            return owner
    except FileNotFoundError:
        pass
    except BaseException:
        os.close(owner)
        raise
    os.close(owner)
    return None


def verify_cgroup(cgroup: Path, limits: dict[str, int]) -> None:
    expected = {
        "cgroup.type": "domain", "pids.max": str(limits["tasks"]), "memory.max": str(limits["memory_bytes"]),
        "memory.swap.max": "0", "memory.oom.group": "0", "cpu.max": f"{1000 * limits['cpu_percent']} 100000",
    }
    for name, value in expected.items():
        if (cgroup / name).read_text().strip() != value:
            raise RuntimeError(f"Worker cgroup constraint mismatch: {name}")


def cgroup_empty(cgroup: Path) -> bool:
    try:
        return "populated 0" in (cgroup / "cgroup.events").read_text().splitlines()
    except FileNotFoundError:
        # The manager may remove a drained transient cgroup before the runner reads it.
        return (CGROUP_ROOT / "cgroup.controllers").is_file() and not cgroup.exists()
    except OSError:
        return False


def _verify_mounts(root: Path, limits: dict[str, int]) -> None:
    usage = os.statvfs(WORKSPACE)
    if (usage.f_frsize * usage.f_blocks != limits["workspace_bytes"]
            or usage.f_files != limits["workspace_inodes"]):
        raise RuntimeError("Worker workspace quota mismatch")
    found_workspace = False
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        _, _, _, subroot, destination, options, *_ = before.split()
        if destination.startswith((str(root) + "/", str(WORKSPACE) + "/")):
            raise RuntimeError("Unexpected nested mount inside a worker input or workspace")
        if destination == str(WORKSPACE):
            found_workspace = (subroot == "/" and after.split()[0] == "tmpfs"
                               and {"rw", "nosuid", "nodev", "noexec"} <= set(options.split(",")))
    if not found_workspace or any(WORKSPACE.iterdir()):
        raise RuntimeError("Worker workspace is not a fresh private tmpfs")


def _command(root: Path, request: dict, filter_fd: int) -> list[str]:
    argv = ["/usr/bin/bwrap", *(f"--unshare-{name}" for name in NAMESPACES), *SANDBOX_OPTIONS,
            "--ro-bind", str(root / "inputs"), "/inputs", "--bind", str(WORKSPACE), "/work",
            "--symlink", "work/tmp", "/tmp"]
    for source, destination in request["mounts"]:
        argv.extend(("--ro-bind", source, destination))
    for key, value in WORKER_ENV.items():
        argv.extend(("--setenv", key, value))
    return [*argv, "--remount-ro", "/", "--chdir", "/inputs/project", "--seccomp", str(filter_fd),
            "--", *request["argv"]]


def _file_stamp(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _capture(fd: int, write, limits: dict) -> None:
    # The worker's filesystem is already quiescent. Read only the handoff
    # subtrees. Store bytes under runner-chosen names, never worker paths.
    from unicodedata import normalize

    directories = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    device = os.fstat(fd).st_dev
    files, errors, captured_directories = {}, [], []
    remaining = limits["workspace_bytes"]
    entries = limits["workspace_inodes"]

    def visit(parent: int, name: str, path: str, depth: int) -> None:
        nonlocal remaining, entries
        entries -= 1
        if entries < 0 or depth > 32:
            raise RuntimeError("Worker output tree exceeds its entry or depth budget")
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if info.st_dev != device:
                raise RuntimeError("Unexpected output mount")
            if info.st_uid != os.geteuid():
                raise RuntimeError(f"Unexpected output owner: {info.st_uid}")
            if info.st_mode & 0o7022:
                raise RuntimeError(f"Unsupported output mode: {stat.S_IMODE(info.st_mode):o}")
            if stat.S_ISDIR(info.st_mode):
                captured_directories.append(path)
                child = os.open(name, directories, dir_fd=parent)
                try:
                    if _file_stamp(info) != _file_stamp(os.fstat(child)):
                        raise RuntimeError("Output directory changed")
                    names = sorted(os.listdir(child))
                    aliases = set()
                    for entry in names:
                        key = normalize("NFC", entry.casefold())
                        if (key in aliases or key in {".git", ".harness"} or entry.endswith((".", " "))
                                or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in entry)
                                or any(c in entry for c in "\\:")):
                            errors.append(f"Invalid or aliased output name: {path}/{entry!r}")
                            continue
                        aliases.add(key)
                        visit(child, entry, f"{path}/{entry}", depth + 1)
                    if _file_stamp(info) != _file_stamp(os.fstat(child)):
                        raise RuntimeError("Output directory changed")
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= remaining:
                file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(file_fd, "rb") as stream:
                    if _file_stamp(info) != _file_stamp(os.fstat(file_fd)):
                        raise RuntimeError("Output file changed before capture")
                    data = stream.read(info.st_size + 1)
                    if (len(data) != info.st_size or _file_stamp(info) != _file_stamp(os.fstat(file_fd))
                            or _file_stamp(info) != _file_stamp(os.stat(name, dir_fd=parent, follow_symlinks=False))):
                        raise RuntimeError("Output file changed during capture")
                blob = f"blob-{len(files)}"
                write(blob, data)
                remaining -= len(data)
                files[path] = {"blob": blob, "size": len(data), "mode": stat.S_IMODE(info.st_mode),
                               "sha256": hashlib.sha256(data).hexdigest()}
            else:
                raise RuntimeError("Unsupported file type, link count, or logical size")
        except (OSError, RuntimeError) as error:
            errors.append(f"{path}: {error}")

    for subtree in ("output", "source"):
        if subtree in os.listdir(fd):
            try:
                if not stat.S_ISDIR(os.stat(subtree, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise RuntimeError(f"Invalid handoff subtree: {subtree}")
                visit(fd, subtree, subtree, 0)
            except (OSError, RuntimeError) as error:
                errors.append(str(error))
    write("capture.json", json.dumps({
        "files": files, "errors": errors, "directories": captured_directories,
    }).encode())


def _discard_staging(root: Path, original: os.stat_result) -> None:
    # Only the private, disposable staging directory belongs to this helper.
    # The attempt directory and quarantine must survive for reconciliation.
    if (root.parent != Path("/tmp") or not root.name.startswith("harness-worker-")
            or not stat.S_ISDIR(original.st_mode) or original.st_uid != os.getuid()
            or stat.S_IMODE(original.st_mode) != 0o700):
        raise RuntimeError("Refusing to remove unverified worker staging")
    try:
        if os.path.samestat(root.lstat(), original):
            shutil.rmtree(root)
    except FileNotFoundError:
        pass


def _handoff_ready(control: selectors.BaseSelector, target: socket.socket, deadline: float) -> bool:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    control.register(target, selectors.EVENT_READ)
    try:
        events = {key.fileobj for key, _ in control.select(remaining)}
        return events == {target} and time.monotonic() < deadline
    finally:
        control.unregister(target)


def _handoff_holder(root: Path, destination: Path, unit: str) -> None:
    request = json.loads((root / "request.json").read_bytes())
    original = root.lstat()
    owner = _open_runner(request)
    if owner is None:
        _discard_staging(root, original)
        return
    cgroup = unit_cgroup(unit)
    deadline = request["handoff_deadline"]
    armed = False
    drained = False
    fds = []
    try:
        quarantine = destination.lstat()
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener, selectors.DefaultSelector() as control:
            listener.bind(str(root / "handoff.sock"))
            listener.listen(1)
            listener.setblocking(False)
            control.register(owner, selectors.EVENT_READ)
            control.register(0, selectors.EVENT_READ)
            (root / "handoff-listening").touch(exist_ok=False)
            if not _handoff_ready(control, listener, deadline):
                return
            with listener.accept()[0] as connection:
                connection.setblocking(False)
                if not _handoff_ready(control, connection, deadline):
                    return
                data, fds, flags, _ = socket.recv_fds(connection, 2, 1)
                if data != b"fd" or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) != 1:
                    raise RuntimeError("Invalid workspace descriptor handoff")
                verify_cgroup(cgroup, request["limits"])
                (root / "handoff-armed").touch(exist_ok=False)
                armed = True
                try:
                    connection.sendall(b"1")
                except OSError:
                    # A lost acknowledgment must not discard a retained mount.
                    pass
        # Keep the mount pinned after cancellation or owner loss, even if
        # writer termination is unknown. Only a drained cgroup permits capture.
        while not cgroup_empty(cgroup):
            time.sleep(0.1)
        drained = True
        publish = runpy.run_path(str(root / "artifacts.py"))["publish_new_file"]
        project = Path(request["project_root"])
        relative = destination.relative_to(project)

        def write(name: str, data: bytes) -> None:
            if destination.resolve(strict=True) != destination or not os.path.samestat(destination.lstat(), quarantine):
                raise ValueError("Workspace quarantine changed before capture")
            publish(project, relative / name, data)

        _capture(fds[0], write, request["limits"])
    finally:
        try:
            for fd in fds:
                os.close(fd)
            # Without a retained descriptor the service can never launch.
            # After transfer, only remove abandoned staging after writers stop.
            if not armed or (drained and select.select([owner], [], [], 0)[0]):
                _discard_staging(root, original)
        finally:
            os.close(owner)


def _offer_workspace(root: Path, request: dict) -> None:
    (WORKSPACE / "output").mkdir(mode=0o700)
    source = root / "source"
    if source.is_dir():
        shutil.copytree(source, WORKSPACE / "source")
    fd = os.open(WORKSPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
            remaining = request["handoff_deadline"] - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Workspace handoff setup deadline expired")
            connection.settimeout(remaining)
            connection.connect(str(root / "handoff.sock"))
            socket.send_fds(connection, [b"fd"], [fd])
            if connection.recv(1) != b"1":
                raise RuntimeError("The runner did not retain the attempt workspace")
    finally:
        os.close(fd)


def _collect(process: subprocess.Popen, owner: int, budget: int, deadline: float) -> tuple[str, bytes, bytes]:
    stdout, stderr = bytearray(), bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(0, selectors.EVENT_READ)
        ready.register(owner, selectors.EVENT_READ)
        ready.register(process.stdout, selectors.EVENT_READ, stdout)
        ready.register(process.stderr, selectors.EVENT_READ, stderr)
        while len(ready.get_map()) > 2 or process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout", bytes(stdout), bytes(stderr)
            for event, _ in ready.select(min(remaining, 0.05)):
                if event.fd in (0, owner):
                    return "cancelled", b"", b""
                allowance = budget - len(stdout) - len(stderr)
                chunk = os.read(event.fd, min(64 * 1024, allowance + 1))
                if not chunk:
                    ready.unregister(event.fd)
                elif len(chunk) > allowance:
                    return "output", b"", b""
                else:
                    event.data.extend(chunk)
    return "exited", bytes(stdout), bytes(stderr)


@contextmanager
def _sealed_memfd(name: str, content: bytes):
    import fcntl

    fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        with os.fdopen(os.dup(fd), "wb") as stream:
            stream.write(content)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _worker_input(root: Path, has_prompt: bool):
    if not has_prompt:
        with Path("/dev/null").open("rb") as stream:
            yield stream
        return
    prompt = root / "prompt"
    with _sealed_memfd("harness-worker-prompt", prompt.read_bytes()) as fd:
        prompt.unlink()
        with Path(f"/proc/self/fd/{fd}").open("rb") as stream:
            yield stream


def _start(root: Path, request: dict, cgroup: Path, owner: int) -> None:
    with (_sealed_memfd("harness-worker-seccomp", seccomp_bytes()) as filter_fd,
          _worker_input(root, request["has_prompt"]) as data):
        child = subprocess.Popen(
            _command(root, request, filter_fd), stdin=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}, cwd="/", close_fds=True, pass_fds=(filter_fd,),
        )
        try:
            with child.stdout, child.stderr:
                status, stdout, stderr = _collect(child, owner, request["limits"]["output_bytes"], request["deadline"])
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=1)
    until = time.monotonic() + 1
    while (cgroup / "cgroup.procs").read_text().splitlines() != [str(os.getpid())]:
        if time.monotonic() >= until:
            raise RuntimeError("Worker cgroup still contains processes after Bubblewrap exited")
        time.sleep(0.01)
    if status == "cancelled":
        if "handoff_deadline" not in request:
            shutil.rmtree(root)
    else:
        (root / "stdout").write_bytes(stdout)
        (root / "stderr").write_bytes(stderr)
        (root / "result.json").write_text(json.dumps({"status": status, "returncode": child.returncode}),
                                         encoding="utf-8")


def _serve(root: Path, unit: str) -> None:
    request = json.loads((root / "request.json").read_bytes())
    cgroup = unit_cgroup(unit)
    relative = cgroup.relative_to(CGROUP_ROOT).as_posix()
    if Path("/proc/self/cgroup").read_text().strip() != f"0::/{relative}":
        raise RuntimeError("Worker supervisor is outside the expected cgroup")
    verify_cgroup(cgroup, request["limits"])
    _verify_mounts(root, request["limits"])
    for directory in ("home", "tmp", "config", "data", "cache", "state"):
        (WORKSPACE / directory).mkdir(mode=0o700)
    handoff = "handoff_deadline" in request
    owner = _open_runner(request)
    if owner is None:
        if not handoff:
            shutil.rmtree(root)
        return
    try:
        if handoff:
            _offer_workspace(root, request)
        with selectors.DefaultSelector() as control:
            control.register(0, selectors.EVENT_READ)
            control.register(owner, selectors.EVENT_READ)
            (root / "ready").touch(exist_ok=False)
            ready = {key.fd for key, _ in control.select(max(0, request["deadline"] - time.monotonic()))}
            if owner in ready:
                if not handoff:
                    shutil.rmtree(root)
                return
            if 0 not in ready:
                return
            launch = os.read(0, 1)
            if not launch or control.select(0):
                if not handoff:
                    shutil.rmtree(root)
                return
        if launch == b"1" and time.monotonic() < request["deadline"]:
            # EOF and owner death are watched while Bubblewrap sets up and runs.
            _start(root, request, cgroup, owner)
    finally:
        os.close(owner)


if __name__ == "__main__":
    if sys.argv[1] == "--hold":
        _handoff_holder(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
        sys.exit(0)
    try:
        _serve(Path(sys.argv[1]), sys.argv[2])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        try:
            (Path(sys.argv[1]) / "setup-error").write_text(str(error), encoding="utf-8")
        except FileNotFoundError:
            # The holder may already have removed expired or orphaned staging.
            pass
        sys.exit(1)
