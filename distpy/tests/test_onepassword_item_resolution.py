"""Secret-safe complete-item resolution shared by platform adapters."""
import sys
from pathlib import Path
import json
import unittest
from unittest.mock import patch
import subprocess
import importlib.util

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/shared"))
from runner.onepassword import OnePasswordSession  # noqa: E402
from runner.model import Result  # noqa: E402

sys.path.insert(0, str(ROOT / "platforms/linux"))
_adapter_spec = importlib.util.spec_from_file_location(
    "machineconfigs_test_linux_adapter", ROOT / "platforms/linux/adapter.py")
_adapter = importlib.util.module_from_spec(_adapter_spec)
sys.modules[_adapter_spec.name] = _adapter
_adapter_spec.loader.exec_module(_adapter)
LinuxAdapter = _adapter.LinuxAdapter


class Session(OnePasswordSession):
    def __init__(self):
        self.init_onepassword()

    def op_env(self):
        return {"OP_SESSION_test": "session-token"}


class OnePasswordItemTests(unittest.TestCase):
    def test_sudo_is_per_operation_and_noninteractive_uses_n_flag(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = False
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_adapter.shutil.which", return_value="/usr/bin/sudo"):
            self.assertEqual(
                adapter._privileged_argv(["/usr/bin/python3", "consumer.py", "apply"], "apply"),
                ["/usr/bin/sudo", "-n", "--", "/usr/bin/python3", "consumer.py", "apply"],
            )

    def test_missing_sudo_is_reported_without_wrapping_the_runner(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = True
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_adapter.shutil.which", return_value=None):
            self.assertIsNone(adapter._privileged_argv(["consumer"], "apply"))

    def test_item_json_is_captured_in_memory_without_logging_or_argv_secrets(self):
        payload = '{"fields":[{"label":"secret","value":"never-log-me"}]}'
        session = Session()
        with patch("runner.onepassword.shutil.which", return_value="/usr/bin/op"), \
                patch("runner.onepassword.process.capture", return_value=(0, payload, "")) as capture:
            data, error = session.read_item_json("Vault", "Item")
        self.assertIsNone(error)
        self.assertEqual(data, payload)
        argv = capture.call_args.args[0]
        self.assertEqual(argv, ["/usr/bin/op", "item", "get", "Item", "--vault", "Vault", "--format", "json"])
        self.assertNotIn("never-log-me", " ".join(argv))
        self.assertEqual(capture.call_args.kwargs["env"], {"OP_SESSION_test": "session-token"})

    def test_item_error_does_not_forward_cli_diagnostics(self):
        session = Session()
        with patch("runner.onepassword.shutil.which", return_value="/usr/bin/op"), \
                patch("runner.onepassword.process.capture",
                      return_value=(1, "", "secret details printed by an unexpected CLI")):
            data, error = session.read_item_json("Vault", "Item")
        self.assertIsNone(data)
        self.assertEqual(error, "could not retrieve the 1Password item; check sign-in and item access")
        self.assertNotIn("secret details", error)

    def test_item_json_must_be_an_object(self):
        session = Session()
        with patch("runner.onepassword.shutil.which", return_value="/usr/bin/op"), \
                patch("runner.onepassword.process.capture", return_value=(0, "[]", "")):
            data, error = session.read_item_json("Vault", "Item")
        self.assertIsNone(data)
        self.assertEqual(error, "1Password returned an unexpected item")

    def test_lossy_decoding_cannot_reach_a_credential_file(self):
        with patch("runner.onepassword.shutil.which", return_value="/usr/bin/op"), \
                patch("runner.onepassword.process.capture", return_value=(0, '{"value":"\ufffd"}', "")):
            data, problem = Session().read_item_json("Vault", "Item")
        self.assertIsNone(data)
        self.assertIn("encoding", problem)

    def test_duplicate_json_fields_are_rejected_before_forwarding(self):
        with patch("runner.onepassword.shutil.which", return_value="/usr/bin/op"), \
                patch("runner.onepassword.process.capture", return_value=(0, '{"key":1,"key":2}', "")):
            data, problem = Session().read_item_json("Vault", "Item")
        self.assertIsNone(data)
        self.assertEqual(problem, "1Password returned invalid item JSON")

    def test_privileged_item_is_sent_only_on_consumer_stdin_after_sudo_auth(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = True
        adapter.read_item_json = lambda vault, item: ('{"secret":"do-not-log"}', None)
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_adapter.shutil.which", return_value="/usr/bin/sudo"), \
                patch("machineconfigs_test_linux_adapter.subprocess.run",
                      side_effect=[subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 0)]) as run:
            result = adapter.run_privileged_with_op_item(
                ["/usr/local/bin/importer", "--stdin"], "Vault", "Item")
        self.assertEqual(result.status, "CONVERGED")
        auth, consumer = run.call_args_list
        self.assertEqual(auth.args[0], ["/usr/bin/sudo", "-v"])
        self.assertNotIn("do-not-log", repr(auth))
        self.assertEqual(consumer.args[0], ["/usr/bin/sudo", "-n", "--", "/usr/local/bin/importer", "--stdin"])
        self.assertEqual(consumer.kwargs["input"], b'{"secret":"do-not-log"}')
        self.assertNotIn("do-not-log", repr(consumer.args[0]))

    def test_noninteractive_sudo_denial_does_not_forward_the_item(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter._interactive = False
        adapter.read_item_json = lambda vault, item: ('{"secret":"do-not-forward"}', None)
        with patch.object(adapter, "already_elevated", return_value=False), \
                patch("machineconfigs_test_linux_adapter.shutil.which", return_value="/usr/bin/sudo"), \
                patch("machineconfigs_test_linux_adapter.subprocess.run",
                      return_value=subprocess.CompletedProcess([], 1)) as run:
            result = adapter.run_privileged_with_op_item(["importer"], "Vault", "Item")
        self.assertEqual(result.status, "SKIPPED")
        self.assertIn("authorization is unavailable", result.detail)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("do-not-forward", repr(run.call_args))

    def test_router_secure_file_consumer_uses_secret_safe_item_delivery(self):
        adapter = LinuxAdapter.__new__(LinuxAdapter)
        adapter.system_config = "/bundle/platforms/linux/consumers/system-config.py"
        node = {"id": "serverbackups.router-credentials", "kind": "onepassword-secure-files", "args": [json.dumps({
            "vault": "MachineConfigs", "item": "ServerBackupsRouter",
            "destination": "/etc/serverbackups/router",
            "files": {"private_key": "id_ed25519", "known_hosts": "known_hosts"},
        })]}
        with patch.object(Path, "read_bytes", return_value=b"manifest"), patch.object(adapter, "root", ROOT, create=True), \
                patch.object(Path, "lstat", return_value=type("Info", (), {"st_mode": 0o40700, "st_uid": 0})), \
                patch.object(adapter, "run_privileged_with_op_item",
                          return_value=Result("CONVERGED", "secure")) as deliver:
            result = adapter.apply_configuration(node)
        self.assertEqual(result.status, "CONVERGED")
        argv, vault, item = deliver.call_args.args
        self.assertEqual(vault, "MachineConfigs")
        self.assertEqual(item, "ServerBackupsRouter")
        self.assertEqual(argv[:4], ["/usr/bin/python3", "-I", "-S", "-B"])
        self.assertIn("/opt/machineconfigs/approved/", argv[4])
        self.assertEqual(argv[-3:], ["apply", node["id"], "-"])
        self.assertNotIn("private_key_value", json.dumps(node))


if __name__ == "__main__":
    unittest.main()
