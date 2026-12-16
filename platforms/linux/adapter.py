"""Linux adapter (loosely maintained): Bash profile snippets and read-only apt probes."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import Result
from runner.providers import AptProvider, HomebrewProvider


class LinuxAdapter(Adapter):
    platform = "linux"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.providers = [AptProvider(), HomebrewProvider()]
        self.dispatch = str(self.root / "platforms" / "linux" / "consumers" / "dispatch.sh")

    def host_facts(self) -> Dict[str, str]:
        facts = super().host_facts()
        try:
            for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
                if line.startswith("PRETTY_NAME="):
                    facts["os"] = line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return facts

    def _argv(self, mode: str, node: dict) -> Optional[List[str]]:
        kind = node.get("kind")
        if kind in {"path-item", "bin-script"}:
            return self.script_argv(mode, node)
        if kind not in {"bash-profile-snippet", "bash-profile-loader"}:
            return None
        if kind == "bash-profile-snippet":
            return ["/bin/bash", self.dispatch, mode, kind, node["name"], *node.get("args", [])]
        args: List[str] = []
        for member in node.get("members", []):
            args.extend([member["id"], member["source"], str(member["order"])])
        return ["/bin/bash", self.dispatch, mode, kind, *args]

    def probe_configuration(self, node: dict) -> Result:
        argv = self._argv("verify", node)
        return process.consumer_probe(argv) if argv else super().probe_configuration(node)

    def apply_configuration(self, node: dict) -> Optional[Result]:
        argv = self._argv("apply", node)
        return process.consumer_apply(argv) if argv else None

    def replace(self, node: dict) -> Optional[Result]:
        argv = self._argv("replace", node)
        return process.consumer_replace(argv) if argv else None


def create_adapter(root: Path) -> LinuxAdapter:
    return LinuxAdapter(root)
