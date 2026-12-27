"""Versioned scope storage, registration validation and process locking."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
from typing import Iterator, Optional
from uuid import uuid4

import extfd_fs as fs
from extfd_fs import Invalid, require

SEGMENT = r"[a-z0-9_-]+"
RESOURCE = re.compile(SEGMENT + r"(?:\." + SEGMENT + r")+")
DIGEST = re.compile("[a-f0-9]{64}")
TOKEN = re.compile("[a-f0-9]{32}")
OPTIONS = {"destination", "source", "kind", "delivery", "policy", "allow_empty_prune",
           "retention", "confidential", "mode", "dir_mode", "uid", "gid", "acl", "preserve"}


def encode(value: object) -> bytes:
    """Produce a stable byte representation for signatures and review tokens."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def identifier(value: str) -> None:
    """Require an owner and at least one nonempty resource segment."""
    require(isinstance(value, str) and RESOURCE.fullmatch(value), "invalid resource ID")


def relative(name: str, directory: bool) -> None:
    """Validate internal file names; dot means the single-file root."""
    require(isinstance(name, str) and (
        all(fs.component(part) for part in name.split("/")) if directory else name == "."),
        "invalid member name")


def validate(config: dict, system: bool) -> None:
    """Validate the full policy, both at registration and at every load."""
    require(type(config) is dict and set(config) - {"exclude", "file_acl"} == OPTIONS, "invalid resource fields")
    patterns = config.get("exclude", [])
    require(isinstance(patterns, list) and (not patterns or config["kind"] == "directory")
            and all(isinstance(item, str) and 0 < len(item) <= 256 and not set(item) & set("/\\\0")
                    for item in patterns), "invalid directory exclusions")
    for field in ("confidential", "allow_empty_prune", "preserve", "acl"):
        require(type(config[field]) is bool, "invalid flag")
    for field in ("uid", "gid", "mode", "dir_mode"):
        value = config[field]
        limit = 0o777 if "mode" in field else 2**32 - 2
        require(value is None or (type(value) is int and 0 <= value <= limit),
                "invalid ownership or mode")
        if value is not None:
            require(not fs.WINDOWS, "Unix metadata unsupported on Windows")
            if not system and field in ("mode", "dir_mode"):
                access = 0o500 if field == "dir_mode" else 0o400
                require(value & access == access, "mode must permit verification")
                if field == "dir_mode" and config["kind"] == "directory":
                    require(value & 0o200, "managed tree needs owner write permission")
            if system:
                require((not value & 0o022) if "mode" in field else field != "uid" or value == 0,
                        "system paths must remain root-owned without other writers")
            if config["confidential"] and "mode" in field:
                require(not value & 0o077, "confidential mode is too open")
    require(fs.WINDOWS or not config["acl"], "private ACL requires Windows")
    if "file_acl" in config:
        require(fs.WINDOWS and config["file_acl"] is True and config["kind"] == "directory"
                and not config["acl"] and not config["confidential"],
                "file-only ACL requires an ordinary Windows directory without a tree ACL")
    require(type(config["retention"]) is int and config["retention"] >= 1,
            "retention must be positive")
    kind, delivery = config["kind"], config["delivery"]
    require(kind in ("file", "directory", "metadata"), "invalid resource kind")
    require(config["policy"] in ("overlay", "prune"), "invalid directory policy")
    require(config["policy"] == "overlay" or kind == "directory", "prune requires directory")
    require(not config["confidential"] or config["policy"] != "prune",
            "confidential pruning requires a backup mechanism and is unavailable")
    require(not config["allow_empty_prune"] or config["policy"] == "prune",
            "empty pruning requires prune policy")
    require(not config["preserve"] or kind == "metadata", "preserve requires metadata")
    require(kind != "file" or config["dir_mode"] is None, "file has no directory mode")
    require(kind != "metadata" or config["mode"] is None, "use --dir-mode for metadata")
    if kind == "metadata":
        require(delivery == "none" and not config["confidential"], "metadata has no payload")
    else:
        require(delivery in ("live", "snapshot", "supplied"), "invalid delivery")
        require(delivery != "supplied" or kind == "file", "stdin requires a file")
        require(delivery != "snapshot" or not config["confidential"],
                "confidential snapshots cannot be persisted")
    fs.absolute(config["destination"])
    if delivery == "live" or (delivery == "snapshot" and config["source"] is not None):
        fs.absolute(config["source"])
    else:
        require(config["source"] is None, "unexpected source")


def roots(system: bool) -> tuple[Path, Path]:
    """Choose local configuration and state directories for this scope."""
    if fs.WINDOWS:
        base = fs.win.data_root(system)
        return base / "config", base / "state"
    if sys.platform == "darwin":
        base = (Path("/Library") if system else Path.home() / "Library") / "Application Support/extfd"
        return base / "config", base / "state"
    if system:
        return Path("/etc/extfd"), Path("/var/lib/extfd")
    home = Path.home()
    return (Path(os.getenv("XDG_CONFIG_HOME") or home / ".config") / "extfd",
            Path(os.getenv("XDG_STATE_HOME") or home / ".local/state") / "extfd")


def check_identity(system: bool) -> None:
    """Never mix elevated execution with per-user mappings."""
    privileged = bool(fs.win.shell.IsUserAnAdmin()) if fs.WINDOWS else os.geteuid() == 0
    require(privileged == system, "scope does not match process privileges")
    if not fs.WINDOWS:
        require(os.getuid() == os.geteuid(), "setuid execution refused")


@contextmanager
def locked(path: Path, writing: bool) -> Iterator[None]:
    """Take a nonblocking OS lock; never create a lock on read-only runs."""
    with path.open("r+b" if writing else "rb") as handle:
        try:
            if fs.WINDOWS:
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if writing else msvcrt.LK_NBRLCK, 1)
            else:
                import fcntl
                mode = fcntl.LOCK_EX if writing else fcntl.LOCK_SH
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
        except OSError as exc:
            raise Invalid("scope busy or locking unavailable") from exc
        yield


def unique(items: list) -> dict:
    """Forbid duplicate JSON keys."""
    result = dict(items)
    require(len(result) == len(items), "duplicate metadata key")
    return result


def empty_state() -> dict:
    """Create a never-deployed baseline only for a new registration."""
    return {"revision": 0, "time": None, "files": {}, "directories": [], "deployments": []}


class Store:
    """One local scope; all operations run under the same lock."""

    def __init__(self, system: bool):
        """Select locations without touching the filesystem."""
        self.system = system
        self.config, self.state = roots(system)
        self.registry = self.config / "registry.json"
        self.entries: dict[str, dict] = {}
        self.archives: list[dict] = []
        self.key = b""

    def initialize(self) -> None:
        """Prepare private roots and an exclusive lock file on first use."""
        for root in (self.state, self.config):
            fs.parents(root, self.system)
            fs.private(root, True, self.system)
        lock = self.state / "lock"
        if not fs.inspect(lock, False):
            try:
                if fs.WINDOWS:
                    fs.win.make(lock, False, self.system)
                else:
                    os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass

    @contextmanager
    def open(self, writing: bool, create: bool = False) -> Iterator[None]:
        """Open a validated scope, failing closed on partial initialization."""
        check_identity(self.system)
        for root in (self.config, self.state):
            fs.absolute(str(root))
        require(not fs.overlaps(self.config, self.state), "overlapping storage roots")
        exists = [fs.inspect_local(root, True, self.system) for root in (self.state, self.config)]
        if not any(exists):
            if not (writing and create):
                yield
                return
            self.initialize()
        for root in (self.state, self.config):
            fs.private(root, True, self.system)
        lock = self.state / "lock"
        fs.private(lock, False, self.system)
        with locked(lock, writing):
            key = self.state / "key"
            if not fs.inspect(key, False):
                require(writing and create and not any(self.config.iterdir())
                        and set(self.state.iterdir()) == {lock}, "missing scope key")
                self.key = os.urandom(32)
                fs.atomic(key, self.key, self.system)
                self.commit()
            fs.private(key, False, self.system)
            self.key = key.read_bytes()
            require(len(self.key) == 32, "invalid scope key")
            registry = self.read(self.registry)
            require(set(registry) == {"active", "retired"}
                    and type(registry["active"]) is dict and type(registry["retired"]) is list,
                    "invalid registry")
            self.entries, self.archives = registry["active"], registry["retired"]
            seen = set()
            for rid, entry in self.entries.items():
                identifier(rid)
                self.validate_entry(entry)
                require(entry["generation"] not in seen, "duplicate generation")
                seen.add(entry["generation"])
                self.check_paths(rid, entry["config"])
                self.baseline(entry)
                self.pending(entry)
            for archive in self.archives:
                require(type(archive) is dict and set(archive) == {"id", "entry"}, "invalid archive")
                identifier(archive["id"])
                self.validate_entry(archive["entry"])
            yield

    def validate_entry(self, entry: dict) -> None:
        """Verify generation and immutable snapshot reference syntax."""
        require(type(entry) is dict and set(entry) == {"config", "generation", "pin"}
                and isinstance(entry["generation"], str) and TOKEN.fullmatch(entry["generation"]),
                "invalid registration")
        validate(entry["config"], self.system)
        if entry["config"]["delivery"] == "snapshot":
            require(isinstance(entry["pin"], str) and TOKEN.fullmatch(entry["pin"]), "bad pin")
        else:
            require(entry["pin"] is None, "unexpected pin")

    def check_paths(self, rid: str, config: dict) -> None:
        """Keep all sources, state and owned destination trees disjoint."""
        dest = Path(config["destination"])
        source = Path(config["source"]) if config["source"] else None
        for root in (self.config, self.state):
            require(not fs.overlaps(dest, root) and not (source and fs.overlaps(source, root)),
                    "mapping overlaps extfd storage")
        require(not source or not fs.overlaps(source, dest), "source overlaps destination")
        for other, entry in self.entries.items():
            if rid == other:
                continue
            existing = entry["config"]
            target = Path(existing["destination"])
            require(not fs.overlaps(dest, target)
                    and not (source and fs.overlaps(source, target))
                    and not (existing["source"] and fs.overlaps(dest, Path(existing["source"]))),
                    "overlapping resource paths")

    def sign(self, path: Path, payload: dict) -> str:
        """Bind metadata to its filename and scope."""
        return hmac.new(self.key, b"record\0" + encode([path.name, 1, payload]), "sha256").hexdigest()

    def write(self, path: Path, payload: dict) -> None:
        """Commit one protected document atomically."""
        document = {"version": 1, "data": payload, "mac": self.sign(path, payload)}
        fs.atomic(path, encode(document) + b"\n", self.system)

    def read(self, path: Path) -> dict:
        """Verify framing, version and integrity before returning a document."""
        fs.private(path, False, self.system)
        try:
            document = json.loads(path.read_bytes(), object_pairs_hook=unique)
            require(type(document) is dict and set(document) == {"version", "data", "mac"},
                    "malformed document")
            require(type(document["version"]) is int and document["version"] == 1,
                    "unsupported schema version")
            payload = document["data"]
            require(type(payload) is dict and isinstance(document["mac"], str)
                    and hmac.compare_digest(document["mac"], self.sign(path, payload)),
                    "metadata integrity failure")
            return payload
        except (ValueError, TypeError, RecursionError) as exc:
            raise Invalid("corrupt metadata") from exc

    def commit(self) -> None:
        """Publish the active registry and retired generation references."""
        self.write(self.registry, {"active": self.entries, "retired": self.archives})

    def path(self, entry: dict, suffix: str) -> Path:
        """Use internal random names, never resource IDs, for storage paths."""
        return self.state / (entry["generation"] + "." + suffix + ".json")

    def baseline(self, entry: dict) -> dict:
        """Load the last committed fingerprints; never infer missing state."""
        state = self.read(self.path(entry, "state"))
        require(set(state) == set(empty_state()) and type(state["revision"]) is int
                and state["revision"] >= 0 and type(state["files"]) is dict
                and type(state["directories"]) is list and type(state["deployments"]) is list,
                "invalid baseline")
        require(len(state["deployments"]) == min(20, state["revision"]), "missing deployment history")
        for offset, record in enumerate(reversed(state["deployments"])):
            require(type(record) is dict and set(record) == {"revision", "time", "members"}
                    and record["revision"] == state["revision"] - offset
                    and isinstance(record["time"], str) and type(record["members"]) is int,
                    "invalid deployment history")
        kind = entry["config"]["kind"]
        if state["revision"] == 0:
            require(state == empty_state(), "inconsistent initial baseline")
        else:
            require(isinstance(state["time"], str) and
                    state["time"] == state["deployments"][-1]["time"] and
                    len(state["files"]) == state["deployments"][-1]["members"] and
                    (kind != "file" or set(state["files"]) == {"."}) and
                    (kind != "metadata" or not state["files"]), "inconsistent baseline")
        for name, digest in state["files"].items():
            relative(name, kind == "directory")
            require(isinstance(digest, str) and DIGEST.fullmatch(digest), "invalid fingerprint")
        for name in state["directories"]:
            require(kind == "directory", "unexpected directory membership")
            relative(name, True)
        return state

    def pending(self, entry: dict) -> Optional[dict]:
        """Identify interrupted work without replaying its instructions."""
        path = self.path(entry, "transaction")
        if not fs.inspect(path, False):
            return None
        data = self.read(path)
        require(set(data) == {"operation", "revision", "review", "time"}
                and data["operation"] in ("apply", "restore")
                and type(data["revision"]) is int and isinstance(data["time"], str)
                and isinstance(data["review"], str) and DIGEST.fullmatch(data["review"]),
                "invalid transaction")
        return data

    def restored(self, entry: dict) -> set[str]:
        """Remember explicit restores of absent members without asserting ownership."""
        path = self.path(entry, "restored")
        if not fs.inspect(path, False):
            return set()
        record = self.read(path)
        require(entry["config"]["kind"] == "directory" and set(record) == {"members"}
                and type(record["members"]) is list, "invalid restore record")
        for name in record["members"]:
            relative(name, True)
        return set(record["members"])

    def fingerprint(self, data: bytes, confidential: bool) -> str:
        """Separate secret fingerprints from the record authentication domain."""
        if confidential:
            return hmac.new(self.key, b"secret\0" + data, "sha256").hexdigest()
        return hashlib.sha256(data).hexdigest()

    def registration(self, rid: str, config: dict, refresh: bool) -> tuple[dict, bool]:
        """Preserve history only across compatible registration changes."""
        identifier(rid)
        validate(config, self.system)
        self.check_paths(rid, config)
        old = self.entries.get(rid)
        if old:
            before = old["config"]
            require(all(before[k] == config[k] for k in ("destination", "kind", "confidential")),
                    "unregister before changing destination, kind or confidentiality")
            if before == config and not refresh:
                return old, False
            require(not self.pending(old), "resolve interrupted deployment first")
        entry = {"config": config, "generation": old["generation"] if old else uuid4().hex,
                 "pin": None}
        if config["delivery"] == "snapshot":
            if old and old["pin"] and not refresh:
                require(old["config"]["source"] == config["source"], "use --refresh-snapshot")
                entry["pin"] = old["pin"]
            else:
                entry["pin"] = uuid4().hex
        else:
            require(not refresh, "refresh requires snapshot delivery")
        return entry, True
