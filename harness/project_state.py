"""Canonical project lock and private SQLite WAL admission."""

import os
import shutil
import sqlite3
import stat
import struct
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if os.name == "posix":
    import fcntl


class RunStateError(RuntimeError):
    """The requested state operation cannot be performed safely."""


class ProjectBusyError(RunStateError):
    """Another process holds the project lock."""


class InterruptedAttemptError(RunStateError):
    """The project has an unresolved attempt or effect."""


def _identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode


def _stamp(info: os.stat_result) -> tuple:
    return (*_identity(info), info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _private(info: os.stat_result, path: Path, *, directory: bool = False) -> None:
    compatible = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not compatible or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RunStateError(f"Expected a private runner-owned {'directory' if directory else 'file'}: {path}")


def _protect_root(root: Path) -> None:
    """Reject ancestors where another unprivileged user can replace a path component."""
    for path in (root, *root.parents):
        info = path.lstat()
        sticky_parent = path != root and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or (info.st_mode & 0o022 and not sticky_parent)
                or (path == root and info.st_uid != os.geteuid())):
            raise RunStateError(f"Cannot establish exclusive runner control of {path}")


def _wal_header(path: Path) -> None:
    """Refuse a nonempty WAL whose header cannot identify a SQLite recovery set."""
    with path.open("rb") as stream:
        header = stream.read(32)
    if not header:
        return
    # A short initial header cannot contain a committed transaction.
    magic_numbers = (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83")
    if len(header) < 32 and any(magic.startswith(header[:4]) for magic in magic_numbers):
        return
    if len(header) == 32 and header[:4] in magic_numbers:
        endian = "<" if header[3] == 0x82 else ">"
        first = second = 0
        words = struct.unpack(f"{endian}6I", header[:24])
        for left, right in zip(words[::2], words[1::2], strict=True):
            first = (first + left + second) & 0xffffffff
            second = (second + right + first) & 0xffffffff
        if (first, second) == struct.unpack(">2I", header[24:]):
            return
    raise RunStateError("Cannot verify SQLite WAL recovery set: invalid WAL header")


class LockedProject:
    def __init__(self, path: Path, directory: int, lock: int, root_identity: tuple):
        self.path = path
        self.directory = directory
        self.lock = lock
        self.root_identity = root_identity

    def verify(self) -> None:
        _protect_root(self.path.parent)
        if (_identity(self.path.parent.lstat()) != self.root_identity
                or _identity(self.path.lstat()) != _identity(os.fstat(self.directory))
                or _identity((self.path / "project.lock").lstat()) != _identity(os.fstat(self.lock))):
            raise RunStateError(f"Project lock or its directory was replaced: {self.path}")

    def sources(self, database: Path) -> dict[str, tuple]:
        self.verify()
        main, wal, shm = (database.name + suffix for suffix in ("", "-wal", "-shm"))
        present = {name for name in os.listdir(self.directory)
                   if name == main or name.startswith((main + "-", main + "."))}
        if main not in present and present:
            raise RunStateError(f"Missing database with recovery files present: {database}")
        if present - {main, wal, shm} or (shm in present and wal not in present):
            raise RunStateError(f"Cannot verify conflicting SQLite recovery files: {database}")
        result = {}
        for name in sorted(present):
            info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            _private(info, self.path / name)
            result[name] = _stamp(info)
        return result

    def copy(self, sources: dict[str, tuple], database: Path, destination: Path) -> None:
        for name, expected in sources.items():
            if name.endswith("-shm"):
                continue
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory), "rb") as source:
                if _stamp(os.fstat(source.fileno())) != expected:
                    raise RunStateError(f"SQLite source changed before copying: {self.path / name}")
                with (destination / name).open("xb") as target:
                    shutil.copyfileobj(source, target)
                if _stamp(os.fstat(source.fileno())) != expected:
                    raise RunStateError(f"SQLite source changed during copying: {self.path / name}")
        self.verify_sources(sources, database)
        wal = destination / (database.name + "-wal")
        if wal.exists():
            _wal_header(wal)

    def verify_sources(self, sources: dict[str, tuple], database: Path) -> None:
        if self.sources(database) != sources:
            raise RunStateError(f"SQLite source set changed during admission: {database}")


@contextmanager
def project_lock(directory: Path, *, create: bool) -> Iterator[LockedProject]:
    if os.name != "posix":
        raise RunStateError("Project locking requires a local POSIX filesystem")
    lock_path = directory / "project.lock"
    try:
        root = directory.parent
        _protect_root(root)
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        with ExitStack() as resources:
            root_identity = _identity(root.lstat())
            parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            resources.callback(os.close, parent)
            _private(os.fstat(parent), directory, directory=True)
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                lock = os.open(lock_path.name, flags, dir_fd=parent)
            except FileNotFoundError:
                entries = set(os.listdir(parent))
                if not create or entries - {lock_path.name}:
                    raise RunStateError(f"Missing project lock for existing state or recovery files: {lock_path}")
                lock = os.open(lock_path.name, flags | os.O_CREAT, 0o600, dir_fd=parent)
            resources.callback(os.close, lock)
            _private(os.fstat(lock), lock_path)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ProjectBusyError(f"Project is busy: {root}") from exc
            project = LockedProject(directory, parent, lock, root_identity)
            project.verify()
            try:
                yield project
            finally:
                project.verify()
    except OSError as exc:
        raise RunStateError(f"Cannot access project state {directory}: {exc}") from exc


@contextmanager
def open_sqlite(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


@contextmanager
def private_copy(project: LockedProject, sources: dict[str, tuple], database: Path) -> Iterator[sqlite3.Connection]:
    with TemporaryDirectory(prefix="harness-sqlite-") as temporary:
        destination = Path(temporary)
        project.copy(sources, database, destination)
        with open_sqlite(destination / database.name) as db:
            db.execute("BEGIN")
            yield db
