"""Compose two local sources into OpenCode's per-user V2 configuration."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import ntpath
import os
from pathlib import Path
import posixpath
import re
from typing import Optional

from . import agentconfigs, process
from .model import CONVERGED, DRIFT, FAILED, MISSING, UNSUPPORTED, Result
from .resources import fs, storage

SOURCES = {"instructions": "AGENTS.md", "skills": "skills"}
MARK = "/* MachineConfigs:opencode.agentconfigs:"
HEADER = "// MachineConfigs: OpenCode AgentConfigs sources\n"
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\r\n]*|/\*[\s\S]*?\*/|[^\x20\t\r\n,{}\[\]":/]+|[^ \t\r\n]')


class Conflict(Exception):
    """An edit would require guessing ownership."""


def marker(key: str, value: str, field: bool = False) -> str:
    """Bind ownership to one exact key and value, even after reformatting."""
    digest = hashlib.sha256((key + "\0" + value).encode()).hexdigest()[:16]
    return f"{MARK}{digest}{' field' if field else ''} */"


def literal(key: str, value: str, field: bool = False) -> str:
    return marker(key, value, field) + " " + json.dumps(value)


def new_field(key: str, value: str) -> str:
    return f'"{key}": [{literal(key, value, True)}]'


def generated(values: dict[str, str]) -> str:
    fields = ["  " + new_field(key, values[key]) for key in SOURCES if key in values]
    return HEADER + "{\n" + ",\n".join(fields) + "\n}\n"


def unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def invalid_constant(_):
    raise ValueError("non-JSON number")


@dataclass
class Entry:
    value: str
    index: int
    tag: Optional[re.Match]
    field: bool


class Document:
    """Validate JSONC and retain source offsets for only the two root arrays."""

    def __init__(self, text: str, editable: bool):
        self.text = text
        self.tokens = []
        tags = {}
        for token in TOKEN.finditer(text, int(text.startswith("\ufeff"))):
            if token[0] in ('"', "/"):
                raise ValueError("incomplete string or comment")
            if token[0].startswith(("//", "/*")):
                if token[0].startswith(MARK):
                    if not editable or len(self.tokens) in tags:
                        raise Conflict
                    tags[len(self.tokens)] = token
                continue
            self.tokens.append(token)

        # Whitespace between tokens prevents comments from joining invalid fragments.
        tokens = self.tokens
        clean = []
        for i, token in enumerate(tokens):
            if (token[0] == "," and i and i + 1 < len(tokens) and tokens[i + 1][0] in ("]", "}")
                    and tokens[i - 1][0] not in ("[", "{", ",")):
                continue
            clean.append(token[0])
        data = json.loads(" ".join(clean), object_pairs_hook=unique, parse_constant=invalid_constant)
        if not isinstance(data, dict):
            raise ValueError("object required")
        self.arrays = {}
        self.entries = {key: [] for key in SOURCES}
        depth = 0
        for i, token in enumerate(tokens):
            if depth == 1 and token[0] == ":":
                key = json.loads(tokens[i - 1][0])
                if key in SOURCES:
                    values = data[key]
                    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                        raise ValueError("string array required")
                    self.arrays[key] = i + 1
                    for n, value in enumerate(values):
                        index = i + 2 + n * 2
                        tag = tags.pop(index, None)
                        field = bool(tag and tag[0].endswith(" field */"))
                        if tag and tag[0] != marker(key, value, field):
                            raise Conflict
                        self.entries[key].append(Entry(value, index, tag, field))
            if token[0] in ("[", "{"):
                depth += 1
            elif token[0] in ("]", "}"):
                depth -= 1
        if tags:
            raise Conflict

    def remove(self, key: str, entry: Entry) -> list:
        """Remove an unchanged generated field or just the tagged item and a separator."""
        tokens = self.tokens
        i = entry.index
        start = tokens[self.arrays[key] - 2].start()
        end = tokens[i + 1].end()
        if entry.field and self.text[start:end] == new_field(key, entry.value):
            edits = [(start, end, "")]
            comma = tokens[i + 2]
            if comma[0] == ",":
                edits.append((comma.start(), comma.end(), ""))
            return edits
        edits = [(entry.tag.start(), entry.tag.end(), ""), (tokens[i].start(), tokens[i].end(), "")]
        comma = tokens[i + 1] if tokens[i + 1][0] == "," else tokens[i - 1]
        if comma[0] == ",":
            edits.append((comma.start(), comma.end(), ""))
        return edits

    def edit(self, desired: dict[str, str], other: Document, platform: str) -> Optional[str]:
        """Apply non-overlapping token edits. Unmarked sources are always user-owned."""
        edits = []
        added = {}
        owned = {}
        remaining = {}
        tokens = self.tokens
        for key in SOURCES:
            entries = self.entries[key]
            managed = [e for e in entries if e.tag]
            if len(managed) > 1:
                raise Conflict
            want = desired.get(key)
            if want:
                matches = [e for e in other.entries[key] + entries if not e.tag
                           and normalized(e.value, platform) == normalized(want, platform)]
                if len(matches) > 1:
                    raise Conflict
                if matches:
                    want = None
                else:
                    remaining[key] = want
            if managed:
                entry, = managed
                owned[key] = entry.value
                i = entry.index
                if want:
                    if want != entry.value:
                        edits.append((entry.tag.start(), entry.tag.end(), marker(key, want, entry.field)))
                        edits.append((tokens[i].start(), tokens[i].end(), json.dumps(want)))
                else:
                    edits.extend(self.remove(key, entry))
            elif want:
                if key not in self.arrays:
                    added[key] = want
                else:
                    pos = tokens[entries[-1].index if entries else self.arrays[key]].end()
                    edits.append((pos, pos, (", " if entries else "") + literal(key, want)))

        if added:
            newline = "\r\n" if "\r\n" in self.text else "\n"
            fields = ["  " + new_field(k, v) for k, v in added.items()]
            insert = newline + ("," + newline).join(fields) + ("," if len(tokens) > 2 else newline)
            edits.append((tokens[0].end(), tokens[0].end(), insert))
        if self.text == generated(owned):
            # Only an untouched generated document may disappear on removal.
            return generated(remaining) if remaining else None
        if owned and not remaining:
            for header in (HEADER, HEADER.replace("\n", "\r\n")):
                if self.text.startswith(header):
                    edits.append((0, len(header), ""))
        text = self.text
        for start, end, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[end:]
        return text


def normalized(value: str, platform: str) -> str:
    """Compare literal local paths without probing arbitrary user paths or URLs."""
    path = ntpath if platform == "windows" else posixpath
    value = re.sub(r"\{env:([A-Za-z_][A-Za-z_0-9]*)\}", lambda m: os.getenv(m[1], ""), value)
    if value.startswith("~/") or (platform == "windows" and value.startswith("~\\")):
        value = str(Path.home()) + value[1:]
    return path.normcase(path.normpath(value))


def installed(destination: str) -> bool:
    """The prerequisite already checked platform policy. Confirm the active local generation."""
    root = Path.home().joinpath(*agentconfigs.destination_parts(destination))
    store = storage.Store(False)
    with store.open(False):
        entry = store.entries.get("machineconfigs.agentconfigs")
        if (not entry or Path(entry["config"]["destination"]) != root
                or store.pending(entry) or store.restored(entry)):
            return False
        baseline = store.baseline(entry)
        return bool("AGENTS.md" in baseline["files"] and "skills" in baseline["directories"]
                    and fs.inspect_local(root / "AGENTS.md", False, False)
                    and fs.inspect_local(root / "skills", True, False))


def snapshot(path: Path):
    """Capture bytes and access controls for an optimistic concurrency check."""
    info = fs.inspect_local(path, False, False)
    if info is None:
        return None, None
    meta = fs.metadata(path, info)
    if fs.WINDOWS:
        if not fs.win.owned(meta["security"], False) or fs.win.extra_streams(path):
            raise ValueError("unsupported file metadata")
    elif info.st_uid != os.geteuid():
        raise ValueError("unexpected owner")
    return path.read_bytes().decode("utf-8"), meta


def configure(platform: str, node: dict, writing: bool) -> Result:
    """Never surface config text, expanded values, parser exceptions or CLI output."""
    try:
        desired = {}
        if node["id"] == "opencode.agentconfigs":
            destination, = node["args"]
            if set(node.get("probe_requires", [])) != {"package.opencode-cli", "agents.configs"}:
                raise ValueError("missing prerequisites")
            code, version, _ = process.capture(["opencode", "--version"], timeout=15)
            if code or version.strip() != "opencode v2.6.7":
                return Result(UNSUPPORTED, "Requires verified OpenCode CLI v2.6.7; check opencode --version")
            if not installed(destination):
                return Result(FAILED, "Check active extfd AgentConfigs registration, AGENTS.md and skills directory")
            desired = {key: destination + "/" + leaf for key, leaf in SOURCES.items()}
        elif node["id"] != "opencode.uninstall-agentconfigs" or node["args"]:
            raise ValueError("unexpected operation")

        folder = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
        primary, target = folder / "opencode.json", folder / "opencode.jsonc"
        original, _ = snapshot(primary)
        text, meta = snapshot(target)
        other = Document(original if original is not None else "{}", False)
        document = Document(text if text is not None else generated({}), True)
        updated = document.edit(desired, other, platform)
        if updated == text:
            return Result(CONVERGED, "OpenCode AgentConfigs sources present" if desired else
                          "No MachineConfigs-managed AgentConfigs entries remain in OpenCode", verified=True)
        if not writing:
            return Result(MISSING, "Update global OpenCode AgentConfigs sources" if desired else
                          "Uninstall the integration by removing only marked AgentConfigs entries from OpenCode")
        if updated is not None:
            Document(updated, True)

        def recheck():
            if snapshot(target) != (text, meta) or snapshot(primary)[0] != original:
                raise Conflict

        if updated is None:
            recheck()
            target.unlink()
            fs.sync_directory(folder)
        else:
            fs.parents(folder, False)
            fs.atomic(target, updated.encode("utf-8"), False, meta, recheck)
        return configure(platform, node, False)
    except Conflict:
        return Result(DRIFT, "Review duplicate paths, edited or detached OpenCode markers and concurrent edits",
                      replaceable=False)
    except (ValueError, OSError, KeyError, TypeError, RecursionError, fs.Refused):
        return Result(FAILED, "Check OpenCode JSON/JSONC syntax, source arrays, file ownership and local paths")
