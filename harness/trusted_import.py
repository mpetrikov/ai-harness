"""Validate a one-use workspace capture for the existing attempt publisher."""

import json
import re
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .artifacts import ArtifactError, ArtifactEvidence, GitRevisions, publish_new_file, require_untracked_artifact_storage
from .attempt_artifacts import attempt_directory, canonical_path, inspect_path, path_key, read_file, verify_file
from .lifecycle import agent_acquisition
from .restricted_worker import WorkspaceHandoff, trusted_input_identity
from .worker_supervisor import cgroup_empty, unit_cgroup


MAX_CAPTURE_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024


def _directory(run, attempt: str) -> Path:
    return attempt_directory(run.id, attempt) / "workspace-handoff"


def _within(path: str, prefixes: list[str]) -> bool:
    parts = canonical_path(path).parts
    return any(parts[:len(prefix)] == prefix for raw in prefixes
               for prefix in (canonical_path(raw).parts,))


def _owned(path: str, ownership: Mapping) -> bool:
    return _within(path, ownership["source"]) or _within(path, ownership["tests"])


def source_binding(run, stage, name: str, path: str) -> bool:
    if not stage.modifies_source:
        return False
    scope = stage.id.removesuffix("-implementation")
    category = {f"{scope}-changes": "source", f"{scope}-unit-tests": "tests"}.get(name)
    if category is None:
        return False
    ownership = run.ownership.get(stage.id)
    if ownership is None or ownership["owner"] != stage.role or not _within(path, ownership[category]):
        raise ArtifactError(f"Writer artifact {name!r} has no approved {category} ownership for {path!r}")
    return True


def _source_start(run, stage, started: Mapping, *, check_checkout: bool = True) -> tuple[tuple[str, bytes, int], ...]:
    if not stage.modifies_source:
        return ()
    ownership = run.ownership.get(stage.id)
    revision = started["checkout"]
    if ownership is None or ownership["owner"] != stage.role or revision is None:
        raise ArtifactError("Writer handoff requires saved ownership and a checkout")
    git = GitRevisions(run.project_root)
    if check_checkout and git.head(clean=True) != revision:
        raise ArtifactError("Writer checkout differs from the recorded clean start")
    git.verify_retained(run.id, revision)
    files = []
    budget = MAX_CAPTURE_BYTES
    for entry in git._git_bytes("ls-tree", "-r", "-z", revision).split(b"\0"):
        if not entry:
            continue
        fields, filename = entry.split(b"\t", 1)
        path = filename.decode("utf-8", errors="surrogateescape")
        if not _owned(path, ownership):
            continue
        mode, kind, _ = fields.split()
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            raise ArtifactError(f"Unsupported original source file type: {path!r}")
        data = git.retained_file(run.id, revision, path)
        budget -= len(data)
        if budget < 0 or len(files) >= 1024:
            raise ArtifactError("Owned source snapshot exceeds the handoff budget")
        files.append((path, data, int(mode[-3:], 8)))
    return tuple(files)


def prepare(run, stage, attempt: str, started: Mapping, profile: str, files: Mapping[str, bytes]):
    from .stage_evidence import verify_original_index

    if not re.fullmatch(r"[0-9a-f]{64}", profile):
        raise ArtifactError("Expected a pinned profile identity for workspace handoff")
    verify_original_index(run, started["originals"])
    inputs = dict(files)
    for name, item in sorted(started["originals"].items()):
        for index, (path, digest) in enumerate(sorted((item.get("files") or {}).items())):
            destination = f"originals/{name}/{index}/{Path(path).name}"
            if destination in inputs:
                raise ArtifactError("Worker input overlaps a verified original")
            inputs[destination] = verify_file(run.project_root, path, digest)
    source = _source_start(run, stage, started)
    directory = _directory(run, attempt)
    require_untracked_artifact_storage(run.project_root)
    inspect_path(run.project_root, (directory / "intent.json").as_posix(), internal=True, fresh=True)
    (run.project_root / directory.parent).mkdir(mode=0o700, parents=True, exist_ok=True)
    return WorkspaceHandoff(run.project_root / directory, attempt, profile, trusted_input_identity(inputs),
                            source, stage.modifies_source), inputs


def _capture(run, attempt: str, dispatch: Mapping) -> tuple[dict, set[str], str]:
    directory = _directory(run, attempt)
    root = run.project_root
    def read(name: str, limit: int) -> bytes:
        return read_file(root, (directory / name).as_posix(), internal=True, max_bytes=limit)

    workspace = dispatch["workspace"]
    unit = workspace["unit"]
    intent = read("intent.json", 4096)
    if sha256(intent).hexdigest() != workspace["intent"]:
        raise ArtifactError("Workspace handoff identity or process state does not verify")
    try:
        identity = json.loads(intent)
    except (ValueError, RecursionError) as exc:
        raise ArtifactError("Invalid workspace handoff intent") from exc
    if (identity != {"attempt": attempt, "profile": dispatch["worker"], "inputs": workspace["inputs"], "unit": unit}
            or not cgroup_empty(unit_cgroup(unit))):
        raise ArtifactError("Workspace handoff identity or process state does not verify")
    metadata = read("capture.json", MAX_MANIFEST_BYTES)
    try:
        record = json.loads(metadata)
    except (ValueError, RecursionError) as exc:
        raise ArtifactError("Invalid workspace capture metadata") from exc
    if (not isinstance(record, dict) or record.keys() != {"files", "errors", "directories"}
            or not isinstance(record["errors"], list) or not isinstance(record["files"], dict)
            or not isinstance(record["directories"], list)):
        raise ArtifactError("Invalid workspace capture metadata")
    if record["errors"]:
        raise ArtifactError(f"Workspace capture contains invalid entries: {str(record['errors'][0])[:240]!r}")
    if len(record["files"]) > 65536:
        raise ArtifactError("Workspace capture exceeds the file count budget")
    selected = {}
    aliases = set()
    blobs = set()
    remaining = MAX_CAPTURE_BYTES
    for path, item in record["files"].items():
        canonical_path(path)
        key = path_key(path)
        if (key in aliases or not isinstance(item, dict) or item.keys() != {"blob", "size", "mode", "sha256"}
                or not isinstance(item["blob"], str) or not re.fullmatch(r"blob-[0-9]{1,5}", item["blob"])
                or item["blob"] in blobs or type(item["size"]) is not int or not 0 <= item["size"] <= remaining
                or type(item["mode"]) is not int or item["mode"] not in {0o400, 0o444, 0o600, 0o644, 0o700, 0o755}):
            raise ArtifactError("Workspace capture has an invalid file identity or mode")
        aliases.add(key)
        blobs.add(item["blob"])
        content = read(item["blob"], item["size"])
        if len(content) != item["size"] or sha256(content).hexdigest() != item["sha256"]:
            raise ArtifactError("Workspace capture differs from recorded bytes")
        remaining -= len(content)
        selected[path] = (content, item["mode"])
    directories = set()
    for path in record["directories"]:
        if not isinstance(path, str):
            raise ArtifactError("Workspace capture contains an invalid directory path")
        key = path_key(canonical_path(path).as_posix())
        if key in aliases:
            raise ArtifactError("Workspace capture contains an aliased directory")
        directories.add(path)
        aliases.add(key)
    return selected, directories, sha256(metadata).hexdigest()


def _verify_source(run, stage, before: dict, captured: dict) -> dict[str, str]:
    if not stage.modifies_source:
        if captured:
            raise ArtifactError("Read-only stage produced source changes")
        return {}
    ownership = run.ownership[stage.id]
    delta = {}
    for path in sorted(before.keys() | captured.keys()):
        after = captured.get(path)
        if after is not None and after[1] not in {0o644, 0o755}:
            raise ArtifactError(f"Unsupported writer source file mode: {path!r}")
        if before.get(path) == after:
            continue
        operation = "delete" if after is None else "edit" if path in before else "add"
        if not _owned(path, ownership) or operation not in ownership["operations"]:
            raise ArtifactError(f"Unowned or prohibited source change: {operation} {path!r}")
        delta[path] = operation
    return delta


def _verified_group(run, stage, started: Mapping, captured: dict, directories: set[str], *, check_checkout: bool):
    source = {path.removeprefix("source/"): item for path, item in captured.items() if path.startswith("source/")}
    source_dirs = {path for path in directories if path == "source" or path.startswith("source/")}
    before = {path: (data, mode) for path, data, mode in _source_start(
        run, stage, started, check_checkout=check_checkout,
    )}
    delta = _verify_source(run, stage, before, source)
    if stage.modifies_source and ("source" not in source_dirs or not delta):
        raise ArtifactError("Writer output requires a verified owned source tree delta")
    if not stage.modifies_source and source_dirs:
        raise ArtifactError("Read-only stage produced a source tree")

    reports = set()
    selected = {}
    for name, destinations in started["destinations"].items():
        if name in started["reused_originals"]:
            continue
        for raw, destination in zip(run.artifact_mapping[name].get("paths", ()), destinations, strict=True):
            if source_binding(run, stage, name, raw):
                item = source.get(raw) if raw in delta else before.get(raw)
                if item is None:
                    raise ArtifactError(f"Writer artifact {name!r} is missing from the verified source tree: {raw!r}")
            else:
                report = f"output/{raw}"
                reports.add(report)
                item = captured.get(report)
                if item is None:
                    raise ArtifactError("Workspace output group is partial or contains undeclared files")
            selected[destination] = item[0]
    expected_dirs = {"output", *(parent.as_posix() for path in reports for parent in Path(path).parents)} - {"."}
    if captured.keys() - {f"source/{path}" for path in source} != reports or directories - source_dirs != expected_dirs:
        raise ArtifactError("Workspace output group is partial or contains undeclared files")
    return selected, delta


def import_outputs(run, stage, attempt: str, started: Mapping, handoff: WorkspaceHandoff, output_paths,
                   *, expected_capture: str, before_write=lambda: None):
    from .stage_evidence import resolve_inputs, verify_original_index

    if (handoff.attempt != attempt or handoff.directory != run.project_root / _directory(run, attempt)
            or handoff.profile != started["dispatch"]["worker"]
            or handoff.dispatch_identity() != started["dispatch"]["workspace"]):
        raise ArtifactError("Workspace handoff does not belong to the dispatched attempt")
    git = GitRevisions(run.project_root)
    latest = {name: asdict(item) for name, item in resolve_inputs(run, stage, git).items()}
    if latest != started["inputs"] or (started["checkout"] is not None and git.head() != started["checkout"]):
        raise ArtifactError("Attempt inputs or checkout changed after the attempt started")
    verify_original_index(run, started["originals"])
    if started["checkout"] is not None:
        git.verify_retained(run.id, started["checkout"])
    captured, directories, digest = _capture(run, attempt, started["dispatch"])
    if digest != expected_capture:
        raise ArtifactError("Workspace capture changed after the launcher accepted it")
    selected, delta = _verified_group(run, stage, started, captured, directories, check_checkout=True)
    claims: dict[str, dict] = {}
    files = {}
    for name, paths in output_paths.items():
        if name in started["reused_originals"]:
            continue
        for staged, destination in zip(paths, started["destinations"][name], strict=True):
            relative = staged.relative_to(run.project_root)
            inspect_path(run.project_root, relative.as_posix(), internal=True, fresh=True)
            content = selected[destination]
            files[relative] = content
            claims.setdefault(name, {})[relative.as_posix()] = sha256(content).hexdigest()
    before_write()
    for relative, content in files.items():
        publish_new_file(run.project_root, relative, content)
    return {name: ArtifactEvidence("files", files=items) for name, items in claims.items()}, {
        "capture": digest, "source_delta": delta,
    }


def verify_sealed_capture(run, stage, attempt: str, started: Mapping, seal: Mapping, *, check_checkout: bool) -> dict[str, bytes]:
    dispatch = started["dispatch"]
    receipt = seal.get("handoff")
    if dispatch["acquisition"] != agent_acquisition(stage):
        raise ArtifactError("Invalid dispatched output acquisition method")
    if dispatch["acquisition"] == "controlled-review" and "handoff" not in seal:
        return {}
    if dispatch["acquisition"] != "workspace" or receipt is None:
        raise ArtifactError("Publication differs from the dispatched output acquisition method")
    captured, directories, digest = _capture(run, attempt, dispatch)
    if digest != receipt["capture"]:
        raise ArtifactError("Sealed workspace capture no longer verifies")
    selected, delta = _verified_group(run, stage, started, captured, directories, check_checkout=check_checkout)
    if delta != receipt["source_delta"]:
        raise ArtifactError("Sealed source delta no longer verifies")
    for name, record in seal["artifacts"].items():
        if name in started["reused_originals"] or record["kind"] != "files":
            continue
        for destination in started["destinations"][name]:
            if sha256(selected[destination]).hexdigest() != record["files"][destination]:
                raise ArtifactError("Published artifact differs from the sealed workspace capture")
    return selected
