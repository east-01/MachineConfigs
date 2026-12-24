"""Apt installation is scoped to a named package and never upgrades installed packages."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/shared"))
sys.path.insert(0, str(ROOT / "platforms/linux"))
_spec = importlib.util.spec_from_file_location(
    "machineconfigs_test_linux_apt_adapter", ROOT / "platforms/linux/adapter.py")
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)
LinuxAdapter = _module.LinuxAdapter
from runner.model import CONVERGED, FAILED, Result  # noqa: E402


class LinuxAptTests(unittest.TestCase):
    def test_onepassword_cli_configures_vendor_source_before_package_install(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = False
        with patch.object(adapter, "already_elevated", return_value=True), \
                patch.object(adapter, "_configure_onepassword_apt_source", return_value=None) as configure, \
                patch("machineconfigs_test_linux_apt_adapter.shutil.which",
                      side_effect=lambda name: f"/usr/bin/{name}"
                      if name in {"dpkg-query", "apt-cache", "apt-get"} else None), \
                patch("machineconfigs_test_linux_apt_adapter.process.capture",
                      side_effect=[(1, "", ""), (0, "Package: 1password-cli\n", "")]), \
                patch("machineconfigs_test_linux_apt_adapter.process.consumer_apply",
                      return_value=Result(CONVERGED, "ok")) as apply:
            result = adapter._install_apt_package("1password-cli")
        self.assertEqual(result.status, CONVERGED)
        configure.assert_called_once_with()
        self.assertEqual(apply.call_count, 2)
        self.assertEqual(apply.call_args_list[0].args[0], ["/usr/bin/apt-get", "update"])
        install = apply.call_args_list[1].args[0]
        self.assertEqual(install, [
            "/usr/bin/apt-get", "install", "--yes", "--no-install-recommends",
            "--", "1password-cli",
        ])

    def test_installs_only_selected_package_with_noninteractive_sudo(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = False
        which = {name: f"/usr/bin/{name}" for name in ("dpkg-query", "apt-cache", "apt-get", "sudo")}
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_apt_adapter.shutil.which",
                      side_effect=lambda name: which.get(name)), \
                patch("machineconfigs_test_linux_apt_adapter.process.capture",
                      side_effect=[(1, "", ""), (0, "Package: restic\n", "")]), \
                patch("machineconfigs_test_linux_apt_adapter.process.consumer_apply",
                      return_value=Result(CONVERGED, "installed")) as apply:
            result = adapter._install_apt_package("restic")
        self.assertEqual(result.status, CONVERGED)
        argv = apply.call_args.args[0]
        self.assertEqual(argv[:4], ["/usr/bin/sudo", "-n", "--", "/usr/bin/apt-get"])
        self.assertEqual(argv[4:], ["install", "--yes", "--no-install-recommends", "--", "restic"])
        self.assertNotIn("upgrade", argv)

    def test_does_not_upgrade_an_already_installed_package(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        with patch("machineconfigs_test_linux_apt_adapter.shutil.which",
                   side_effect=lambda name: "/usr/bin/dpkg-query" if name == "dpkg-query" else None), \
                patch("machineconfigs_test_linux_apt_adapter.process.capture",
                      return_value=(0, "install ok installed", "")), \
                patch("machineconfigs_test_linux_apt_adapter.process.consumer_apply") as apply:
            result = adapter._install_apt_package("restic")
        self.assertEqual(result.status, FAILED)
        self.assertIn("will not upgrade", result.detail)
        apply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
