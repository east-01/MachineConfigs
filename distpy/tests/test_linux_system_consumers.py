"""Read-only, isolated checks for Linux system consumers."""
import os
import importlib.util
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CONSUMER = ROOT / "platforms/linux/consumers/system-config.py"
_spec = importlib.util.spec_from_file_location("machineconfigs_system_config_consumer", CONSUMER)
system_config = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = system_config
_spec.loader.exec_module(system_config)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux system consumers")
class LinuxSystemConsumerTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only secure 1Password file provisioning")
    def test_secure_item_files_are_root_only_atomic_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "router"
            mapped = {"private_key": "id_ed25519", "known_hosts": "known_hosts"}
            payload = json.dumps({"fields": [
                {"label": "private_key", "value": "-----BEGIN OPENSSH PRIVATE KEY-----\r\nc2Vj\r\ncmV0\r\n-----END OPENSSH PRIVATE KEY-----\r\n"},
                {"label": "known_hosts", "value": "192.168.8.1 ssh-ed25519 AAAAverified\n"},
            ]})
            root.mkdir(mode=0o700)
            existing_key = root / "id_ed25519"
            existing_key.write_text(
                "-----BEGIN OPENSSH PRIVATE KEY-----\nc2VjcmV0\n-----END OPENSSH PRIVATE KEY-----",
                encoding="utf-8",
            )
            existing_key.chmod(0o600)
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)):
                system_config.secure_item_files(str(root), json.dumps(mapped))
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
            self.assertEqual(known_hosts.read_text(), "192.168.8.1 ssh-ed25519 AAAAverified\n")
            with patch.object(system_config.sys, "stdin", io.StringIO(payload)):
                system_config.secure_item_files(str(root), json.dumps(mapped))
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
                        str(root), json.dumps({"known_hosts": "known_hosts"}))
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
                        str(root), json.dumps({"private_key": "id_ed25519", "known_hosts": "known_hosts"}))
            self.assertEqual(error.exception.code, 5)
            self.assertEqual(target.read_text(encoding="utf-8"), existing)
            self.assertFalse((root / "known_hosts").exists())
            self.assertNotIn(item_key, output.getvalue())
            self.assertNotIn(existing, output.getvalue())

    @staticmethod
    def make_dropin_fixture(root):
        source = root / "bundled"
        source_file = source / "serverbackups-backup@.service.d" / "machineconfigs-metrics.conf"
        source_file.parent.mkdir(parents=True)
        source_file.write_text(
            '[Service]\nEnvironment="SERVERBACKUPS_METRICS_DIR=/var/lib/node_exporter/textfile_collector"\n'
            'ReadWritePaths=/var/lib/node_exporter/textfile_collector\n',
            encoding="utf-8",
        )
        return source

    def test_systemd_dropin_audit_detects_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_dropin_fixture(root)
            with patch.object(system_config, "SYSTEMD_UNIT_DIR", root / "etc/systemd/system"):
                with self.assertRaises(SystemExit) as error:
                    system_config.deploy_dropins("verify", str(source), "serverbackups-backup@.service")
            self.assertEqual(error.exception.code, 4)

    def test_systemd_dropin_audit_detects_incorrect_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_dropin_fixture(root)
            target = root / "etc/systemd/system/serverbackups-backup@.service.d/machineconfigs-metrics.conf"
            target.parent.mkdir(parents=True)
            target.write_text("[Service]\n# incorrect\n", encoding="utf-8")
            with patch.object(system_config, "SYSTEMD_UNIT_DIR", root / "etc/systemd/system"):
                with self.assertRaises(SystemExit) as error:
                    system_config.deploy_dropins("verify", str(source), "serverbackups-backup@.service")
            self.assertEqual(error.exception.code, 4)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only isolated systemd drop-in apply")
    def test_systemd_dropin_install_is_atomic_idempotent_and_preserves_unrelated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_dropin_fixture(root)
            unit_dir = root / "etc/systemd/system"
            dropin_dir = unit_dir / "serverbackups-backup@.service.d"
            dropin_dir.mkdir(parents=True)
            admin = dropin_dir / "administrator.conf"
            admin.write_text("[Service]\nEnvironment=ADMIN_SETTING=kept\n", encoding="utf-8")
            target = dropin_dir / "machineconfigs-metrics.conf"
            with patch.object(system_config, "SYSTEMD_UNIT_DIR", unit_dir), \
                    patch.object(system_config.subprocess, "run") as reload:
                system_config.deploy_dropins("apply", str(source), "serverbackups-backup@.service")
                self.assertEqual(reload.call_count, 1)
                metadata = target.stat()
                first_mtime = metadata.st_mtime_ns
                self.assertEqual(metadata.st_uid, 0)
                self.assertEqual(metadata.st_gid, 0)
                self.assertEqual(metadata.st_mode & 0o777, 0o644)
                self.assertFalse(any(item.name.startswith(".dropin-") for item in dropin_dir.iterdir()))
                system_config.deploy_dropins("apply", str(source), "serverbackups-backup@.service")
                self.assertEqual(reload.call_count, 1)
                self.assertEqual(target.stat().st_mtime_ns, first_mtime)
            self.assertEqual(admin.read_text(encoding="utf-8"), "[Service]\nEnvironment=ADMIN_SETTING=kept\n")

    def test_systemd_dropin_audit_checks_permissions_and_ownership(self):
        if not (sys.platform.startswith("linux") and os.geteuid() == 0):
            self.skipTest("root-only isolated metadata audit")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_dropin_fixture(root)
            target = root / "etc/systemd/system/serverbackups-backup@.service.d/machineconfigs-metrics.conf"
            target.parent.mkdir(parents=True)
            target.write_bytes((source / "serverbackups-backup@.service.d/machineconfigs-metrics.conf").read_bytes())
            target.chmod(0o600)
            with patch.object(system_config, "SYSTEMD_UNIT_DIR", root / "etc/systemd/system"):
                with self.assertRaises(SystemExit) as mode_error:
                    system_config.deploy_dropins("verify", str(source), "serverbackups-backup@.service")
                self.assertEqual(mode_error.exception.code, 4)
                target.chmod(0o644)
                os.chown(target, 65534, 65534)
                with self.assertRaises(SystemExit) as owner_error:
                    system_config.deploy_dropins("verify", str(source), "serverbackups-backup@.service")
            self.assertEqual(owner_error.exception.code, 4)

    def test_systemd_dropin_rejects_unsafe_unit_names(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit) as error:
                system_config.deploy_dropins("verify", directory, "../bad.service")
            self.assertEqual(error.exception.code, 2)

    def test_managed_directory_verify_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state"
            target.mkdir(mode=0o700)
            os.chmod(target, 0o700)
            result = subprocess.run(
                [sys.executable, str(CONSUMER), "verify", "managed-directory",
                 str(target), "root", "root", "0700", "strict"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o700)

    def test_managed_directory_verify_reports_missing_without_creating(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "missing"
            result = subprocess.run(
                [sys.executable, str(CONSUMER), "verify", "managed-directory",
                 str(target), "root", "root", "0755", "preserve"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 4)
            self.assertFalse(target.exists())

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only isolated directory apply")
    def test_managed_directory_reconcile_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state"
            target.mkdir(mode=0o755)
            marker = target / "operations.json"
            marker.write_text('{"keep":true}\n', encoding="utf-8")
            for _ in range(2):
                result = subprocess.run(
                    [sys.executable, str(CONSUMER), "apply", "managed-directory",
                     str(target), "root", "root", "0700", "strict"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8"), '{"keep":true}\n')
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o700)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "root-only isolated directory apply")
    def test_preserve_permissions_keeps_existing_collector_metadata_and_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "collector"
            target.mkdir(mode=0o750)
            os.chmod(target, 0o750)
            marker = target / "producer.prom"
            marker.write_text("existing_metric 1\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(CONSUMER), "apply", "managed-directory",
                 str(target), "root", "root", "0755", "preserve"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o750)
            self.assertEqual(marker.read_text(encoding="utf-8"), "existing_metric 1\n")

    def test_managed_file_verify_is_read_only_and_reports_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            target = Path(directory) / "target"
            source.write_text("bundled\n", encoding="utf-8")
            before = list(Path(directory).iterdir())
            result = subprocess.run(
                [sys.executable, str(CONSUMER), "verify", "managed-file",
                 str(source), str(target), "0644", "root", "root"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(directory).iterdir()), before)

    def test_managed_file_verify_refuses_symlink_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, target, outside = base / "source", base / "target", base / "outside"
            source.write_text("bundled\n", encoding="utf-8")
            outside.write_text("unchanged\n", encoding="utf-8")
            target.symlink_to(outside)
            result = subprocess.run(
                [sys.executable, str(CONSUMER), "verify", "managed-file",
                 str(source), str(target), "0644", "root", "root"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertEqual(outside.read_text(encoding="utf-8"), "unchanged\n")


if __name__ == "__main__":
    unittest.main()
