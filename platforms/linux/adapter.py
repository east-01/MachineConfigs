"""Linux adapter: Bash profiles, scoped APT installs, and root-managed consumers."""
from __future__ import annotations

from pathlib import Path
import json
import hashlib
import os
import re
import stat
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional
from urllib.request import urlopen
from urllib.parse import urlsplit

from runner import process
from runner.adapter import Adapter
from runner.onepassword import OnePasswordSession
from runner.model import CONVERGED, FAILED, MISSING, SKIPPED, Result, status_for_exit_code
from runner.providers import AptProvider, HomebrewProvider, verification_argv


class LinuxAdapter(OnePasswordSession, Adapter):
    platform = "linux"
    OP_KEY_URL = "https://downloads.1password.com/linux/keys/1password.asc"
    OP_REPOSITORY_URL = "https://downloads.1password.com/linux/debian"
    OP_POLICY_URL = "https://downloads.1password.com/linux/debian/debsig/1password.pol"
    OP_FINGERPRINT = "3FEF9748469ADBE15DA7CA80AC2D62742012EA22"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.providers = [AptProvider(installer=self._install_apt_package), HomebrewProvider()]
        self.dispatch = str(self.root / "platforms" / "linux" / "consumers" / "dispatch.sh")
        self.system_config = str(self.root / "platforms" / "linux" / "consumers" / "system-config.py")
        self.init_onepassword()
        self._interactive = True

    def already_elevated(self) -> bool:
        return os.geteuid() == 0

    def begin(self, mode: str, nodes, interactive: bool) -> None:
        self._interactive = interactive
        process.set_attended(interactive)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            process.set_attended(True)

    def _install_apt_package(self, package: str) -> Result:
        dpkg = shutil.which("dpkg-query")
        if dpkg:
            code, stdout, _ = process.capture([dpkg, "-W", "-f=${Status}", package], timeout=30)
            if code == 0 and "install ok installed" in stdout:
                return Result(FAILED, f"{package} is already installed; MachineConfigs will not upgrade it")
        apt_cache, apt_get = shutil.which("apt-cache"), shutil.which("apt-get")
        if not apt_cache or not apt_get:
            return Result(FAILED, "apt-cache/apt-get is unavailable; install the selected package manually")
        if package == "1password-cli":
            result = self._configure_onepassword_apt_source()
            if result is not None:
                return result
            update = [apt_get, "update"]
            if not self.already_elevated():
                sudo = shutil.which("sudo")
                if not sudo:
                    return Result(FAILED, "sudo is required to refresh the 1Password package source")
                update = [sudo, *( [] if self._interactive else ["-n"]), "--", *update]
            update_result = process.consumer_apply(update)
            if update_result.status != CONVERGED:
                return update_result
        code, stdout, _ = process.capture([apt_cache, "show", package], timeout=30)
        if code or not stdout.strip():
            return Result(FAILED, f"apt package '{package}' is not available in the configured package sources")
        argv = [apt_get, "install", "--yes", "--no-install-recommends", "--", package]
        if not self.already_elevated():
            sudo = shutil.which("sudo")
            if not sudo:
                return Result(FAILED, "sudo is required to install this apt package but is not installed")
            argv = [sudo, *( [] if self._interactive else ["-n"]), "--", *argv]
        return process.consumer_apply(argv)

    def _root_command(self, argv: List[str]) -> Optional[List[str]]:
        if self.already_elevated():
            return argv
        sudo = shutil.which("sudo")
        if not sudo:
            return None
        return [sudo, *( [] if self._interactive else ["-n"]), "--", *argv]

    @staticmethod
    def _download_https(url: str) -> bytes:
        with urlopen(url, timeout=30) as response:
            requested, final = urlsplit(url), urlsplit(response.geturl())
            if (final.scheme.lower() != "https"
                    or final.hostname != requested.hostname):
                raise ValueError("download redirected away from the trusted HTTPS host")
            return response.read(1024 * 1024 + 1)

    def _configure_onepassword_apt_source(self) -> Optional[Result]:
        """Set up only 1Password's documented, fingerprint-pinned APT source."""
        try:
            architecture = subprocess.run(
                ["dpkg", "--print-architecture"], check=True, capture_output=True, text=True,
                timeout=15,
            ).stdout.strip()
            if architecture not in {"amd64", "arm64"}:
                return Result(FAILED, f"1Password CLI APT source does not support architecture {architecture!r}")
            key = self._download_https(self.OP_KEY_URL)
            policy = self._download_https(self.OP_POLICY_URL)
            if len(key) > 1024 * 1024 or len(policy) > 1024 * 1024:
                return Result(FAILED, "1Password signing metadata exceeded the safe size limit")
            with tempfile.TemporaryDirectory(prefix="machineconfigs-1password-") as temporary:
                armored = Path(temporary) / "1password.asc"
                keyring = Path(temporary) / "1password.gpg"
                armored.write_bytes(key)
                gpg = shutil.which("gpg")
                if not gpg:
                    return Result(FAILED, "gpg is required to verify the 1Password APT signing key")
                listed = subprocess.run(
                    [gpg, "--batch", "--show-keys", "--with-colons", str(armored)],
                    check=True, capture_output=True, text=True, timeout=30,
                ).stdout
                fingerprints = [line.split(":")[9].upper() for line in listed.splitlines()
                                if line.startswith("fpr:") and len(line.split(":")) > 9]
                if self.OP_FINGERPRINT not in fingerprints:
                    return Result(FAILED, "downloaded 1Password APT key has an unexpected fingerprint")
                subprocess.run(
                    [gpg, "--batch", "--yes", "--dearmor", "--output", str(keyring), str(armored)],
                    check=True, capture_output=True, timeout=30,
                )
                repo_line = (
                    f"deb [arch={architecture} signed-by=/usr/share/keyrings/"
                    f"1password-archive-keyring.gpg] {self.OP_REPOSITORY_URL}/{architecture} stable main\n"
                ).encode("ascii")
                files = [
                    (keyring, Path("/usr/share/keyrings/1password-archive-keyring.gpg"), 0o644),
                    (None, Path("/etc/apt/sources.list.d/1password.list"), 0o644),
                    (None, Path("/etc/debsig/policies/AC2D62742012EA22/1password.pol"), 0o644),
                    (keyring, Path("/usr/share/debsig/keyrings/AC2D62742012EA22/debsig.gpg"), 0o644),
                ]
                for source, destination, mode in files:
                    expected = (repo_line if destination.name == "1password.list"
                                else policy if destination.name == "1password.pol" else keyring.read_bytes())
                    if destination.is_symlink() or any(parent.is_symlink() for parent in destination.parents):
                        return Result(FAILED, f"linked path refused in 1Password APT configuration: {destination}")
                    if destination.exists():
                        metadata = destination.stat()
                        if (not destination.is_file() or metadata.st_uid != 0 or metadata.st_gid != 0
                                or (metadata.st_mode & 0o777) != mode):
                            return Result(FAILED, f"unsafe ownership or permissions on 1Password APT file: {destination}")
                        current = destination.read_bytes()
                        if destination.name in {"1password-archive-keyring.gpg", "debsig.gpg"}:
                            existing = Path(temporary) / f"existing-{destination.parent.name}.gpg"
                            existing.write_bytes(current)
                            check = subprocess.run(
                                [gpg, "--batch", "--show-keys", "--with-colons", str(existing)],
                                capture_output=True, text=True, timeout=30,
                            )
                            current_fingerprints = [
                                line.split(":")[9].upper() for line in check.stdout.splitlines()
                                if line.startswith("fpr:") and len(line.split(":")) > 9
                            ]
                            if check.returncode or current_fingerprints != fingerprints:
                                return Result(FAILED, f"existing 1Password key file has unexpected content: {destination}")
                            continue
                        if current != expected:
                            return Result(FAILED, f"existing 1Password APT configuration differs: {destination}")
                        continue
                    command = self._root_command([
                        "install", "-D", "-o", "root", "-g", "root", "-m", f"{mode:04o}",
                        str(source) if source is not None else "-",
                        str(destination),
                    ])
                    if command is None:
                        return Result(FAILED, "sudo is required to configure the 1Password APT source")
                    # `install` needs a pathname; stage text metadata beside the keyring
                    # in the private temporary directory and let root install that file.
                    if source is None:
                        staged = Path(temporary) / destination.name
                        staged.write_bytes(expected)
                        command[-2] = str(staged)
                    installed = process.consumer_apply(command)
                    if installed.status != CONVERGED:
                        return installed
            return None
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return Result(FAILED, f"could not configure the official 1Password APT source ({type(error).__name__})")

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
        if kind == "systemd-unit-state":
            if mode == "apply":
                return self.approved_command(node, mode)
            return [sys.executable, self.system_config, mode, kind, *node["args"]]
        if kind != "bash-profile-loader":
            return None
        args: List[str] = []
        for member in node.get("members", []):
            args.extend([member["id"], member["source"], str(member["order"])])
        return ["/bin/bash", self.dispatch, mode, kind, *args]

    def probe_configuration(self, node: dict) -> Result:
        if self.uses_resource(node):
            return self.deploy_resource(node, False)
        if node.get("kind") == "onepassword-item-import":
            return self._probe_import_state(node)
        if node.get("kind") == "onepassword-secure-files":
            return self._probe_secure_files(node)
        argv = self._argv("verify", node)
        return process.consumer_probe(argv, env=self._consumer_env(node)) if argv else super().probe_configuration(node)

    def approved_command(self, node: dict, mode: str, approval: Optional[str] = None) -> List[str]:
        """Only a node ID and release binding cross into the fixed protected runtime."""
        release = Path("/opt/machineconfigs/approved")
        if sys.platform.startswith("linux"):
            # Check the boundary *before* requesting sudo. The operator cannot
            # read beyond the private root; the administrator installs its contents.
            for path in [*reversed(release.parents), release]:
                info = path.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid
                        or info.st_mode & (0o077 if path == release else 0o022)):
                    raise ValueError("unsafe approved Linux release; administrator review required")
        digest = hashlib.sha256((self.root / "BUILD-MANIFEST.json").read_bytes()).hexdigest()
        return ["/usr/bin/python3", "-I", "-S", "-B",
                "/opt/machineconfigs/approved/platforms/linux/consumers/approved.py",
                digest, mode, node["id"], approval or "-"]

    def system_resource(self, node: dict, writing: bool, approval: Optional[str]) -> Result:
        """Keep sudo noninteractive on read-only verification and after authorization."""
        from runner import resources
        if not self.already_elevated() and not shutil.which("/usr/bin/sudo"):
            return Result(MISSING, "root-scoped verification requires sudo")
        try:
            argv = self.approved_command(node, "apply" if writing else "verify", approval)
            if not self.already_elevated():
                flags = [] if writing and self._interactive else ["-n"]
                argv = ["/usr/bin/sudo", *flags, "--", *argv]
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
            if done.returncode == 0:
                return resources.translate(json.loads(done.stdout))
        except (ValueError, KeyError, OSError, subprocess.TimeoutExpired):
            pass
        return Result(FAILED, "extfd system operation unavailable; verify sudo and the approved Linux release")

    def system_reconcile(self, writing: bool) -> list[str]:
        """The approved release derives its own complete system ID set."""
        argv = self.approved_command({"id": "extfd.reconcile"}, "apply" if writing else "verify")
        if not self.already_elevated():
            argv = ["/usr/bin/sudo", "-n", "--", *argv]
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=180, check=True)
            return json.loads(done.stdout)["obsolete"]
        except subprocess.SubprocessError as error:
            raise ValueError("protected registry unavailable; check the approved release and sudo") from error

    def probe_package(self, node: dict) -> Result:
        result = super().probe_package(node)
        minimum = node.get("minimum_version")
        if result.status != CONVERGED or not minimum:
            return result
        argv, reason = verification_argv(node.get("verify"))
        if argv is None:
            return Result(FAILED, f"cannot verify required version of {node.get('id')}: {reason}")
        code, stdout, stderr = process.capture(argv, timeout=60)
        match = re.search(r"(?<![0-9])([0-9]+(?:\.[0-9]+){1,2})(?![0-9])", stdout + "\n" + stderr)
        if code or not match:
            return Result(FAILED, f"could not determine {node.get('id')} version")
        actual = tuple(int(part) for part in match.group(1).split("."))
        wanted = tuple(int(part) for part in minimum.split("."))
        actual += (0,) * (3 - len(actual))
        wanted += (0,) * (3 - len(wanted))
        if actual < wanted:
            return Result(FAILED, f"{node.get('id')} {match.group(1)} is older than required {minimum}")
        return result

    @staticmethod
    def _item_import_spec(node: dict) -> dict:
        try:
            return json.loads(node["args"][0])
        except (ValueError, KeyError, IndexError, TypeError):
            return {}

    def _probe_import_state(self, node: dict) -> Result:
        spec = self._item_import_spec(node)
        if not spec:
            return Result(FAILED, "invalid 1Password import plan")
        argv = self.approved_command(node, "verify")
        if not self.already_elevated():
            sudo = shutil.which("/usr/bin/sudo")
            if not sudo:
                return Result(MISSING, "cannot verify root-only credential files: sudo is unavailable")
            argv = [sudo, "-n", "--", *argv]
        return process.consumer_probe(argv)

    def _secure_files_spec(self, node: dict) -> dict:
        try:
            return json.loads(node["args"][0])
        except (ValueError, KeyError, IndexError, TypeError):
            return {}

    def _probe_secure_files(self, node: dict) -> Result:
        spec = self._secure_files_spec(node)
        if not spec:
            return Result(FAILED, "invalid secure-file import plan")
        argv = self.approved_command(node, "verify")
        if not self.already_elevated():
            sudo = shutil.which("/usr/bin/sudo")
            if not sudo:
                return Result(MISSING, "cannot verify root-only secure files: sudo is unavailable")
            argv = [sudo, "-n", "--", *argv]
        return process.consumer_probe(argv)

    def _privileged_argv(self, argv: List[str], mode: str) -> Optional[List[str]]:
        if mode == "verify" or self.already_elevated():
            return argv
        sudo = shutil.which("/usr/bin/sudo")
        if not sudo:
            return None
        flags = [] if self._interactive else ["-n"]
        return [sudo, *flags, "--", *argv]

    def run_privileged_with_op_item(self, argv: List[str], vault: str, item: str) -> Result:
        """Resolve a whole item as the operator, then send JSON only over stdin.

        sudo authentication happens before the payload is supplied, so a sudo
        password prompt can never consume or reveal the item. Consumer output
        is deliberately discarded because a badly behaved importer could echo
        secret input.
        """
        if self.already_elevated():
            command = argv
        else:
            sudo = shutil.which("/usr/bin/sudo")
            if not sudo:
                return Result(SKIPPED, "sudo is required but is not installed")
            auth = [sudo, "-v"] if self._interactive else [sudo, "-n", "-v"]
            try:
                checked = subprocess.run(auth, stdin=None if self._interactive else subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            except OSError:
                return Result(SKIPPED, "sudo is unavailable for this operation")
            if checked.returncode:
                return Result(SKIPPED, "sudo authorization is unavailable for this operation")
            command = [sudo, "-n", "--", *argv]
        payload, problem = self.read_item_json(vault, item)
        if problem:
            return Result(MISSING, problem)
        try:
            completed = subprocess.run(command, input=payload.encode("utf-8"),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       check=False, timeout=120)
        except OSError:
            return Result(FAILED, "could not run the privileged 1Password consumer")
        except subprocess.TimeoutExpired:
            return Result(FAILED, "privileged 1Password consumer timed out; secret output suppressed")
        finally:
            payload = None
        status = status_for_exit_code(completed.returncode)
        if status == CONVERGED:
            return Result(CONVERGED, "1Password item securely delivered to privileged consumer")
        return Result(status, f"privileged consumer failed (exit {completed.returncode}); secret output suppressed")

    def apply_configuration(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "onepassword-item-import":
            spec = self._item_import_spec(node)
            if not spec:
                return Result(FAILED, "invalid 1Password import plan")
            return self.run_privileged_with_op_item(
                self.approved_command(node, "apply"), spec["vault"], spec["item"])
        if node.get("kind") == "onepassword-secure-files":
            spec = self._secure_files_spec(node)
            if not spec:
                return Result(FAILED, "invalid secure-file import plan")
            return self.run_privileged_with_op_item(
                self.approved_command(node, "apply"),
                spec["vault"], spec["item"])
        argv = self._argv("apply", node)
        if not argv:
            return None
        privileged = node.get("elevation") == "sudo-per-operation"
        if privileged:
            argv = self._privileged_argv(argv, "apply")
            if argv is None:
                return Result(FAILED,
                              "sudo is required for this operation but is not installed")
        return process.consumer_apply(argv, env=self._consumer_env(node))

    def replace(self, node: dict) -> Optional[Result]:
        if self.uses_resource(node):
            return None
        argv = self._argv("replace", node)
        if not argv:
            return None
        if node.get("elevation") == "sudo-per-operation":
            argv = self._privileged_argv(argv, "replace")
            if argv is None:
                return Result(FAILED, "sudo is required for this operation but is not installed")
        return process.consumer_apply(argv, env=self._consumer_env(node))

    def probe_readiness(self, node: dict) -> Result:
        if node.get("kind") == "onepassword-session":
            return self._probe_op_session()
        return super().probe_readiness(node)

    def apply_readiness(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "onepassword-session":
            return self._sign_in_op(setup_account=True)
        return super().apply_readiness(node)

    def live_test(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "onepassword-session":
            return self._sign_in_op(setup_account=False)
        return super().live_test(node)


def create_adapter(root: Path) -> LinuxAdapter:
    return LinuxAdapter(root)
