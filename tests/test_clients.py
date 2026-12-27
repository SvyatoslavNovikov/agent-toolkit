"""Client protocols work without accounts. Optional cross-repo suite uses GIT_DOCS_TOOLKIT."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import atk
from adapters.claude import protocol as claude
from adapters.cursor import protocol as cursor
from adapters.codex import protocol as codex
from clients import Client, cursor_open
from core.config.guards import validate
from core.guards.decision import evaluate


class ProtocolTests(unittest.TestCase):
    def test_decisions(self):
        for action in ("ask", "deny"):
            self.assertEqual(claude.permission(action, "reason")["hookSpecificOutput"]["permissionDecision"], action)
            self.assertEqual(cursor.permission(action, "reason")["permission"], action)
            self.assertEqual(codex.permission(action, "reason")["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(claude.permission("allow", ""), {})
        self.assertEqual(codex.permission("allow", ""), {})
        self.assertEqual(cursor.permission("allow", ""), {"permission": "allow"})

    def test_cursor_models(self):
        for agent, model, expected in [("generalPurpose", "grok-4.7-medium", "allow"),
                                       ("general-purpose", "composer-2", "allow"),
                                       ("generalPurpose", "sonnet", "deny"),
                                       ("generalPurpose", "", "deny"), ("req-writer", "sonnet", "allow")]:
            result = cursor.subagent({"subagent_type": agent, "subagent_model": model})
            self.assertEqual(result["permission"], expected)

    def test_reminder_once(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "markers"
            data = dict(conversation_id="../invalid", context_usage_percent=10)
            self.assertEqual(cursor.compact(data, folder), {})
            data["context_usage_percent"] = 70
            self.assertIn("user_message", cursor.compact(data, folder))
            self.assertEqual(cursor.compact(data, folder), {})
            self.assertEqual(len(list(folder.iterdir())), 1)

    def test_invalid_policy(self):
        for policy in ({"client_files": ["../other.py"]}, {"secret_env": "x"}, {"typo": []}):
            with self.assertRaises(ValueError):
                validate(policy)
        self.assertEqual(evaluate("", Path.cwd(), Path.cwd(), {})[0], "deny")


@unittest.skipUnless(os.environ.get("GIT_DOCS_TOOLKIT"), "Set GIT_DOCS_TOOLKIT to test both repos")
class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "Тест A"
        self.reg = self.base / "state/registry.json"
        self.profile = Path(os.environ["GIT_DOCS_TOOLKIT"]).resolve()
        (self.root / ".git").mkdir(parents=True)
        for marker in atk.read(self.profile / "profile.json")["markers"]:
            path = self.root / marker
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        atk.update(self.reg, self.root, atk.binding(self.root, self.profile))
        local = Client(self.root, "claude", self.reg).local
        local.mkdir(parents=True)
        (local / "guards.json").write_text(json.dumps({"write_hosts": [r"api\.example\.com"]}))
        self.targets = {}

    def modules_cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(atk.HERE / "atk.py"),
                                 "--registry", str(self.reg), *args],
                                cwd=self.root, capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stdout

    def test_selective_modules(self):
        self.assertEqual(json.loads(self.modules_cli("modules"))["modules"], [])
        self.modules_cli("run", "jira", "--help", success=False)
        self.modules_cli("modules", "--set", "../jira", success=False)
        self.modules_cli("modules", "--set", "common", success=False)
        self.modules_cli("modules", "--set", "jira", "jira", success=False)
        state = json.loads(self.modules_cli("modules", "--set", "jira", "figma"))
        self.assertEqual(state["modules"], ["figma", "jira"])
        config = Path(state["config_dir"]) / "jira.config.json"
        self.assertFalse(config.exists())
        self.modules_cli("run", "jira", "--help")
        self.modules_cli("run", "confluence", "--help", success=False)
        self.modules_cli("run", "figma", "--help", success=False)
        self.modules_cli("run", "jira", "digest", "ACME-1", success=False)
        config.parent.mkdir(parents=True)
        config.write_text('{"base_url":"https://jira.invalid","token":"forbidden"}')
        self.modules_cli("run", "jira", "--help", success=False)
        config.write_text('{"base_url":"https://jira.invalid"}')
        for client in ("claude", "codex", "cursor"):
            target = self.target(client)
            folder = target.verify()[1]
            self.assertTrue((folder / "skills/jira/SKILL.md").exists())
            self.assertEqual((folder / "agents/figma-reader.md").exists(), client == "claude")
            self.assertFalse((folder / "skills/confluence").exists())
            self.assertFalse((folder / "skills/testit").exists())
            self.assertIn("JIRA_TOKEN", target.policy["secret_env"])
            self.assertIn(r"jira\.invalid", target.policy["write_hosts"])
            self.assertNotIn("CONF_TOKEN", target.policy["secret_env"])
        self.assertEqual(json.loads(self.modules_cli("modules", "--set"))["modules"], [])
        self.assertTrue(config.exists())
        self.assertNotEqual(Client(self.root, "cursor", self.reg).stamp, self.targets["cursor"].stamp)

    def test_integrations_per_root(self):
        import shutil
        other = self.base / "B"
        shutil.copytree(self.root, other)
        atk.update(self.reg, other, atk.binding(other, self.profile))
        self.modules_cli("modules", "--set", "confluence", "testit")
        for name in ("confluence", "testit"):
            self.modules_cli("run", name, "--help")
        self.assertNotIn("modules", atk.current(other, atk.load(self.reg)))
        self.assertNotEqual(atk.module_configs(self.reg, atk.current(other, atk.load(self.reg))),
                            atk.module_configs(self.reg, atk.current(self.root, atk.load(self.reg))))
        self.assertEqual(Client(other, "cursor", self.reg).modules, [])

    def test_module_integrity(self):
        import shutil
        mirror = self.base / "method"
        shutil.copytree(self.profile, mirror, ignore=shutil.ignore_patterns(".git"))
        atk.update(self.reg, self.root, atk.binding(self.root, mirror, ["jira"]), replace=True)
        (mirror / "integrations/testit/README.md").write_text("unselected")
        atk.current(self.root, atk.load(self.reg))
        (mirror / "integrations/common/scripts/lib/artifacts.py").write_text("changed")
        with self.assertRaises(ValueError):
            atk.current(self.root, atk.load(self.reg))

    def test_module_write_guard(self):
        for cmd in ('python -I -B "C:/my toolkit/atk.py" run jira publish X-1',
                    'python -B ./jira_cli.py publish X-1'):
            self.assertEqual(evaluate(cmd, self.root, self.root, {})[0], "allow")
            self.assertEqual(evaluate(cmd + " --apply", self.root, self.root, {})[0], "ask")

    def target(self, client):
        if client not in self.targets:
            target = Client(self.root, client, self.reg)
            target.build()
            self.targets[client] = target
        return self.targets[client]

    def run_event(self, client, phase, data):
        target = self.target(client)
        hooks = atk.read(target.paths()[0] / "hooks/hooks.json")["hooks"]
        if client == "cursor":
            key = {"before": "beforeShellExecution", "after": "postToolUse", "start": "sessionStart"}[phase]
            command = hooks[key][0]["command"]
        else:
            key = {"before": "PreToolUse", "after": "PostToolUse", "start": "SessionStart"}[phase]
            hook = hooks[key][0]["hooks"][0]
            command = [hook["command"], *hook["args"]] if "args" in hook else hook["command"]
        if isinstance(command, str) and os.name != "nt":
            import shlex
            command = shlex.split(command)
        payload = json.dumps(data) if isinstance(data, dict) else data
        run = subprocess.run(command, input=payload, encoding="utf-8", cwd=self.root,
                             check=True, capture_output=True, timeout=15)
        return json.loads(run.stdout)

    def test_runtime_consistency(self):
        from unittest.mock import patch
        with patch.dict(os.environ, ATK_RUNTIME_DIR=str(self.reg.parent)):
            self.assertEqual(atk.resolve.runtime_registry(), self.reg)
            self.assertEqual(Client(self.root, "cursor", self.reg).registry, self.reg)
            with self.assertRaises(ValueError):
                Client(self.root, "cursor", self.base / "other.json")
        with patch.dict(os.environ, ATK_RUNTIME_DIR=str(self.root)):
            with self.assertRaises(ValueError):
                atk.resolve.runtime_registry()

    def test_application_is_local_and_checked(self):
        app = self.base / "App"
        (app / ".git").mkdir(parents=True)
        other = self.base / "Other"
        (other / ".git").mkdir(parents=True)
        previous = self.target("cursor")
        self.modules_cli("app", "--set", str(self.root), success=False)
        self.modules_cli("app", "--set", "relative", success=False)
        self.modules_cli("app", "--set", str(app))
        self.modules_cli("app", "--set", str(app))
        self.assertEqual(json.loads(self.modules_cli("app"))["application"], str(app))
        self.modules_cli("app", "--set", str(other), success=False)
        self.assertNotEqual(previous.stamp, Client(self.root, "cursor", self.reg).stamp)
        event = self.run_event("cursor", "before", {"command": "git status"})
        self.assertEqual(event["permission"], "deny")
        self.targets.clear()
        start = self.run_event("cursor", "start", {})
        self.assertIn("App", start["additional_context"])
        (app / ".git").rename(app / "saved")
        (app / ".git").mkdir()
        self.modules_cli("app", success=False)
        self.modules_cli("app", "--clear")
        self.assertIsNone(json.loads(self.modules_cli("app"))["application"])
        self.assertEqual(previous.stamp, Client(self.root, "cursor", self.reg).stamp)

    def test_codex_stale_application_selection(self):
        app = self.base / "App"
        (app / ".git").mkdir(parents=True)
        self.target("codex")
        self.modules_cli("app", "--set", str(app))
        data = {"tool_input": {"command": "git status"}}
        result = self.run_event("codex", "before", data)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.targets.clear()
        self.assertEqual(self.run_event("codex", "before", data), {})

    def test_mismatched_runtime_cli(self):
        env = dict(os.environ, ATK_RUNTIME_DIR=str(self.base / "other"))
        for script, args in [("atk.py", ["status"]), ("clients.py", ["build", "--client", "cursor"])]:
            proc = subprocess.run([sys.executable, "-I", "-B", str(atk.HERE / script),
                                   "--registry", str(self.reg), *args], env=env,
                                  cwd=self.root, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"ATK_RUNTIME_DIR", proc.stderr)
        self.assertFalse((self.base / "other").exists())

    def test_shell_events(self):
        for client in ("claude", "cursor", "codex"):
            for command, expected in [("git status", "allow"), ("echo TEST_"+"TOKEN=abcdefghijklm", "deny"),
                                      ("curl -X POST https://api.example.com", "ask")]:
                payload = {"command": command}
                if client != "cursor":
                    payload = {"tool_input": payload}
                result = self.run_event(client, "before", payload)
                action = result.get("permission", result.get("hookSpecificOutput", {}).get("permissionDecision", "allow"))
                self.assertEqual(action, "deny" if client == "codex" and expected == "ask" else expected)
                self.assertNotIn("abcdefghijklm", str(result))

    def test_codex_launch_parameters(self):
        status = json.loads(self.modules_cli("status"))
        self.assertEqual(len(status["roles"]), 6)
        self.assertEqual(set(status["codex_roles"]), set(status["roles"]) | {"researcher", "validator"})
        for role, model, base, raised in (
            ("researcher", "gpt-6.2-sol", "medium", "high"),
            ("validator", "gpt-6-luna", "high", "high"),
            ("req-writer", "gpt-6.2-sol", "medium", "high"),
            ("req-reviewer", "gpt-6.3-astra", "high", "xhigh"),
            ("test-case-author", "gpt-6.2-sol", "high", "xhigh"),
            ("app-developer", "gpt-6.2-sol", "high", "xhigh"),
            ("code-reviewer", "gpt-6.3-astra", "high", "xhigh"),
            ("playwright-runner", "gpt-6.1-terra", "medium", "high"),
        ):
            for flags, effort in (([], base), (["--complex"], raised)):
                with self.subTest(role=role, flags=flags):
                    data = json.loads(self.modules_cli("codex-role", role, *flags))
                    self.assertEqual(data["name"], role if effort == base else role + "-" + effort)
                    self.assertEqual(data["model"], model)
                    self.assertEqual(data["model_reasoning_effort"], effort)
                    self.assertIn("Не делегируй", data["guard"])
                    self.assertEqual(Path(data["source"]).stem, role)
                    self.assertTrue(Path(data["source"]).is_file())
        self.modules_cli("codex-role", "../bad", success=False)

    def test_codex_agents_packaged_outside_plugins(self):
        from adapters.codex.roles import agents
        before = set(self.root.rglob("*"))
        target = self.target("codex")
        target.verify()
        paths = {p.stem: p for p in (target.output / "agents").glob("*.toml")}
        self.assertEqual(len(paths), 15)
        for fields, _ in agents(atk.HERE, self.profile):
            data = paths[fields["name"]].read_text(encoding="utf-8")
            if sys.version_info >= (3, 11):
                import tomllib
                self.assertEqual(tomllib.loads(data), fields)
            self.assertIn("Не делегируй", data)
            self.assertNotIn(str(self.root), data)
            self.assertNotIn("sandbox_mode =", data)
        self.assertIn("P0", paths["req-reviewer"].read_text(encoding="utf-8"))
        self.assertEqual(set(self.root.rglob("*")), before)
        paths["validator"].write_text("changed")
        with self.assertRaises(ValueError):
            target.verify()
        with self.assertRaises(ValueError):
            target.build()

    def test_codex_settings_bound_to_profile(self):
        import shutil
        from adapters.codex.roles import catalog
        mirror = self.base / "profile"
        shutil.copytree(self.profile, mirror, ignore=shutil.ignore_patterns(".git"))
        atk.update(self.reg, self.root, atk.binding(self.root, mirror), replace=True)
        path = mirror / "adapters/codex/roles.json"
        roles = atk.read(path)
        roles["req-reviewer"]["complex"] = "medium"
        path.write_text(json.dumps(roles))
        self.modules_cli("codex-role", "req-reviewer", success=False)
        with self.assertRaises(ValueError):
            catalog(atk.HERE, mirror)
        del roles["req-reviewer"]
        path.write_text(json.dumps(roles))
        with self.assertRaises(ValueError):
            catalog(atk.HERE, mirror)

    def test_codex_keeps_git_docs_instructions(self):
        _, docs = self.target("codex").verify()
        skill = Path("skills/git-docs/SKILL.md")
        self.assertEqual((docs / skill).read_text(encoding="utf-8"),
                         (self.profile / "plugin" / skill).read_text(encoding="utf-8"))

    def test_start_and_post(self):
        file = self.root / "docs/requirements/bugs/broken.md"
        file.parent.mkdir()
        file.write_text("# Broken")
        for client in ("claude", "cursor"):
            start = self.run_event(client, "start", {})
            self.assertIn("context.md", str(start))
            policy = (atk.HERE / "core/rules/session.md").read_text(encoding="utf-8").strip()
            context = (start["additional_context"] if client == "cursor"
                       else start["hookSpecificOutput"]["additionalContext"])
            self.assertIn(policy, context)
            result = self.run_event(client, "after", {"tool_input": {"file_path": str(file)}})
            self.assertIn("broken.md", str(result))
        file = self.root / ".cursor/agents/a.md"
        file.parent.mkdir(parents=True)
        file.write_text("invalid")
        result = self.run_event("cursor", "after", {"tool_input": json.dumps({"path": str(file)})})
        self.assertIn("a.md", result["additional_context"])

    def test_isolation(self):
        self.target("cursor")
        for data in ("{", {"cwd": str(self.base)}, {"workspace_roots": [str(self.root), str(self.base)]}):
            if isinstance(data, dict):
                data["command"] = "git status"
            self.assertEqual(self.run_event("cursor", "before", data)["permission"], "deny")
        atk.update(self.reg, self.root, None)
        self.assertEqual(self.run_event("cursor", "before", {"command": "git status"})["permission"], "deny")

    def test_policy_change_needs_rebuild(self):
        project = self.target("claude")
        payload = {"tool_input": {"command": "git status"}}
        self.assertEqual(self.run_event("claude", "before", payload), {})
        config = project.local / "guards.json"
        config.write_text("{", encoding="utf-8")
        result = self.run_event("claude", "before", payload)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        config.write_text("{}", encoding="utf-8")
        result = self.run_event("claude", "before", payload)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotEqual(Client(self.root, "claude", self.reg).stamp, project.stamp)

    def test_nested_checkout_and_malformed_input(self):
        child = self.root / "sub"
        (child / ".git").mkdir(parents=True)
        for data in ("{", {"cwd": str(child), "tool_input": {"command": "git status"}}):
            output = self.run_event("claude", "before", data)
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_cursor_paths_from_windows(self):
        if os.name != "nt":
            self.skipTest("Windows URI-style path")
        result = self.run_event("cursor", "before", {
            "workspace_roots": ["/" + self.root.as_posix()], "command": "git status"})
        self.assertEqual(result["permission"], "allow")

    def test_cursor_resolution_and_tamper(self):
        event = {"hook_event_name": "workspaceOpen", "workspace_roots": [str(self.root)]}
        self.assertFalse(cursor_open(event, self.reg)["pluginPaths"])
        client = self.target("cursor")
        self.assertEqual(cursor_open(event, self.reg)["pluginPaths"], list(map(str, client.paths())))
        self.assertEqual(client.build(), client.verify())
        (client.paths()[0] / "hooks/hooks.json").write_text("{}")
        self.assertFalse(cursor_open(event, self.reg)["pluginPaths"])
        with self.assertRaises(ValueError):
            client.build()

    def test_overlays(self):
        before = set(self.root.rglob("*"))
        for name in ("claude", "cursor"):
            core, docs = self.target(name).verify()
            self.assertTrue((core / ("." + name + "-plugin/plugin.json")).exists())
            self.assertEqual(len(list(docs.glob("agents/*.md"))), 6)
            self.assertEqual(len(list(docs.glob("skills/*/SKILL.md"))), 5)
            self.assertFalse((docs / "hooks/hooks.json").exists())
            body = (docs / "agents/app-developer.md").read_text(encoding="utf-8")
            self.assertEqual("SendMessage" in body, name == "claude")
            self.assertEqual("grok" in body, name == "cursor")
        self.assertEqual(set(self.root.rglob("*")), before)
