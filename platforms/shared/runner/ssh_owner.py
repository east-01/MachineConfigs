"""One-time, explicitly approved Windows ownership repair for a migrated SSH fragment."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
from typing import Optional

from .model import CONVERGED, DRIFT, Result
from .resources import api, content, fs, storage
from extfd_deploy import observe


def set_owner(handle: int, sid: str) -> None:
    """Change only OWNER_SECURITY_INFORMATION on the already-open file."""
    owner = ctypes.c_void_p()
    win = fs.win
    win.checked(win.adv.ConvertStringSidToSidW(sid, ctypes.byref(owner)))
    try:
        error = win.adv.SetSecurityInfo(wintypes.HANDLE(handle), 1, 1, owner, None, None, None)
        if error:
            raise ctypes.WinError(error)
    finally:
        win.kernel.LocalFree(owner)


def transfer(path: Path, identity: tuple, recheck) -> None:
    """Hold a single-link file against replacement while rechecking consent."""
    import msvcrt
    win = fs.win
    win.kernel.CreateFileW.restype = wintypes.HANDLE
    # GENERIC_READ | WRITE_OWNER, share read only, OPEN_EXISTING, OPEN_REPARSE_POINT.
    handle = win.kernel.CreateFileW(str(path), 0x80080000, 1, None, 3, 0x00200000, None)
    win.checked(handle != wintypes.HANDLE(-1).value)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        win.kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb"):
        info = os.fstat(fd)
        if info.st_nlink != 1 or not info.st_ino or (info.st_dev, info.st_ino) != identity:
            raise fs.Refused("SSH fragment changed before ownership repair")
        recheck()
        set_owner(handle, win.user_sid())
        # Keep the handle open through the permissions change. This path
        # may only receive metadata; no replacement or install is authorized.
        current = fs.inspect_local(path, False, False)
        if not current or (current.st_dev, current.st_ino) != identity or current.st_nlink != 1:
            raise fs.Refused("SSH ownership changed; recheck file identity before continuing")
        fs.enforce(path, False, {"security": "private"}, False)


def review(store, request, path: Path) -> tuple:
    """Require signed migration evidence and identical local, pinned and reviewed content."""
    rid = request.rid
    entry = store.entries.get(rid)
    if (not entry or entry["config"] != request.config or store.pending(entry)
            or request.config != api.configuration(path, acl=True)):
        raise fs.Refused("matching migrated SSH registration required; review ownership manually")
    state = store.baseline(entry)
    archive = store.path(entry, "legacy-" + hashlib.sha256(b".").hexdigest())
    if not fs.inspect(archive, False):
        raise fs.Refused("missing SSH migration evidence; review ownership manually")
    record = store.read(archive)
    info = fs.inspect_local(path, False, False)
    local = observe(path, False, store, False)
    sid = fs.win.user_sid()
    allowed = {f"O:BAD:{flags}(A;;FA;;;{sid})" for flags in ("P", "PAI")}
    if (not info or not local.meta or local.meta["security"] not in allowed
            or record.get("id") != rid or record.get("member") != "."
            or content.unpack(record.get("record")).strip().lower() != local.digest.encode("ascii")
            or state["files"].get(".") != local.digest or state["revision"] != 1
            or content.load_pin(store, entry) != request.stage or request.stage.files["."] != local.data):
        raise fs.Refused("SSH ownership or content differs from the migrated fragment; review manually")
    identity = (info.st_dev, info.st_ino)
    evidence = [rid, entry, state, identity, local.digest, local.meta]
    return identity, "ssh-owner:" + hashlib.sha256(storage.encode(evidence)).hexdigest()


def repair(request, writing: bool, approval: Optional[str]) -> Optional[Result]:
    """Never elevate, accept a caller-selected path, or reuse replacement consent."""
    path = Path.home() / ".ssh/config.d/machineconfigs-extended.conf"
    if request.rid != "machineconfigs.ssh.config" or request.config["destination"] != str(path):
        raise fs.Refused("unexpected SSH fragment mapping")
    if not fs.inspect_local(path, False, False) or fs.win.owned(fs.win.security(path), False):
        if approval and approval.startswith("ssh-owner:"):
            raise fs.Refused("stale SSH ownership approval")
        return None
    store = storage.Store(False)
    with store.open(writing):
        identity, token = review(store, request, path)
        if not writing or approval is None:
            return Result(DRIFT, "The Administrators group owns ~/.ssh/config.d/machineconfigs-extended.conf. "
                          "Contents match the migrated baseline and reviewed bundle.",
                          review=token, ownership_repair=True)

        def recheck():
            if approval != token or review(store, request, path) != (identity, token):
                raise fs.Refused("stale SSH ownership approval")

        recheck()
        transfer(path, identity, recheck)
    if api.converge([request], writing=False)["status"] != "current":
        raise fs.Refused("SSH ownership changed; verification incomplete, run audit")
    return Result(CONVERGED, "Verified SSH fragment ownership and private permissions; contents unchanged",
                  verified=True, operations=[{"id": request.rid, "status": "applied",
                                             "items": [{"action": "ownership", "member": "."},
                                                       {"action": "metadata", "member": "."}]}])
