"""Import a reviewed upstream release verbatim; ordinary builds run verify only."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.1"
FILES = ("VERSION", "extfd.py", "extfd_api.py", "extfd_content.py", "extfd_deploy.py",
         "extfd_fs.py", "extfd_store.py", "extfd_win.py")
LOCK = ROOT / "distpy/extfd.lock.json"
RUNTIME = Path("config/shared/extfd")


def release(directory: Path) -> dict[str, bytes]:
    """Read only the reviewed file allowlist."""
    files = {name: (directory / name).read_bytes() for name in FILES}
    if files["VERSION"].decode("ascii").strip() != VERSION or (
            f'VERSION = "{VERSION}"'.encode() not in files["extfd.py"]):
        raise ValueError("Incompatible extfd release")
    return files


def hashes(files: dict[str, bytes]) -> dict[str, str]:
    """Bind the complete runtime to one reviewed release."""
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def stage(payload: Path) -> None:
    """Always bundle the pinned runtime, including in disconnected builds."""
    files = release(ROOT / RUNTIME)
    if hashes(files) != json.loads(LOCK.read_bytes()):
        raise ValueError("Bundled extfd differs from the reviewed lock file")
    destination = payload / RUNTIME
    destination.mkdir(exist_ok=True, parents=True)
    for name, data in files.items():
        (destination / name).write_bytes(data)


def main() -> None:
    """Explicit release maintenance only; review the resulting source and lock diff."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviewed_source", type=Path)
    files = release(parser.parse_args().reviewed_source)
    destination = ROOT / RUNTIME
    destination.mkdir(exist_ok=True, parents=True)
    for name, data in files.items():
        (destination / name).write_bytes(data)
    LOCK.write_bytes((json.dumps(hashes(files), indent=2, sort_keys=True) + "\n").encode())


if __name__ == "__main__":
    main()
