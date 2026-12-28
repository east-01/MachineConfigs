"""Base class for platform adapters.

The shared core owns ordering, gating, reporting and exit codes. An adapter
only knows how to observe (probe) and change (apply) one node on its OS.
"""
from __future__ import annotations

import getpass
import platform as py_platform
import re
import socket
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from . import providers as provider_module
from . import process
from .model import CONVERGED, MISSING, FAILED, UNSUPPORTED, Result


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
        kind = node.get("kind")
        if self.uses_resource(node):
            return self.deploy_resource(node, False)
        if kind == "opencode-agentconfigs":
            from . import opencode
            return opencode.configure(self.platform, node, writing=False)
        if kind == "package":
            return self.probe_package(node)
        if kind == "os-app":
            return self.probe_os_app(node)
        if kind == "unison-hub-login":
            hub = (node.get("args") or [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", hub):
                return Result(MISSING, "invalid SSH hub alias; fix the catalog/profile")
            code, stdout, stderr = process.capture(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                 "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
                 hub, "unison", "-version"], timeout=20)
            version = re.search(r"(\d+)\.(\d+)\.(\d+)", stdout + stderr)
            if code != 0:
                return Result(MISSING, f"{hub}: {process.last_line(stderr, stdout) or 'SSH failed'}; fix existing SSH login / hub Unison manually")
            if not version:
                return Result(MISSING, f"{hub}: could not parse Unison version; ensure unison is on the SSH PATH")
            if tuple(map(int, version.groups())) < (2, 52, 0):
                return Result(MISSING, f"{hub}: Unison {version.group(0)} is older than 2.52.0; update manually")
            return Result(CONVERGED, f"{hub}: unattended SSH and Unison {version.group(0)} ready")
        if kind in {"onepassword-session", "wireguard-path", "filevault-unattended-boot",
                    "export-store", "unison-reset-ready"}:
            return self.probe_readiness(node)
        return self.probe_configuration(node)

    def probe_package(self, node: dict) -> Result:
        return provider_module.probe_application(node, self.providers, self.platform)

    def probe_os_app(self, node: dict) -> Result:
        return Result(UNSUPPORTED, f"no {self.platform} OS application probe")

    def probe_configuration(self, node: dict) -> Result:
        return Result(UNSUPPORTED, f"no {self.platform} consumer for kind '{node.get('kind')}'")

    def probe_readiness(self, node: dict) -> Result:
        return Result(UNSUPPORTED, f"readiness kind '{node.get('kind')}' is not implemented for {self.platform}")

    def live_test(self, node: dict) -> Optional[Result]:
        """Test an interactive readiness check during an audit, with the operator's consent.

        May prompt and hold run-scoped state that finish() releases, but must
        not change the machine. Return None when there is no such test.
        """
        return None

    # -- mutations -----------------------------------------------------------
    def apply(self, node: dict) -> Optional[Result]:
        """Converge a node. Return None when there is no automatic remediation."""
        kind = node.get("kind")
        if self.uses_resource(node):
            return self.deploy_resource(node, True)
        if kind == "opencode-agentconfigs":
            from . import opencode
            return opencode.configure(self.platform, node, writing=True)
        if kind == "package":
            return self.apply_package(node)
        if kind == "os-app":
            return None
        if kind == "unison-hub-login":
            return None
        if kind in {"onepassword-session", "wireguard-path", "filevault-unattended-boot"}:
            return self.apply_readiness(node)
        return self.apply_configuration(node)

    def apply_package(self, node: dict) -> Optional[Result]:
        return provider_module.apply_application(node, self.providers)

    def replace(self, node: dict) -> Optional[Result]:
        """Replace a managed file only after the engine obtains consent."""
        return None

    def uses_resource(self, node: dict) -> bool:
        """Only whole-object policies are delegated to the pinned engine."""
        from .resources import scope
        return scope(self.platform, node) is not None

    def deploy_resource(self, node: dict, writing: bool, approval: Optional[str] = None) -> Result:
        """Preflight user-owned Include blocks before deploying a complete fragment."""
        from . import resources
        if resources.scope(self.platform, node) == "system":
            return self.system_resource(node, writing, approval)
        hook = node["kind"] == "ssh-config"
        if hook:
            before = self.probe_configuration(node)
            if before.status not in (CONVERGED, MISSING):
                before.replaceable = False
                return before
        result = resources.user_operation(self.root, self.platform, node, writing, approval)
        if not hook or result.status != CONVERGED:
            return result
        if writing and before.status == MISSING:
            updated = self.apply_configuration(node)
            if not updated or updated.status != CONVERGED:
                return updated or Result(FAILED, "SSH Include installation failed")
            before = self.probe_configuration(node)
        return result if before.status == CONVERGED else before

    def apply_configuration(self, node: dict) -> Optional[Result]:
        return None

    def apply_readiness(self, node: dict) -> Optional[Result]:
        return None

    # -- lifecycle -----------------------------------------------------------
    # True where nothing after stage 2 can ask (Windows, with the helper).
    walk_away = False

    def begin(self, mode: str, nodes: Sequence[dict], interactive: bool) -> None:
        """Before the first change of an apply or export, for example to get approval once."""

    def already_elevated(self) -> bool:
        return False

    def ensure_session(self) -> Optional[Result]:
        """Before a secret reader: None, or the result of signing in again."""
        return None

    def leave_attended(self) -> None:
        """Stage 2 is over: release what only stages 1 and 2 may use."""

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
