#!/usr/bin/python3
"""Pin an exact, ordered list of apps in the macOS Dock.

Usage: pinned-apps.py MODE CONFIG_ID ID=/path/to/App.app...
Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply would
fix), 5 drift/conflict. The last output line becomes the report detail.

Only the app side of the Dock (`persistent-apps`) is managed. verify is
read-only. apply saves the current Dock settings first, then replaces the list
and restarts the Dock. No elevation. See docs/specs/pinned-apps.md.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

DEFAULTS = "/usr/bin/defaults"
KILLALL = "/usr/bin/killall"
DOMAIN = "com.apple.dock"


class Stop(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def run(argv: List[str]) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)


def parse_apps(arguments: List[str]) -> List[Tuple[str, str]]:
    apps = []
    for argument in arguments:
        identifier, separator, path = argument.partition("=")
        if not (identifier and separator and path.startswith("/") and path.endswith(".app")):
            raise Stop(2, f"Invalid pinned app argument: {argument}")
        apps.append((identifier, path))
    if not apps:
        raise Stop(2, "No apps to pin were given.")
    return apps


def read_dock() -> Tuple[bytes, dict]:
    result = run([DEFAULTS, "export", DOMAIN, "-"])
    try:
        settings = plistlib.loads(result.stdout) if result.returncode == 0 else None
    except Exception:  # plistlib raises several types for malformed input
        settings = None
    if not isinstance(settings, dict):
        raise Stop(1, "Could not read the Dock settings.")
    return result.stdout, settings


def tile_path(tile: object) -> Optional[str]:
    """App path of a Dock tile; None for spacers and anything unrecognized."""
    data = tile.get("tile-data") if isinstance(tile, dict) else None
    file_data = data.get("file-data") if isinstance(data, dict) else None
    url = file_data.get("_CFURLString") if isinstance(file_data, dict) else None
    if not isinstance(url, str) or not url:
        return None
    path = unquote(urlparse(url).path) if url.startswith("file:") else url
    return path.rstrip("/")


def tile_fragment(path: str) -> str:
    """One Dock tile as the XML fragment `defaults write -array` accepts."""
    tile = {
        "tile-type": "file-tile",
        "tile-data": {"file-data": {"_CFURLString": f"file://{quote(path)}/", "_CFURLStringType": 15}},
    }
    document = plistlib.dumps(tile).decode("utf-8")
    return document.split('<plist version="1.0">', 1)[1].rsplit("</plist>", 1)[0].strip()


def label(path: Optional[str]) -> str:
    return os.path.basename(path)[:-len(".app")] if path and path.endswith(".app") else (path or "spacer")


def back_up(raw: bytes) -> Path:
    folder = Path.home() / "Library" / "Application Support" / "MachineConfigs" / "dock"
    target = folder / f"com.apple.dock.{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.plist"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
    except OSError as error:
        raise Stop(1, f"Could not save the current Dock settings, so nothing was changed: {error}")
    return target


def main(argv: List[str]) -> str:
    if len(argv) < 2 or argv[0] not in ("apply", "verify"):
        raise Stop(2, "Usage: pinned-apps.py apply|verify CONFIG_ID ID=/path/to/App.app...")
    mode, config_id = argv[0], argv[1]
    apps = parse_apps(argv[2:])
    if sys.platform != "darwin":
        raise Stop(3, "The Dock exists only on macOS.")
    if os.geteuid() == 0:
        raise Stop(2, "Run as the user who owns the Dock, not as root.")

    raw, settings = read_dock()
    current = [tile_path(tile) for tile in settings.get("persistent-apps") or []]
    wanted = [path for _, path in apps]
    order = ", ".join(label(path) for path in wanted)
    absent = [f"{identifier} ({path})" for identifier, path in apps if not os.path.isdir(path)]
    if absent:
        raise Stop(4, f"Missing: cannot pin apps that are not installed: {', '.join(absent)}.")
    if current == wanted:
        return f"Verified Dock apps for {config_id}: {order}."

    removed = [label(path) for path in current if path not in wanted]
    change = f"want {order}" + (f"; unpins {', '.join(removed)}" if removed else "")
    if mode == "verify":
        raise Stop(4, f"Missing: Dock apps differ: {change}.")

    print(f"Changing Dock apps: {change}.", flush=True)
    backup = back_up(raw)
    print(f"Previous Dock settings saved. Undo: defaults import {DOMAIN} \"{backup}\" && killall Dock", flush=True)
    written = run([DEFAULTS, "write", DOMAIN, "persistent-apps", "-array", *map(tile_fragment, wanted)])
    if written.returncode != 0:
        raise Stop(1, "Could not write the Dock apps.")
    if run([KILLALL, "Dock"]).returncode != 0:
        return "Applied Dock apps; the Dock is not running, so they show at the next login."
    return f"Applied Dock apps for {config_id}."


if __name__ == "__main__":
    try:
        print(main(sys.argv[1:]))
    except Stop as stop:
        print(stop, file=sys.stderr)
        sys.exit(stop.code)
