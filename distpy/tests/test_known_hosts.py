"""ssh.known_hosts: the real consumer, a fake op and a temporary user profile."""
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(Path(__file__).resolve().parent)]
import build  # noqa: E402
from windows_guard import GUARD  # noqa: E402


def key(fill):
    blob = b"".join(len(part).to_bytes(4, "big") + part for part in (b"ssh-ed25519", bytes([fill]) * 32))
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


A, B = key(1), key(2)


class PlanTests(unittest.TestCase):
    def test_it_is_read_while_present_and_unison_waits_for_it(self):
        for name in ("winvm", "desktop"):
            profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
            ids, configs, selected = build.resolve_machine_selections_with_sources(profile)
            plan = build.build_execution_plan(name, "windows", ids, configs, selected, profile["identity"]["hostname"])
            nodes = {node["id"]: node for node in plan["nodes"]}
            self.assertEqual(nodes["ssh.known_hosts"]["stage"], 2, name)
            self.assertIn("ssh.known_hosts", nodes["unison.unattended"]["depends_on"], name)
            self.assertEqual(nodes["ssh.known_hosts"]["elevation"], "none", name)


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")
class ConsumerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.home = self.base / "home"
        (self.home / ".ssh").mkdir(parents=True)
        self.file = self.home / ".ssh" / "known_hosts"
        (self.base / "bin").mkdir()
        self.env = {key.upper(): value for key, value in os.environ.items() if not key.upper().startswith("MCFG_")}
        self.env.update(USERPROFILE=str(self.home), LOCALAPPDATA=str(self.base / "local"),
                        PATH=str(self.base / "bin") + os.pathsep + self.env["PATH"])

    def run_consumer(self, mode, value=None):
        fake = self.base / "bin" / "op.cmd"
        if value is None:
            fake.write_text("@echo VAULT-READ>&2\n@exit /b 1\n")
        else:
            (self.base / "value.txt").write_text(value)
            fake.write_text(f'@type "{self.base / "value.txt"}"\n')
        script = self.base / "harness.ps1"
        script.write_text(
            f"{GUARD}& '{ROOT / 'platforms/windows/consumers/ssh-known-hosts.ps1'}' -Mode {mode} "
            "-ConfigId ssh.known_hosts -Vault v -Item i -Field f\nexit $LASTEXITCODE", encoding="utf-8")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(script)], env=self.env, capture_output=True, text=True, timeout=90)
        return result.returncode, result.stdout + result.stderr

    def test_install_keep_and_repeat(self):
        self.assertEqual(self.run_consumer("verify")[0], 4)
        self.file.write_bytes(b"other.example " + B.encode())  # no final line break
        value = f"# servers\nTalos,10.13.0.10 {A}\ngolth,10.13.0.12,192.168.8.12 {B} comment\n"
        code, output = self.run_consumer("apply", value)
        self.assertEqual(code, 0, output)
        written = self.file.read_bytes()
        self.assertTrue(written.startswith(b"other.example " + B.encode() + b"\n"))
        self.assertEqual(len(written.decode().splitlines()), 6)
        self.assertEqual(self.run_consumer("apply", value)[0], 0)
        self.assertEqual(self.file.read_bytes(), written, "idempotent")
        code, output = self.run_consumer("verify")
        self.assertEqual(code, 0, output)
        self.assertNotIn("VAULT-READ", output)
        keygen = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh-keygen.exe"
        if keygen.is_file():
            for host in ("talos", "10.13.0.10", "golth", "192.168.8.12"):
                found = subprocess.run([str(keygen), "-F", host, "-f", str(self.file)], capture_output=True, timeout=30)
                self.assertEqual(found.returncode, 0, host)

    def test_one_host_and_one_entry_round_trips(self):
        self.assertEqual(self.run_consumer("apply", f"golth {A}\n")[0], 0)
        self.assertEqual(self.run_consumer("verify")[0], 0)

    def test_a_changed_key_is_never_replaced_or_added_beside(self):
        for existing in (f"golth {B}\n", f"golth {A}\ngolth {B}\n", f"@revoked * {A}\n", f"x,golth {B}\n"):
            self.file.write_text(existing)
            with self.subTest(existing=existing):
                code, output = self.run_consumer("apply", f"golth {A}\n")
                self.assertEqual(code, 5, output)
                self.assertEqual(self.file.read_text(), existing)

    def test_hashed_entries_are_understood(self):
        salt = b"01234567890123456789"
        digest = hmac.new(salt, b"golth", hashlib.sha1).digest()
        field = f"|1|{base64.b64encode(salt).decode()}|{base64.b64encode(digest).decode()}"
        self.file.write_text(f"{field} {B}\n")
        self.assertEqual(self.run_consumer("apply", f"golth {A}\n")[0], 5)
        self.assertEqual(self.run_consumer("apply", f"golth {B}\n")[0], 0)
        self.assertEqual(self.file.read_text(), f"{field} {B}\n")

    def test_only_whole_keys_of_named_hosts_are_accepted(self):
        for value in ("golth SHA256:Fm9szWaAKQFhOMHr6VXJ4Ta5Um/c97ASGcL0W8IHHN4", f"* {A}", f"@cert-authority golth {A}",
                      f"|1|c2FsdA==|aGFzaA== {A}", f"golth ssh-rsa {A.split()[1]}", f"golth {A}\ngolth {B}", "# none"):
            with self.subTest(value=value):
                code, output = self.run_consumer("apply", value + "\n")
                self.assertEqual(code, 4, output)
                self.assertFalse(self.file.exists())

    def test_a_removed_line_is_missing(self):
        self.run_consumer("apply", f"golth {A}\n")
        self.file.write_text("")
        self.assertEqual(self.run_consumer("verify")[0], 4)


if __name__ == "__main__":
    unittest.main()
