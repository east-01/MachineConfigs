"""The packages this runner installed on this machine, per user.

`windows.clear-apps` may remove a package that the profile no longer selects,
but only one listed here: software that was already present, or that someone
else installed, is never removed this way. Packages installed before the record
existed join it once, through the operator-confirmed adopt step.
See docs/specs/clear-apps.md.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

SCHEMA_VERSION = 1


def key(provider: str, package: str) -> str:
    """`provider:package`, compared without case (winget and Chocolatey IDs ignore case)."""
    return f"{provider}:{package}".lower()


def default_path() -> Optional[Path]:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "MachineConfigs" / "installed-packages.json" if base else None


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class InstallRecord:
    def __init__(self, path: Optional[Path]) -> None:
        self.path = path

    def _read(self) -> dict:
        if self.path is None or not self.path.is_file():
            return {"schema_version": SCHEMA_VERSION, "adopted": False, "packages": []}
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"the install record {self.path} could not be read ({error})") from error
        packages = document.get("packages") if isinstance(document, dict) else None
        if (not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION
                or not isinstance(document.get("adopted"), bool) or not isinstance(packages, list)
                or not all(isinstance(item, dict) and isinstance(item.get("provider"), str)
                           and isinstance(item.get("package"), str) for item in packages)):
            raise ValueError(f"the install record {self.path} has an unknown format")
        return document

    def _write(self, document: dict) -> None:
        if self.path is None:
            raise ValueError("there is no place for the install record (LOCALAPPDATA is not set)")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(document, indent=2) + "\n"
        handle, temporary = tempfile.mkstemp(prefix=".installed-", dir=str(self.path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
            os.replace(temporary, self.path)
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            raise

    def packages(self) -> List[Dict[str, str]]:
        """Recorded packages. Raises ValueError when the record is unreadable."""
        return list(self._read()["packages"])

    def adopted(self) -> bool:
        """Whether the one-time adopt step has been answered on this machine."""
        return bool(self._read()["adopted"])

    def add(self, provider: str, package: str, config_id: str, how: str = "installed") -> None:
        document = self._read()
        if any(key(item["provider"], item["package"]) == key(provider, package) for item in document["packages"]):
            return
        document["packages"].append({
            "provider": provider, "package": package, "config_id": config_id, "how": how, "recorded_at": _now()})
        self._write(document)

    def adopt(self, packages: List[Dict[str, str]]) -> None:
        """Record the confirmed packages (may be none) and close the adopt step for good."""
        for item in packages:
            self.add(item["provider"], item["package"], item.get("config_id", ""), how="adopted")
        document = self._read()
        document["adopted"] = True
        self._write(document)

    def discard(self, provider: str, package: str) -> None:
        document = self._read()
        kept = [item for item in document["packages"] if key(item["provider"], item["package"]) != key(provider, package)]
        if len(kept) != len(document["packages"]):
            document["packages"] = kept
            self._write(document)
