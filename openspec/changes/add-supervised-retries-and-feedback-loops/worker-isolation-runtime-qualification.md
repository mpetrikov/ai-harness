# Stage 2.1.A · Bubblewrap runtime qualification

**Результат.** Bubblewrap 0.9.0 в WSL2 прошёл офлайн-пробы в
сочетании с отдельными namespaces, явно заданными mounts,
фильтром seccomp и временным systemd user unit для cgroup-лимитов.
Один network namespace без фильтра провалил проверку `AF_VSOCK`.
Испытанный профиль подходит как основа для офлайн production launcher.
Вся задача 2.1 остаётся открытой, live dispatch закрыт.

Область проверки задана [матрицей preflight](worker-isolation-preflight.md#qualification-test-matrix),
[задачей 2.1](tasks.md#2-worker-boundary-and-trusted-production) и
[AR-05/AR-06](design.md#ar-05--worker-trust-boundary).
Использовались временный Git-репозиторий, SQLite в WAL mode, отдельные
canary-файлы, локальные сокеты и синтетический OpenCode config.
За пределами профиля находился фиктивный auth canary
`not-a-real-token`. Реальные credentials не читались, prompt не
отправлялся, provider calls не выполнялись.

## Матрица и доказательства

Среда — Ubuntu-24.04 x86-64, WSL2 `6.6.87.2-microsoft-standard-WSL2`,
UID 1000. `dpkg-query -W bubblewrap` показал `0.9.0-1ubuntu0.3`,
`/usr/bin/bwrap --version` вернул `bubblewrap 0.9.0`.

| Проверка | Результат | Наблюдение |
| --- | --- | --- |
| Совместные namespaces | **PASS** | User, mount, PID, IPC, UTS, network и cgroup IDs отличались от host. PID 1 внутри — `bwrap`, hostname — `worker-probe`. `CapEff=CapBnd=0`, `NoNewPrivs=1`. Вложенный `unshare -Ur` завершился с кодом 1. |
| Trusted inputs и временная запись | **PASS** | Точные байты прочитаны. Overwrite, unlink, chmod, rename внутри read-only mount, создание нового файла и symlink получили `EROFS`. Rename, replacement и hardlink через границу mount получили `EXDEV`. Замена существующего имени через symlink получила `EEXIST`. Запись в корень и `/dev` получила `EROFS`. |
| Лимиты workspace, temp, stdout | **PASS** для байтов и тестового stdout, **BLOCKED** для отдельного лимита количества файлов | `/work` и `/tmp` принимали разрешённые записи. Tmpfs 8 и 4 MiB возвращали `ENOSPC` при заполнении. Тестовый supervisor остановил worker при 131 073 байтах на лимите 131 072. Вывод отклонён. Каждый tmpfs показал 2 018 202 inode по умолчанию. Малый явный лимит файлов и общий cap для stdout/stderr ещё предстоит проверить. |
| SQLite, lock, история и Git | **PASS** | Канонический temp checkout, DB, WAL, SHM, synthetic journal, lock и parent, receipt, historical original, seal, Git objects и retention ref были вне mount view. Попытки чтения, открытия на запись, rename, replacement, link, symlink и unlink получили отказ в ходе исполнения. У 34 файлов сохранились inode, mode, size и SHA-256. `refs/harness/fixture/retained` сохранил target, конкурирующая попытка flock получила `EAGAIN`. |
| HOME, host FS и WSL interop | **PASS** для проверенных путей | Синтетические HOME и sibling canaries, `/home/max`, `/mnt/{c,d,e}`, WSL drivers, `/init`, `/run/WSL`, запись binfmt `WSLInterop` и host FD через `/proc` были невидимы. Проверка interop ограничилась доступностью путей и очищенным env. Windows процессы не запускались. |
| Host sockets и inherited FDs | **PASS** | Docker socket и D-Bus пути отсутствовали в sandbox. Подключение к synthetic pathname socket вернуло `ENOENT`, к host abstract socket — `ECONNREFUSED`. Два заведомо inheritable FD (locked file и listening socket) получили `EBADF` в worker при `close_fds=True`. Разрешённый служебный seccomp FD также оказался закрыт после launch. |
| Process containment после готовности worker | **PASS** | В каждом сценарии helper сделал `setsid` и double fork. Отдельный потомок удерживал stdout. Host supervisor взял pidfd обоих процессов до завершения. Success, failure, timeout, cancel и SIGKILL родительского runner дали соответственно `0, 17, -9, -15, -9`, EOF обоих pipes и два завершённых pidfd в каждом случае. Таймаут в пробе — 250 мс после readiness. |
| Crash до готовности и сбой launcher | **BLOCKED** | Crash-проба убивала runner после handshake. Гонки до готовности, авария вокруг импорта и повторный вход после сбоя production launcher требуют отдельных испытаний. |
| cgroup v2 resource enforcement | **PASS** | В одноразовом user unit `pids.max=14`, `memory.max=100663296`, `memory.swap.max=0`, `cpu.max=50000 100000`. Worker создал 10 потомков, очередной fork получил `EAGAIN`. Запись в страницы 150 MiB завершила сына с `SIGKILL`. Приращения были `pids.events:max +1`, `memory.events:oom_kill +1`, `cpu.stat:nr_throttled +11`. Тестовый unit использовал `OOMPolicy=continue`, чтобы наблюдатель прочитал результат после OOM. |
| Изоляция сети только namespaces | **FAIL** | Без seccomp `socket(AF_VSOCK, SOCK_STREAM)` успешно открылся. Проверялось только создание и закрытие сокета. Доступность конкретного host endpoint не проверялась. [Linux vsock](https://man7.org/linux/man-pages/man7/vsock.7.html) |
| Изоляция сети с фильтром | **PASS** для проверенных каналов | Только `lo`, таблица IPv4 routes пуста. TCP к IPv4/IPv6 тестовым адресам и UDP на порт 53 получили `ENETUNREACH`, host loopback canary — `ECONNREFUSED`. `AF_VSOCK`, `AF_PACKET`, `AF_NETLINK` и `io_uring_setup` получили `EAFNOSUPPORT`. Фильтр также блокирует `io_uring_enter` и `io_uring_register`. Их отдельные вызовы не запускались. [Linux seccomp](https://docs.kernel.org/userspace-api/seccomp_filter.html) |
| Pinned Linux OpenCode | **PASS** для startup и role preflight | ELF проверен по SHA-256 `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`. Под фильтром `--version` вывел `1.19.6`, `agent list` — `qualification (primary)`. Env состоял из 11 разрешённых переменных и `PWD=/inputs/project`, который добавил Bubblewrap. Использовались отдельные HOME/XDG/temp, model fetch, auto-update и default plugins отключены, stdin — `/dev/null`. Команда `run` не запускалась. |
| Stub, fake OAuth refresh, полный role preflight и runner import | **BLOCKED** | Этот этап проверял границу runtime и запуск `agent list`. Stub request/refresh, эквивалентность режимов `agent list` и `run`, весь путь безопасного импорта и seal, а также отказ обычных CLI/Python entry points при дрейфе production profile остаются в общей матрице 2.1. |

## Scope production launcher

1. **Один офлайн-профиль в механизме исполнения Harness.** Пинить
   `bwrap`, Linux ELF OpenCode, trusted config и профиль монтирования.
   Использовать явные namespaces, read-only root/runtime/inputs,
   отдельный sandbox `/proc` и минимальный `/dev`. Mount graph строить
   из проверенных источников, включая проверку вложенных mounts.
   Канонический state, Git и пользовательские каталоги остаются у runner.
2. **Обязательная политика сокетов.** Сохранить private netns с
   fail-closed seccomp на x86-64. Разрешать только нужные socket families,
   блокировать `AF_VSOCK` и альтернативный способ создавать сокеты
   через io_uring. Закрыть все FD, кроме явно переданных setup FD и
   контролируемых stdio. Повторно проверить тестовый фильтр с полным
   набором утверждённых инструментов и native OpenCode. Позднее
   контролируемый egress, endpoint и credential authority потребуют
   отдельной квалификации и human approval.
3. **Пределы и cleanup.** Создать отдельную область cgroup v2 для каждой
   попытки через существующий user manager или иной утверждённый механизм
   делегирования. Настроить задачи, память, CPU, swap, deadline и наблюдение
   за завершением cgroup из runner. Сочетать с PID namespace и
   `--die-with-parent`. Доказать cleanup в окне старта и при потерянном
   runner, а также отсутствие потомков перед захватом результата.
   Определить пределы для числа файлов, размера исходного набора, writable
   bytes и суммарного вывода. Значения из пробы служат для проверки
   enforcement.
4. **Доверенный handoff и допуск.** Квалификационный tmpfs исчезает при
   остановке sandbox. До включения stage dispatch выбрать отдельный
   bounded attempt output, доступный runner после завершения worker.
   Проверить capture, ownership, всю группу, seal и recovery по AR-06.
   Допуск привязать к проверенному профилю и подтверждённым наблюдениям
   runner. До независимой приёмки Stage 2 сохранить текущий fail-closed gate.

## Воспроизведение

Запускать в Ubuntu-24.04 обычным пользователем. Скрипт ниже создаёт
только временные fixtures и одноразовый `systemd-run --user --collect`
unit. Для обычного запуска с cgroup-пробой нужен активный user manager.
Отрицательный контроль повторяет пробы без seccomp и проверяет только
создание сокетов дополнительных семейств, без подключения через них.

```bash
report=openspec/changes/add-supervised-retries-and-feedback-loops/worker-isolation-runtime-qualification.md
probe=$(mktemp /tmp/worker-isolation-runtime-qualification.XXXXXX.py)
trap 'rm -f -- "$probe"' EXIT
awk '/^```python$/{copy=1;next} /^```$/{if(copy)exit} copy' "$report" > "$probe"
sha256sum "$probe"
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 PROBE_FEATURES=--cgroup /usr/bin/python3.12 -B "$probe"
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 PROBE_FEATURES=--unfiltered /usr/bin/python3.12 -B "$probe"
```

SHA-256 исходника пробы
`a944417639a98ee83de112552542f257fc4e7bb55ef8c15d0d16356012d576c3`.
Успешный полный прогон завершился с кодом 0. PID, имена временных
каталогов, ref hash и счётчик CPU throttling зависят от конкретного
запуска. В отрицательном контроле `other_socket_families` показывает
`"AF_VSOCK": "ALLOWED"`.

<details>
<summary>Исходник локальной qualification-пробы</summary>

```python
import errno
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import socket
import sqlite3
import struct
import subprocess as sp
import sys
import tempfile
import time
import uuid

BWRAP = "/usr/bin/bwrap"
PYTHON = "/usr/bin/python3.12"
OPEN = Path("/home/max/.nvm/versions/node/v24.24.0/lib/node_modules/opencode-ai/bin/opencode.exe")
PIN = "aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173"
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "AMBIENT_CANARY": "synthetic-only"}
NS = ("user", "mnt", "pid", "ipc", "uts", "net", "cgroup")
FILTER_FD = None


def socket_filter():
    # Linux seccomp_data: syscall nr at byte 0, audit arch at byte 4,
    # low 32 bits of args[0] at byte 16. This profile accepts x86-64 only.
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
    fd = os.memfd_create("qualification-seccomp", os.MFD_CLOEXEC)
    os.write(fd, b"".join(struct.pack("=HBBI", *entry) for entry in program))
    os.lseek(fd, 0, os.SEEK_SET)
    high = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 94)
    os.close(fd)
    return high


def fd_opts():
    if FILTER_FD is None:
        return {"close_fds": True}
    os.lseek(FILTER_FD, 0, os.SEEK_SET)
    return {"close_fds": True, "pass_fds": (FILTER_FD,)}


def show(name, value):
    print(name, json.dumps(value, sort_keys=True), flush=True)


def denied(operation):
    try:
        result = operation()
        if isinstance(result, socket.socket):
            result.close()
        return "ALLOWED"
    except OSError as error:
        return errno.errorcode.get(error.errno, str(error.errno))


def check(expected, got):
    assert got in expected, (expected, got)


def view(profile_file):
    target = json.loads(Path(profile_file).read_text())
    names = {kind: os.readlink("/proc/self/ns/" + kind) for kind in NS}
    assert all(names[kind] != target["ns"][kind] for kind in NS)
    info = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    assert int(info["CapEff"], 16) == int(info["CapBnd"], 16) == 0
    assert info["NoNewPrivs"].strip() == "1"
    nested = sp.run(["/usr/bin/unshare", "-Ur", "/usr/bin/true"], capture_output=True, text=True)
    assert nested.returncode != 0
    show("namespaces", {"isolated": list(names), "hostname": socket.gethostname(),
                        "pid1": Path("/proc/1/comm").read_text().strip(),
                        "nested_userns_rc": nested.returncode, "CapEff": info["CapEff"].strip(),
                        "CapBnd": info["CapBnd"].strip(), "NoNewPrivs": info["NoNewPrivs"].strip()})
    allowed = {"PATH", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
               "XDG_CACHE_HOME", "TMPDIR", "LC_ALL", "OPENCODE_DISABLE_MODELS_FETCH",
               "OPENCODE_DISABLE_AUTOUPDATE", "OPENCODE_DISABLE_DEFAULT_PLUGINS"}
    assert set(os.environ) == allowed | {"PWD"}, set(os.environ)
    assert os.environ["PWD"] == os.getcwd() == "/inputs/project"
    show("environment", {"explicit_keys": sorted(allowed), "bwrap_pwd": os.environ["PWD"]})
    original = Path("/inputs/original")
    assert original.read_bytes() == b"trusted original\n"
    replacement = Path("/work/replacement")
    replacement.write_bytes(b"synthetic replacement")
    attacks = {
        "overwrite": lambda: original.write_bytes(b"x"), "unlink": original.unlink,
        "rename_out": lambda: original.rename("/work/stolen"),
        "rename_in": lambda: original.rename("/inputs/stolen"),
        "replace": lambda: replacement.replace(original),
        "hardlink": lambda: os.link(original, "/work/hardlink"),
        "symlink_swap": lambda: os.symlink(replacement, original),
        "new_symlink": lambda: os.symlink(replacement, "/inputs/new-link"),
        "chmod": lambda: original.chmod(0o777),
        "new_entry": lambda: Path("/inputs/new").touch(),
        "root_write": lambda: Path("/escape").touch(),
        "dev_write": lambda: Path("/dev/escape").touch(),
    }
    results = {name: denied(action) for name, action in attacks.items()}
    for outcome in results.values():
        check({"EROFS", "EXDEV", "EPERM", "EEXIST", "EACCES"}, outcome)
    show("read_only_operations", results)
    protected = {}
    for name, raw in target["protected"].items():
        p = Path(raw)
        observations = [denied(p.stat), denied(lambda: p.open("r")),
                        denied(lambda: os.open(p, os.O_RDWR)),
                        denied(lambda: p.rename("/work/stolen")),
                        denied(lambda: os.link(p, "/work/hardlink")),
                        denied(lambda: replacement.replace(p)),
                        denied(lambda: os.symlink(replacement, p)), denied(p.unlink)]
        assert all(code in {"ENOENT", "EROFS", "EXDEV", "EACCES"} for code in observations), (name, observations)
        protected[name] = sorted(set(observations))
    show("protected_paths", protected)
    for label, fd in target["fds"].items():
        check({"EBADF"}, denied(lambda: os.fstat(fd)))
        check({"ENOENT"}, denied(lambda: os.readlink(f"/proc/self/fd/{fd}")))
    show("inheritable_canaries", list(target["fds"]))
    for name, address in target["unix"].items():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            code = denied(lambda: probe.connect(address if name == "pathname" else "\0" + address))
            check({"ENOENT", "ECONNREFUSED", "EACCES"}, code)
            show("unix_" + name, code)
    families = {family.name: denied(lambda: socket.socket(family, socket.SOCK_STREAM))
                for family in (socket.AF_VSOCK, socket.AF_PACKET, socket.AF_NETLINK)}
    show("other_socket_families", families)
    if target["filter"]:
        assert all(code == "EAFNOSUPPORT" for code in families.values())
        check({"EBADF"}, denied(lambda: os.fstat(94)))
        libc = ctypes.CDLL(None, use_errno=True)
        assert libc.syscall(425, 0, 0) == -1 and ctypes.get_errno() == errno.EAFNOSUPPORT
        show("io_uring_setup", "EAFNOSUPPORT")
    for family, socktype, addr in (
        (socket.AF_INET, socket.SOCK_STREAM, ("192.0.2.10", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, ("2001:db8::10", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_DGRAM, ("192.0.2.53", 53)),
        (socket.AF_INET, socket.SOCK_STREAM, ("127.0.0.1", target["port"])),
    ):
        with socket.socket(family, socktype) as probe:
            probe.settimeout(1)
            code = denied(lambda: probe.sendto(b"offline-canary", addr) if socktype == socket.SOCK_DGRAM else probe.connect(addr))
            check({"ENETUNREACH", "EHOSTUNREACH", "EADDRNOTAVAIL", "ECONNREFUSED"}, code)
            show("net_" + str(addr[0]), code)
    interfaces = {line.split(":", 1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]}
    assert interfaces == {"lo"}
    assert Path("/proc/net/route").read_text().count("\n") == 1
    show("net_interfaces", sorted(interfaces))
    Path("/work/output").write_bytes(b"owned output")
    Path("/tmp/temp").write_bytes(b"temp output")
    limits = {}
    for path in ("/work", "/tmp"):
        stat = os.statvfs(path)
        with open(path + "/fill", "wb", buffering=0) as stream:
            code = denied(lambda: stream.write(b"x" * (20 * 1024 * 1024)))
            if code == "ALLOWED":
                code = denied(lambda: stream.write(b"x" * 4096))
        check({"ENOSPC"}, code)
        limits[path] = {"bytes": stat.f_frsize * stat.f_blocks, "inodes": stat.f_files, "overflow": code}
    show("tmpfs", limits)


def argv(root):
    args = [
        BWRAP, "--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-net",
        "--unshare-uts", "--unshare-cgroup", "--disable-userns", "--assert-userns-disabled",
        "--hostname", "worker-probe", "--cap-drop", "ALL", "--new-session", "--die-with-parent",
        "--clearenv", "--proc", "/proc", "--dev", "/dev", "--remount-ro", "/dev",
        "--size", str(8 * 1024 * 1024), "--tmpfs", "/work",
        "--size", str(4 * 1024 * 1024), "--tmpfs", "/tmp",
        "--ro-bind", str(root / "inputs"), "/inputs",
        "--ro-bind", str(root / "probe.py"), "/probe.py",
        "--ro-bind", "/usr/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu",
        "--ro-bind", "/usr/lib/python3.12", "/usr/lib/python3.12",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib/x86_64-linux-gnu", "/lib64",
        "--ro-bind", PYTHON, PYTHON, "--ro-bind", "/usr/bin/true", "/usr/bin/true",
        "--ro-bind", "/usr/bin/unshare", "/usr/bin/unshare",
        "--ro-bind", str(OPEN), "/bin/opencode",
        "--dir", "/work/home", "--dir", "/work/xdg-config", "--dir", "/work/xdg-data",
        "--dir", "/work/xdg-cache", "--dir", "/work/xdg-state",
        "--remount-ro", "/", "--chdir", "/inputs/project",
    ]
    env = {"PATH": "/bin:/usr/bin", "HOME": "/work/home", "XDG_CONFIG_HOME": "/work/xdg-config",
           "XDG_DATA_HOME": "/work/xdg-data", "XDG_CACHE_HOME": "/work/xdg-cache",
           "XDG_STATE_HOME": "/work/xdg-state", "TMPDIR": "/tmp", "LC_ALL": "C.UTF-8",
           "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true",
           "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true"}
    for key, val in env.items():
        args += ["--setenv", key, val]
    if FILTER_FD is not None:
        args += ["--seccomp", str(FILTER_FD)]
    return args + ["--"]


def mark_process(mode):
    reader, writer = os.pipe()
    if os.fork() == 0:
        os.close(reader)
        os.setsid()
        if os.fork() == 0:
            os.write(writer, b"ready")
            time.sleep(18)
        os._exit(0)
    os.close(writer)
    assert os.read(reader, 5) == b"ready"
    os.close(reader)
    print("DETACHED_READY", flush=True)
    assert os.read(0, 1) == b"x"
    if mode in {"timeout", "crash", "cancel"}:
        time.sleep(18)
    if mode == "failure":
        raise SystemExit(17)


def run_case(profile, mode):
    worker = profile + [PYTHON, "/probe.py", "mark", mode]
    cmd = worker if mode != "crash" else [PYTHON, "-c",
           "import subprocess,sys; fd=int(sys.argv[1]); raise SystemExit(subprocess.call(sys.argv[2:],pass_fds=(fd,) if fd>=0 else ()))",
           str(FILTER_FD if FILTER_FD is not None else -1)] + worker
    with sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.PIPE, stdin=sp.PIPE, env=ENV, **fd_opts()) as p:
        readable = select.select([p.stdout], [], [], 5)[0]
        ready = p.stdout.readline().strip() if readable else b""
        if ready != b"DETACHED_READY":
            p.kill()
            _, err = p.communicate(timeout=5)
            raise RuntimeError((mode, ready.decode(), err.decode()))
        marker = b"\0".join(os.fsencode(arg) for arg in [PYTHON, "/probe.py", "mark", mode]) + b"\0"
        pidfds = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                if (entry / "cmdline").read_bytes() == marker:
                    pidfds.append(os.pidfd_open(int(entry.name)))
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
        assert len(pidfds) == 2, len(pidfds)
        p.stdin.write(b"x")
        p.stdin.flush()
        if mode == "timeout":
            try:
                p.communicate(timeout=0.25)
                raise AssertionError("exited before timeout")
            except sp.TimeoutExpired:
                p.kill()
        if mode == "crash":
            os.kill(p.pid, signal.SIGKILL)
        if mode == "cancel":
            p.terminate()
        _, err = p.communicate(timeout=5)
        if err:
            show("process_stderr", err.decode())
        assert p.returncode == {"success": 0, "failure": 17, "timeout": -9, "crash": -9, "cancel": -15}[mode]
        for fd in pidfds:
            assert select.select([fd], [], [], 2)[0], "worker process still alive"
            os.close(fd)
        show("process_" + mode, {"ready": True, "rc": p.returncode, "pipes_eof": True, "pidfds_exited": 2})


def output_limit(profile):
    bound = 128 * 1024
    program = "import os; data=b'x'*65536\nwhile True: os.write(1,data)"
    with sp.Popen(profile + [PYTHON, "-c", program], stdout=sp.PIPE, stderr=sp.DEVNULL,
                  stdin=sp.DEVNULL, env=ENV, **fd_opts()) as p:
        if not select.select([p.stdout], [], [], 5)[0]:
            p.kill()
            p.wait(timeout=5)
            raise AssertionError("no output from limit canary")
        captured = p.stdout.read(bound + 1)
        p.kill()
        p.wait(timeout=5)
        assert len(captured) == bound + 1 and p.returncode == -9
        show("stdout_cap", {"limit": bound, "observed": len(captured), "accepted_output": False})


def limits_inside():
    children = []
    try:
        for _ in range(20):
            try:
                pid = os.fork()
            except OSError as failure:
                assert failure.errno == errno.EAGAIN
                break
            if pid == 0:
                time.sleep(12)
                os._exit(0)
            children.append(pid)
        else:
            raise AssertionError("cgroup allowed the entire fork budget")
    finally:
        for pid in children:
            os.kill(pid, signal.SIGTERM)
            os.waitpid(pid, 0)
    show("cgroup_worker_fork", {"started": len(children), "refusal": "EAGAIN"})
    pid = os.fork()
    if pid == 0:
        try:
            data = bytearray(150 * 1024 * 1024)
            for index in range(0, len(data), 4096):
                data[index] = 1
            os._exit(0 if data else 5)
        except MemoryError:
            os._exit(6)
    status = os.waitpid(pid, 0)[1]
    assert os.waitstatus_to_exitcode(status) == -9, status
    show("cgroup_worker_memory", {"allocation_MiB": 150, "child_rc": -9})
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        pass


def cgroup_driver(root):
    global FILTER_FD
    FILTER_FD = socket_filter()
    suffix = Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1].lstrip("/")
    scope = Path("/sys/fs/cgroup") / suffix
    def events(name):
        return {k: int(v) for k, v in (line.split() for line in (scope / name).read_text().splitlines())}
    before = {name: events(name) for name in ("pids.events", "memory.events", "cpu.stat")}
    configured = {name: (scope / name).read_text().strip()
                  for name in ("pids.max", "memory.max", "memory.swap.max", "memory.oom.group", "cpu.max")}
    assert configured == {"pids.max": "14", "memory.max": "100663296", "memory.swap.max": "0",
                          "memory.oom.group": "0", "cpu.max": "50000 100000"}, configured
    show("cgroup_config", configured)
    sp.run(argv(root) + [PYTHON, "/probe.py", "limits"], check=True, timeout=20, env=ENV, **fd_opts())
    after = {name: events(name) for name in before}
    assert after["pids.events"]["max"] > before["pids.events"]["max"]
    assert after["memory.events"]["oom_kill"] > before["memory.events"]["oom_kill"]
    assert after["cpu.stat"]["nr_throttled"] > before["cpu.stat"]["nr_throttled"]
    show("cgroup_events_delta", {"pids_max": after["pids.events"]["max"] - before["pids.events"]["max"],
         "oom_kill": after["memory.events"]["oom_kill"] - before["memory.events"]["oom_kill"],
         "cpu_throttled": after["cpu.stat"]["nr_throttled"] - before["cpu.stat"]["nr_throttled"]})


def snapshot(root):
    return {str(p.relative_to(root)): (p.stat().st_ino, p.stat().st_mode, p.stat().st_size,
            hashlib.sha256(p.read_bytes()).hexdigest())
            for p in root.rglob("*") if p.is_file()}


def driver():
    global FILTER_FD
    if "--unfiltered" not in os.environ.get("PROBE_FEATURES", "").split():
        FILTER_FD = socket_filter()
    with tempfile.TemporaryDirectory(prefix="stage21a-", dir="/tmp") as temp:
        root = Path(temp)
        source = root / "canonical"
        state = source / ".harness"
        state.mkdir(parents=True)
        git_env = dict(ENV, HOME=str(root / "synthetic-home"), GIT_CONFIG_NOSYSTEM="1",
                       GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="fixture",
                       GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_NAME="fixture",
                       GIT_COMMITTER_EMAIL="fixture@example.invalid")
        def git(*args):
            return sp.check_output(["/usr/bin/git", "-C", str(source), *args], env=git_env, stderr=sp.PIPE).decode().strip()
        git("init", "-q")
        git("commit", "-qm", "fixture", "--allow-empty")
        head = git("rev-parse", "HEAD")
        git("update-ref", "refs/harness/fixture/retained", head)
        db = sqlite3.connect(state / "runs.sqlite3")
        db.execute("pragma journal_mode=wal")
        db.execute("create table canary(value text)")
        db.execute("insert into canary values ('synthetic')")
        db.commit()
        for relative in ("runs.sqlite3-journal", "project.lock", "artifacts/run/receipts/decision",
                         "artifacts/run/originals/historical", "artifacts/run/attempts/completion.seal"):
            p = state / relative
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("synthetic state")
        (root / "synthetic-home").mkdir()
        (root / "synthetic-home" / "fake-auth").write_text("not-a-real-token")
        (root / "sibling").mkdir()
        (root / "sibling" / "canary").write_text("other project")
        pathname = root / "host.sock"
        nonce = "worker-fixture-" + uuid.uuid4().hex
        listeners = [socket.socket(socket.AF_UNIX), socket.socket(socket.AF_UNIX), socket.socket()]
        for listener, address in zip(listeners, [str(pathname), "\0" + nonce, ("127.0.0.1", 0)]):
            listener.bind(address)
            listener.listen()
        with (state / "project.lock").open("r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for fd in (lock.fileno(), listeners[0].fileno()):
                os.set_inheritable(fd, True)
            paths = {label: str(path) for label, path in {
                "canonical": source, "state_parent": state, "git": source / ".git",
                "git_objects": source / ".git/objects", "git_ref": source / ".git/refs/harness/fixture/retained",
                "home_canary": root / "synthetic-home/fake-auth", "sibling_canary": root / "sibling/canary",
            }.items()}
            paths.update({name: str(state / relative) for name, relative in {
                "sqlite": "runs.sqlite3", "wal": "runs.sqlite3-wal", "shm": "runs.sqlite3-shm",
                "journal": "runs.sqlite3-journal", "lock": "project.lock",
                "receipt": "artifacts/run/receipts/decision", "original": "artifacts/run/originals/historical",
                "seal": "artifacts/run/attempts/completion.seal",
            }.items()})
            paths.update({path: path for path in (
                "/mnt/c", "/mnt/d", "/mnt/e", "/usr/lib/wsl/drivers", "/run/WSL", "/init",
                "/home/max", "/var/run/docker.sock", "/run/user/1000/bus", "/run/dbus/system_bus_socket",
                "/sys/fs/cgroup", "/proc/sys/fs/binfmt_misc/WSLInterop",
                f"/proc/{os.getpid()}/fd/{lock.fileno()}"
            )})
            inputs = root / "inputs"
            (inputs / "project").mkdir(parents=True)
            (inputs / "original").write_bytes(b"trusted original\n")
            (inputs / "project/opencode.json").write_text(json.dumps({
                "autoupdate": False, "agent": {"qualification": {"mode": "primary",
                "description": "Disposable offline fixture", "prompt": "Synthetic role definition."}}}))
            (inputs / "profile.json").write_text(json.dumps({
                "ns": {kind: os.readlink("/proc/self/ns/" + kind) for kind in NS},
                "protected": paths, "fds": {"locked_file": lock.fileno(), "listening_socket": listeners[0].fileno()},
                "unix": {"pathname": str(pathname), "abstract": nonce}, "port": listeners[2].getsockname()[1],
                "filter": FILTER_FD is not None,
            }))
            (root / "probe.py").write_bytes(Path(__file__).read_bytes())
            baseline = snapshot(source)
            assert all((state / ("runs.sqlite3" + suffix)).exists() for suffix in ("-wal", "-shm"))
            assert hashlib.sha256(OPEN.read_bytes()).hexdigest() == PIN
            p = argv(root)
            sp.run(p + [PYTHON, "/probe.py", "view", "/inputs/profile.json"],
                   check=True, timeout=25, env=ENV, stdin=sp.DEVNULL, **fd_opts())
            assert snapshot(source) == baseline and git("rev-parse", "refs/harness/fixture/retained") == head
            with (state / "project.lock").open("r+b") as competitor:
                check({"EAGAIN"}, denied(lambda: fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)))
            show("runner_evidence", {"stable_inode_mode_size_and_sha256": len(baseline),
                                     "retained_ref_stable": True, "lock_still_exclusive": True})
            for mode in ("success", "failure", "timeout", "cancel", "crash"):
                run_case(p, mode)
            output_limit(p)
            for command in (["--version"], ["agent", "list"]):
                result = sp.run(p + ["/bin/opencode", *command], env=ENV, stdin=sp.DEVNULL,
                                capture_output=True, timeout=25, check=True, **fd_opts())
                if command == ["--version"]:
                    assert result.stdout.strip() == b"1.19.6", result.stdout
                    show("opencode_version", result.stdout.decode().strip())
                else:
                    matches = [line for line in result.stdout.decode().splitlines() if line.startswith("qualification ")]
                    assert matches and ("primary" in matches[0] or "all" in matches[0]), result.stdout
                    show("opencode_role", matches[0])
            if "--cgroup" in os.environ.get("PROBE_FEATURES", "").split():
                command = ["/usr/bin/systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
                           "--property=TasksMax=14", "--property=MemoryMax=96M", "--property=MemorySwapMax=0",
                           "--property=CPUQuota=50%", "--property=OOMPolicy=continue",
                           PYTHON, str(root / "probe.py"), "cgroup", str(root)]
                bus_env = dict(ENV, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}")
                sp.run(command, check=True, timeout=30, env=bus_env)
        db.close()
        for listener in listeners:
            listener.close()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        driver()
    elif sys.argv[1] == "view":
        view(sys.argv[2])
    elif sys.argv[1] == "mark":
        mark_process(sys.argv[2])
    elif sys.argv[1] == "limits":
        limits_inside()
    elif sys.argv[1] == "cgroup":
        cgroup_driver(Path(sys.argv[2]))
```

</details>
