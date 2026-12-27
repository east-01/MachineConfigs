"""Root-only Linux file receipts are checked non-interactively and read-only."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/shared"))
sys.path.insert(0, str(ROOT / "platforms/linux"))
_spec = importlib.util.spec_from_file_location(
    "machineconfigs_test_linux_privileged_probe", ROOT / "platforms/linux/adapter.py")
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)
LinuxAdapter = _module.LinuxAdapter
from runner.model import CONVERGED, MISSING, Result  # noqa: E402


class LinuxPrivilegedProbeTests(unittest.TestCase):
    def test_managed_file_verification_uses_noninteractive_sudo(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter.root = ROOT
        with patch.object(Path, "read_bytes", return_value=b"fixture manifest"), \
                patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=0o40700, st_uid=0)), \
                patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_privileged_probe.shutil.which",
                      return_value="/usr/bin/sudo"), \
                patch("machineconfigs_test_linux_privileged_probe.subprocess.run") as probe:
            probe.return_value.returncode = 0
            probe.return_value.stdout = b'{"status":"current","results":[]}'
            result = adapter.probe_configuration({"id": "serverbackups.runner", "kind": "managed-file"})
        self.assertEqual(result.status, CONVERGED)
        self.assertEqual(probe.call_args.args[0][:3], ["/usr/bin/sudo", "-n", "--"])
        self.assertIn("/opt/machineconfigs/approved/platforms/linux/consumers/approved.py", probe.call_args.args[0])
        self.assertEqual(probe.call_args.args[0][-3:], ["verify", "serverbackups.runner", "-"])

    def test_untrusted_release_is_refused_before_sudo(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter.root = ROOT
        with patch.object(sys, "platform", "linux"), \
                patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=0o40777, st_uid=42)), \
                patch.object(_module.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unsafe approved"):
                adapter.approved_command({"id": "serverbackups.runner"}, "apply")
            run.assert_not_called()

    def test_missing_sudo_does_not_run_root_only_probe(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        with patch.object(adapter, "_argv", return_value=["python3", "system-config.py"]), \
                patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_privileged_probe.shutil.which", return_value=None), \
                patch("machineconfigs_test_linux_privileged_probe.process.consumer_probe") as probe:
            result = adapter.probe_configuration({"kind": "systemd-units"})
        self.assertEqual(result.status, MISSING)
        probe.assert_not_called()

    def test_systemd_dropins_uses_adapter_consumer_and_reports_missing_sudo(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter.root = ROOT
        adapter.system_config = str(ROOT / "platforms/linux/consumers/system-config.py")
        node = {
            "kind": "systemd-dropins",
            "args": ["config/serverbackups/metrics-dropins", "serverbackups-backup@.service"],
        }
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_privileged_probe.shutil.which", return_value=None), \
                patch("machineconfigs_test_linux_privileged_probe.process.consumer_probe") as probe:
            result = adapter.probe_configuration(node)
        self.assertEqual(result.status, MISSING)
        self.assertIn("sudo", result.detail)
        probe.assert_not_called()
        self.assertIsNone(adapter._argv("verify", node))
        from runner import resources
        requests = resources.system_requests(ROOT, dict(node, id="serverbackups.metrics-dropins"))
        self.assertEqual(requests[0].config["delivery"], "snapshot")
        self.assertEqual(Path(requests[0].config["destination"]).as_posix(),
                         "/etc/systemd/system/serverbackups-backup@.service.d/machineconfigs-metrics.conf")


if __name__ == "__main__":
    unittest.main()
