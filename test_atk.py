import json
from pathlib import Path
import tempfile
import unittest

from atk import binding, cursor, load, update


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.reg = base / "state" / "registry.json"
        self.root = base / "проект A"
        self.other = base / "проект B"
        self.profile = base / "tools" / "demo"
        for root in (self.root, self.other):
            (root / ".git").mkdir(parents=True)
            (root / "context.md").write_text("ok")
        spec = dict(name="demo", version="1", kind="method", requires=1,
                    markers=["context.md"], lint="lint.py")
        for client in ("cursor", "codex"):
            folder = self.profile / "plugin" / ("." + client + "-plugin")
            folder.mkdir(parents=True)
            (folder / "plugin.json").write_text(json.dumps({"name": "demo", "version": "1"}))
        (self.profile / "profile.json").write_text(json.dumps(spec))
        (self.profile / "SETUP.md").write_text("ok")
        (self.profile / "lint.py").write_text("# test")
        self.entry = binding(self.root, self.profile)
        update(self.reg, self.root, self.entry)

    def paths(self, *roots):
        return cursor({"hook_event_name": "workspaceOpen",
                       "workspace_roots": list(map(str, roots))}, self.reg)["pluginPaths"]

    def test_isolation_and_removal(self):
        self.assertEqual(self.paths(self.root), self.entry["plugins"])
        self.assertFalse(self.paths(self.other))
        self.assertFalse(self.paths(self.root, self.other))
        update(self.reg, self.other, binding(self.other, self.profile))
        update(self.reg, self.root, None)
        self.assertFalse(self.paths(self.root))
        self.assertEqual(self.paths(self.other), self.entry["plugins"])

    def test_idempotent(self):
        before = self.reg.read_bytes()
        update(self.reg, self.root, self.entry)
        self.assertEqual(self.reg.read_bytes(), before)
        self.assertEqual(set(p.name for p in self.root.iterdir()), {".git", "context.md"})

    def test_upgrade_explicit(self):
        (self.profile / "lint.py").write_text("# 2")
        self.assertFalse(self.paths(self.root))
        new = binding(self.root, self.profile)
        with self.assertRaises(ValueError):
            update(self.reg, self.root, new)
        update(self.reg, self.root, new, replace=True)
        self.assertEqual(self.paths(self.root), new["plugins"])

    def test_replaced_git(self):
        (self.root / ".git").rename(self.root / ".old")
        (self.root / ".git").mkdir()
        self.assertFalse(self.paths(self.root))

    def test_fail_closed(self):
        db = load(self.reg)
        db["bindings"].append(self.entry)
        self.reg.write_text(json.dumps(db))
        self.assertFalse(self.paths(self.root))
        self.reg.write_text("{")
        self.assertFalse(self.paths(self.root))

    def test_busy_registry(self):
        self.reg.with_suffix(".lock").touch()
        with self.assertRaises(FileExistsError):
            update(self.reg, self.root, None)
        self.assertEqual(self.paths(self.root), self.entry["plugins"])


if __name__ == "__main__":
    unittest.main()
