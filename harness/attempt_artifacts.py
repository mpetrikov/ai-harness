"""Runner-owned attempt paths and reads of retained originals."""

import os
import re
import stat
from collections.abc import Mapping
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path, PurePosixPath
from unicodedata import normalize

from .artifacts import ArtifactBinding, ArtifactError, publish_new_file


def canonical_path(value: str, *, internal: bool = False) -> PurePosixPath:
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or path.as_posix() != value
            or any(part.endswith((".", " ")) for part in path.parts)
            or "\\" in value or ":" in value or any(ord(character) < 32 for character in value)):
        raise ArtifactError(f"Expected a canonical project-relative path: {value!r}")
    reserved = {".git", ".harness"}
    parts = path.parts[2:] if internal and path.parts[:2] == (".harness", "artifacts") else path.parts
    if any(part.casefold() in reserved for part in parts):
        raise ArtifactError(f"Reserved artifact path: {value!r}")
    return path


def path_key(value: str) -> tuple[str, ...]:
    return tuple(normalize("NFC", part.casefold()) for part in PurePosixPath(value).parts)


def validate_templates(mapping: Mapping, generated: set[str]) -> None:
    paths = []
    for name, value in mapping.items():
        binding = ArtifactBinding.parse(name, value)
        for raw in binding.paths:
            key = path_key(canonical_path(raw).as_posix())
            if any((name in generated or other in generated or name == other)
                   and (key[:len(prior)] == prior or prior[:len(key)] == key)
                   for other, prior in paths):
                raise ArtifactError(f"Artifact {name!r} overlaps another artifact at {raw!r}")
            paths.append((name, key))


def _identity(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ArtifactError("Invalid artifact owner identity")
    return value


def attempt_directory(run_id: str, attempt_id: str) -> Path:
    return Path(".harness", "artifacts", _identity(run_id), "attempts", _identity(attempt_id))


def output_paths(run_id: str, attempt_id: str, mapping: Mapping, names: tuple[str, ...]) -> dict[str, list[str]]:
    directory = attempt_directory(run_id, attempt_id) / "published"
    return {name: [(directory / raw).as_posix() for raw in mapping[name].get("paths", [])] for name in names}


def input_path(run_id: str, raw: str, digest: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ArtifactError("Invalid original digest")
    return Path(".harness", "artifacts", _identity(run_id), "originals", digest, *canonical_path(raw).parts)


def receipt_directory(run_id: str, decision_id: str) -> Path:
    return Path(".harness", "artifacts", _identity(run_id), "receipts", _identity(decision_id))


def logical_output_path(raw: str) -> str:
    parts = canonical_path(raw, internal=True).parts
    index = 6 if parts[3] == "attempts" else 5
    return PurePosixPath(*parts[index:]).as_posix()


def inspect_path(root: Path, raw: str, *, internal: bool = False, fresh: bool = False) -> None:
    """Validate existing components, including the leaf when present."""
    parts = canonical_path(raw, internal=internal).parts
    path = root
    for index, part in enumerate(parts):
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ArtifactError(f"Cannot inspect artifact path {raw!r}: {exc}") from exc
        leaf = index == len(parts) - 1
        valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1 if leaf else stat.S_ISDIR(info.st_mode)
        if not valid or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ArtifactError(f"Expected an owned, unaliased artifact path: {raw!r}")
        if leaf and fresh:
            raise ArtifactError(f"Expected a fresh artifact path: {raw!r}")


def read_file(root: Path, raw: str, *, internal: bool = False, max_bytes: int | None = None) -> bytes:
    """Open relative to directory descriptors and refuse links or changing files."""
    from .project_state import _stamp

    parts = canonical_path(raw, internal=internal).parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        with ExitStack() as stack:
            parent = os.open(root, flags)
            stack.callback(os.close, parent)
            for part in parts[:-1]:
                parent = os.open(part, flags, dir_fd=parent)
                stack.callback(os.close, parent)
                info = os.fstat(parent)
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise ArtifactError(f"Artifact has an unowned parent: {raw!r}")
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(fd)
                if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                        or before.st_uid != os.geteuid() or before.st_mode & 0o022):
                    raise ArtifactError(f"Expected an owned, unaliased artifact: {raw!r}")
                if max_bytes is not None and before.st_size > max_bytes:
                    raise ArtifactError(f"Artifact exceeds its byte budget: {raw!r}")
                content = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
                if (_stamp(before) != _stamp(os.fstat(fd))
                        or _stamp(before) != _stamp((root / raw).lstat())
                        or len(content) != before.st_size):
                    raise ArtifactError(f"Artifact changed during capture: {raw!r}")
                return content
    except OSError as exc:
        raise ArtifactError(f"Cannot read artifact {raw!r}: {exc}") from exc


def verify_file(root: Path, raw: str, digest: str) -> bytes:
    content = read_file(root, raw, internal=True)
    if sha256(content).hexdigest() != digest:
        raise ArtifactError(f"Artifact {raw!r} differs from its saved evidence")
    return content


def retain_input(root: Path, run_id: str, raw: str, digest: str) -> str:
    retained = input_path(run_id, raw, digest)
    content = read_file(root, raw)
    if sha256(content).hexdigest() != digest:
        raise ArtifactError(f"Original {raw!r} changed during retention")
    if not os.path.lexists(root / retained):
        publish_new_file(root, retained, content)
    verify_file(root, retained.as_posix(), digest)
    return retained.as_posix()


def admitted_worker_identity(adapter: object) -> str | None:
    """Admission is closed until the restricted worker qualifies."""
    return None


def verified_worker_effects(worker: str, run_id: str, stage_id: str, attempt_id: str, execution: Mapping) -> bool:
    """Only a qualified verifier may settle agent effects."""
    return False
