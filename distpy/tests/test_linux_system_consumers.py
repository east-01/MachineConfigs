"""Read-only, isolated checks for Linux system consumers."""
import os
import importlib.util
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from extfd_fixture import r

ROOT = Path(__file__).resolve().parents[2]
CONSUMER = ROOT / "platforms/linux/consumers/system-config.py"
with patch.dict(sys.modules, {} if sys.platform.startswith("linux") else {"grp": Mock()}):
    _spec = importlib.util.spec_from_file_location("machineconfigs_system_config_consumer", CONSUMER)
    system_config = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = system_config
    _spec.loader.exec_module(system_config)


class SecureInputTests(unittest.TestCase):
    def test_bad_input_cannot_reach_extfd_or_echo_to_the_terminal(self):
        key = "-----BEGIN OPENSSH PRIVATE KEY-----\nYWJj\n-----END OPENSSH PRIVATE KEY-----\n"
        host = "router ssh-ed25519 YWJj\n"
        for data in ({"private_key": key, "known_hosts": "truncated-secret"},
                     {"private_key": key[:-12], "known_hosts": host},
                     {"private_key": key, "known_hosts": ""},
                     {"fields": [{"label": "private_key", "value": key}] * 2, "known_hosts": host}):
            with self.subTest(), tempfile.TemporaryDirectory() as base:
                root = Path(base) / "router"
                output = io.StringIO()
                with patch.object(sys, "stdin", io.StringIO(json.dumps(data))), \
                        patch.object(r.fs, "inspect_local", return_value=None), \
                        patch.object(r.api, "converge") as deploy, \
                        redirect_stdout(output), redirect_stderr(output), self.assertRaises(SystemExit):
                    system_config.secure_item_files(
                        str(root), json.dumps({"private_key": "id_ed25519", "known_hosts": "known_hosts"}),
                        "serverbackups.router-credentials")
                deploy.assert_not_called()
                self.assertFalse(root.exists())
                self.assertNotIn("YWJj", output.getvalue())
                self.assertNotIn("truncated-secret", output.getvalue())


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux system consumers")
class LinuxSystemConsumerTests(unittest.TestCase):
    def setUp(self):
        # Only temporary disposable files, including the system registry.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        inspect = r.fs.inspect
        for guard in (patch.object(r.storage, "roots", return_value=(base / "config", base / "state")),
                      patch.object(r.fs, "inspect", side_effect=lambda path, directory, system=False:
                                   inspect(path, directory, False))):
            guard.start()
            self.addCleanup(guard.stop)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only secure 1Password file provisioning")
    def test_secure_item_files_are_root_only_atomic_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "router"
            mapped = {"private_key": "id_ed25519", "known_hosts": "known_hosts"}
            payload = json.dumps({"fields": [
                {"label": "private_key", "value": "-----BEGIN OPENSSH PRIVATE KEY-----\r\nc2Vj\r\ncmV0\r\n-----END OPENSSH PRIVATE KEY-----\r\n"},
                {"label": "known_hosts", "value": "192.168.8.1 ssh-ed25519 YWJj\n"},
            ]})
            root.mkdir(mode=0o700)
            existing_key = root / "id_ed25519"
            existing_key.write_text(
                "-----BEGIN OPENSSH PRIVATE KEY-----\nc2VjcmV0\n-----END OPENSSH PRIVATE KEY-----",
                encoding="utf-8",
            )
            existing_key.chmod(0o600)
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)):
                system_config.secure_item_files(str(root), json.dumps(mapped), "test.router")
            private_key = root / "id_ed25519"
            known_hosts = root / "known_hosts"
            self.assertEqual(root.stat().st_uid, 0)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            for target in (private_key, known_hosts):
                self.assertEqual(target.stat().st_uid, 0)
                self.assertEqual(target.stat().st_gid, 0)
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            first_mtime = private_key.stat().st_mtime_ns
            self.assertEqual(
                private_key.read_text(),
                "-----BEGIN OPENSSH PRIVATE KEY-----\nc2VjcmV0\n-----END OPENSSH PRIVATE KEY-----",
            )
            self.assertEqual(known_hosts.read_text(), "192.168.8.1 ssh-ed25519 YWJj\n")
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)):
                system_config.secure_item_files(str(root), json.dumps(mapped), "test.router")
            self.assertEqual(private_key.stat().st_mtime_ns, first_mtime)
            self.assertFalse(any(path.name.startswith(".secure-") for path in root.iterdir()))

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only secure 1Password file provisioning")
    def test_secure_item_files_refuse_to_replace_existing_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "router"
            root.mkdir(mode=0o700)
            target = root / "known_hosts"
            target.write_text("existing verified host key\n")
            target.chmod(0o600)
            payload = json.dumps({"known_hosts": "replacement key\n"})
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)):
                with self.assertRaises(SystemExit) as error:
                    system_config.secure_item_files(
                        str(root), json.dumps({"known_hosts": "known_hosts"}), "test.router")
            self.assertEqual(error.exception.code, 5)
            self.assertEqual(target.read_text(), "existing verified host key\n")
            self.assertFalse((root / "id_ed25519").exists())

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only secure 1Password file provisioning")
    def test_secure_item_files_refuse_unrelated_existing_private_key_without_leaking_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "router"
            root.mkdir(mode=0o700)
            target = root / "id_ed25519"
            existing = "-----BEGIN OPENSSH PRIVATE KEY-----\nunrelated-existing-key\n"
            target.write_text(existing, encoding="utf-8")
            target.chmod(0o600)
            item_key = "-----BEGIN OPENSSH PRIVATE KEY-----\nnew-item-key\n"
            payload = json.dumps({"private_key": item_key, "known_hosts": "router ssh-ed25519 key"})
            output = io.StringIO()
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)), \
                    redirect_stdout(output), redirect_stderr(output):
                with self.assertRaises(SystemExit) as error:
                    system_config.secure_item_files(
                        str(root), json.dumps({"private_key": "id_ed25519", "known_hosts": "known_hosts"}), "test.router")
            self.assertEqual(error.exception.code, 5)
            self.assertEqual(target.read_text(encoding="utf-8"), existing)
            self.assertFalse((root / "known_hosts").exists())
            self.assertNotIn(item_key, output.getvalue())
            self.assertNotIn(existing, output.getvalue())
