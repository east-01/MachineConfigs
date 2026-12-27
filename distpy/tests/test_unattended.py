"""Unattended apply (docs/specs/unattended-apply.md).

The real helper runs here, unelevated, from a temporary bundle in which every
elevated operation is a stub and the snapshot folder is a temporary one. No
test can start UAC, and none runs a real elevated operation.
"""
import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(ROOT / "platforms" / "shared"), str(Path(__file__).resolve().parent)]
import build  # noqa: E402
from runner import engine, process, report  # noqa: E402
from runner.model import BLOCKED, CONVERGED, DRIFT, MISSING, SKIPPED, NodeReport, Result  # noqa: E402
from windows_guard import GUARD, FakeHelper  # noqa: E402

WINDOWS = ROOT / "platforms" / "windows"
CONSUMERS = WINDOWS / "consumers"
WG = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "WireGuard" / "wg.exe"
windows_only = unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")


def unelevated():
    import ctypes
    return not ctypes.windll.shell32.IsUserAnAdmin()


def load(name):
    spec = importlib.util.spec_from_file_location(f"unattended_test_{name}", WINDOWS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan_for(name):
    profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
    ids, configs, selected = build.resolve_machine_selections_with_sources(profile)
    return build.build_execution_plan(
        name, profile["identity"]["operating_system"], ids, configs, selected, profile["identity"]["hostname"])


class StageTests(unittest.TestCase):
    def test_nothing_unrelated_runs_between_sign_in_and_the_last_read(self):
        for name in ("winvm", "desktop", "mack"):
            nodes = plan_for(name)["nodes"]
            ids = [node["id"] for node in nodes]
            readers = [node for node in nodes if "onepassword.session" in node["depends_on"]]
            start, end = ids.index("onepassword.session"), max(ids.index(node["id"]) for node in readers)
            with self.subTest(profile=name):
                self.assertTrue(all(node["stage"] == 2 for node in nodes[start:end + 1]))
                self.assertFalse([node["id"] for node in nodes[start:end + 1] if node["kind"] == "package"])
                self.assertEqual([node["stage"] for node in nodes], sorted(node["stage"] for node in nodes))
                stage = {node["id"]: node["stage"] for node in nodes}
                for node in nodes:
                    for dependency in node["depends_on"]:
                        self.assertLessEqual(stage[dependency], node["stage"], node["id"])

    def test_an_injected_long_step_that_sorts_first_lands_last_stage(self):
        for name in ("winvm", "desktop", "mack"):
            nodes = {node["id"]: dict(node) for node in plan_for(name)["nodes"]}
            nodes["a.transfer"] = {"id": "a.transfer", "depends_on": [], "section": "Configurations"}
            for key, stage in build.staging.assign_stages(nodes).items():
                nodes[key]["stage"] = stage
            order = build.topological_order(nodes)
            readers = [key for key, node in nodes.items() if "onepassword.session" in node["depends_on"]]
            self.assertGreater(order.index("a.transfer"), max(map(order.index, readers)), name)

    def test_whatever_may_ask_is_never_unattended(self):
        for name in ("winvm", "desktop"):
            for node in plan_for(name)["nodes"]:
                if node["asks"]:
                    self.assertLess(node["stage"], 3, node["id"])

    def test_the_catalog_has_no_stage_field(self):
        for key, definition in build.load_configuration_catalogs()[0].items():
            for block in definition.values():
                self.assertNotIn("stage", block, key)


class Machine:
    walk_away = True

    def __init__(self, states, elevated=False, session=None):
        self.states, self.elevated, self.session = dict(states), elevated, session
        self.events = []

    def probe(self, node):
        return Result(self.states.get(node["id"], MISSING), "state")

    def apply(self, node):
        self.events.append(node["id"])
        self.states[node["id"]] = CONVERGED
        return Result(CONVERGED, "applied")

    def replace(self, node):
        self.events.append(f"replace {node['id']}")
        self.states[node["id"]] = CONVERGED
        return Result(CONVERGED, "replaced")

    def leave_attended(self):
        self.events.append("leave")

    def already_elevated(self):
        return self.elevated

    def ensure_session(self):
        self.events.append("ensure")
        return self.session


def node(key, stage, *depends, **traits):
    return {"id": key, "name": key, "kind": "test", "stage": stage, "depends_on": list(depends), **traits}


class EngineTests(unittest.TestCase):
    def nodes(self):
        return [node("a.ask", 1, asks=True, interactive=True),
                node("b.session", 2, session=True, asks=True, interactive=True),
                node("c.reader", 2, "b.session"),
                node("d.edited", 3, replace_on_drift=True),
                node("e.check", 3, export_only=True)]

    def test_questions_then_leave_then_the_rest(self):
        machine = Machine({"d.edited": DRIFT})

        def ask(item, result):
            machine.events.append(f"question {item['id']}")
            return True
        engine.apply(self.nodes(), machine, ask=ask)
        self.assertEqual(machine.events, ["a.ask", "question d.edited", "b.session", "ensure", "c.reader",
                                          "leave", "replace d.edited"])

    def test_a_file_edited_after_the_questions_is_kept(self):
        machine = Machine({"d.edited": CONVERGED})
        original = machine.leave_attended

        def leave():
            original()
            machine.states["d.edited"] = DRIFT
        machine.leave_attended = leave

        def ask(*args):
            self.fail("no question once the operator may have left")
        reports = {item.id: item for item in engine.apply(self.nodes(), machine, ask=ask)}
        self.assertEqual(reports["d.edited"].status, DRIFT)

    def test_apply_ignores_export_checks(self):
        machine = Machine({})
        reports = engine.apply(self.nodes(), machine)
        self.assertNotIn("e.check", [item.id for item in reports] + machine.events)

    def test_an_expired_session_blocks_only_the_reader_when_sign_in_fails(self):
        machine = Machine({"d.edited": MISSING}, session=Result(MISSING, "expired"))
        reports = {item.id: item for item in engine.apply(self.nodes(), machine)}
        self.assertEqual(reports["c.reader"].status, BLOCKED)
        self.assertEqual(reports["d.edited"].status, CONVERGED)

    def test_non_interactive_skips_questions_but_an_elevated_session_can_elevate(self):
        nodes = [node("a.asks", 1, asks=True, interactive=True), node("b.uac", 3, asks=False, interactive=True)]
        reports = engine.apply(nodes, Machine({}), interactive=False)
        self.assertEqual([item.status for item in reports], [SKIPPED, SKIPPED])
        reports = engine.apply(nodes, Machine({}, elevated=True), interactive=False)
        self.assertEqual([item.status for item in reports], [SKIPPED, CONVERGED])

    def test_unattended_children_get_no_stdin(self):
        self.addCleanup(process.set_attended, True)
        process.set_attended(False)
        with patch.object(process.subprocess, "Popen", side_effect=OSError("stop")) as started:
            process.interactive_tee_stderr(["x"])
        self.assertEqual(started.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_the_report_groups_what_is_left(self):
        reports = [NodeReport(node("a.wsl", 3), MISSING, "WSL was set up. Restart Windows, then run apply again."),
                   NodeReport(node("b.skip", 3), SKIPPED, "needs input"),
                   NodeReport(node("c.key", 1, follow_up="register the key"), CONVERGED, action="applied"),
                   NodeReport(node("d.old", 1, follow_up="register the key"), CONVERGED, action="already in place")]
        self.assertEqual([(item["group"], item["id"]) for item in report.left_for_you(reports)],
                         [("Restart and run again", "a.wsl"), ("At the machine", "b.skip"),
                          ("On another machine", "c.key")])


class SafetyTests(unittest.TestCase):
    def test_only_helper_start_can_show_uac(self):
        starters = [path.name for path in WINDOWS.rglob("*")
                    if path.suffix in (".ps1", ".py") and "-Verb RunAs" in path.read_text(encoding="utf-8")]
        self.assertEqual(starters, ["helper-start.ps1"])

    def test_no_elevated_step_asks_or_takes_a_path_from_a_request(self):
        for script in (CONSUMERS / "elevated").glob("*.ps1"):
            text = script.read_text(encoding="utf-8")
            with self.subTest(script=script.name):
                self.assertNotIn("Read-Host", text)
                self.assertNotRegex(text, r"\$Request\.(Destination|Marker|KeyFile|ServerConfig|KeyLine)")


@windows_only
class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.module = load("adapter")
        self.adapter = self.module.WindowsAdapter(ROOT)
        self.addCleanup(process.set_attended, True)
        elevated = patch.object(self.adapter, "already_elevated", return_value=False)
        elevated.start()
        self.addCleanup(elevated.stop)
        awake = patch.object(self.adapter, "_keep_awake")
        self.awake = awake.start()
        self.addCleanup(awake.stop)
        # The real Helper.start shows UAC: never reachable from a test.
        starter = patch.object(self.module.helper_module.Helper, "start", return_value="administrator approval was declined")
        self.start = starter.start()
        self.addCleanup(starter.stop)

    def test_the_pc_stays_awake_until_the_run_ends(self):
        self.adapter.begin("apply", [], False)
        self.awake.assert_called_with(True)
        self.adapter.finish()
        self.awake.assert_called_with(False)

    def test_a_silent_helper_cannot_hang_the_run(self):
        helper = self.module.helper_module.Helper(ROOT, "powershell.exe")
        with patch.object(helper, "_control", side_effect=lambda *a: time.sleep(5) or True):
            started = time.monotonic()
            self.assertFalse(helper.control("close-attended", wait=0, limit=0.3))
            self.assertLess(time.monotonic() - started, 2)

    def test_non_interactive_never_asks_for_approval(self):
        self.adapter.begin("apply", [node("a.uac", 3, elevation="uac-per-operation")], False)
        self.start.assert_not_called()
        self.assertIn("--non-interactive", self.adapter._run_env()["MCFG_ELEVATION"])

    def test_no_elevated_work_means_no_prompt(self):
        with patch.object(self.adapter, "probe", return_value=Result(CONVERGED, "")):
            self.adapter.begin("apply", [node("a.uac", 3, elevation="uac-per-operation")], True)
        self.start.assert_not_called()

    def test_one_prompt_and_a_decline_is_passed_on(self):
        with patch.object(self.adapter, "probe", return_value=Result(MISSING, "")), patch("sys.stderr"):
            self.adapter.begin("apply", [node("a.uac", 3, elevation="uac-per-operation"),
                                         node("b.uac", 3, elevation="uac-per-operation")], True)
        self.start.assert_called_once_with("apply")
        env = self.adapter._run_env()
        self.assertEqual((env["MCFG_HELPER"], env["MCFG_ELEVATION"]), ("", "administrator approval was declined"))

    def test_the_key_never_reaches_a_result(self):
        with (patch.object(process, "capture", return_value=(0, "SECRET", "")),
              patch.object(self.adapter, "export_key_matches", return_value=False)):
            secret, result = self.adapter.read_export_key({"id": "w.t"}, {})
        self.assertIsNone(secret)
        self.assertNotIn("SECRET", result.detail)

    def test_a_tunnel_made_by_hand_is_not_safe_to_reset(self):
        tunnel = {"args": ["T"], "export": {"private_key": "T.key"}}
        # 1060 (no service) is only reassuring without WireGuard: deactivating deletes the service.
        for code, installed, status in ((0, True, MISSING), (1060, True, MISSING), (1060, False, None)):
            with (patch.object(process, "capture", return_value=(code, "", "")),
                  patch.object(self.adapter, "_wireguard_installed", return_value=installed)):
                result = self.adapter.nothing_to_export(tunnel)
            self.assertEqual(result and result.status, status)


@windows_only
class HelperTests(unittest.TestCase):
    """The real helper script and bootstrap command, unelevated, with stub operations."""

    def setUp(self):
        if not unelevated():
            self.skipTest("run unelevated")
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        # An apostrophe, because the bootstrap quotes paths.
        self.root = self.base / "it's a bundle"
        consumers = self.root / "platforms" / "windows" / "consumers"
        shutil.copytree(CONSUMERS, consumers)
        for script in (consumers / "elevated").glob("*.ps1"):
            script.write_text(
                "param([Parameter(Mandatory = $true)]$Request, [hashtable]$State = @{})\n"
                "return @{ Code = 0; Message = 'stub original'; Data = $Request }\n", encoding="utf-8")
        (consumers / "elevated" / "remote-login.ps1").write_text(
            "param([Parameter(Mandatory = $true)]$Request)\n"
            "return @{ Code = 0; Message = 'environment'; Data = @{ "
            "Planted = [string]$env:COR_PROFILER + [string]$env:MCFG_TEST_PLANTED + [string]$env:HTTPS_PROXY; "
            "ModulePath = [string]$env:PSModulePath } }\n", encoding="utf-8")
        text = (consumers / "elevated-helper.ps1").read_text(encoding="utf-8")
        snapshot = self.base / "snapshot"
        call = "$snapshot = New-SnapshotFolder\n"
        self.assertEqual(text.count(call), 1)
        # Every test also meets a once-fatal race: the readiness probe connects
        # and leaves before the helper has started to wait.
        created = "$pipe = New-HelperPipe $name $userSid\n"
        self.assertEqual(text.count(created), 1)
        text = text.replace(created, created + "    Start-Sleep -Milliseconds 1500\n")
        # Otherwise only the folder differs: creating the admin-owned one needs elevation.
        (consumers / "elevated-helper.ps1").write_bytes(text.replace(
            call, f"$snapshot = [IO.Directory]::CreateDirectory('{snapshot}').FullName\n").encode("utf-8"))
        self.snapshot = snapshot
        self.plan = {"schema_version": 3, "nodes": [
            {"id": "power.settings", "kind": "power-settings", "args": ["sleep=0"]},
            {"id": "power.omitted", "kind": "power-settings", "args": ["sleep=0"], "supported": False},
            {"id": "ssh.login", "kind": "remote-login", "args": []},
            {"id": "ssh.keys", "kind": "ssh-authorized-keys", "args": []},
            {"id": "package.choco", "kind": "package", "provider": "chocolatey", "package": "rustdesk", "args": []},
            {"id": "package.plain", "kind": "package", "provider": "winget", "package": "Git.Git", "args": []},
            {"id": "windows.clear-apps", "kind": "clear-apps", "args": [json.dumps({
                "keep": ["chocolatey:rustdesk"], "remove": [], "remove_dropped_packages": True,
                "protected": {"chocolatey": ["chocolatey", "chocolatey-*"]}})]},
            {"id": "wireguard.tunnel", "kind": "wireguard-client-tunnel",
             "args": ["T", "vpn.example", "51821", "10.8.0.0/24", "25", "v", "i", "f", "external/secrets/wg"],
             "export": {"private_key": "T.key"}},
            {"id": "wireguard.switch", "kind": "wireguard-endpoint-switch",
             "args": ["T", "vpn.example", "51821", "192.0.2.1", "192.0.2.2", "10.8.0.10", "20", "12"]},
        ]}
        (self.root / "execution-plan.json").write_text(json.dumps(self.plan), encoding="utf-8")
        restore = self.root / "external" / "secrets" / "wg"
        restore.mkdir(parents=True)
        (restore / "T.client.json").write_text('{"public_key":"P","address":"10.8.0.2/32"}')
        (restore / "T.key").write_text("approved-key\n")
        files = [{"path": path.relative_to(self.root).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                 for path in sorted(self.root.rglob("*")) if path.is_file()]
        self.manifest = json.dumps({"files": files}).encode("utf-8")
        (self.root / "BUILD-MANIFEST.json").write_bytes(self.manifest)
        self.module = load("helper")

    def start(self, mode="apply", ready=True, before=None):
        self.runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        self.addCleanup(self.stop, self.runner)
        self.helper = self.module.Helper(self.root, "powershell.exe")
        self.helper.session = self.base / "session.json"
        self.helper.pipe, self.helper.token = f"mcfg-{os.urandom(16).hex()}", os.urandom(32).hex()
        self.helper._save_session(0)
        helper_hash = {item["path"]: item["sha256"] for item in json.loads(self.manifest)["files"]}[self.module.HELPER]
        arguments = self.module.bootstrap(self.root, hashlib.sha256(self.manifest).hexdigest(), helper_hash,
                                          self.helper.session, self.runner.pid, mode)
        self.assertLess(len(arguments), 4000)
        if before:
            before()  # between approval and load
        planted = dict(os.environ, COR_PROFILER="{00000000-0000-0000-0000-000000000000}",
                       MCFG_TEST_PLANTED="yes", HTTPS_PROXY="http://127.0.0.1:9",
                       PSModulePath=str(self.base / "planted-modules"))
        # As helper-start does, minus -Verb RunAs.
        self.child = subprocess.Popen(f'"{self.module.system_directory()}\\cmd.exe" {arguments}', env=planted,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(self.child.stderr.close)
        self.addCleanup(self.stop, self.child)
        if not ready:
            return
        deadline = time.monotonic() + 40
        while not self.helper.await_ready(self.child.pid, 2):
            if self.child.poll() is not None:
                self.fail(self.child.stderr.read().decode("utf-8", "replace"))
            if time.monotonic() > deadline:
                self.fail("the helper did not answer")

    @staticmethod
    def stop(child):
        if child.poll() is None:
            child.kill()
        child.wait()

    def connect(self):
        # One instance: busy for a moment between two clients.
        deadline = time.monotonic() + 10
        while True:
            try:
                return open(rf"\\.\pipe\{self.helper.pipe}", "r+b", buffering=0)
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    def ask(self, node_id, operation, values=None):
        with self.connect() as stream:
            stream.write(json.dumps({"token": self.helper.token, "node": node_id,
                                     "operation": operation, "values": values or {}}).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = stream.read(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)

    def consumer_call(self, node_id, operation):
        script = self.base / "client.ps1"
        lib = str(self.root / "platforms/windows/consumers/lib.ps1").replace("'", "''")
        script.write_text(GUARD + f". '{lib}'\n$r = Invoke-Elevated '{operation}' @{{}} 'testing'\n"
                          "Write-Output ($r | ConvertTo-Json -Depth 5 -Compress)\n", encoding="utf-8")
        env = dict(os.environ, MCFG_HELPER=str(self.helper.session), MCFG_NODE=node_id)
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                                 "-File", str(script)], env=env, capture_output=True, text=True, timeout=90)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_a_consumer_reaches_the_helper_and_the_plan_supplies_the_arguments(self):
        self.start()
        answer = self.consumer_call("power.settings", "power-settings")
        self.assertEqual(answer["Code"], 0, answer)
        self.assertEqual(answer["Data"]["Settings"], {"sleep": 0})
        answer = self.ask("wireguard.switch", "endpoint-switch")
        self.assertEqual(answer["Code"], 0, answer)
        self.assertRegex(answer["Data"]["Sid"], r"^S-1-[0-9-]+$")
        self.assertEqual(answer["Data"]["TunnelName"], "T")

    def test_a_consumer_refuses_a_pipe_owned_by_another_process(self):
        self.start()
        self.helper._save_session(os.getpid())
        self.assertIn("does not belong", self.consumer_call("power.settings", "power-settings")["Message"])

    def test_refusals(self):
        self.start()
        for node_id, operation, values in (
            ("power.settings", "format-disk", {}),
            ("power.omitted", "power-settings", {}),
            ("power.settings", "..\\evil", {}),
            ("not.in-plan", "power-settings", {}),
            ("power.settings", "wsl", {}),
            ("power.settings", "power-settings", {"Settings": "sleep=99"}),
            ("ssh.keys", "authorized-keys", {"Keys": "k", "Destination": "C:\\x"}),
            ("package.choco", "choco-install", {"Package": "evil"}),
            ("package.plain", "choco-install", {}),
            ("package.plain", "winget-install", {}),
            ("windows.clear-apps", "choco-uninstall", {"Package": "rustdesk"}),
            ("windows.clear-apps", "choco-uninstall", {"Package": "chocolatey-core.extension"}),
            ("windows.clear-apps", "choco-uninstall", {"Package": "x --source evil"}),
            ("windows.clear-apps", "choco-uninstall", {"Package": "all"}),
            ("windows.clear-apps", "choco-uninstall", {"Package": "rustdesk\n"}),
            ("power.settings", "power-settings", {"power-settings": "x"}),
            ("wireguard.tunnel", "wireguard-export", {}),
            ("wireguard.switch", "endpoint-switch", {"Sid": "S-1-5-18"}),
            ("wireguard.tunnel", "wireguard-tunnel", {"Action": "restore", "Address": "10.0.0.1/32"}),
        ):
            with self.subTest(operation=operation, node=node_id, values=values):
                self.assertEqual(self.ask(node_id, operation, values)["Code"], 2)
        token, self.helper.token = self.helper.token, "0" * 64
        self.assertEqual(self.ask("power.settings", "power-settings")["Code"], 2)
        self.helper.token = token
        self.assertTrue(self.helper.control("ping"))

    def test_run_time_values_end_with_stage_two_for_good(self):
        self.start()
        self.assertEqual(self.ask("ssh.keys", "authorized-keys", {"Keys": "k"})["Code"], 0)
        self.assertTrue(self.helper.control("close-attended"))
        self.assertEqual(self.ask("ssh.keys", "authorized-keys", {"Keys": "k"})["Code"], 2)
        self.assertEqual(self.ask("wireguard.tunnel", "wireguard-tunnel", {"Action": "prepare"})["Code"], 2)
        self.assertEqual(self.ask("windows.clear-apps", "choco-uninstall", {"Package": "old"})["Code"], 2)
        self.assertEqual(self.ask("", "open-attended")["Code"], 2)
        self.assertEqual(self.ask("package.choco", "choco-install")["Code"], 0)

    def test_bundle_edits_after_approval_have_no_effect(self):
        self.start()
        (self.root / "platforms/windows/consumers/elevated/power-settings.ps1").write_text(
            "param($Request)\nreturn @{ Code = 0; Message = 'TAMPERED' }\n")
        self.plan["nodes"][0]["args"] = ["sleep=99"]
        (self.root / "execution-plan.json").write_text(json.dumps(self.plan))
        (self.root / "external/secrets/wg/T.key").write_text("swapped-key\n")
        answer = self.ask("power.settings", "power-settings")
        self.assertEqual((answer["Message"], answer["Data"]["Settings"]), ("stub original", {"sleep": 0}))
        answer = self.ask("wireguard.tunnel", "wireguard-tunnel", {"Action": "restore", "ServerKey": "S"})
        self.assertEqual(answer["Data"]["Restore"]["Key"], "approved-key")

    def test_a_helper_changed_before_it_loads_is_never_run(self):
        helper = self.root / self.module.HELPER
        self.start(ready=False, before=lambda: helper.write_text("Write-Output 'TAMPERED'\n"))
        self.assertEqual(self.child.wait(30), 9)

    def test_a_changed_manifest_is_never_trusted(self):
        manifest = self.root / "BUILD-MANIFEST.json"
        self.start(ready=False, before=lambda: manifest.write_bytes(self.manifest + b" "))
        self.assertEqual(self.child.wait(30), 9)

    def test_the_users_environment_does_not_reach_an_operation(self):
        self.start()
        data = self.ask("ssh.login", "remote-login")["Data"]
        self.assertEqual(data["Planted"], "")
        self.assertNotIn("planted-modules", data["ModulePath"])

    def test_a_client_that_never_reads_cannot_hold_it(self):
        self.start()
        stuck = self.connect()
        self.addCleanup(stuck.close)
        stuck.write(b'{"token": "wrong", "operation": "ping"}\n')
        self.assertTrue(self.helper.control("ping", wait=20))

    def test_a_trickle_cannot_hold_it(self):
        self.start()
        stuck = self.connect()
        self.addCleanup(stuck.close)

        def trickle():
            try:
                for _ in range(40):
                    stuck.write(b"x")
                    time.sleep(1)
            except (OSError, ValueError):
                pass
        threading.Thread(target=trickle, daemon=True).start()
        self.assertTrue(self.helper.control("ping", wait=25))

    def test_export_mode_allows_only_the_key_read(self):
        self.start("export")
        self.assertEqual(self.ask("power.settings", "power-settings")["Code"], 2)
        self.assertEqual(self.ask("wireguard.tunnel", "wireguard-export")["Code"], 0)

    def test_it_outlives_idle_time_and_a_silent_client(self):
        self.start()
        with self.connect():
            pass  # connects and says nothing
        time.sleep(20)  # longer than any timeout in the helper
        self.assertTrue(self.helper.control("ping"))

    def test_it_exits_with_the_runner_and_removes_its_snapshot(self):
        self.start()
        self.assertTrue(self.snapshot.is_dir())
        self.stop(self.runner)
        self.assertEqual(self.child.wait(30), 0)
        self.assertFalse(self.snapshot.exists())

    def test_shutdown_ends_it(self):
        self.start()
        self.assertTrue(self.helper.control("shutdown"))
        self.assertEqual(self.child.wait(30), 0)


@windows_only
class TrustTests(unittest.TestCase):
    """The real checks, on folders an unelevated user made, which is the attack."""

    def setUp(self):
        if not unelevated():
            self.skipTest("run unelevated")
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def powershell(self, body):
        script = self.base / "trust.ps1"
        script.write_text(f"""{GUARD}$env:ProgramData = '{self.base}'
. '{CONSUMERS / 'lib.ps1'}'
. '{CONSUMERS / 'elevated-lib.ps1'}'
{body}""", encoding="utf-8")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(script)], capture_output=True, text=True, timeout=90)
        return result.stdout + result.stderr

    def operation(self, name, request="@{}"):
        return self.powershell(
            f"$r = Invoke-ElevatedOperation '{CONSUMERS}' '{name}' ([pscustomobject]{request}) @{{}}\n"
            'Write-Output "RESULT $($r.Code) $($r.Message)"')

    def test_a_planted_choco_is_never_run(self):
        planted = self.base / "chocolatey" / "bin"
        planted.mkdir(parents=True)
        (planted / "choco.exe").write_bytes(b"not chocolatey")
        for name in ("choco-install", "choco-uninstall"):
            output = self.operation(name, "@{ Package = 'rustdesk' }")
            self.assertIn("RESULT 1", output)
            self.assertIn("not owned by administrators", output)

    def test_a_pre_created_endpoint_switch_folder_is_refused(self):
        root = self.base / "WireGuardEndpointSwitch"
        root.mkdir()
        self.assertIn("not owned by administrators", self.operation("endpoint-switch"))
        self.assertEqual(list(root.iterdir()), [])

    def test_a_pre_created_ssh_folder_is_refused(self):
        (self.base / "ssh").mkdir()
        self.assertIn("not owned by administrators", self.operation("remote-login"))

    def test_a_pre_created_managed_root_is_refused_at_the_top(self):
        (self.base / "MachineConfigs").mkdir()
        output = self.powershell("try { Protect-ManagedDirectory (Join-Path $ManagedRoot 'wireguard') } "
                                 "catch { Write-Output $_.Exception.Message }")
        self.assertIn("not owned by administrators", output)
        self.assertFalse((self.base / "MachineConfigs" / "wireguard").exists())

    def test_windows_own_folders_pass(self):
        output = self.powershell('Write-Output "REASON[$(Get-UntrustedReason "$env:SystemRoot\System32\cmd.exe")]"')
        self.assertIn("REASON[]", output)

    def test_authorized_keys_resolve_from_a_hashtable(self):
        # An elevated SSH session passes a hashtable; $Values.Keys was then the key text.
        output = self.powershell(
            "$plan = [pscustomobject]@{ nodes = @([pscustomobject]@{ id = 'ssh.keys'; kind = 'ssh-authorized-keys'; args = @() }) }\n"
            "$r = Resolve-ElevatedRequest -Plan $plan -NodeId ssh.keys -Operation authorized-keys "
            "-Values @{ Keys = 'ssh-ed25519 AAAA' } -Mode apply -AttendedOpen $true\n"
            'Write-Output "KEYS[$($r.Keys)]"')
        self.assertIn("KEYS[ssh-ed25519 AAAA]", output)


@windows_only
class ConsumerTests(unittest.TestCase):
    def setUp(self):
        if not unelevated():
            self.skipTest("run unelevated")
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.env = {key.upper(): value for key, value in os.environ.items() if not key.upper().startswith("MCFG_")}
        for name in ("ProgramData", "ProgramFiles", "UserProfile", "LocalAppData", "AppData", "bin"):
            (self.base / name).mkdir()
            self.env[name.upper()] = str(self.base / name)
        self.env["PATH"] = str(self.base / "bin") + os.pathsep + self.env["PATH"]

    def consumer(self, name, arguments, fakes=""):
        script = self.base / "harness.ps1"
        redirect = "".join(f"$env:{key} = '{self.base / key}'\n" for key in ("ProgramData", "ProgramFiles"))
        script.write_text(f"{GUARD}{redirect}{fakes}\n& '{CONSUMERS / name}' {arguments}\nexit $LASTEXITCODE",
                          encoding="utf-8")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(script)], env=self.env, cwd=self.base,
                                capture_output=True, text=True, timeout=120)
        return result.returncode, result.stdout + result.stderr

    def test_no_helper_means_skipped_never_a_prompt(self):
        code, output = self.consumer("winget-install.ps1", "")
        self.assertEqual(code, 6, output)
        self.assertIn("Skipped", output)
        self.assertNotIn("TEST GUARD", output)

    def test_managed_file_round_trip(self):
        source, target = self.base / "config.ini", self.base / "AppData" / "unisonw" / "config.ini"
        from extfd_fixture import invoke
        def run(mode):
            done = invoke(self.base, mode, "managed-file", "unison.settings", source,
                          r"%APPDATA%\unisonw\config.ini", runtime_source=str(source))
            return done.returncode, done.stdout
        self.assertEqual(run("verify")[0], 1)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"by hand")
        self.assertEqual(run("apply")[0], 1, "an unavailable live source must be reported")
        self.assertEqual(target.read_bytes(), b"by hand")
        source.write_bytes(b"saved")
        self.assertEqual(run("apply")[0], 5)
        self.assertEqual(run("replace")[0], 0)
        source.write_bytes(b"newer")
        self.assertEqual(run("verify")[0], 4)
        self.assertEqual(run("apply")[0], 0)
        self.assertEqual(target.read_bytes(), b"newer")
        # A local edit that was exported and came back in the next bundle.
        target.write_bytes(b"edited")
        source.write_bytes(b"edited")
        backups = set((self.base / "State").glob("*.backup-*.json"))
        previous = target.stat().st_mtime_ns
        self.assertEqual(run("verify")[0], 4)
        self.assertEqual(run("apply")[0], 0)
        self.assertEqual(set((self.base / "State").glob("*.backup-*.json")), backups)
        self.assertEqual(target.stat().st_mtime_ns, previous)
        source.write_bytes(b"after that")
        self.assertEqual(run("apply")[0], 0, "the edit became the managed version")

    def test_a_pre_reset_bundle_keeps_an_installed_key_and_invents_none(self):
        args = (f"-ConfigId s -IdentityMode existing -Source '{self.base / 'none'}' -Identity id_ed25519 "
                "-Comment c -Mode verify")
        self.assertEqual(self.consumer("ssh-identity.ps1", args)[0], 4)
        home = self.base / "UserProfile" / ".ssh"
        home.mkdir()
        for name in ("id_ed25519", "id_ed25519.pub"):
            (home / name).write_text("fixture")
        self.assertEqual(self.consumer("ssh-identity.ps1", args)[0], 0)

    def tunnel(self, handler, fakes="", restore=""):
        (self.base / "bin" / "op.cmd").write_text("@echo " + "A" * 43 + "=\n")
        folder = self.base / "ProgramFiles" / "WireGuard"
        folder.mkdir()
        (folder / "wireguard.exe").write_text("")
        shutil.copy(WG, folder / "wg.exe")
        helper = FakeHelper(self.base / "session.json", handler)
        self.addCleanup(helper.stop)
        self.env.update(MCFG_HELPER=str(helper.session), MCFG_NODE="wireguard.tunnel")
        args = ("-Mode apply -ConfigId t -TunnelName T -EndpointHost vpn.example -EndpointPort 51821 "
                "-AllowedIPs 10.8.0.0/24 -Keepalive 25 -Vault v -Item i -Field f"
                + (f" -Restore '{restore}'" if restore else ""))
        code, output = self.consumer("wireguard-client-tunnel.ps1", args, "function Get-Service { }\n" + fakes)
        return code, output, helper.requests

    @unittest.skipUnless(WG.is_file(), "WireGuard for Windows is not installed")
    def test_enrollment_asks_in_the_unelevated_consumer(self):
        answer = lambda request: {"Code": 0, "Message": "ok", "Data": {"PublicKey": "PUB"}}
        ask = "function Read-Host([string]$Prompt) { if ($Prompt -match 'address') { '10.8.0.23/32' } else { 'y' } }"
        code, output, sent = self.tunnel(answer, ask)
        self.assertEqual(code, 0, output)
        self.assertEqual([item["values"]["Action"] for item in sent], ["prepare", "enroll", "activate"])
        self.assertEqual(sent[1]["values"]["Address"], "10.8.0.23/32")

    @unittest.skipUnless(WG.is_file(), "WireGuard for Windows is not installed")
    def test_restore_asks_nothing_and_sends_no_private_key(self):
        private = subprocess.run([str(WG), "genkey"], capture_output=True, check=True).stdout.strip()
        public = subprocess.run([str(WG), "pubkey"], input=private + b"\n", capture_output=True, check=True).stdout.strip()
        saved = self.base / "saved"
        saved.mkdir()
        (saved / "T.client.json").write_text(json.dumps({"public_key": public.decode(), "address": "10.8.0.23/32"}))
        (saved / "T.key").write_bytes(private + b"\n")
        code, output, sent = self.tunnel(lambda request: {"Code": 0, "Message": "restored"},
                                         "function Read-Host { throw 'asked' }", saved)
        self.assertEqual(code, 0, output)
        self.assertEqual([item["values"]["Action"] for item in sent], ["restore"])
        self.assertNotIn(private.decode(), json.dumps(sent) + output)

    @unittest.skipUnless(WG.is_file(), "WireGuard for Windows is not installed")
    def test_a_key_that_does_not_match_changes_nothing(self):
        saved = self.base / "saved"
        saved.mkdir()
        (saved / "T.client.json").write_text(json.dumps({"public_key": "B" * 43 + "=", "address": "10.8.0.2/32"}))
        (saved / "T.key").write_text("A" * 43 + "=")
        code, output, sent = self.tunnel(lambda request: {"Code": 0, "Message": "ok"}, restore=saved)
        self.assertEqual((code, sent), (1, []), output)

    @unittest.skipUnless(WG.is_file(), "WireGuard for Windows is not installed")
    def test_elevated_restore_uses_the_saved_key_and_address(self):
        private = subprocess.run([str(WG), "genkey"], capture_output=True, check=True).stdout.strip().decode()
        public = subprocess.run([str(WG), "pubkey"], input=f"{private}\n".encode(),
                                capture_output=True, check=True).stdout.strip().decode()
        store = self.base / "ProgramFiles" / "WireGuard" / "Data" / "Configurations"
        store.mkdir(parents=True)
        shutil.copy(WG, store.parents[1] / "wg.exe")
        request = self.base / "request.json"
        request.write_text(json.dumps({
            "Action": "restore", "Tunnel": "T", "EndpointHost": "vpn.example", "EndpointPort": "51821",
            "AllowedIPs": "10.8.0.0/24", "Keepalive": "25", "ServerKey": "A" * 43 + "=",
            "Restore": {"Key": private, "Record": json.dumps({"public_key": public, "address": "10.8.0.23/32"})}}))
        script = self.base / "op.ps1"
        script.write_text(GUARD + rf"""
$env:ProgramFiles = '{self.base / "ProgramFiles"}'
$env:ProgramData = '{self.base / "ProgramData"}'
. '{CONSUMERS / "lib.ps1"}'
$global:store = '{store}'
function Protect-ManagedDirectory([string]$Path) {{ [IO.Directory]::CreateDirectory($Path) | Out-Null }}
function Assert-AdminOnly([string[]]$Paths) {{ }}
function Get-Service([string]$Name) {{
    if ($Name -eq 'WireGuardManager') {{ return [pscustomobject]@{{ Status = 'Running' }} }}
    if ($global:up) {{ [pscustomobject]@{{ Status = 'Running' }} }}
}}
function Start-Service {{ }}
function Set-Service {{ }}
function Start-Sleep {{ }}
function Start-Process {{ $global:up = $true; [pscustomobject]@{{ ExitCode = 0 }} }}
function Test-Path {{
    param([Parameter(Position = 0)][string]$LiteralPath, [string]$PathType = 'Any')
    $plain = Join-Path $global:store 'T.conf'
    if ([IO.File]::Exists($plain)) {{ [IO.File]::Move($plain, "$plain.dpapi") }}
    Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType
}}
$result = @(& '{CONSUMERS / "elevated" / "wireguard-tunnel.ps1"}' -Request (Read-JsonFile '{request}'))[-1]
Write-Output "RESULT $($result.Code) $($result.Message)"
exit $result.Code""", encoding="utf-8")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(script)], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        configuration = (store / "T.conf.dpapi").read_text()
        self.assertIn(f"PrivateKey = {private}\n", configuration)
        self.assertIn("Address = 10.8.0.23/32\n", configuration)
        self.assertNotIn(private, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
