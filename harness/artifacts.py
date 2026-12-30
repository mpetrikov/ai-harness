"""Resolve project artifact bindings and record evidence for the originals."""

import hashlib
import os
import re
import stat
import subprocess
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


class ArtifactError(ValueError):
    """A required artifact is missing, invalid, or changed."""


@dataclass(frozen=True)
class ArtifactBinding:
    kind: str
    paths: tuple[str, ...] = ()
    reuse_original: bool = False

    @classmethod
    def parse(cls, artifact: str, value: object) -> "ArtifactBinding":
        if isinstance(value, dict):
            if value == {"kind": "revision"}:
                return cls("revision")
            if value.get("kind") == "files" and set(value) in ({"kind", "paths"}, {"kind", "paths", "reuse_original"}):
                paths = value["paths"]
                reuse = value.get("reuse_original", False)
                if isinstance(paths, list) and paths and all(
                    isinstance(path, str) and path.strip() and "\0" not in path for path in paths
                ) and len(set(paths)) == len(paths) and type(reuse) is bool:
                    return cls("files", tuple(paths), reuse)
        raise ArtifactError(f"Artifact {artifact!r} has a missing or invalid binding")

    def require_generated_file(self, artifact: str) -> None:
        if self.kind != "files" or len(self.paths) != 1 or self.reuse_original:
            raise ArtifactError(f"Bind artifact {artifact!r} to one generated file")


@dataclass(frozen=True)
class ArtifactEvidence:
    kind: str
    files: dict[str, str] | None = None
    revision: str | None = None

    def reference(self) -> list[str] | str | None:
        return list(self.files) if self.files is not None else self.revision


def capture_files(root: Path, artifact: str, paths: tuple[Path, ...]) -> ArtifactEvidence:
    files = {}
    for path in paths:
        try:
            if not path.is_file():
                raise ValueError("expected an existing file")
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, ValueError) as exc:
            raise ArtifactError(f"Artifact {artifact!r}, path {path}: {exc}") from exc
    return ArtifactEvidence("files", files=files)


def publish_new_file(root: Path, relative: Path, content: bytes) -> None:
    """Publish complete bytes to a fresh path without following directory links."""
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ArtifactError("Publication requires a project-relative file path")
    if relative.parts[:2] == (".harness", "artifacts"):
        require_untracked_artifact_storage(root)
    else:
        require_artifact_destination(root, relative)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        with ExitStack() as directories:
            directory = os.open(root, flags)
            directories.callback(os.close, directory)
            for part in relative.parts[:-1]:
                try:
                    child = os.open(part, flags, dir_fd=directory)
                except FileNotFoundError:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=directory)
                        os.fsync(directory)
                    except FileExistsError:
                        pass
                    child = os.open(part, flags, dir_fd=directory)
                directories.callback(os.close, child)
                info = os.fstat(child)
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise ArtifactError(f"Publication path {relative} has an unowned parent")
                directory = child

            temporary = f".harness-{uuid4().hex}"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(temporary, relative.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            finally:
                os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
    except OSError as exc:
        raise ArtifactError(f"Cannot publish artifact {relative}: {exc}") from exc


class GitRevisions:
    """Read commit evidence from the Git checkout at the exact project root."""

    def __init__(self, root: Path):
        self.root = root

    def _git(self, *arguments: str) -> str:
        return self._git_bytes(*arguments).decode("utf-8", errors="surrogateescape").removesuffix("\n")

    def _git_bytes(self, *arguments: str) -> bytes:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env["GIT_NO_LAZY_FETCH"] = "1"
        try:
            result = subprocess.run(
                ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *arguments], cwd=self.root, env=env,
                check=True, capture_output=True, timeout=10,
            )
        except subprocess.CalledProcessError as exc:
            raise ArtifactError(f"Git revision check failed: {exc.stderr.decode(errors='replace').strip()}") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ArtifactError(f"Git revision check failed: {exc}") from exc
        return result.stdout

    def _check_root(self) -> None:
        if Path(self._git("rev-parse", "--show-toplevel")).resolve() != self.root:
            raise ArtifactError("Git checkout root does not match the project root")

    def head(self, *, clean: bool = False) -> str:
        self._check_root()
        revision = self._git("rev-parse", "--verify", "HEAD^{commit}")
        if clean and self._git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
            raise ArtifactError("The integrated revision requires a clean Git checkout")
        return revision

    def verify(self, revision: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
            raise ArtifactError("Expected a full Git commit ID")
        self._check_root()
        if self._git("rev-parse", "--verify", f"{revision}^{{commit}}") != revision:
            raise ArtifactError("The recorded revision does not identify a commit")
        return revision

    def _retention_ref(self, run_id: str, revision: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ArtifactError("Invalid Git retention owner")
        self.verify(revision)
        metadata = self.root / ".git"
        try:
            info = metadata.lstat()
            objects = (metadata / "objects").lstat()
        except OSError as exc:
            raise ArtifactError(f"Cannot inspect Git retention storage: {exc}") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ArtifactError("Git retention requires runner-owned local metadata")
        if Path(self._git("rev-parse", "--absolute-git-dir")) != metadata:
            raise ArtifactError("Git retention requires the canonical Git directory")
        if Path(self._git("rev-parse", "--path-format=absolute", "--git-common-dir")) != metadata:
            raise ArtifactError("Git retention requires local Git objects")
        if not stat.S_ISDIR(objects.st_mode) or objects.st_uid != os.geteuid() or objects.st_mode & 0o022:
            raise ArtifactError("Git retention requires an owned local object store")
        if os.path.lexists(metadata / "objects/info/alternates"):
            raise ArtifactError("Git retention cannot depend on alternate object stores")
        ref = f"refs/harness/{run_id}/{revision}"
        path = metadata
        for part in ref.split("/"):
            path /= part
            try:
                info = path.lstat()
            except FileNotFoundError:
                break
            except OSError as exc:
                raise ArtifactError(f"Cannot inspect Git retention reference {ref!r}: {exc}") from exc
            valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1 if part == revision else stat.S_ISDIR(info.st_mode)
            if not valid or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ArtifactError(f"Git retention reference {ref!r} is aliased or unowned")
        return ref

    def retain(self, run_id: str, revision: str) -> None:
        ref = self._retention_ref(run_id, revision)
        try:
            self._git("show-ref", "--verify", "--hash", ref)
        except ArtifactError:
            self._git("-c", "core.hooksPath=/dev/null", "update-ref", "--no-deref", ref, revision, "0" * len(revision))
        self.verify_retained(run_id, revision)

    def verify_retained(self, run_id: str, revision: str) -> None:
        ref = self._retention_ref(run_id, revision)
        if self._git("for-each-ref", "--format=%(refname) %(objectname) %(symref)", ref) != f"{ref} {revision} ":
            raise ArtifactError(f"Missing or conflicting retained Git object {revision}")

    def _verified_object(self, object_id: str, kind: str) -> bytes:
        content = self._git_bytes("cat-file", kind, object_id)
        header = f"{kind} {len(content)}\0".encode("ascii")
        digest = hashlib.new("sha1" if len(object_id) == 40 else "sha256")
        digest.update(header)
        digest.update(content)
        if digest.hexdigest() != object_id:
            raise ArtifactError(f"Retained Git {kind} differs from object ID {object_id}")
        return content

    def retained_file(self, run_id: str, revision: str, path: str) -> bytes:
        from .attempt_artifacts import canonical_path

        parts = canonical_path(path).parts
        self.verify_retained(run_id, revision)
        commit = self._verified_object(revision, "commit")
        tree = commit.split(b"\n", 1)[0].removeprefix(b"tree ").decode("ascii")
        for index, name in enumerate(parts):
            self._verified_object(tree, "tree")
            entry = self._git_bytes("ls-tree", "-z", tree, "--", f":(literal){name}")
            if not entry:
                raise ArtifactError(f"Retained source path {path!r} is missing")
            metadata, _, filename = entry.partition(b"\t")
            match = re.fullmatch(rb"(\d+) (blob|tree|commit) ([0-9a-f]+)", metadata)
            if match is None or filename != os.fsencode(name) + b"\0":
                raise ArtifactError(f"Retained source path {path!r} has invalid tree evidence")
            mode, kind, object_id = (item.decode("ascii") for item in match.groups())
            if index == len(parts) - 1:
                if kind == "blob" and mode in {"100644", "100755"}:
                    return self._verified_object(object_id, "blob")
            elif kind == "tree" and mode == "040000":
                tree = object_id
                continue
            raise ArtifactError(f"Retained source path {path!r} is not a regular file")

    def require_ignored(self, relative: Path) -> None:
        try:
            self._git("check-ignore", "--quiet", "--", f"./{relative.as_posix()}")
        except ArtifactError as exc:
            raise ArtifactError(f"Review output {relative} requires an untracked, Git-ignored path") from exc

    def changed_paths(self, baseline: str, candidate: str) -> set[str]:
        try:
            self._git("merge-base", "--is-ancestor", baseline, candidate)
        except ArtifactError as exc:
            raise ArtifactError("The integrated revision must descend from the source baseline") from exc
        paths = self._git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", baseline, candidate, "--")
        return set(paths.rstrip("\0").split("\0")) if paths else set()

    def tree_diff(self, baseline: str, candidate: str) -> bytes:
        """Compare verified commits using candidate attributes and fixed patch options."""
        return self._git_bytes(
            f"--attr-source={candidate}", "-c", "core.quotePath=true",
            "-c", "diff.suppressBlankEmpty=false", "diff-tree", "-r", "--no-commit-id",
            "--patch", "--full-index", "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
            "--no-renames", "--diff-algorithm=myers", "--no-indent-heuristic", "--unified=3",
            "--inter-hunk-context=0", "--src-prefix=a/", "--dst-prefix=b/", "--no-relative",
            "--output-indicator-new=+", "--output-indicator-old=-", "--output-indicator-context= ",
            "--ignore-submodules=none", "--submodule=short", "-O/dev/null", baseline, candidate, "--",
        )

    def verify_tree_files(self, revision: str, artifact: str, files: Mapping[str, str]) -> None:
        for path, digest in files.items():
            try:
                content = self._git_bytes("cat-file", "blob", f"{revision}:{path}")
            except ArtifactError as exc:
                raise ArtifactError(f"Candidate lacks committed file {path!r} for {artifact!r}") from exc
            if hashlib.sha256(content).hexdigest() != digest:
                raise ArtifactError(f"Candidate file {path!r} differs from recorded {artifact!r} evidence")


def require_artifact_destination(root: Path, relative: Path, *, ignored: bool = False) -> None:
    """Check a destination against the nearest enclosing Git worktree, if any."""
    for checkout in (root, *root.parents):
        try:
            (checkout / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ArtifactError(f"Cannot inspect Git metadata at {checkout}: {exc}") from exc
        break
    else:
        return

    git = GitRevisions(checkout)
    git._check_root()
    target = root.relative_to(checkout) / relative
    if ignored:
        git.require_ignored(target)
    ancestors = target.parents[:-1]
    pathspecs = [f":(literal){path.as_posix()}" for path in (target, *ancestors)]
    tracked = git._git_bytes("ls-files", "-z", "--", *pathspecs).split(b"\0")
    leaf = os.fsencode(target.as_posix())
    parents = {os.fsencode(path.as_posix()) for path in ancestors}
    if any(path in parents or path == leaf or path.startswith(leaf + b"/") for path in tracked):
        raise ArtifactError(f"Generated artifact {relative} overlaps a tracked path")


def require_untracked_artifact_storage(root: Path) -> None:
    require_artifact_destination(root, Path(".harness/artifacts"))
