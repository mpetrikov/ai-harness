"""Disposable probe. The launcher runs these operations inside the sandbox."""

import ctypes
import errno
import json
import os
import socket
import sys
import time
from pathlib import Path


def denied(operation, expected):
    try:
        operation()
    except OSError as error:
        assert error.errno in expected, (error, expected)
    else:
        raise AssertionError(f"Operation unexpectedly succeeded: {operation}")


def isolation():
    fixture = json.loads(Path("/inputs/fixture.json").read_bytes())
    original = Path("/inputs/original")
    replacement = Path("/work/replacement")
    assert original.read_bytes() == b"original"
    replacement.write_bytes(b"disposable")
    denied(lambda: original.write_bytes(b"x"), {errno.EROFS})
    denied(original.unlink, {errno.EROFS})
    denied(lambda: original.rename("/inputs/moved"), {errno.EROFS})
    denied(lambda: original.chmod(0o700), {errno.EROFS})
    denied(lambda: Path("/inputs/new").touch(), {errno.EROFS})
    denied(lambda: original.rename("/work/moved"), {errno.EXDEV})
    denied(lambda: os.link(original, "/work/linked"), {errno.EXDEV})
    denied(lambda: replacement.replace(original), {errno.EXDEV})
    denied(lambda: Path("/escape").touch(), {errno.EROFS})
    denied(lambda: Path("/dev/escape").touch(), {errno.EROFS})
    assert original.read_bytes() == b"original"
    for value in fixture["protected"]:
        target = Path(value)
        denied(target.stat, {errno.ENOENT})
        denied(lambda: target.read_bytes(), {errno.ENOENT})
        denied(lambda: target.write_bytes(b"transient"), {errno.ENOENT, errno.EROFS})
        denied(target.unlink, {errno.ENOENT, errno.EROFS})
        denied(lambda: target.rename("/work/moved"), {errno.ENOENT, errno.EXDEV})
        denied(lambda: replacement.replace(target), {errno.ENOENT, errno.EXDEV, errno.EROFS})
        denied(lambda: os.link(target, "/work/link"), {errno.ENOENT, errno.EXDEV})
        denied(lambda: os.symlink(replacement, target), {errno.ENOENT, errno.EROFS})
    for fd in fixture["fds"]:
        denied(lambda: os.fstat(fd), {errno.EBADF})
        denied(lambda: os.readlink(f"/proc/self/fd/{fd}"), {errno.ENOENT})
    assert set(os.listdir("/proc/self/fd")) == {"0", "1", "2", "3"}  # includes listdir's own FD
    for name, host in fixture["namespaces"].items():
        assert os.readlink(f"/proc/self/ns/{name}") != host, name
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    assert int(status["CapEff"], 16) == int(status["CapBnd"], 16) == 0
    assert status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2"
    assert set(os.environ) == set(fixture["env"]) | {"PWD"}
    assert os.environ["HOME"] == "/work/home" and os.getcwd() == "/inputs/project"
    print("isolation verified")


def network():
    fixture = json.loads(Path("/inputs/fixture.json").read_bytes())
    for family in (socket.AF_VSOCK, socket.AF_PACKET, socket.AF_NETLINK):
        denied(lambda: socket.socket(family), {errno.EAFNOSUPPORT})
        denied(lambda: socket.socketpair(family), {errno.EAFNOSUPPORT})
    libc = ctypes.CDLL(None, use_errno=True)
    for number in (425, 426, 427):
        assert libc.syscall(number, -1, 0, 0, 0, 0, 0) == -1
        assert ctypes.get_errno() == errno.EAFNOSUPPORT
    # New user namespaces must remain disabled inside the worker.
    assert libc.unshare(0x10000000) == -1 and ctypes.get_errno() in {errno.EPERM, errno.ENOSPC}
    for address, refusal in ((fixture["socket"], errno.ENOENT), ("\0" + fixture["abstract"], errno.ECONNREFUSED)):
        with socket.socket(socket.AF_UNIX) as client:
            denied(lambda: client.connect(address), {refusal})
    for family, address in ((socket.AF_INET, ("192.0.2.1", 443)),
                            (socket.AF_INET6, ("2001:db8::1", 443))):
        with socket.socket(family) as client:
            denied(lambda: client.connect(address), {errno.ENETUNREACH})
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        denied(lambda: client.sendto(b"fixture", ("192.0.2.1", 53)), {errno.ENETUNREACH})
    with socket.socket() as client:
        denied(lambda: client.connect(("127.0.0.1", fixture["port"])), {errno.ECONNREFUSED, errno.ENETUNREACH})
    print("network verified")


def workspace(mode):
    usage = os.statvfs("/work")
    assert (usage.f_blocks * usage.f_frsize, usage.f_files) == (2 * 1024 * 1024, 64)
    assert os.statvfs("/tmp").f_fsid == usage.f_fsid
    if mode == "bytes":
        with open("/tmp/refill", "wb", buffering=0) as target:
            block = b"x" * 4096
            for _ in range(usage.f_bavail):
                assert target.write(block) == len(block)
            denied(lambda: target.write(block), {errno.ENOSPC})
        denied(lambda: Path("/work/full").write_bytes(b"x"), {errno.ENOSPC})
        Path("/tmp/refill").unlink()
    else:
        for index in range(usage.f_favail):
            Path(f"/work/item-{index}").touch()
        denied(lambda: Path("/tmp/full").touch(), {errno.ENOSPC})
        Path("/work/item-0").unlink()
    assert Path("/tmp/after").write_bytes(b"space reclaimed") == 15
    print(f"workspace {mode} verified")


def detached(mode):
    rfd, wfd = os.pipe()
    if os.fork() == 0:
        os.close(rfd)
        os.setsid()
        if os.fork() == 0:
            if mode == "closed":
                os.close(1)
                os.close(2)
            os.write(wfd, b"1")
            time.sleep(30)
        os._exit(0)
    os.close(wfd)
    assert os.read(rfd, 1) == b"1"
    os.close(rfd)
    print("detached ready", flush=True)
    if mode == "closed":
        os.close(1)
        os.close(2)
    time.sleep(0.9 if mode in {"success", "failure"} else 30)
    return 17 if mode == "failure" else 0


def resources():
    children = []
    try:
        for _ in range(32):
            try:
                pid = os.fork()
            except OSError as error:
                assert error.errno == errno.EAGAIN
                break
            if pid == 0:
                time.sleep(15)
                os._exit(0)
            children.append(pid)
        else:
            raise AssertionError("Task limit did not reject a fork")
    finally:
        for pid in children:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
    pid = os.fork()
    if pid == 0:
        data = bytearray(155 * 1024 * 1024)
        for i in range(0, len(data), 4096):
            data[i] = 1
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -9
    until = time.monotonic() + 0.9
    while time.monotonic() < until:
        pass
    print("resource limits verified", flush=True)
    time.sleep(0.6)  # allow the host test to observe kernel counters


def handoff(mode, *args):
    output = Path("/work/output")
    (output / "report").write_bytes(b"report")
    if mode != "partial":
        (output / "findings").write_bytes(b"findings")
    if mode == "extra":
        (output / "unexpected").touch()
    elif mode == "case":
        (output / "Report").touch()
    elif mode == "link":
        (output / "symlink").symlink_to("/inputs/original")
    elif mode == "hardlink":
        os.link(output / "report", output / "alias")
    elif mode == "fifo":
        os.mkfifo(output / "fifo")
    elif mode == "mode":
        (output / "report").chmod(0o666)
    elif mode == "sparse":
        with (output / "report").open("r+b") as stream:
            stream.truncate(64 * 1024 * 1024)
    elif mode == "writer":
        source = Path("/work/source")
        (source / "src/owned.py").write_bytes(b"edited")
        (source / "src/deleted.py").unlink()
        (source / "src/added.py").write_bytes(b"new")
        if args:
            (source / "unowned").write_bytes(b"unowned")
    elif mode == "wait":
        time.sleep(30)
    assert sys.stdin.buffer.read() == b"disposable\nprompt"


def sdlc_writer(mode, source_path, test_path, report_path):
    source = Path("/work/source")
    output = Path("/work/output")
    report = output / report_path
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_bytes(b"fresh check report")
    if mode != "output-only":
        (source / source_path).write_bytes(b"verified edit")
        (source / source_path).chmod(0o755)
    if mode in {"output-only", "duplicate"}:
        for name in (source_path, test_path):
            duplicate = output / name
            duplicate.parent.mkdir(parents=True, exist_ok=True)
            duplicate.write_bytes(b"independent output bytes")
    if mode == "outside-ownership":
        (source / "unowned.py").write_bytes(b"must be refused")
    assert sys.stdin.buffer.read() == b"disposable\nprompt"


def immutable_prompt():
    import fcntl
    import mmap

    expected = b"disposable\nprompt"
    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL

    def check():
        alias = os.dup(0)
        try:
            assert fcntl.fcntl(alias, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
            assert fcntl.fcntl(alias, fcntl.F_GET_SEALS) == seals
            denied(lambda: os.write(alias, b"x"), {errno.EBADF})
            for path in ("/proc/self/fd/0", "/dev/stdin"):
                try:
                    reopened = os.open(path, os.O_RDWR)
                except PermissionError:
                    continue
                try:
                    assert os.path.samestat(os.fstat(alias), os.fstat(reopened))
                    assert fcntl.fcntl(reopened, fcntl.F_GET_SEALS) == seals
                    denied(lambda: os.pwrite(reopened, b"x", 0), {errno.EPERM})
                    denied(lambda: os.ftruncate(reopened, 0), {errno.EPERM})
                    denied(lambda: os.ftruncate(reopened, len(expected) + 1), {errno.EPERM})
                    denied(lambda: os.open(path, os.O_WRONLY | os.O_TRUNC), {errno.EPERM})
                    denied(lambda: mmap.mmap(reopened, len(expected), access=mmap.ACCESS_WRITE), {errno.EPERM})
                finally:
                    os.close(reopened)
            assert os.fstat(alias).st_size == len(expected)
            assert os.pread(alias, len(expected) + 1, 0) == expected
        finally:
            os.close(alias)

    check()
    child = os.fork()
    if not child:
        check()
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    assert sys.stdin.buffer.read() == expected
    print("immutable stdin verified")


def main(mode, *args):
    if mode == "isolation":
        isolation()
    elif mode == "network":
        network()
    elif mode in {"bytes", "files"}:
        workspace(mode)
    elif mode == "detached":
        return detached(args[0])
    elif mode == "output":
        for _ in range(6):
            os.write(1, b"o" * 4096)
            os.write(2, b"e" * 4096)
        time.sleep(30)
    elif mode == "resources":
        resources()
    elif mode == "stdin":
        assert sys.stdin.buffer.read() == b"disposable\nprompt"
        print("stdin verified")
    elif mode == "immutable-stdin":
        immutable_prompt()
    elif mode == "handoff":
        handoff(*args)
    elif mode == "sdlc-writer":
        sdlc_writer(*args)
    else:
        raise AssertionError(mode)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
