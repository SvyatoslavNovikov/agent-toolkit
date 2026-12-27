import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from atk import HERE, binding, cursor, install_resolver, load, update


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

    def lookup(self, root, *args, valid=False):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(self.reg.with_name("resolve.py")), *args],
            cwd=root, capture_output=True, encoding="utf-8")
        if valid:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            return json.loads(result.stdout)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotIn(str(self.reg.parent.parent), result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_setup_diagnostics_distinguish_missing_from_invalid(self):
        install_resolver(self.reg)
        before = self.reg.read_bytes()
        self.assertIn("[UNBOUND]", self.lookup(self.other))
        nested = self.other / "nested"
        nested.mkdir()
        self.assertIn("[INVALID]", self.lookup(nested))
        (self.profile / "SETUP.md").write_text("changed")
        self.assertIn("[INVALID]", self.lookup(self.root))
        self.assertEqual(self.reg.read_bytes(), before)
        self.reg.write_text("{")
        self.assertIn("[INVALID]", self.lookup(self.other))
        self.reg.unlink()
        self.assertIn("[UNBOUND]", self.lookup(self.other))
        self.assertFalse(self.reg.exists())

    def test_isolated_lookup(self):
        install_resolver(self.reg)
        profile_b = self.other.parent / "unrelated" / "метод B"
        shutil.copytree(self.profile, profile_b)
        second = binding(self.other, profile_b)
        update(self.reg, self.other, second)
        before = self.reg.read_bytes()
        for root, entry in [(self.root, self.entry), (self.other, second)]:
            self.assertEqual(self.lookup(root, valid=True),
                             {k: entry[k] for k in ("root", "core", "profile")})
        self.lookup(self.root, "--root", str(self.other))
        self.lookup(self.root, "--registry", str(self.reg))
        self.lookup(self.root.parent)
        nested = self.root / "sub"
        nested.mkdir()
        self.lookup(nested)
        self.assertEqual(self.reg.read_bytes(), before)
        self.assertEqual(set(p.name for p in self.root.iterdir()), {".git", "context.md", "sub"})

    def test_changed_and_unbound(self):
        install_resolver(self.reg)
        self.lookup(self.other)
        update(self.reg, self.other, binding(self.other, self.profile))
        (self.root / ".git").rename(self.root / ".previous")
        (self.root / ".git").mkdir()
        self.assertIn("[INVALID]", self.lookup(self.root))
        self.lookup(self.other, valid=True)
        (self.profile / "lint.py").write_text("# changed")
        self.lookup(self.other)

    def test_invalid_registry_and_errors_are_private(self):
        install_resolver(self.reg)
        db = load(self.reg)
        db["bindings"][0]["profile"] = str(self.other / "missing")
        self.reg.write_text(json.dumps(db))
        self.lookup(self.root)
        db["bindings"].append(self.entry)
        self.reg.write_text(json.dumps(db))
        self.lookup(self.root)
        self.reg.write_text("{")
        self.lookup(self.root)
        self.reg.unlink()
        self.lookup(self.root)
        self.assertFalse(self.reg.exists())

    def test_installer_protects_local_edits(self):
        install_resolver(self.reg)
        target = self.reg.with_name("resolve.py")
        install_resolver(self.reg)
        target.write_text("# local")
        with self.assertRaises(ValueError):
            install_resolver(self.reg)
        self.assertEqual(target.read_text(), "# local")
        install_resolver(self.reg, replace=True)
        self.assertEqual(target.read_bytes(), (HERE / "resolve.py").read_bytes())
        with self.assertRaises(ValueError):
            install_resolver(self.root / "registry.json")

    def test_moved_project_and_separate_core(self):
        install_resolver(self.reg)
        elsewhere = self.root.parent / "tools elsewhere" / "ядро"
        for name in ("plugin", "profile.json", "SETUP.md", "atk.py", "workspace_open.py",
                     "resolve.py", "check_codex.py", "adapters/codex", "adapters/__init__.py"):
            src = HERE / name
            if src.is_dir():
                shutil.copytree(src, elsewhere / name)
            else:
                shutil.copy2(src, elsewhere / name)
        moved = self.root.rename(self.root.with_name("переезд"))
        self.lookup(moved)
        result = subprocess.run([sys.executable, "-I", "-B", str(elsewhere / "atk.py"),
                                 "--registry", str(self.reg), "bind", "--profile", str(self.profile)],
                                cwd=moved, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lookup(moved, valid=True),
                         dict(root=str(moved), core=str(elsewhere), profile=str(self.profile)))
        self.assertFalse(self.paths(moved))
        models = elsewhere / "adapters/codex/roles.json"
        original = models.read_bytes()
        models.write_text("{}")
        self.lookup(moved)
        models.write_bytes(original)
        self.lookup(moved, valid=True)
        (elsewhere / "atk.py").write_text("raise SystemExit('unexpected execution')")
        self.lookup(moved)

    def test_sync_requires_verified_capability(self):
        script = self.profile / "lint.py"
        script.write_text("import sys\nprint(sys.argv[1:])", encoding="utf-8")
        cli = [sys.executable, "-I", "-B", str(HERE / "atk.py"), "--registry", str(self.reg)]

        def invoke(command):
            return subprocess.run(cli + [command], cwd=self.root, capture_output=True)

        update(self.reg, self.root, binding(self.root, self.profile), replace=True)
        self.assertEqual(invoke("sync").returncode, 2)
        manifest = self.profile / "profile.json"
        spec = json.loads(manifest.read_text())
        spec["supports_sync"] = True
        manifest.write_text(json.dumps(spec))
        self.assertEqual(invoke("sync").returncode, 2)
        update(self.reg, self.root, binding(self.root, self.profile), replace=True)
        self.assertNotIn(b"--sync", invoke("lint").stdout)
        result = invoke("sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"--sync", result.stdout)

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
