"""Exercise delivery only in a disposable home with an inert fixture bundle."""
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build
from windows_guard import GUARD


class LocalDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "test home"
        self.home.mkdir()
        self.dest = self.home / "mcfg"
        self.archive = root / "fixture-v1.2.3.tar.gz"
        self.identity = dict(hostname=build.socket.gethostname().swapcase(),
                             operating_system={"Windows": "windows", "Linux": "linux",
                                               "Darwin": "macos"}[build.host_platform.system()],
                             architecture=build.host_platform.machine())
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def deliver(self, digest=None):
        render = build.render_usb_installer

        def guarded(*args):
            name, script = render(*args)
            if os.name == "nt":
                script = script.replace("param()", "param()\n" + GUARD, 1)
            return name, script

        with patch.object(build, "render_usb_installer", guarded):
            build.deliver_local(self.archive, digest or build.file_hash(self.archive), "fixture", self.identity)

    def bundle(self, runner=True):
        payload = self.archive.parent / "payload"
        payload.mkdir()
        (payload / "BUILD-MANIFEST.json").write_text("{}")
        if runner:
            entry = "configuremachine.ps1" if os.name == "nt" else "configuremachine.sh"
            (payload / entry).write_text("exit 99\n")
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(payload, arcname=".")

    def test_first_install_and_replacement(self):
        self.bundle()
        self.deliver()
        (self.dest / "old").write_text("saved")
        self.deliver()
        backup, = self.home.glob("mcfg.previous-*")
        self.assertEqual((backup / "old").read_text(), "saved")
        self.assertFalse((self.dest / "old").exists())
        self.assertTrue((self.dest / "BUILD-MANIFEST.json").is_file())
        self.assertFalse(list(self.home.glob(".mcfg-*")))
        self.assertTrue(self.archive.is_file())

    def test_refuses_bad_checksum_and_incomplete_bundle(self):
        self.bundle(runner=False)
        self.dest.mkdir()
        (self.dest / "old").touch()
        for digest in ("0" * 64, None):
            with self.assertRaises(subprocess.CalledProcessError):
                self.deliver(digest)
            self.assertTrue((self.dest / "old").is_file())
            self.assertFalse(list(self.home.glob(".mcfg-*")))
            self.assertFalse(list(self.home.glob("mcfg.previous-*")))

    def test_refuses_non_directory(self):
        self.bundle()
        self.dest.write_text("mine")
        with self.assertRaises(subprocess.CalledProcessError):
            self.deliver()
        self.assertEqual(self.dest.read_text(), "mine")

    def test_preflight_refuses_wrong_target_and_nested_output(self):
        for key in self.identity:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "LOCAL"):
                build.validate_local_target({**self.identity, key: "mismatch"}, self.archive.parent)
        with self.assertRaisesRegex(ValueError, "outside"):
            build.validate_local_target(self.identity, self.dest / "dist")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_cli_and_repeat_command(self):
        with patch.object(sys, "argv", ["build.py", "--delivery", "LOCAL"]):
            self.assertEqual(build.parse_args().delivery, "local")
        command = build.repeat_build_command("fixture", "1.2.3", "local", self.archive.parent)
        self.assertIn("-Delivery 'local'", command)
        self.assertNotIn("-UsbDrive", command)
        self.assertNotIn("-SshTarget", command)
