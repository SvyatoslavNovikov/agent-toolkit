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

    def test_start_and_post(self):
        file = self.root / "docs/requirements/bugs/broken.md"
        file.parent.mkdir()
        file.write_text("# Broken")
        for client in ("claude", "cursor"):
            start = self.run_event(client, "start", {})
            self.assertIn("context.md", str(start))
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
