"""Bounded in-memory source staging, pinned snapshots and backup versions."""
from __future__ import annotations

import ast
import base64
from fnmatch import fnmatchcase
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import queue
import re
import stat
import threading
import time
from typing import BinaryIO, Callable, Optional, Sequence, TypeVar
from uuid import uuid4

import extfd_fs as fs
from extfd_fs import Refused, require
from extfd_store import Store, relative

LIMIT = 64 * 1024 * 1024
MAX_ENTRIES = 10000
FILE_TIMEOUT = 30
TREE_TIMEOUT = 180
BACKUP = re.compile(r"\d{19}-[a-f0-9]{32}")
RELEASE_FILES = ("VERSION", "extfd.py", "extfd_api.py", "extfd_content.py", "extfd_deploy.py",
                 "extfd_fs.py", "extfd_store.py", "extfd_win.py")
RELEASE_MANIFEST = "extfd-release.json"
WORKERS = threading.BoundedSemaphore(4)
T = TypeVar("T")


def now() -> str:
    """Use UTC for human-readable history timestamps."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pack(data: bytes) -> str:
    """Encode a binary payload for an authenticated document."""
    return base64.b64encode(data).decode("ascii")


def unpack(text: str) -> bytes:
    """Reject invalid payloads even in structurally valid documents."""
    require(isinstance(text, str), "invalid payload")
    try:
        data = base64.b64decode(text, validate=True)
    except ValueError as exc:
        raise fs.Invalid("invalid stored payload") from exc
    require(len(data) <= LIMIT, "stored payload exceeds limit")
    return data


@dataclass
class Stage:
    """Immutable-by-convention local bytes and directory membership."""

    files: dict[str, bytes] = field(default_factory=dict, repr=False)
    directories: list[str] = field(default_factory=list)
    release: bool = False

    def fingerprints(self, store: Store, secret: bool) -> dict[str, str]:
        """Generate the complete authoritative file manifest."""
        return {name: store.fingerprint(data, secret) for name, data in self.files.items()}

    def document(self) -> dict:
        """Serialize a reviewed non-confidential snapshot."""
        document = {"files": {name: pack(data) for name, data in self.files.items()},
                    "directories": self.directories}
        if self.release:
            document["release"] = "extfd-v1"
        return document


def release_version(stage: Stage) -> str:
    """Validate the fixed standalone runtime without executing publisher code."""
    if stage.directories or set(stage.files) != set(RELEASE_FILES):
        raise Refused("incomplete or unexpected extfd release files")
    raw = stage.files["VERSION"].strip()
    if not re.fullmatch(rb"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", raw):
        raise Refused("invalid extfd release version")
    version = raw.decode("ascii")
    for name, data in stage.files.items():
        if not data or len(data) > 1024 * 1024:
            raise Refused("invalid extfd release member size")
        if name == "VERSION":
            continue
        try:
            tree = ast.parse(data.decode("utf-8"), filename=name, feature_version=(3, 9))
            compile(tree, name, "exec", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError) as exc:
            raise Refused(f"invalid Python in extfd release: {name}") from exc
        if name in ("extfd.py", "extfd_api.py"):
            key, expected = ("VERSION", version) if name == "extfd.py" else ("API_VERSION", 1)
            values = [node.value for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == key for t in node.targets)]
            if (len(values) != 1 or not isinstance(values[0], ast.Constant)
                    or type(values[0].value) is not type(expected) or values[0].value != expected):
                raise Refused(f"incompatible extfd release: {key}")
    return version


def release_manifest(stage: Stage) -> bytes:
    """Canonical publisher record. The configured publisher directory must be trusted."""
    doc = {"format": 1, "api": 1, "version": release_version(stage),
           "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in stage.files.items()}}
    return (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode("ascii")


def prefer_release(pinned: Stage, candidate: Stage, *, bundle: bool) -> Stage:
    """A trusted pin is the version floor; never silently reuse a release number."""
    old = tuple(map(int, release_version(pinned).split(".")))
    new = tuple(map(int, release_version(candidate).split(".")))
    if new < old:
        if bundle and pinned.release:
            return pinned
        raise Refused("older extfd release refused; newer local pin retained")
    if new == old and candidate.files != pinned.files:
        raise Refused("changed extfd release with the same version refused")
    return candidate


def load_pin(store: Store, entry: dict) -> Stage:
    """Read only the registered immutable snapshot, even if its source changed."""
    data = store.read(store.path(entry, entry["pin"]))
    release = "release" in data
    if release:
        require(data.pop("release") == "extfd-v1" and not store.system and entry["config"]["source"]
                and entry["config"]["kind"] == "directory", "invalid extfd release pin")
    require(set(data) == {"files", "directories"} and type(data["files"]) is dict
            and type(data["directories"]) is list, "invalid snapshot")
    tree = entry["config"]["kind"] == "directory"
    require(tree or (set(data["files"]) == {"."} and not data["directories"]), "invalid file pin")
    for member in list(data["files"]) + data["directories"]:
        relative(member, tree)
    stage = Stage({name: unpack(value) for name, value in data["files"].items()}, data["directories"], release)
    if release:
        release_version(stage)
    return stage


def supplied(stream: BinaryIO, length: Optional[int], allow_empty: bool) -> Stage:
    """Require a caller-validated byte count and EOF; accept no short prefix."""
    if length is None or not 0 <= length <= LIMIT:
        raise Refused("stdin requires a validated --length within the staging limit")
    if length == 0 and not allow_empty:
        raise Refused("empty input requires --allow-empty")
    data = stream.read(length + 1)
    if len(data) != length:
        raise Refused("input length mismatch")
    return Stage({".": data})


def excluded(name: str, patterns: Sequence[str]) -> bool:
    """Exclude complete subtrees by case-insensitive basename glob."""
    return any(fnmatchcase(fs.folded(part), fs.folded(pattern))
               for part in name.split("/") for pattern in patterns)


def scan(root: Path, tree: bool, system: bool, patterns: Sequence[str] = ()) -> Stage:
    """Enumerate without glob/walk error suppression or link traversal."""
    stage = Stage()
    names = set()
    remaining = LIMIT

    def visit(path: Path, directory: bool, member: str) -> None:
        """Reject ambiguous or unstable entries, including special files."""
        nonlocal remaining
        key = fs.folded(member)
        if key in names or len(names) > MAX_ENTRIES:
            raise Refused("source name collision or entry limit exceeded")
        names.add(key)
        info = fs.inspect(path, directory, system)
        if not info:
            raise Refused("source unavailable or changed")
        if directory:
            if member != ".":
                stage.directories.append(member)
            for child in sorted(path.iterdir(), key=lambda p: p.name):
                if excluded(child.name, patterns):
                    continue
                if not fs.component(child.name):
                    raise Refused("unsafe source member name")
                visit(child, stat.S_ISDIR(child.lstat().st_mode), child.relative_to(root).as_posix())
        else:
            if info.st_size > remaining:
                raise Refused("source exceeds staging limit")
            with path.open("rb") as stream:
                data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise Refused("source changed during read")
            remaining -= len(data)
            stage.files[member] = data
        after = fs.inspect(path, directory, system)
        if not after or (info.st_ino, info.st_size, info.st_mtime_ns) != (
                after.st_ino, after.st_size, after.st_mtime_ns):
            raise Refused("source changed during enumeration")

    visit(root, tree, ".")
    return stage


def bounded(operation: Callable[[], T], timeout: float) -> T:
    """Bound waiting on stalled mounts. Workers only read, never deploy."""
    result: queue.Queue = queue.Queue()
    if not WORKERS.acquire(blocking=False):
        raise Refused("source worker limit reached")

    def worker() -> None:
        """Return only explicitly safe errors to the calling thread."""
        try:
            result.put(operation())
        except Refused as exc:
            result.put(Refused(str(exc)))
        except (OSError, ValueError, RecursionError):
            result.put(Refused("source unavailable or incomplete"))
        finally:
            WORKERS.release()

    threading.Thread(target=worker, daemon=True).start()
    try:
        value = result.get(timeout=timeout)
    except queue.Empty as exc:
        raise Refused("source timed out") from exc
    if isinstance(value, Refused):
        raise value
    return value


def source_kind(path: Path, system: bool, timeout: float) -> str:
    """Infer type for a reachable source; explicit --kind works offline."""
    def inspect_kind() -> str:
        """Validate the parent before probing an untrusted leaf."""
        if path.parent != Path(path.anchor):
            fs.inspect(path.parent, True, system)
        directory = stat.S_ISDIR(path.lstat().st_mode)
        fs.inspect(path, directory, system)
        return "directory" if directory else "file"

    return bounded(inspect_kind, timeout)


def stage_source(root: Path, tree: bool, system: bool, timeout: Optional[float],
                 patterns: Sequence[str] = ()) -> Stage:
    """Verify staged bytes and complete membership on a second pass."""
    def read_twice() -> Stage:
        """Perform all network access inside the bounded operation."""
        stage = scan(root, tree, system, patterns)
        if stage != scan(root, tree, system, patterns):
            raise Refused("source changed during staging")
        return stage

    if timeout is None:
        timeout = TREE_TIMEOUT if tree else FILE_TIMEOUT
    return bounded(read_twice, timeout)


def read_runtime(root: Path) -> Stage:
    """Read only the runtime allowlist. Never enumerate a publisher's working tree."""
    files = {}
    for name in RELEASE_FILES:
        info = fs.inspect(root / name, False)
        if not info or not 0 < info.st_size <= 1024 * 1024:
            raise Refused(f"extfd release unavailable or incomplete: {name}")
        files[name] = scan(root / name, False, False).files["."]
    return Stage(files, release=True)


def published_release(root: Path, timeout: Optional[float]) -> Stage:
    """Bound the full SMB read and reject a changing, damaged or unpublished release."""
    def read() -> Stage:
        marker = root / RELEASE_MANIFEST
        info = fs.inspect(marker, False)
        if not info or info.st_size > 4096:
            raise Refused("extfd release manifest unavailable; local pin retained")
        expected = scan(marker, False, False).files["."]
        stage = read_runtime(root)
        if (expected != release_manifest(stage) or stage != read_runtime(root)
                or expected != scan(marker, False, False).files["."]):
            raise Refused("extfd release changed or does not match its published manifest")
        return stage

    return bounded(read, TREE_TIMEOUT if timeout is None else timeout)


def backup_ids(store: Store, entry: dict) -> list[str]:
    """Enumerate versions newest first without reading external paths."""
    prefix = entry["generation"] + ".backup-"
    versions = []
    for path in store.state.iterdir():
        if path.name.startswith(prefix):
            version = path.name[len(prefix):-5]
            require(path.suffix == ".json" and BACKUP.fullmatch(version), "invalid backup name")
            versions.append(version)
    return sorted(versions, reverse=True)


def read_backup(store: Store, entry: dict, version: str) -> tuple[dict, bytes]:
    """Validate a recoverable backup and its destination-relative member."""
    require(BACKUP.fullmatch(version) and not entry["config"]["confidential"],
            "invalid backup selection")
    payload = store.read(store.path(entry, "backup-" + version))
    require(set(payload) == {"member", "time", "metadata", "data"}
            and isinstance(payload["time"], str) and type(payload["metadata"]) is dict,
            "invalid backup")
    relative(payload["member"], entry["config"]["kind"] == "directory")
    meta = payload["metadata"]
    require(type(meta.get("mtime")) is int and (
        isinstance(meta.get("security"), str) if fs.WINDOWS else
        all(type(meta.get(key)) is int for key in ("mode", "uid", "gid"))),
        "invalid backup metadata")
    data = unpack(payload.pop("data"))
    payload["version"] = version
    return payload, data


def backup(store: Store, entry: dict, member: str, data: bytes, metadata: dict) -> str:
    """Require a durable, verified backup before permitting replacement."""
    require(not entry["config"]["confidential"], "confidential backups disabled")
    version = f"{time.time_ns():019d}-{uuid4().hex}"
    path = store.path(entry, "backup-" + version)
    store.write(path, {"member": member, "time": now(), "metadata": metadata, "data": pack(data)})
    saved, content = read_backup(store, entry, version)
    require(content == data and saved["metadata"] == metadata, "backup verification failed")
    return version


def trim(store: Store, entry: dict) -> None:
    """Retire excess versions per member only after successful verification."""
    counts: dict[str, int] = {}
    for version in backup_ids(store, entry):
        record, _ = read_backup(store, entry, version)
        name = record["member"]
        counts[name] = counts.get(name, 0) + 1
        if counts[name] > entry["config"]["retention"]:
            store.path(entry, "backup-" + version).unlink()
