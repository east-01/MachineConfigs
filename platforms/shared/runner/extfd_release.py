"""Verify the distribution's extfd files without importing the payload."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat

VERSION = "0.2.1"
RUNTIME_FILES = ("VERSION", "extfd.py", "extfd_api.py", "extfd_content.py", "extfd_fs.py",
                 "extfd_deploy.py", "extfd_store.py", "extfd_win.py")


def verify(root: Path) -> dict:
    """Check the complete import directory against the delivered manifest."""
    manifest = json.loads((root / "BUILD-MANIFEST.json").read_bytes())
    if manifest.get("extfd_version") != VERSION:
        raise ValueError("incompatible extfd release")
    files = {item["path"]: item["sha256"] for item in manifest["files"]}
    runtime = root / "config/shared/extfd"
    for path in (root / "config", root / "config/shared", runtime):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("redirected extfd runtime")
    if {item.name for item in runtime.iterdir()} != set(RUNTIME_FILES):
        raise ValueError("incomplete or unexpected extfd runtime files")
    for name in ("execution-plan.json", *("config/shared/extfd/" + item for item in RUNTIME_FILES)):
        path = root / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or info.st_nlink != 1 or files.get(name) != hashlib.sha256(path.read_bytes()).hexdigest()):
            raise ValueError(f"unverified distribution file: {name}")
    return manifest
