"""Isolated consumer harness: call the actual bundled engine in disposable roots."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from typing import Iterator
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/shared"))
from runner import resources as r
from runner.model import CONVERGED, DRIFT, FAILED, MISSING


@contextmanager
def isolated(base: Path, home: Path = None, local: Path = None) -> Iterator[None]:
    """Redirect both platform destinations and the known-folder storage locator."""
    profile = home or base
    env = {"HOME": str(profile), "USERPROFILE": str(profile), "LOCALAPPDATA": str(local or base / "Local"),
           "APPDATA": str(base / "AppData"), "XDG_CACHE_HOME": str(base / "Cache")}
    with patch.dict(os.environ, env), patch.object(Path, "home", return_value=profile), \
            patch.object(r.storage, "roots", return_value=(base / "Registry", base / "State")):
        yield


def invoke(base: Path, mode: str, kind: str, key: str, source: Path, *extra: str,
           platform: str = "windows", home: Path = None, local: Path = None, **fields: object
           ) -> subprocess.CompletedProcess:
    """Exercise the prepared request and explicit fresh approval path."""
    node = dict(id=key, kind=kind, name=key, args=[source.name, *extra], **fields)
    with isolated(base, home, local):
        token = None
        if mode == "replace":
            token = r.user_operation(source.parent, platform, node, False).review
        outcome = r.user_operation(source.parent, platform, node, mode != "verify", token)
    code = {CONVERGED: 0, MISSING: 4, DRIFT: 5, FAILED: 1}[outcome.status]
    text = ("Drift: " if code == 5 else "") + outcome.detail
    return subprocess.CompletedProcess([], code, text, "")


def backups(base: Path) -> list[bytes]:
    """Read and verify the actual centralized backup documents."""
    with isolated(base):
        store = r.storage.Store(False)
        with store.open(False):
            return [r.content.read_backup(store, entry, version)[1] for entry in store.entries.values()
                    for version in r.content.backup_ids(store, entry)]
