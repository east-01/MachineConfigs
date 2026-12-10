"""Base class for platform adapters.

The shared core owns ordering, gating, reporting and exit codes. An adapter
only knows how to observe (probe) and change (apply) one node on its OS.
"""
from __future__ import annotations

import getpass
import platform as py_platform
import socket
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from . import providers as provider_module
from .model import FAILED, UNSUPPORTED, Result


class Adapter:
    platform = "unknown"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.providers: List[provider_module.Provider] = []

    # -- facts ---------------------------------------------------------------
    def host_facts(self) -> Dict[str, str]:
        return {
            "host": socket.gethostname(),
            "user": getpass.getuser(),
            "os": f"{py_platform.system()} {py_platform.release()}",
            "architecture": py_platform.machine(),
        }

    # -- probes (must be read-only) ------------------------------------------
    def probe(self, node: dict) -> Result:
        node_type = node.get("type")
        if node_type == "application":
            return provider_module.probe_application(node, self.providers, self.platform)
        if node_type == "configuration":
            return self.probe_configuration(node)
        if node_type == "readiness":
            return self.probe_readiness(node)
        return Result(FAILED, f"unknown node type {node_type!r}")

    def probe_configuration(self, node: dict) -> Result:
        return Result(UNSUPPORTED, f"no {self.platform} consumer for kind '{node.get('kind')}'")

    def probe_readiness(self, node: dict) -> Result:
        return Result(UNSUPPORTED, f"readiness check '{node.get('check')}' is not implemented for {self.platform}")

    def live_test(self, node: dict) -> Optional[Result]:
        """Test an interactive readiness check during an audit, with the operator's consent.

        May prompt and hold run-scoped state that finish() releases, but must
        not change the machine. Return None when there is no such test.
        """
        return None

    # -- mutations -----------------------------------------------------------
    def apply(self, node: dict) -> Optional[Result]:
        """Converge a node. Return None when there is no automatic remediation."""
        node_type = node.get("type")
        if node_type == "application":
            return provider_module.apply_application(node, self.providers)
        if node_type == "configuration":
            return self.apply_configuration(node)
        if node_type == "readiness":
            return self.apply_readiness(node)
        return None

    def apply_configuration(self, node: dict) -> Optional[Result]:
        return None

    def apply_readiness(self, node: dict) -> Optional[Result]:
        return None

    # -- lifecycle -----------------------------------------------------------
    def finish(self) -> None:
        """Release run-scoped state. Called once after every audit/apply run."""

    # -- inventory -----------------------------------------------------------
    def unmanaged_inventory(self, nodes: Sequence[dict]) -> Optional[List[str]]:
        managed = provider_module.managed_packages(nodes)
        results: List[str] = []
        supported = False
        for provider in self.providers:
            if not provider.available():
                continue
            found = provider.unmanaged(managed)
            if found is not None:
                supported = True
                results.extend(found)
        return results if supported else None

    # -- helpers -------------------------------------------------------------
    def bundle_path(self, relative: str) -> str:
        return str(self.root / relative)
