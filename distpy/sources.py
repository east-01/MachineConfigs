"""Explicit payload sources and build-host root resolution (never fetch secrets)."""
import json
from fnmatch import fnmatchcase
import os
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


def reject_link(path, info):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Linked source paths are refused: {path}")


def assert_unlinked(path, checked=None):
    """Check parents first. Share verified parents only within one export pair."""
    for part in [*reversed(path.parents), path]:
        if checked is not None and part != path and part in checked:
            continue
        try:
            info = part.lstat()
        except FileNotFoundError:
            return None
        reject_link(part, info)
        if checked is not None and part != path:
            checked.add(part)
    return info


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


def inspect_source(base, source, checked=None):
    path = base.joinpath(*relative_path(source["path"]).parts)
    info = assert_unlinked(path.absolute(), checked)
    if info is not None:
        path.resolve(strict=True).relative_to(base.resolve(strict=True))
    return path, info


def files_at(base, source, *, bin_script=False, entry=None, exclude=()):
    """Walk once. Each child has a checked parent; never follow a directory link."""
    prefix = bundle_path(source)
    path, info = inspect_source(base, source)
    if info is None:
        raise ValueError(f"Source does not exist: {prefix}")
    files = []

    def walk(item, metadata, relative):
        if item.name == "__pycache__" or item.name.endswith(".pyc"):
            return
        if stat.S_ISDIR(metadata.st_mode):
            # On Windows the directory listing already supplies attributes,
            # including the reparse-point bit. Avoid per-child SMB path probes.
            with os.scandir(item) as listing:
                children = sorted(listing, key=lambda child: child.name)
            for child in children:
                if any(fnmatchcase(child.name.casefold(), pattern.casefold()) for pattern in exclude):
                    continue
                child_info = child.stat(follow_symlinks=False)
                reject_link(child.path, child_info)
                walk(Path(child.path), child_info, relative + "/" + child.name)
        elif stat.S_ISREG(metadata.st_mode):
            files.append((item, relative))
        else:
            raise ValueError(f"Source is not a regular file: {item}")

    walk(path, info, prefix)
    if bin_script:
        if entry is not None:
            relative_path(entry)
        if stat.S_ISDIR(info.st_mode):
            if not entry or not any(local == path / entry for local, _ in files):
                raise ValueError("bin-script needs an existing entry inside its source directory.")
        elif entry:
            raise ValueError("bin-script entry is only valid for a directory source.")
    return files


def source_files(repo, source, **options):
    validate_source(source)
    if source["type"] not in FILE_TYPES:
        return []
    base = repo / "config" if source["type"] == "repo-file" else resolve_root(repo, source)
    return files_at(base, source, **options)


def copy_files(files, payload):
    for source_path, relative in files:
        destination = payload / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination)
    return [relative for _, relative in files]


def copy_source(repo, source, payload, **options):
    return copy_files(source_files(repo, source, **options), payload)


def git_state(base):
    # Only an exact checkout is recorded. Avoid asking Git to search every
    # ancestor of an ordinary network directory.
    if not (base / ".git").exists():
        return None, "not-a-git-checkout"

    def git(*args):
        return subprocess.run(["git", "--no-optional-locks", "-C", str(base), *args],
                              check=True, capture_output=True, text=True, timeout=15).stdout

    try:
        top = git("rev-parse", "--show-toplevel").strip()
        if Path(top).resolve() != base.resolve():
            return None, "not-a-git-checkout"
        revision = git("rev-parse", "HEAD").strip()
        dirty = git("status", "--porcelain", "--untracked-files=all")
        return revision, "dirty" if dirty.strip() else "clean"
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Git metadata check timed out. Check the share and retry.") from exc
    except (OSError, subprocess.CalledProcessError):
        return None, "not-a-git-checkout"
