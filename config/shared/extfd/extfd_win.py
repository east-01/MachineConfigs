"""Small Win32 boundary for local paths, ownership and protected DACLs."""
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path
import re
from typing import Optional


adv = c.WinDLL("advapi32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
shell = c.WinDLL("shell32", use_last_error=True)
P = c.c_void_p
DWORD = w.DWORD
DACL = 4
PROTECTED = 0x80000000


class Attributes(c.Structure):
    """SECURITY_ATTRIBUTES used at creation, before any content is written."""

    _fields_ = [("size", DWORD), ("descriptor", P), ("inherit", w.BOOL)]


class StreamData(c.Structure):
    """WIN32_FIND_STREAM_DATA for checking unsupported named data streams."""

    _fields_ = [("size", c.c_longlong), ("name", w.WCHAR * 296)]


def extra_streams(path: Path) -> bool:
    """Avoid silently losing alternate NTFS streams during replacement."""
    data = StreamData()
    kernel.FindFirstStreamW.restype = w.HANDLE
    handle = kernel.FindFirstStreamW(str(path), 0, c.byref(data), 0)
    checked(handle != w.HANDLE(-1).value)
    try:
        if data.name != "::$DATA" or kernel.FindNextStreamW(w.HANDLE(handle), c.byref(data)):
            return True
        checked(c.get_last_error() == 38)  # ERROR_HANDLE_EOF
        return False
    finally:
        kernel.FindClose(w.HANDLE(handle))


def checked(ok: int) -> None:
    """Raise a native error without adding any file content."""
    if not ok:
        raise c.WinError(c.get_last_error())


def data_root(system: bool) -> Path:
    """Use OS known folders even when the process environment is untrusted."""
    buf = c.create_unicode_buffer(260)
    if shell.SHGetFolderPathW(None, 35 if system else 28, None, 0, buf):
        raise OSError("Known folder unavailable")
    return Path(buf.value) / "extfd"


def fixed(path: Path) -> bool:
    """Exclude remote drives and SUBST aliases from local storage."""
    if len(path.drive) != 2 or kernel.GetDriveTypeW(path.anchor) != 3:
        return False
    target = c.create_unicode_buffer(32768)
    checked(kernel.QueryDosDeviceW(path.drive, target, len(target)))
    return target.value.startswith("\\Device\\HarddiskVolume")


def attributes(path: Path) -> int:
    """Get reparse attributes even for tags that Python lstat follows."""
    flags = kernel.GetFileAttributesW(str(path))
    if flags == -1 and c.get_last_error() not in (2, 3):
        raise c.WinError(c.get_last_error())
    return 0 if flags == -1 else flags


@lru_cache(maxsize=1)
def user_sid() -> str:
    """Read the process token's user SID, without account-name lookups."""
    token = w.HANDLE()
    checked(adv.OpenProcessToken(w.HANDLE(-1), 8, c.byref(token)))
    try:
        size = DWORD()
        adv.GetTokenInformation(token, 1, None, 0, c.byref(size))
        data = c.create_string_buffer(size.value)
        checked(adv.GetTokenInformation(token, 1, data, size, c.byref(size)))
        text = w.LPWSTR()
        checked(adv.ConvertSidToStringSidW(P.from_buffer(data), c.byref(text)))
        try:
            return str(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def security(path: Path) -> str:
    """Return the owner and DACL as SDDL."""
    sd = P()
    error = adv.GetNamedSecurityInfoW(str(path), 1, 5, None, None, None, None, c.byref(sd))
    if error:
        raise c.WinError(error)
    try:
        text = w.LPWSTR()
        checked(adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd, 1, 5, c.byref(text), None))
        try:
            return str(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(sd)


def private(directory: bool, system: bool) -> str:
    """Specify a protected ACL for a single user or the machine admins."""
    flags = "OICI" if directory else ""
    principals = ["SY", "BA"] if system else [user_sid(), "SY"]
    return "D:P" + "".join(f"(A;{flags};FA;;;{sid})" for sid in principals)


def owned(sddl: str, system: bool) -> bool:
    """Reject ACL changes and replacements on foreign-owned paths."""
    owners = ("SY", "BA") if system else (user_sid(),)
    return any(sddl.startswith(f"O:{sid}D:") for sid in owners)


def protected(sddl: str, directory: bool, system: bool) -> bool:
    """Check the effective policy by requiring the exact private descriptor."""
    return owned(sddl, system) and sddl.endswith(private(directory, system))


def trusted(path: Path) -> bool:
    """Restrict system mappings to admin-owned paths without other writers."""
    sddl = security(path)
    if not owned(sddl, True) or "NO_ACCESS_CONTROL" in sddl:
        return False
    # ProgramData itself permits creation of new names. Only descend into
    # separately owner-checked admin directories, never adopt a squatted one.
    common = path == data_root(True).parent
    for ace in re.findall(r"\(([^()]*)\)", sddl):
        fields = ace.split(";")
        if len(fields) != 6 or fields[0] != "A":
            return False
        if common and "IO" in fields[1]:
            continue
        if common and fields[-1] == "BU" and fields[2] == "DCLCRPCR":
            continue
        if fields[-1] not in ("SY", "BA") and fields[2] not in ("FR", "FRFX", "FX", "0x1200a9"):
            return False
    return "(" in sddl and sddl.count("(") == sddl.count("(A;")


def descriptor(sddl: str) -> P:
    """Allocate a security descriptor; the caller frees it with LocalFree."""
    sd = P()
    checked(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, c.byref(sd), None))
    return sd


def make(path: Path, directory: bool, system: bool) -> None:
    """Exclusively create a private directory or empty file."""
    sd = descriptor(("O:BA" if system else "") + private(directory, system))
    try:
        attrs = Attributes(c.sizeof(Attributes), sd, False)
        if directory:
            checked(kernel.CreateDirectoryW(str(path), c.byref(attrs)))
        else:
            kernel.CreateFileW.restype = w.HANDLE
            handle = kernel.CreateFileW(str(path), 0x40000000, 0, c.byref(attrs), 1, 128, None)
            checked(handle != w.HANDLE(-1).value)
            kernel.CloseHandle(w.HANDLE(handle))
    finally:
        kernel.LocalFree(sd)


def set_acl(path: Path, directory: bool, system: bool, original: Optional[str]) -> None:
    """Enforce privacy or preserve an existing file's DACL on replacement."""
    sddl = original[original.index("D:"):] if original else private(directory, system)
    sd = descriptor(sddl)
    try:
        flags = DACL | (PROTECTED if sddl.startswith("D:P") else 0x20000000)
        checked(adv.SetFileSecurityW(str(path), DWORD(flags), sd))
    finally:
        kernel.LocalFree(sd)
