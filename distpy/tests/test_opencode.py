"""OpenCode consumer tests with a real disposable extfd deployment."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from extfd_fixture import ROOT, isolated, r
from runner import agentconfigs, engine, opencode, plan, providers
from runner.adapter import Adapter
from runner.model import BLOCKED, CONVERGED, DRIFT, FAILED, MISSING, PLANNED, UNSUPPORTED

sys.path.insert(0, str(ROOT / "distpy"))
import build


ENABLE = "opencode.agentconfigs"
UNINSTALL = "opencode.uninstall-agentconfigs"
DEST = "~/Documents/AgentConfigs"


def selection(profile):
    return build.build_execution_plan(profile["id"], profile["identity"]["operating_system"],
                                      *build.resolve_machine_selections_with_sources(profile))["nodes"]


class PlanTests(unittest.TestCase):
    def test_pilot_closure_overrides_and_optional_uninstall(self):
        profile = json.loads((ROOT / "profiles/laptop.json").read_bytes())
        custom = "~/Documents/Local Tools/AgentConfigs"
        profile["configuration_settings"]["agents.configs"] = {"destination": custom}
        nodes = plan.closure(selection(profile), [ENABLE])
        self.assertEqual(nodes[-1]["id"], ENABLE)
        self.assertEqual(nodes[-1]["args"], [custom])
        self.assertEqual(set(nodes[-1]["probe_requires"]), {"agents.configs", "package.opencode-cli"})
        self.assertIn("windows.clear-apps", {n["id"] for n in nodes})
        self.assertNotIn("package.opencode", {n["id"] for n in nodes})
        self.assertTrue(all(row.status == PLANNED for row in engine.plan_only(nodes)))
        self.assertIn(custom, engine.plan_only(nodes)[-1].detail)
        self.assertNotIn(UNINSTALL, {n["id"] for n in nodes})
        profile["configuration_includes"].append(UNINSTALL)
        with self.assertRaisesRegex(ValueError, "either opencode.agentconfigs"):
            selection(profile)
        profile["configuration_includes"].remove(ENABLE)
        uninstall, = plan.closure(selection(profile), [UNINSTALL])
        self.assertEqual(uninstall["args"], [])
        self.assertEqual(uninstall["depends_on"], [])
        preview, = engine.plan_only([uninstall])
        self.assertIn("Uninstall the OpenCode integration only", preview.detail)
        self.assertIn("keep OpenCode and AgentConfigs installed", preview.detail)

    def test_opt_in_and_dependency_exclusion(self):
        for name in ("golth", "talos", "winvm", "mack"):
            profile = json.loads((ROOT / f"profiles/{name}.json").read_bytes())
            self.assertNotIn(ENABLE, {n["id"] for n in selection(profile)})
        profile["configuration_includes"].append(ENABLE)
        self.assertEqual(plan.closure(selection(profile), [ENABLE])[-1]["args"], [DEST])
        profile["configuration_excludes"].append("package.opencode-cli")
        with self.assertRaisesRegex(ValueError, "explicitly excluded"):
            selection(profile)


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "XDG_CONFIG_HOME/opencode"
        self.target = self.folder / "opencode.jsonc"
        self.primary = self.folder / "opencode.json"
        self.local = self.root / "Documents/AgentConfigs"
        self.adapter = Adapter(self.root)
        self.adapter.platform = "windows" if os.name == "nt" else "linux"
        self.node = dict(id=ENABLE, kind="opencode-agentconfigs", args=[DEST],
                         depends_on=["agents.configs", "package.opencode-cli"],
                         probe_requires=["agents.configs", "package.opencode-cli"])
        self.uninstall = dict(id=UNINSTALL, kind="opencode-agentconfigs", args=[])
        context = isolated(self.root)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        os.environ["XDG_CONFIG_HOME"] = str(self.folder.parent)
        folders = patch.object(agentconfigs, "windows_folders", return_value=(self.root, [self.root / "Documents"]))
        folders.start()
        self.addCleanup(folders.stop)
        self.source = self.root / "seed"
        (self.source / "skills/mcfg-fixture").mkdir(parents=True)
        (self.source / "AGENTS.md").write_text("TEST-GLOBAL {env:USERPROFILE} @sibling.md")
        (self.source / "sibling.md").write_text("TEST-SIBLING")
        (self.source / "skills/mcfg-fixture/SKILL.md").write_text(
            "---\nname: mcfg-fixture\ndescription: TEST-SKILL\n---\nTEST-BODY")
        self.deployment = dict(id="agents.configs", kind="external-directory", destination=DEST,
                               args=["seed"], depends_on=["windows.clear-apps"], probe_requires=["windows.clear-apps"],
                               runtime_source=str(self.source), exclude=[])
        result = self.adapter.apply(self.deployment)
        self.assertEqual(result.status, CONVERGED, result.detail)

    def apply(self, node=None):
        result = self.adapter.apply(node or self.node)
        self.assertEqual(result.status, CONVERGED, result.detail)


class ConsumerTests(Fixture):
    def setUp(self):
        super().setUp()
        version = patch.object(opencode.process, "capture", return_value=(0, "opencode v2.6.7\n", ""))
        self.version = version.start()
        self.addCleanup(version.stop)

    def test_create_probe_idempotence_updates_and_uninstall_without_client(self):
        self.assertEqual(self.adapter.probe(self.node).status, MISSING)
        self.assertFalse(self.folder.exists())
        self.apply()
        first = self.target.read_bytes()
        stamp = self.target.stat().st_mtime_ns
        for path in (DEST + "/AGENTS.md", DEST + "/skills"):
            self.assertEqual(first.count(path.encode()), 1)
        self.assertNotIn(b"TEST-GLOBAL", first)
        self.assertNotIn(str(self.source).encode(), first)
        (self.source / "AGENTS.md").write_text("updated")
        self.apply(self.deployment)
        self.assertEqual((self.local / "AGENTS.md").read_text(), "updated")
        self.apply()
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)
        self.assertEqual(self.adapter.probe(self.node).status, CONVERGED)
        (self.local / "AGENTS.md").unlink()
        self.version.side_effect = AssertionError("uninstall must be independent")
        self.assertEqual(self.adapter.probe(self.uninstall).status, MISSING)
        self.apply(self.uninstall)
        self.assertFalse(self.target.exists())
        self.apply(self.uninstall)

    def test_json_companion_and_normalized_user_sources(self):
        self.folder.mkdir(parents=True)
        original = json.dumps(dict(model="custom", providers={"example": {"token": "PRIVATE"}},
                                   instructions=["https://example.com/a", str(self.local / "AGENTS.md")],
                                   skills=["./tools"])).encode()
        self.primary.write_bytes(original)
        self.apply()
        self.assertNotIn("instructions", self.target.read_text())
        self.assertNotIn("PRIVATE", self.target.read_text())
        self.primary.write_text(json.dumps(dict(instructions=["{env:HOME}/Documents/./AgentConfigs/AGENTS.md"],
                                                skills=[DEST + "/other/../skills/"])))
        revised = self.primary.read_bytes()
        self.apply()
        self.assertFalse(self.target.exists())
        self.apply(self.uninstall)
        self.assertEqual(self.primary.read_bytes(), revised)
        self.primary.write_bytes(original)
        self.apply()
        self.assertEqual(self.primary.read_bytes(), original)

    def test_surgical_jsonc_with_comments_secrets_and_nested_names(self):
        self.folder.mkdir(parents=True)
        config = '''{
  // user preferences
  "providers": {"foo": {"skills": {}, "token": "PRIVATE", "url":"https://host/\\\"x"}},
  "mcp": {"servers": {}}, "plugins": [], "permissions": [],
  "instructions": [ /* begin */ "mine.md", "//literal", // end
  ],
  "skills": ["./my skills" /* keep */],
}'''.replace("\n", "\r\n")
        self.target.write_bytes(config.encode())
        self.assertEqual(self.adapter.probe(self.node).status, MISSING)
        self.assertEqual(self.target.read_bytes(), config.encode())
        self.apply()
        text = self.target.read_bytes().decode()
        self.assertIn(DEST + "/skills", text)
        self.assertIn(DEST + "/AGENTS.md", text)
        self.assertIn(config.split('"instructions"')[0], text)
        self.assertEqual(text.count("\r\n"), config.count("\r\n"))
        self.apply()
        self.assertEqual(self.target.read_bytes().decode(), text)
        self.target.write_bytes(text.replace("mine.md", "changed.md").encode())
        self.apply(self.uninstall)
        restored = self.target.read_bytes().decode()
        self.assertNotIn("MachineConfigs", restored)
        self.assertNotIn(DEST, restored)
        self.assertEqual(restored.replace(" ", ""), config.replace("mine.md", "changed.md").replace(" ", ""))

    def test_user_edits_to_companion_survive_uninstall(self):
        self.apply()
        self.target.write_text(self.target.read_text().replace("{", '{\n  "model": "mine",', 1)
                               .replace("],", "] /* preserve comment */,")
                               .replace('"skills": [', '"skills": ["user", '))
        self.apply(self.uninstall)
        after = self.target.read_text()
        self.assertIn('"model": "mine"', after)
        self.assertIn('"user"', after)
        self.assertIn("/* preserve comment */", after)
        self.assertNotIn(DEST, after)
        self.assertNotIn("instructions", after)
        self.assertNotIn("MachineConfigs", after)
        self.assertEqual(self.adapter.probe(self.uninstall).status, CONVERGED)

    def test_relocation_and_unmarked_duplicates(self):
        self.folder.mkdir(parents=True)
        old = "~/Documents/Original/AgentConfigs"
        self.target.write_text('{"instructions": ["a", ' + opencode.literal("instructions", old + "/AGENTS.md")
                               + '], "skills": ["./user"]}')
        self.apply()
        self.assertNotIn(old, self.target.read_text())
        self.assertIn(DEST, self.target.read_text())
        self.apply(self.uninstall)
        self.assertIn('"./user"', self.target.read_text())
        self.assertNotIn(DEST, self.target.read_text())
        self.target.write_text(json.dumps({"skills": [DEST + "/skills", DEST + "/./skills/"]}))
        before = self.target.read_bytes()
        self.assertEqual(self.adapter.apply(self.node).status, DRIFT)
        self.apply(self.uninstall)
        self.assertEqual(before, self.target.read_bytes())

    def test_no_registration_or_missing_entry_point(self):
        with patch.object(r.storage, "roots", return_value=(self.root / "not-installed", self.root / "absent")):
            self.assertEqual(self.adapter.apply(self.node).status, FAILED)
        (self.local / "AGENTS.md").unlink()
        self.assertEqual(self.adapter.apply(self.node).status, FAILED)
        self.assertFalse(self.folder.exists())

    def test_missing_array_drift_and_edited_marker(self):
        self.folder.mkdir(parents=True)
        self.target.write_text('{"skills":[], "model":"custom"}')
        self.apply()
        text = self.target.read_text()
        self.target.write_text(text.replace(opencode.literal("skills", DEST + "/skills"), ""))
        self.assertEqual(self.adapter.probe(self.node).status, MISSING)
        self.apply()
        changed = self.target.read_text().replace(DEST + "/skills", "private")
        self.target.write_text(changed)
        for node in (self.node, self.uninstall):
            self.assertEqual(self.adapter.apply(node).status, DRIFT)
            self.assertEqual(self.target.read_text(), changed)

    def test_malformed_ambiguous_and_redacted(self):
        self.folder.mkdir(parents=True)
        for bad in ("", "{", "[1]", "{,}", '{"model":NaN}', '{"skills":[,]}', '{"skills":{}}',
                    '{"instructions":[123]}', '{"instructions":[],"instructions":[]}',
                    '{"providers":{"apiKey":"PRIVATE"} /*oops', '{"skills":["PRIVATE",,]}'):
            for path in (self.primary, self.target):
                path.write_text(bad)
                for node in (self.node, self.uninstall):
                    result = self.adapter.apply(node)
                    self.assertEqual(result.status, FAILED)
                    self.assertNotIn("PRIVATE", repr(result))
                self.assertEqual(path.read_text(), bad)
                path.unlink()
        self.assertFalse(self.target.exists())

    def test_safety_gates_and_blocked_probe(self):
        passed, detail = providers.run_verification({"command": "opencode --version"},
                                                    capture=lambda *a, **kw: (1, "PRIVATE", "PRIVATE"))
        self.assertFalse(passed)
        self.assertNotIn("PRIVATE", detail)
        self.version.return_value = 0, "opencode v1.9.0", "PRIVATE"
        self.assertEqual(self.adapter.apply(self.node).status, UNSUPPORTED)
        self.version.return_value = 0, "opencode v2.6.7", ""
        (self.local / "skills").rename(self.local / "old")
        self.assertEqual(self.adapter.apply(self.node).status, FAILED)
        self.assertEqual(self.adapter.probe(dict(self.node, args=["~/Documents/Other/AgentConfigs"])).status, FAILED)
        self.version.reset_mock()
        self.assertEqual(engine.audit([self.node], self.adapter)[0].status, BLOCKED)
        self.assertEqual(engine.apply([self.node], self.adapter)[0].status, BLOCKED)
        self.version.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_concurrent_edit_refused(self):
        self.folder.mkdir(parents=True)
        self.target.write_text("{}")
        atomic = r.fs.atomic

        def race(*args):
            self.target.write_text('{"model":"a"}')
            atomic(*args)

        with patch.object(r.fs, "atomic", side_effect=race):
            self.assertEqual(self.adapter.apply(self.node).status, DRIFT)
        self.assertEqual(self.target.read_text(), '{"model":"a"}')

    def test_platform_paths_defaults_and_windows_case(self):
        del os.environ["XDG_CONFIG_HOME"]
        target = self.root / ".config/opencode/opencode.jsonc"
        for platform in ("windows", "linux", "macos"):
            self.adapter.platform = platform
            self.apply()
            self.assertIn(DEST + "/skills", target.read_text())
            self.apply(self.uninstall)
        self.assertEqual(opencode.normalized(r"C:\USER\a\..\B\\", "windows"),
                         opencode.normalized("c:/user/b", "windows"))
        self.assertNotEqual(opencode.normalized("/a", "linux"), opencode.normalized("/A", "linux"))


@unittest.skipUnless(os.environ.get("MCFG_TEST_OPENCODE") == "1", "opt in to a real standalone CLI")
class ClientTests(Fixture):
    def test_standalone_discovery(self):
        """Ask the real client to load one synthetic skill. No external model or API key."""
        executable = shutil.which("opencode")
        self.assertIsNotNone(executable)
        repo = self.root / "project"
        repo.mkdir()
        (repo / "AGENTS.md").write_text("TEST-REPOSITORY")
        (repo / "extra.md").write_text("TEST-RELATIVE")
        (repo / "more").mkdir()
        (repo / "more/original.md").write_text("---\ndescription: TEST-ORIGINAL\n---\n")
        (self.root / "user.md").write_text("TEST-USER")
        self.folder.mkdir(parents=True)
        (self.folder / "AGENTS.md").write_text("TEST-AMBIENT")
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE"}}
        env.update({k: str(self.root) for k in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR")})
        env.update({k: str(self.root / k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                                                   "XDG_CACHE_HOME", "LOCALAPPDATA", "APPDATA")})
        env.update(OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1")
        observed = set()

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if "TEST-REPOSITORY" in request:
                    for token in ("TEST-REPOSITORY", "TEST-AMBIENT", "TEST-USER", "TEST-RELATIVE",
                                  "TEST-GLOBAL {env:USERPROFILE} @sibling.md", "TEST-SIBLING",
                                  "TEST-ORIGINAL", "TEST-SKILL", "<id>mcfg-fixture</id>", "TEST-BODY"):
                        if token in request:
                            observed.add(token)
                    if "Instructions from: " + json.dumps(str(self_root / "AGENTS.md"))[1:-1] in request:
                        observed.add("absolute source")
                delta, finish = {"content": "OK"}, "stop"
                if "TEST-REPOSITORY" in request and "requested" not in observed:
                    observed.add("requested")
                    delta = {"tool_calls": [dict(index=0, id="call_fixture", type="function",
                                                 function=dict(name="skill", arguments='{"id":"mcfg-fixture"}'))]}
                    finish = "tool_calls"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for part, end in [(delta, None), ({}, finish)]:
                    data = dict(id="fixture", model="dummy", object="chat.completion.chunk", created=1,
                                choices=[dict(index=0, delta=part, finish_reason=end)])
                    self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")

        self_root = self.local
        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        provider = dict(package="@opencode/ai/providers/openai-compatible",
                        settings=dict(baseURL=f"http://127.0.0.1:{server.server_port}/v1", apiKey="synthetic"),
                        models=dict(dummy=dict(name="Fixture")))
        self.primary.write_text(json.dumps(dict(update="disable", providers=dict(fixture=provider),
                                                instructions=["{env:HOME}/user.md", "extra.md"], skills=["./more"])))
        self.apply()
        child = subprocess.run([executable, "run", "--standalone", "--model", "fixture/dummy", "Test"],
                               cwd=repo, env=env, timeout=60, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(observed, {"TEST-REPOSITORY", "TEST-AMBIENT", "TEST-USER", "TEST-RELATIVE",
                                    "TEST-GLOBAL {env:USERPROFILE} @sibling.md", "absolute source",
                                    "TEST-ORIGINAL", "TEST-SKILL", "<id>mcfg-fixture</id>", "requested", "TEST-BODY"})
