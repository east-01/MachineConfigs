"""Explicit payload sources and build-host root resolution (never fetch secrets)."""
import json
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

ROOT_NAME = re.compile(r"[a-z][a-z0-9-]*\Z")
FILE_TYPES = {"repo-file", "external-file"}
SOURCE_TYPES = FILE_TYPES | {"onepassword-field", "onepassword-attachment"}


def relative_path(value):
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value
            or value.startswith("/") or any(ord(c) < 32 for c in value)
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError(f"Unsafe relative source path: {value!r}")
    return PurePosixPath(value)


def validate_source(source):
    if (not isinstance(source, dict) or not isinstance(source.get("type"), str)
            or source["type"] not in SOURCE_TYPES):
        raise ValueError("source must be a mapping with a known explicit type.")
    kind = source["type"]
    if kind in FILE_TYPES:
        allowed = {"type", "path"} | ({"root"} if kind == "external-file" else set())
        if source.keys() - allowed:
            raise ValueError("Unknown file source fields.")
        relative_path(source.get("path"))
        if kind == "external-file" and (
                not isinstance(source.get("root"), str) or not ROOT_NAME.fullmatch(source["root"])):
            raise ValueError("external-file needs a valid root name.")
    else:
        for key in ("vault", "item"):
            if not isinstance(source.get(key), str) or not source[key].strip():
                raise ValueError(f"{kind} needs {key}.")
        fields = (("attachment",) if kind == "onepassword-attachment" else
                  ("field",) if "field" in source else ("username_field", "password_field"))
        if any(not isinstance(source.get(key), str) or not source[key].strip() for key in fields):
            raise ValueError(f"{kind} needs {', '.join(fields)}.")
        if "section" in source and not isinstance(source["section"], str):
            raise ValueError("source section must be a string.")


def bundle_path(source):
    validate_source(source)
    if source["type"] not in FILE_TYPES:
        raise ValueError("This kind requires a file payload source.")
    prefix = "config" if source["type"] == "repo-file" else "external/" + source["root"]
    return prefix + "/" + source["path"]


def load_roots(repo):
    path = repo / "distpy/source-roots.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or set(data) != {"schema_version", "machines"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["machines"], dict)):
        raise ValueError(f"Invalid {path}: expected schema_version 1 and machines mapping.")
    names = set()
    for hostname, machine in data["machines"].items():
        if (not isinstance(hostname, str) or not hostname.strip() or hostname.lower() in names
                or not isinstance(machine, dict) or set(machine) != {"roots"}
                or not isinstance(machine["roots"], dict)):
            raise ValueError(f"Invalid or duplicate machine in {path}.")
        names.add(hostname.lower())
        for root, folder in machine["roots"].items():
            if (not ROOT_NAME.fullmatch(root) or not isinstance(folder, str) or not folder.strip()):
                raise ValueError(f"Invalid root mapping in {path}.")
    return data


def assert_unlinked(path):
    """lstat every component, including junctions (also on Python 3.9)."""
    for part in [path, *path.parents]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Linked source paths are refused: {part}")


def configured_root(repo, root):
    """Resolve the mapping without accessing the potentially disconnected share."""
    hostname = socket.gethostname()
    data = load_roots(repo)
    machine = next((v for k, v in data["machines"].items() if k.lower() == hostname.lower()), {})
    folder = machine.get("roots", {}).get(root)
    error = f"Build machine {hostname!r}, source root {root!r}: edit distpy/source-roots.json"
    if not folder:
        raise ValueError(error + " (machine or root not listed).")
    base = Path(folder)
    if not base.is_absolute():
        raise ValueError(error + " (root folder must be absolute).")
    return base


def resolve_root(repo, source):
    base = configured_root(repo, source["root"])
    if not base.is_dir():
        raise ValueError(f"Build machine {socket.gethostname()!r}, source root {source['root']!r}: "
                         "edit distpy/source-roots.json (root folder missing or not absolute).")
    return base


def _accessible(folder):
    # A thread blocked in a network filesystem call cannot be cancelled.
    # Put the filesystem access in a child process that can be stopped.
    probe = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c",
         "import os,sys; sys.exit(0 if os.path.isdir(sys.argv[1]) else 3)", str(folder)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        probe.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # Windows may wait for SMB I/O even after TerminateProcess. Unlike
        # subprocess.run(timeout=...), don't hold up review while reaping it.
        probe.kill()
        threading.Thread(target=probe.wait, daemon=True).start()
        return False
    if probe.returncode not in (0, 3):
        raise RuntimeError(f"External root probe failed (exit {probe.returncode}).")
    return probe.returncode == 0


def unavailable_roots(repo, names):
    folders = {name: configured_root(repo, name) for name in sorted(set(names))}
    if not folders:
        return set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        checks = {folder: pool.submit(_accessible, folder) for folder in set(folders.values())}
        return {name for name, folder in folders.items() if not checks[folder].result()}


def resolve_source(repo, source):
    validate_source(source)
    if source["type"] not in FILE_TYPES:
        return None
    if source["type"] == "repo-file":
        base = repo / "config"
    else:
        base = resolve_root(repo, source)
    path = base.joinpath(*relative_path(source["path"]).parts)
    assert_unlinked(path.absolute())
    path.resolve().relative_to(base.resolve())
    if not path.exists():
        raise ValueError(f"Source does not exist: {bundle_path(source)}")
    return base, path


def source_files(repo, source):
    resolved = resolve_source(repo, source)
    if resolved is None:
        return []
    _, path = resolved
    files = []
    def walk(item):
        assert_unlinked(item.absolute())
        if item.name == "__pycache__" or item.name.endswith(".pyc"):
            return
        if item.is_dir():
            for child in sorted(item.iterdir()):
                walk(child)
        elif item.is_file():
            files.append(item)
        else:
            raise ValueError(f"Source is not a regular file: {item}")
    walk(path)
    prefix = bundle_path(source)
    return [(item, prefix + ("/" + item.relative_to(path).as_posix() if path.is_dir() else ""))
            for item in files]


def copy_source(repo, source, payload):
    files = source_files(repo, source)
    for source_path, relative in files:
        destination = payload / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination)
    return [relative for _, relative in files]


def git_state(base):
    try:
        top = subprocess.run(["git", "-C", str(base), "rev-parse", "--show-toplevel"],
                             check=True, capture_output=True, text=True).stdout.strip()
        if Path(top).resolve() != base.resolve():
            return None, "not-a-git-checkout"
        revision = subprocess.run(["git", "-C", str(base), "rev-parse", "HEAD"],
                                  check=True, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(base), "status", "--porcelain", "--untracked-files=all"],
                               check=True, capture_output=True, text=True).stdout
        return revision, "dirty" if dirty.strip() else "clean"
    except (OSError, subprocess.CalledProcessError):
        return None, "not-a-git-checkout"
