"""Path validation, platform metadata and single-file commits."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
import re
import stat
import sys
import unicodedata
from typing import Callable, Optional
from uuid import uuid4

WINDOWS = os.name == "nt"
if WINDOWS:
    import extfd_win as win


class Refused(Exception):
    """An expected resource failure with a payload-free diagnostic."""


class Invalid(Refused):
    """A shared safety or configuration failure; stop the operation."""


def require(condition: object, message: str) -> None:
    """Validate untrusted configuration and persistent data."""
    if not condition:
        raise Invalid(message)


def component(name: str) -> bool:
    """Accept portable, unambiguous path components."""
    return bool(name and not name.endswith((" ", "."))
                and not re.search(r'[\x00-\x1f<>:"/\\|?*\ud800-\udfff]', name)
                and not re.match(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\.|$)", name)
                and not (WINDOWS and re.search(r"~[0-9]+(\.|$)", name)))


def absolute(value: str) -> Path:
    """Require literal paths, without expansion, parent escapes or devices."""
    require(isinstance(value, str), "expected a path")
    path = Path(value)
    require(path.is_absolute() and len(path.parts) > 1
            and (WINDOWS or path.anchor == "/")
            and not path.anchor.startswith(("\\\\?", "\\\\."))
            and all(component(part) for part in path.parts[1:]), "unsafe absolute path")
    return path


def folded(value: str) -> str:
    """Conservatively compare names across case and Unicode conventions."""
    return unicodedata.normalize("NFC", value).casefold()


def overlaps(first: Path, second: Path) -> bool:
    """Detect equal and nested destinations, including case aliases."""
    size = min(len(first.parts), len(second.parts))
    return all(folded(a) == folded(b)
               for a, b in zip(first.parts[:size], second.parts[:size]))


@lru_cache(maxsize=1)
def linux_mounts() -> dict[str, str]:
    """Read kernel mount types keyed by device number for this CLI invocation."""
    mounts = {}
    with open("/proc/self/mountinfo", encoding="ascii", errors="surrogateescape") as stream:
        for line in stream:
            fields = line.split()
            try:
                mounts[fields[2]] = fields[fields.index("-") + 1]
            except (IndexError, ValueError) as exc:
                raise Invalid("cannot validate local mounts") from exc
    return mounts


def local_device(device: int) -> bool:
    """Require a recognized local filesystem for Linux state and trusted paths."""
    if not sys.platform.startswith("linux"):
        return True
    kind = linux_mounts().get(f"{os.major(device)}:{os.minor(device)}")
    return kind in {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "tmpfs",
                    "ramfs", "overlay", "bcachefs", "erofs", "squashfs", "jfs", "rootfs"}


def inspect_local(path: Path, directory: bool, system: bool) -> Optional[os.stat_result]:
    """Validate local storage before use, including existing mount points."""
    if WINDOWS and not win.fixed(path):
        raise Refused("local fixed volume required")
    info = inspect(path, directory, system)
    if sys.platform.startswith("linux"):
        ancestor = path
        while True:
            try:
                device = info.st_dev if info else ancestor.lstat().st_dev
                break
            except FileNotFoundError:
                if ancestor == ancestor.parent:
                    raise
                ancestor = ancestor.parent
        if not local_device(device):
            raise Refused("unrecognized or remote filesystem")
    return info


def inspect(path: Path, directory: bool, system: bool = False) -> Optional[os.stat_result]:
    """Inspect every existing component; only absence may return None."""
    absolute(str(path))
    if WINDOWS and system and not win.fixed(path):
        raise Refused("system mappings require a local fixed drive")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            if WINDOWS:
                attributes = win.attributes(current)
                if attributes & 0x400:
                    raise Refused("reparse point refused")
                if not system and current != path:
                    # GetFileAttributesW already verified this ancestor. Avoid
                    # reopening each parent over SMB for every member and pass.
                    if not attributes:
                        return None
                    if not attributes & 0x10:
                        raise Refused("directory expected")
                    continue
            info = current.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise Refused("linked path refused")
        if current != path or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise Refused("directory expected")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused("non-regular or hard-linked file refused")
        if system:
            trusted = win.trusted(current) if WINDOWS else (
                info.st_uid == 0 and not info.st_mode & 0o022 and local_device(info.st_dev))
            if not trusted:
                raise Refused("untrusted system path")
    return info


def private(path: Path, directory: bool, system: bool) -> None:
    """Verify that centralized storage is inaccessible to other users."""
    info = inspect(path, directory)
    if not info:
        raise Invalid("missing private storage")
    if WINDOWS:
        safe = win.fixed(path) and win.protected(win.security(path), directory, system)
    else:
        safe = info.st_uid == (0 if system else os.geteuid()) and not info.st_mode & 0o077
    require(safe, "insecure storage permissions")


def mkdir(path: Path, system: bool) -> None:
    """Create one protected directory."""
    if WINDOWS:
        win.make(path, True, system)
    else:
        path.mkdir(mode=0o700)


def parents(path: Path, system: bool) -> None:
    """Create missing ancestors privately and reject redirected parents."""
    if path == Path(path.anchor) or inspect(path, True, system):
        return
    parents(path.parent, system)
    mkdir(path, system)


def metadata(path: Path, info: os.stat_result) -> dict:
    """Record access controls and modification time for backup and review."""
    result = {"mtime": info.st_mtime_ns}
    if WINDOWS:
        result["security"] = win.security(path)
    else:
        result.update(mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid)
    return result


def desired(config: dict, directory: bool, previous: Optional[dict]) -> dict:
    """Resolve explicit requirements, retaining undeclared access controls."""
    if previous and config["preserve"]:
        return previous.copy()
    result = dict(previous or {})
    if WINDOWS:
        if config["acl"] or config["confidential"] or (not directory and config.get("file_acl")):
            result["security"] = "private"
    else:
        mode = config["dir_mode" if directory else "mode"]
        if config["confidential"] and mode is None:
            mode = 0o700 if directory else 0o600
        if mode is not None:
            result["mode"] = mode
        for key in ("uid", "gid"):
            if config[key] is not None:
                result[key] = config[key]
    return result


def matches(actual: dict, wanted: dict, directory: bool, system: bool) -> bool:
    """Compare access controls; modification times are informational."""
    for key, value in wanted.items():
        if key == "mtime":
            continue
        if key == "security" and value == "private":
            if not win.protected(actual[key], directory, system):
                return False
        elif actual[key] != value:
            return False
    return True


def enforce(path: Path, directory: bool, wanted: dict, system: bool) -> None:
    """Change only declared or preserved metadata, then verify it."""
    actual = metadata(path, path.lstat())
    if matches(actual, wanted, directory, system):
        return
    if WINDOWS:
        if not win.owned(actual["security"], system):
            raise Refused("foreign Windows owner")
        target = wanted["security"]
        win.set_acl(path, directory, system, None if target == "private" else target)
    else:
        uid, gid = wanted.get("uid", -1), wanted.get("gid", -1)
        if (uid != -1 and uid != actual["uid"]) or (gid != -1 and gid != actual["gid"]):
            os.chown(path, uid, gid, follow_symlinks=False)
        if "mode" in wanted:
            if wanted["mode"] & 0o7000:
                raise Refused("special permission bits require manual handling")
            os.chmod(path, wanted["mode"])
    if not matches(metadata(path, path.lstat()), wanted, directory, system):
        raise Refused("metadata verification failed")


def sync_directory(path: Path) -> None:
    """Persist directory entries on platforms with directory fsync."""
    if not WINDOWS:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic(path: Path, data: bytes, system: bool, wanted: Optional[dict] = None,
           recheck: Optional[Callable[[], None]] = None, restore_time: bool = False) -> None:
    """Write privately on the target volume and rename after final validation."""
    existed = inspect(path, False, system) is not None
    temp = path.with_name(".extfd-" + uuid4().hex + ".tmp")
    if WINDOWS:
        win.make(temp, False, system)
    else:
        os.close(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        private(temp, False, system)
        with temp.open("r+b") as stream:
            if stream.write(data) != len(data):
                raise Refused("short write")
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            if stream.read() != data:
                raise Refused("staged content verification failed")
        if wanted:
            if restore_time:
                os.utime(temp, ns=(wanted["mtime"], wanted["mtime"]))
            enforce(temp, False, wanted, system)
        if recheck:
            recheck()
        if existed:
            os.replace(temp, path)
        elif WINDOWS:
            # Windows rename fails if another writer installed a target.
            os.rename(temp, path)
        else:
            # Publish an absent file without clobbering an intervening create.
            os.link(temp, path, follow_symlinks=False)
            temp.unlink()
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)
