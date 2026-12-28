"""Local Documents policy and the reviewed transition from the old AgentConfigs cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Optional

from .model import DRIFT, Result


def destination_parts(value: str) -> list[str]:
    """Catalog and runtime share one portable, home-relative destination syntax."""
    parts = value.split("/") if isinstance(value, str) else []
    if (len(parts) < 3 or parts[:2] != ["~", "Documents"] or parts[-1] != "AgentConfigs"
            or any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9 _-]*", part) or part.endswith(" ")
                   or re.match(r"(?i)^(onedrive|icloud|dropbox|google drive|box|agentconfigs)", part)
                   or re.fullmatch(r"(?i)con|prn|aux|nul|com[0-9]|lpt[0-9]", part)
                   for part in parts[2:-1])):
        raise ValueError("AgentConfigs destination must be ~/Documents/[local folders/]AgentConfigs")
    return parts[1:]


def windows_folders() -> tuple[Path, list[Path]]:
    """Check the effective shell path and registry values without creating folders."""
    import ctypes
    import winreg

    def known(number):
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_FLAG_DONT_VERIFY avoids opening a redirected network location.
        if ctypes.windll.shell32.SHGetFolderPathW(None, number | 0x4000, None, 0, buf):
            raise ValueError("Cannot verify the Windows profile and Documents paths")
        return Path(buf.value)

    policy = r"SOFTWARE\Policies\Microsoft\Windows\OneDrive"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, policy) as key:
            blocked = winreg.QueryValueEx(key, "DisableFileSyncNGSC") == (1, winreg.REG_DWORD)
    except FileNotFoundError:
        blocked = False
    if not blocked:
        raise ValueError("OneDrive sync is not blocked; verify windows.clear-apps")
    folders = [known(5)]  # CSIDL_PERSONAL
    shell = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, shell) as key:
        for name in ("Personal", "{F42EE2D3-909F-4907-8871-4C22FC0BF756}"):
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                continue
            folders.append(Path(os.path.expandvars(value)))
    return known(40), folders  # CSIDL_PROFILE


def check_macos(home: Path, target: Path) -> None:
    """Refuse iCloud Documents, provider-managed paths and uninspectable locations."""
    from . import process

    cloud = home / "Library/Mobile Documents/com~apple~CloudDocs/Documents"
    try:
        cloud.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("iCloud Documents detected; AgentConfigs requires local Documents")
    folder = home
    for part in target.relative_to(home).parts:
        folder /= part
        try:
            info = folder.lstat()
        except FileNotFoundError:
            break
        if info.st_dev != home.stat().st_dev:
            raise ValueError("AgentConfigs must be on the home volume")
        # Apple's xattr lists attribute names without reading their contents.
        code, names, _ = process.capture(["/usr/bin/xattr", "-s", str(folder)], timeout=10)
        if code:
            raise ValueError("Cannot verify macOS Documents cloud attributes")
        if any(key.lower().startswith(("com.apple.icloud", "com.apple.fileprovider", "com.apple.clouddocs"))
               for key in names.splitlines()):
            raise ValueError("AgentConfigs requires a local directory outside cloud providers")


def destination(platform: str, node: dict) -> Path:
    """Resolve a literal path; never use a redirected shell folder as the target."""
    from .resources import fs

    home = Path.home()
    target = home.joinpath(*destination_parts(node.get("destination")))
    if platform == "windows":
        if ("windows.clear-apps" not in node.get("depends_on", [])
                or "windows.clear-apps" not in node.get("probe_requires", [])):
            raise ValueError("AgentConfigs requires windows.clear-apps")
        profile, folders = windows_folders()
        if profile != home or any(folder != home / "Documents" for folder in folders):
            raise ValueError("Windows Documents is redirected; restore local Documents before deploying AgentConfigs")
        for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            if os.environ.get(key) and fs.overlaps(target, Path(os.environ[key])):
                raise ValueError("AgentConfigs overlaps a OneDrive directory")
    fs.inspect_local(target, True, False)
    if platform == "macos":
        check_macos(home, target)
    return target


def previous_cache(platform: str) -> Path:
    home = Path.home()
    if platform == "windows":
        return Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs/AgentConfigs"
    if platform == "macos":
        return home / "Library/Caches/MachineConfigs/AgentConfigs"
    return Path(os.getenv("XDG_CACHE_HOME") or home / ".cache") / "machineconfigs/AgentConfigs"


def relocate(root: Path, platform: str, node: dict, request, writing: bool,
             approval: Optional[str]) -> Optional[Result]:
    """Build and verify a fresh generation before publishing a single registry change."""
    from . import resources as r
    from extfd_deploy import observe

    rid, config = request.rid, request.config
    store = r.storage.Store(False)
    with store.open(writing):
        old = store.entries.get(rid)
        if not old or old["config"]["destination"] == config["destination"]:
            if approval and approval.startswith("relocate:"):
                raise ValueError("AgentConfigs registration changed after review")
            return None
        manifest = json.loads((root / "BUILD-MANIFEST.json").read_bytes())
        selection = json.loads((root / "execution-plan.json").read_bytes())
        if (not r.complete_selection(selection, manifest) or selection.get("platform") != platform
                or node not in selection["nodes"]):
            raise ValueError("AgentConfigs relocation requires a complete online bundle")
        previous, target = Path(old["config"]["destination"]), Path(config["destination"])
        if (rid != "machineconfigs.agentconfigs" or config["delivery"] != "live"
                or config["kind"] != "directory" or config["policy"] != "prune"
                or old["config"] != dict(config, destination=str(previous))
                or r.fs.overlaps(previous, target)):
            raise ValueError("AgentConfigs relocation requires disjoint paths and unchanged source and policy")
        if previous != previous_cache(platform):
            # Only another approved Documents destination can be relocated.
            destination_parts("~/" + previous.relative_to(Path.home()).as_posix())
        if store.pending(old) or store.restored(old):
            raise ValueError("Resolve the previous AgentConfigs operation before relocation")
        state = store.baseline(old)
        if not state["revision"] or not state["files"]:
            raise ValueError("Missing AgentConfigs baseline; review the existing registration")

        def verify_old():
            for name in state["directories"]:
                if not r.fs.inspect_local(previous / name, True, False):
                    raise ValueError(f"Missing old AgentConfigs directory: {name!r}; review before relocating")
            for name, digest in state["files"].items():
                if observe(previous / name, False, store, False).digest != digest:
                    raise ValueError(f"Local changes in old AgentConfigs directory: {name!r}; review before relocating")

        verify_old()
        # Only this in-memory view changes until the final store.commit().
        # No bundled bootstrap on relocation: the live source must be current.
        del store.entries[rid]
        plan, _ = r.api.prepare(store, r.api.Request(rid, config))
        if not plan.stage.files:
            raise ValueError("Empty live AgentConfigs source; existing registration retained")
        if any(item.action not in ("mkdir", "install", "adopt", "unchanged") for item in plan.items):
            raise ValueError("Existing AgentConfigs target differs; review it manually")
        if r.fs.inspect_local(target, True, False):
            # Permit a retry after an interrupted copy, never merge an unrelated tree.
            found = r.content.scan(target, True, False)
            if (not set(found.files) <= set(plan.stage.files)
                    or not set(found.directories) <= set(plan.stage.directories)):
                raise ValueError("Unmanaged files in new AgentConfigs directory; review it manually")
        token = "relocate:" + hashlib.sha256(r.storage.encode([old, state, plan.review])).hexdigest()
        if not writing or approval is None:
            return Result(DRIFT, f"AgentConfigs relocation: {previous} -> {target} ({len(plan.stage.files)} files)",
                          review=token, relocation=True)
        if token != approval or destination(platform, node) != target:
            raise ValueError("Stale AgentConfigs relocation approval; review again")
        result = plan.execute(True, None, False, False)
        if (result["status"] != "applied" or store.pending(plan.entry)
                or store.baseline(plan.entry)["files"] != plan.manifest
                or r.content.scan(target, True, False) != plan.stage):
            raise ValueError("AgentConfigs copy did not verify; previous registration retained")
        verify_old()
        if destination(platform, node) != target:
            raise ValueError("AgentConfigs destination changed during relocation")
        store.archives.append({"id": rid, "entry": old})
        store.commit()
        result = r.translate({"status": "applied", "results": [result]}, [request])
        result.detail += f"; previous files retained at {previous}"
        return result
