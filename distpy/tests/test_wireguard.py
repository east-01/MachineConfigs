"""WireGuard tunnel and endpoint-switch tests: builder layering and validation,
the macOS switch decision logic (real script, fake tools), macOS consumer
verify paths, and the Windows wiring.

The shell tests run the real scripts under Git Bash on Windows (or bash
elsewhere) with fake `wg`, `dig`, `route`, `scutil`, `ping`, `launchctl` and
`stat` on PATH, and MCFG_TEST_ROOT redirecting root-owned paths into a temp
directory. macOS-only behaviour (real launchd, wg-quick, utun) is validated on
Mack, as recorded in docs/specs/wireguard-endpoint-switching.md.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build  # noqa: E402
from build import (  # noqa: E402
    ROOT,
    apply_configuration_layers,
    build_execution_plan,
    consumer_args,
    resolve_machine_selections_with_sources,
)

PEER = "A" * 43 + "="
MACOS = ROOT / "platforms" / "macos"


def _bash():
    if os.name == "nt":
        candidate = Path(r"C:\Program Files\Git\usr\bin\bash.exe")
        return str(candidate) if candidate.is_file() else None
    return shutil.which("bash")


def posix(path) -> str:
    """Path as bash sees it (Git Bash does not translate non-PATH variables)."""
    text = str(path)
    if os.name == "nt" and len(text) > 1 and text[1] == ":":
        return "/" + text[0].lower() + text[2:].replace("\\", "/")
    return text


def plan_for(profile: dict, platform: str) -> dict:
    config_ids, configs, config_sources = (
        resolve_machine_selections_with_sources(profile)
    )
    return build_execution_plan(profile["id"], platform, config_ids, configs, config_sources)


FIXTURE_PROFILES = Path(__file__).resolve().parent / "fixtures" / "profiles"


def mack_profile() -> dict:
    return json.loads((FIXTURE_PROFILES / "mack.json").read_text(encoding="utf-8"))


TUNNEL_DEF = {
    "common": {"tunnel_name": "TalosVPN", "endpoint_host": "vpn.wg.emullen.net", "endpoint_port": 51821,
               "allowed_ips": ["10.8.0.0/24"], "keepalive_seconds": 25},
    "macos": {"kind": "wireguard-client-tunnel",
              "source": {"type": "onepassword-field", "vault": "V", "item": "I", "field": "F"}},
}


class LayeringTests(unittest.TestCase):
    def test_common_then_os_then_profile(self):
        configs = {"t": {**TUNNEL_DEF, "macos": {**TUNNEL_DEF["macos"], "keepalive_seconds": 30}}}
        merged = apply_configuration_layers(
            configs, {"configuration_settings": {"t": {"allowed_ips": ["10.13.0.0/24"]}}})
        spec = merged["t"]["macos"]
        self.assertEqual(spec["endpoint_host"], "vpn.wg.emullen.net")   # common
        self.assertEqual(spec["keepalive_seconds"], 30)                  # OS beats common
        self.assertEqual(spec["allowed_ips"], ["10.13.0.0/24"])          # profile beats both
        self.assertNotIn("common", merged["t"])
        self.assertEqual(configs["t"]["common"]["allowed_ips"], ["10.8.0.0/24"])  # input untouched

    def test_common_never_creates_os_support(self):
        merged = apply_configuration_layers({"t": TUNNEL_DEF}, {})
        self.assertNotIn("windows", merged["t"])

    def test_profile_cannot_override_catalog_owned_keys(self):
        for key in ("source", "kind", "requires", "tunnel_name"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                apply_configuration_layers({"t": TUNNEL_DEF}, {"configuration_settings": {"t": {key: "x"}}})
        with self.assertRaises(ValueError):
            apply_configuration_layers({"t": TUNNEL_DEF}, {"configuration_settings": {"nope": {"allowed_ips": []}}})

    def test_common_may_not_hold_kind_requires_or_source(self):
        for key in ("kind", "requires", "source"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                apply_configuration_layers({"t": {"common": {key: "x"}, "macos": {"kind": "k"}}}, {})


class TunnelArgumentTests(unittest.TestCase):
    def spec(self, **changes):
        merged = apply_configuration_layers({"t": TUNNEL_DEF}, {})["t"]["macos"]
        merged.update(changes)
        return merged

    def test_valid_tunnel_arguments(self):
        self.assertEqual(consumer_args("macos", "t", self.spec(), {}), [
            "TalosVPN", "vpn.wg.emullen.net", "51821", "10.8.0.0/24", "25", "V", "I", "F"])

    def test_invalid_values_are_rejected(self):
        for changes in (
            {"tunnel_name": "MachineConfigs-SMB"},          # 18 chars: wg-quick refuses it
            {"tunnel_name": "bad name"},
            {"endpoint_host": "vpn.wg.emullen.net;rm"},
            {"endpoint_port": 0},
            {"endpoint_port": True},
            {"allowed_ips": ["10.8.0.1/24"]},               # host bits set
            {"allowed_ips": ["10.8.0.0"]},
            {"allowed_ips": []},
            {"keepalive_seconds": -1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                consumer_args("macos", "t", self.spec(**changes), {})


class PlanTests(unittest.TestCase):
    def test_mack_plan_orders_tunnel_switch_and_smb(self):
        plan = plan_for(mack_profile(), "macos")
        order = [node["id"] for node in plan["nodes"]]
        by_id = {node["id"]: node for node in plan["nodes"]}
        tunnel, switch = by_id["wireguard.talos-tunnel"], by_id["wireguard.endpoint-switch"]
        self.assertLess(order.index(tunnel["id"]), order.index(switch["id"]))
        self.assertLess(order.index(tunnel["id"]), order.index("wireguard.smb-path"))
        # The non-root SMB path check reads the switch daemon's snapshot.
        self.assertLess(order.index(switch["id"]), order.index("wireguard.smb-path"))
        self.assertIn(tunnel["id"], switch["depends_on"])
        self.assertEqual(tunnel["args"][:5],
                         ["TalosVPN", "vpn.wg.emullen.net", "51821", "10.8.0.0/24,10.13.0.0/24", "25"])
        self.assertEqual(switch["args"], ["TalosVPN", "vpn.wg.emullen.net", "51821", "192.168.8.10",
                                          "149.28.74.138", "10.8.0.10", "20", "12"])
        self.assertTrue(switch["interactive"])
        self.assertEqual(switch["elevation"], "sudo-per-operation")
        self.assertEqual(by_id["wireguard.smb-path"]["args"][0], "TalosVPN")
        self.assertEqual(by_id["smb.storage"]["args"][-1], "TalosVPN")
        self.assertIn("wireguard", switch["selected_via"])

    def test_profile_allowed_ips_reach_the_tunnel_arguments(self):
        profile = mack_profile()
        profile["configuration_settings"]["wireguard.talos-tunnel"] = {"allowed_ips": ["10.13.0.0/24"]}
        by_id = {node["id"]: node for node in plan_for(profile, "macos")["nodes"]}
        self.assertEqual(by_id["wireguard.talos-tunnel"]["args"][3], "10.13.0.0/24")

    def test_windows_plan_enrolls_the_tunnel_before_switching(self):
        profile = {"id": "win", "identity": {"operating_system": "windows"},
                   "configuration_groups": ["wireguard"]}
        by_id = {node["id"]: node for node in plan_for(profile, "windows")["nodes"]}
        switch = by_id["wireguard.endpoint-switch"]
        self.assertTrue(switch["supported"])
        self.assertEqual(switch["elevation"], "uac-per-operation")
        self.assertEqual(switch["depends_on"], ["package.wireguard", "wireguard.talos-tunnel"])
        tunnel = by_id["wireguard.talos-tunnel"]
        self.assertTrue(tunnel["supported"] and tunnel["interactive"])
        self.assertEqual(tunnel["args"][0], "TalosVPN")

    def test_linux_reports_both_kinds_unsupported(self):
        profile = {"id": "lin", "identity": {"operating_system": "linux"},
                   "configuration_groups": ["wireguard"]}
        nodes = [node for node in plan_for(profile, "linux")["nodes"]
                 if node["id"] in {"wireguard.talos-tunnel", "wireguard.endpoint-switch"}]
        self.assertEqual({node["id"]: node["supported"] for node in nodes}, {
            "wireguard.talos-tunnel": False, "wireguard.endpoint-switch": False})

    def test_only_the_profiles_os_requirements_join_the_closure(self):
        # Windows' switch requires the WireGuard app, which Mack excludes.
        config_ids, *_ = resolve_machine_selections_with_sources(mack_profile())
        self.assertNotIn("package.wireguard", config_ids)

    def test_bundles_carry_the_scripts_and_no_secrets(self):
        profile = mack_profile()
        config_ids, configs, config_sources = (
            resolve_machine_selections_with_sources(profile))
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "payload"
            payload.mkdir()
            build.copy_bundle_sources(payload, "mack", FIXTURE_PROFILES / "mack.json", "macos",
                                      config_ids, configs, config_sources)
            for name in ("lib.sh", "tunnel-up.sh", "endpoint-switch.sh"):
                self.assertTrue((payload / "platforms/macos/wireguard" / name).is_file(), name)
            plan_text = (payload / "execution-plan.json").read_text(encoding="utf-8")
            self.assertNotIn("PrivateKey", plan_text)
            self.assertIn("wireguard_server", plan_text)  # a reference, never a value

    def test_windows_bundle_has_direct_notifier_without_script_host_launcher(self):
        profile_path = FIXTURE_PROFILES / "mini.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        ids, configs, sources = resolve_machine_selections_with_sources(profile)
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "payload"
            build.copy_bundle_sources(payload, "mini", profile_path, "windows", ids, configs, sources)
            folder = payload / "platforms/windows/wireguard"
            self.assertEqual({p.name for p in folder.iterdir()}, {
                "Install-WireGuardEndpointTask.ps1", "EndpointNotifierTask.ps1",
                "Set-WireGuardEndpoint.ps1", "Show-WireGuardEndpointStatus.ps1"})
            installer = (folder / "Install-WireGuardEndpointTask.ps1").read_text(encoding="utf-8")
            self.assertIn("New-ScheduledTaskAction @loginActionSettings", installer)
            self.assertIn("-LogonType Interactive -RunLevel Limited", installer)
            self.assertNotIn("wscript", installer.lower())
            self.assertNotIn(".js", installer.lower())


class FakeTools:
    """Fake macOS tools for the switch and consumer scripts."""

    SCRIPTS = {
        "wg": r'''#!/bin/bash
F="$FAKE"
case "$1" in
  show)
    [ -f "$F/iface" ] && [ "$2" = "$(cat "$F/iface")" ] || exit 1
    peer="$(head -n 1 "$F/peers")"
    case "${3:-}" in
      '') exit 0 ;;
      peers) cat "$F/peers" ;;
      endpoints) printf '%s\t%s\n' "$peer" "$(cat "$F/endpoint")" ;;
      latest-handshakes) printf '%s\t%s\n' "$peer" "$(cat "$F/handshake")" ;;
      transfer) printf '%s\t%s\t%s\n' "$peer" 100 200 ;;
      public-key) cat "$F/pubkey" 2>/dev/null || echo "CLIENTKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=" ;;
    esac ;;
  pubkey) cat >/dev/null; cat "$F/pubkey" 2>/dev/null || echo "CLIENTKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=" ;;
  set)
    echo "$6" >> "$F/sets"; echo "$6" > "$F/endpoint"
    if grep -qxF "$6" "$F/handshake_on" 2>/dev/null; then echo $(( $(date +%s) + 100 )) > "$F/handshake"; fi ;;
esac
''',
        "route": '#!/bin/bash\n[ -f "$FAKE/no_route" ] && exit 1\necho "   interface: ${FAKE_ROUTE_IF:-en0}"\n',
        "scutil": ('#!/bin/bash\nprintf "DNS configuration\\n\\nresolver #1\\n  nameserver[0] : 192.168.8.1\\n'
                   '  if_index : 6 (en0)\\n"\n'),
        "ipconfig": "#!/bin/bash\nexit 1\n",
        "dig": '#!/bin/bash\n[ -f "$FAKE/dns" ] && cat "$FAKE/dns" || exit 9\n',
        "ping": '#!/bin/bash\nhost="${@: -1}"\n[ -f "$FAKE/ping_$host" ]\n',
        "launchctl": ('#!/bin/bash\ncase "$1" in print) [ -f "$FAKE/loaded_${2#system/}" ] ;; '
                      '*) echo "$*" >> "$FAKE/launchctl" ;; esac\n'),
        # Git Bash ignores chmod on NTFS; report the mode a test chose.
        "stat": ('#!/bin/bash\npath="${@: -1}"\n[ -e "$path" ] || exit 1\n'
                 'printf "%s %s\\n" "$(id -un)" "$(cat "$path.testmode" 2>/dev/null || echo 644)"\n'),
    }

    def __init__(self, base: Path):
        self.base = base
        self.fake = base / "fake"
        self.fake.mkdir()
        self.bin = base / "bin"
        self.bin.mkdir()
        for name, body in self.SCRIPTS.items():
            path = self.bin / name
            path.write_text(body, encoding="utf-8", newline="\n")
            os.chmod(path, 0o755)
        self.root = base / "root"
        self.root.mkdir()
        self.home = base / "home"
        self.home.mkdir()

    def set(self, name: str, value: str = "") -> None:
        (self.fake / name).write_text(value + ("\n" if value else ""), encoding="utf-8", newline="\n")

    def read(self, name: str) -> str:
        path = self.fake / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def env(self, **extra) -> dict:
        if os.name == "nt":
            git = Path(_bash()).parents[2]
            path = os.pathsep.join([str(self.bin), str(git / "usr" / "bin"), str(git / "bin")])
        else:
            path = f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"
        switch_path = ":".join([posix(self.bin), "/usr/bin", "/bin"])
        return dict(os.environ, PATH=path, FAKE=posix(self.fake), HOME=posix(self.home),
                    MCFG_TEST_ROOT=posix(self.root), MCFG_SWITCH_PATH=switch_path,
                    MCFG_SWITCH_STABILIZE="0", MCFG_SWITCH_SLEEP="0", **extra)

    def run(self, script: Path, *args: str, **extra) -> subprocess.CompletedProcess:
        return subprocess.run([_bash(), posix(script), *args], env=self.env(**extra),
                              capture_output=True, text=True, timeout=120)


# Git Bash may spend a full second starting the fake wg and probe processes.
SWITCH_ARGS = ["TalosVPN", "vpn.wg.emullen.net", "51821", "192.168.8.10", "149.28.74.138",
               "10.8.0.10", "20", "4" if os.name == "nt" else "1"]


@unittest.skipUnless(_bash(), "bash is not available")
class EndpointSwitchLogicTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tools = FakeTools(Path(self.temp.name))
        run_dir = self.tools.root / "var/run/wireguard"
        run_dir.mkdir(parents=True)
        (run_dir / "TalosVPN.name").write_text("utun7\n", encoding="utf-8", newline="\n")
        self.state = self.tools.root / "Library/Application Support/MachineConfigs/wireguard/state"
        tools = self.tools
        tools.set("iface", "utun7")
        tools.set("peers", PEER)
        tools.set("handshake", "1000")
        tools.set("ping_192.168.8.10")
        tools.set("ping_10.8.0.10")

    def tearDown(self):
        self.temp.cleanup()

    def switch(self, *flags):
        return self.tools.run(MACOS / "wireguard" / "endpoint-switch.sh", *flags, *SWITCH_ARGS)

    def sets(self):
        return self.tools.read("sets").split()

    def test_lan_answer_switches_to_direct_and_records_it(self):
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "149.28.74.138:51821")
        self.tools.set("handshake_on", "192.168.8.10:51821")
        result = self.switch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sets(), ["192.168.8.10:51821"])
        switch = json.loads((self.state / "last-verified-switch.json").read_text(encoding="utf-8"))
        self.assertEqual((switch["endpoint"], switch["path"]), ("192.168.8.10:51821", "direct LAN"))
        status = (self.state / "last-status.json").read_text(encoding="utf-8")
        self.assertNotIn(PEER, status)  # public keys are redacted from status
        snapshot = json.loads((self.state / "peer-state.json").read_text(encoding="utf-8"))
        self.assertEqual(snapshot["interface"], "utun7")
        self.assertEqual(snapshot["public_key"], CLIENT_KEY)  # the public key only
        self.assertGreater(snapshot["latest_handshake"], 1000)
        self.assertTrue((self.tools.root / "Library/Logs/MachineConfigs/wireguard-endpoint-switch.log").is_file())

    def test_public_answer_with_matching_endpoint_changes_nothing(self):
        self.tools.set("dns", "203.0.113.7")
        self.tools.set("endpoint", "149.28.74.138:51821")
        result = self.switch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already matches", result.stdout)
        self.assertEqual(self.sets(), [])

    def test_lan_answer_without_lan_reachability_prefers_the_relay(self):
        (self.tools.fake / "ping_192.168.8.10").unlink()
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "192.168.8.10:51821")
        self.tools.set("handshake_on", "149.28.74.138:51821")
        result = self.switch()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("reachability hint failed", result.stdout)
        self.assertEqual(self.sets(), ["149.28.74.138:51821"])

    def test_dns_failure_makes_no_change(self):
        self.tools.set("endpoint", "149.28.74.138:51821")
        result = self.switch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no endpoint change made", result.stdout)
        self.assertEqual(self.sets(), [])

    def test_no_physical_route_refuses_tunnel_resolvers(self):
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "149.28.74.138:51821")
        result = self.tools.run(MACOS / "wireguard" / "endpoint-switch.sh", *SWITCH_ARGS, FAKE_ROUTE_IF="utun7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("tunnel-dependent resolver", result.stdout)
        self.assertEqual(self.sets(), [])

    def test_cooldown_suppresses_a_rapid_second_switch(self):
        self.state.mkdir(parents=True)
        (self.state / "last-switch").write_text(f"{int(time.time())}\n", encoding="utf-8")
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "149.28.74.138:51821")
        result = self.switch()
        self.assertEqual(result.returncode, 0)
        self.assertIn("cooldown is active", result.stdout)
        self.assertEqual(self.sets(), [])

    def test_failed_direct_verification_falls_back_to_the_relay(self):
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "203.0.113.9:51821")
        self.tools.set("handshake_on", "149.28.74.138:51821")
        (self.tools.fake / "ping_10.8.0.10").unlink()  # no probe/counter evidence either
        result = self.switch()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.sets(), ["192.168.8.10:51821", "149.28.74.138:51821"])
        switch = json.loads((self.state / "last-verified-switch.json").read_text(encoding="utf-8"))
        self.assertEqual(switch["path"], "relay")

    def test_all_candidates_failing_reports_an_error(self):
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "203.0.113.9:51821")
        (self.tools.fake / "ping_10.8.0.10").unlink()
        result = self.switch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("failed connectivity verification", result.stdout)

    def test_multiple_peers_are_refused(self):
        self.tools.set("peers", PEER + "\n" + "B" * 43 + "=")
        self.tools.set("dns", "192.168.8.10")
        result = self.switch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("exactly one is supported", result.stdout)

    def test_tunnel_not_running_exits_2(self):
        (self.tools.root / "var/run/wireguard/TalosVPN.name").unlink()
        result = self.switch()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.sets(), [])

    def test_diagnostic_reports_and_writes_nothing(self):
        self.tools.set("dns", "192.168.8.10")
        self.tools.set("endpoint", "149.28.74.138:51821")
        result = self.switch("--diagnostic")
        self.assertEqual(result.returncode, 0)
        self.assertIn("would set the peer endpoint to 192.168.8.10:51821", result.stdout)
        self.assertEqual(self.sets(), [])
        self.assertFalse((self.tools.root / "Library").exists())


TUNNEL_ARGS = ["config.t", "TalosVPN", "vpn.wg.emullen.net", "51821", "10.8.0.0/24,10.13.0.0/24", "25",
               "V", "I", "F"]
CLIENT_KEY = "CLIENTKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
OTHER_KEY = "OTHERKEYBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB="
SIDECAR = ('{"managed_by":"machineconfigs","tunnel":"TalosVPN","endpoint":"vpn.wg.emullen.net:51821",'
           '"allowed_ips":"10.8.0.0/24,10.13.0.0/24","keepalive":25}')


@unittest.skipUnless(_bash(), "bash is not available")
class MacOSConsumerVerifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tools = FakeTools(Path(self.temp.name))
        self.etc = self.tools.root / "etc/wireguard"
        self.support = self.tools.root / "Library/Application Support/MachineConfigs/wireguard"
        self.daemons = self.tools.root / "Library/LaunchDaemons"

    def tearDown(self):
        self.temp.cleanup()

    def render(self, function: str, *args: str) -> str:
        script = f'. "{posix(MACOS / "wireguard" / "lib.sh")}"; {function} "$@"'
        result = subprocess.run([_bash(), "-c", script, "render", *args], env=self.tools.env(),
                                capture_output=True, text=True, check=True)
        return result.stdout

    def tunnel(self, mode="verify"):
        return self.tools.run(MACOS / "consumers" / "wireguard-client-tunnel.sh", mode, *TUNNEL_ARGS)

    def install_managed_tunnel(self, sidecar=SIDECAR):
        self.etc.mkdir(parents=True)
        (self.etc / "TalosVPN.conf").write_text("[Interface]\n", encoding="utf-8")
        (self.etc / "TalosVPN.conf.testmode").write_text("600", encoding="utf-8")
        (self.etc / "TalosVPN.mcfg.json").write_text(sidecar + "\n", encoding="utf-8")
        (self.etc / "TalosVPN.client-key").write_text(CLIENT_KEY + "\n", encoding="utf-8")
        self.support.mkdir(parents=True)
        shutil.copyfile(MACOS / "wireguard" / "tunnel-up.sh", self.support / "tunnel-up.sh")
        self.daemons.mkdir(parents=True, exist_ok=True)
        (self.daemons / "com.machineconfigs.wireguard.TalosVPN.plist").write_text(
            self.render("wg_render_tunnel_plist", "TalosVPN"), encoding="utf-8", newline="\n")
        self.tools.set("loaded_com.machineconfigs.wireguard.TalosVPN")

    def test_migration_apply_then_verify_converges_with_readable_parents(self):
        # Regression: apply runs with umask 077, so `install -d` left the
        # missing parent .../MachineConfigs root-only and the non-root verify
        # reported the boot LaunchDaemon as not installed.
        self.fake_apply_tools()
        self.daemons.mkdir(parents=True)
        legacy = self.tools.home / ".config/wireguard"
        legacy.mkdir(parents=True)
        (legacy / "MachineConfigs-SMB.conf").write_text(
            "[Interface]\nPrivateKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=\nAddress = 10.8.0.22/32\n",
            encoding="utf-8", newline="\n")
        applied = self.apply_with_answers(b"y\ny\n")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        support_root = posix(self.tools.root / "Library/Application Support/MachineConfigs")
        self.assertIn(f"-d -m 755 {support_root}", self.tools.read("install").splitlines())
        self.assertEqual((self.etc / "TalosVPN.client-key").read_text(encoding="utf-8").strip(), CLIENT_KEY)
        self.assertIn(f"Recorded the TalosVPN client public key {CLIENT_KEY}".encode(), applied.stdout)
        self.tools.set("loaded_com.machineconfigs.wireguard.TalosVPN")
        verified = self.tools.run(MACOS / "consumers" / "wireguard-client-tunnel.sh", "verify", *TUNNEL_ARGS,
                                  FAKE_ROUTE_IF="utun4")
        self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_apply_refuses_when_the_configuration_key_differs_from_the_record(self):
        self.fake_apply_tools()
        self.install_managed_tunnel()
        (self.etc / "TalosVPN.conf").write_text(
            "[Interface]\nPrivateKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=\n", encoding="utf-8", newline="\n")
        (self.etc / "TalosVPN.client-key").write_text(OTHER_KEY + "\n", encoding="utf-8")
        (self.tools.fake / "loaded_com.machineconfigs.wireguard.TalosVPN").unlink()  # something to apply
        result = self.apply_with_answers(b"")
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn(f"{OTHER_KEY} was recorded at install".encode(), result.stderr)
        self.assertEqual(self.tools.read("launchctl"), "")  # nothing was (re)loaded

    def apply_with_answers(self, answers: bytes) -> subprocess.CompletedProcess:
        script = posix(MACOS / "consumers" / "wireguard-client-tunnel.sh")
        return subprocess.run([_bash(), script, "apply", *TUNNEL_ARGS], env=self.tools.env(FAKE_ROUTE_IF="utun4"),
                              input=answers, capture_output=True, timeout=120)

    def fake_apply_tools(self):
        scripts = {
            "op": '#!/bin/bash\necho "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="\n',
            "wg-quick": '#!/bin/bash\necho "$*" >> "$FAKE/wgquick"\n',
            "install": '#!/bin/bash\necho "$*" >> "$FAKE/install"\nexec /usr/bin/install "$@"\n',
            "stat": ('#!/bin/bash\npath="${@: -1}"\n[ -e "$path" ] || exit 1\n'
                     'case "$path" in *.conf) m=600 ;; *) m=644 ;; esac\nprintf "%s %s\\n" "$(id -un)" "$m"\n'),
        }
        for name, body in scripts.items():
            (self.tools.bin / name).write_text(body, encoding="utf-8", newline="\n")
            os.chmod(self.tools.bin / name, 0o755)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions as a non-root user")
    def test_root_only_support_folder_is_reported_not_called_missing(self):
        self.install_managed_tunnel()
        support_root = self.tools.root / "Library/Application Support/MachineConfigs"
        os.chmod(support_root, 0o000)  # the test user owns it, so remove its own access
        try:
            result = self.tunnel()
        finally:
            os.chmod(support_root, 0o755)
        self.assertEqual(result.returncode, 4)
        self.assertIn("is not readable by", result.stderr)

    def snapshot(self, key, tunnel="TalosVPN"):
        state = self.support / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "peer-state.json").write_text(json.dumps(
            {"written_at": 1, "tunnel": tunnel, "interface": "utun4", "public_key": key}, separators=(",", ":")),
            encoding="utf-8")

    def test_client_key_matching_the_record_verifies(self):
        self.install_managed_tunnel()
        self.snapshot(CLIENT_KEY)
        result = self.tunnel()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matches the one recorded at install", result.stdout)

    def test_changed_client_key_is_drift_in_verify_and_apply(self):
        self.install_managed_tunnel()
        self.snapshot(OTHER_KEY)
        for mode in ("verify", "apply"):
            with self.subTest(mode=mode):
                result = self.tunnel(mode)
                self.assertEqual(result.returncode, 5, result.stderr)
                self.assertIn(f"{CLIENT_KEY} was recorded at install", result.stderr)
                self.assertIn(OTHER_KEY, result.stderr)
        # A snapshot of another tunnel is ignored.
        self.snapshot(OTHER_KEY, tunnel="Other")
        self.assertEqual(self.tunnel().returncode, 0)

    def test_missing_key_record_is_missing(self):
        self.install_managed_tunnel()
        (self.etc / "TalosVPN.client-key").unlink()
        result = self.tunnel()
        self.assertEqual(result.returncode, 4)
        self.assertIn("client public key is not recorded yet", result.stderr)

    def test_missing_configuration_with_a_key_record_refuses_re_enrollment(self):
        self.etc.mkdir(parents=True)
        (self.etc / "TalosVPN.client-key").write_text(CLIENT_KEY + "\n", encoding="utf-8")
        for mode in ("verify", "apply"):
            with self.subTest(mode=mode):
                result = self.tunnel(mode)
                self.assertEqual(result.returncode, 5)
                self.assertIn("a new enrollment would change the key", result.stderr)

    def test_fresh_machine_needs_enrollment(self):
        result = self.tunnel()
        self.assertEqual(result.returncode, 4)
        self.assertIn("enrollment walkthrough", result.stderr)

    def test_legacy_configuration_is_offered_for_migration(self):
        legacy = self.tools.home / ".config/wireguard"
        legacy.mkdir(parents=True)
        (legacy / "MachineConfigs-SMB.conf").write_text("[Interface]\n", encoding="utf-8")
        result = self.tunnel()
        self.assertEqual(result.returncode, 4)
        self.assertIn("offers to migrate", result.stderr)

    def test_managed_and_loaded_tunnel_verifies(self):
        self.install_managed_tunnel()
        result = self.tunnel()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("private key not read", result.stdout)

    def test_changed_catalog_settings_are_missing_not_drift(self):
        self.install_managed_tunnel(SIDECAR.replace("10.8.0.0/24,10.13.0.0/24", "10.13.0.0/24"))
        result = self.tunnel()
        self.assertEqual(result.returncode, 4)
        self.assertIn("apply updates the peer settings", result.stderr)

    def test_unloaded_daemon_is_missing(self):
        self.install_managed_tunnel()
        (self.tools.fake / "loaded_com.machineconfigs.wireguard.TalosVPN").unlink()
        result = self.tunnel()
        self.assertEqual(result.returncode, 4)
        self.assertIn("not loaded", result.stderr)

    def test_unmanaged_or_loose_configuration_is_drift(self):
        self.install_managed_tunnel()
        (self.etc / "TalosVPN.mcfg.json").unlink()
        self.assertEqual(self.tunnel().returncode, 5)
        (self.etc / "TalosVPN.mcfg.json").write_text(SIDECAR + "\n", encoding="utf-8")
        (self.etc / "TalosVPN.conf.testmode").write_text("644", encoding="utf-8")
        result = self.tunnel()
        self.assertEqual(result.returncode, 5)
        self.assertIn("mode 0600", result.stderr)

    def test_foreign_daemon_plist_is_drift(self):
        self.install_managed_tunnel()
        (self.daemons / "com.machineconfigs.wireguard.TalosVPN.plist").write_text("<plist/>", encoding="utf-8")
        self.assertEqual(self.tunnel().returncode, 5)

    def switch_consumer(self, mode="verify", args=SWITCH_ARGS):
        return self.tools.run(MACOS / "consumers" / "wireguard-endpoint-switch.sh", mode, "c", *args)

    def install_switch(self, args=SWITCH_ARGS):
        self.support.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(MACOS / "wireguard" / "endpoint-switch.sh", self.support / "endpoint-switch.sh")
        self.daemons.mkdir(parents=True, exist_ok=True)
        (self.daemons / "com.machineconfigs.wireguard-endpoint-switch.plist").write_text(
            self.render("wg_render_switch_plist", *args), encoding="utf-8", newline="\n")
        self.tools.set("loaded_com.machineconfigs.wireguard-endpoint-switch")

    def test_switch_daemon_states(self):
        result = self.switch_consumer()
        self.assertEqual(result.returncode, 4)
        self.assertIn("not installed", result.stderr)

        self.install_switch()
        state = self.support / "state"
        state.mkdir()
        (state / "last-status.json").write_text(
            '{"timestamp":"t","epoch":%d,"level":"INFO","message":"Endpoint already matches"}\n' % int(time.time()),
            encoding="utf-8")
        result = self.switch_consumer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Endpoint already matches", result.stdout)

        changed = SWITCH_ARGS[:3] + ["192.168.8.11"] + SWITCH_ARGS[4:]
        result = self.switch_consumer(args=changed)
        self.assertEqual(result.returncode, 4)
        self.assertIn("out of date", result.stderr)

        (self.daemons / "com.machineconfigs.wireguard-endpoint-switch.plist").write_text("<plist/>", encoding="utf-8")
        self.assertEqual(self.switch_consumer().returncode, 5)

    def test_rendered_plists_are_deterministic_and_carry_the_settings(self):
        plist = self.render("wg_render_switch_plist", *SWITCH_ARGS)
        self.assertEqual(plist, self.render("wg_render_switch_plist", *SWITCH_ARGS))
        self.assertIn("<string>192.168.8.10</string>", plist)
        self.assertIn("/Library/Preferences/SystemConfiguration", plist)
        self.assertIn("Managed by MachineConfigs", plist)
        tunnel = self.render("wg_render_tunnel_plist", "TalosVPN")
        self.assertIn("<key>SuccessfulExit</key>", tunnel)
        self.assertIn("/opt/homebrew/bin", tunnel)


@unittest.skipUnless(_bash(), "bash is not available")
class SmbReadinessSnapshotTests(unittest.TestCase):
    """Non-root readiness falls back to the root daemon's peer-state snapshot."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tools = FakeTools(Path(self.temp.name))
        self.state = self.tools.root / "Library/Application Support/MachineConfigs/wireguard/state"
        self.state.mkdir(parents=True)
        nc = self.tools.bin / "nc"
        nc.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8", newline="\n")
        os.chmod(nc, 0o755)

    def tearDown(self):
        self.temp.cleanup()

    def readiness(self):
        return self.tools.run(MACOS / "consumers" / "wireguard-smb-readiness.sh",
                              "TalosVPN", "10.13.0.10", "445", "180", FAKE_ROUTE_IF="utun7")

    def snapshot(self, written_age, handshake_age, interface="utun7"):
        now = int(time.time())
        (self.state / "peer-state.json").write_text(json.dumps({
            "written_at": now - written_age, "tunnel": "TalosVPN", "interface": interface,
            "endpoint": "192.168.8.10:51821", "latest_handshake": now - handshake_age,
        }, separators=(",", ":")) + "\n", encoding="utf-8")

    def test_fresh_snapshot_passes(self):
        self.snapshot(10, 40)
        result = self.readiness()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("endpoint-switch snapshot", result.stdout)

    def test_stale_or_mismatched_snapshot_fails(self):
        for written_age, handshake_age, interface, expected in (
            (400, 410, "utun7", "old"),
            (10, 400, "utun7", "no peer handshake"),
            (10, 40, "utun3", "not the route interface"),
        ):
            with self.subTest(expected=expected):
                self.snapshot(written_age, handshake_age, interface)
                result = self.readiness()
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr)


class WindowsWiringTests(unittest.TestCase):
    def test_adapter_passes_catalog_values_as_named_parameters(self):
        sys.path.insert(0, str(ROOT / "platforms" / "shared"))
        sys.path.insert(0, str(ROOT / "platforms" / "windows"))
        try:
            import adapter as windows_adapter  # noqa: E402
        finally:
            sys.path.pop(0)
        node = {"kind": "wireguard-endpoint-switch", "name": "wireguard.endpoint-switch",
                "args": ["TalosVPN", "vpn.wg.emullen.net", "51821", "192.168.8.10", "149.28.74.138",
                         "10.8.0.10", "20", "12"]}
        argv = windows_adapter.WindowsAdapter(ROOT)._argv("verify", node)
        self.assertTrue(argv[4].endswith("wireguard-endpoint-switch.ps1"))
        pairs = dict(zip(argv[7::2], argv[8::2]))
        self.assertEqual(pairs["-LocalEndpoint"], "192.168.8.10")
        self.assertEqual(pairs["-VerificationSeconds"], "12")
        sys.modules.pop("adapter", None)

    def test_installer_and_verify_build_the_same_task_arguments(self):
        installer = (ROOT / "platforms/windows/wireguard/Install-WireGuardEndpointTask.ps1").read_text(encoding="utf-8")
        consumer = (ROOT / "platforms/windows/consumers/wireguard-endpoint-switch.ps1").read_text(encoding="utf-8")
        template = ("'-Port {3} -LocalEndpoint \"{4}\" -RemoteEndpoint \"{5}\" -ProbeAddress \"{6}\" "
                    "-SwitchCooldownSeconds {7} -VerificationSeconds {8}')")
        self.assertIn(template, installer)
        self.assertIn(template, consumer)

    def test_users_can_read_the_switch_task(self):
        # Otherwise an unelevated verify reports an installed task as missing.
        installer = (ROOT / "platforms/windows/wireguard/Install-WireGuardEndpointTask.ps1").read_text(encoding="utf-8")
        self.assertIn("SetSecurityDescriptor('D:P(A;;FA;;;BA)(A;;FA;;;SY)(A;;FR;;;AU)', 0)", installer)
        self.assertLess(installer.index("Register-ScheduledTask -TaskName $TaskName -Xml"),
                        installer.index("SetSecurityDescriptor"))

    def test_vendored_switcher_matches_its_origin_when_available(self):
        origin = Path(r"Z:\Prog\Scripts\WindowsConfig\WireGuard")
        if not origin.is_dir():
            self.skipTest("origin share is not mounted")
        for name in ("Set-WireGuardEndpoint.ps1", "Show-WireGuardEndpointStatus.ps1"):
            self.assertEqual((ROOT / "platforms/windows/wireguard" / name).read_bytes(),
                             (origin / name).read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
