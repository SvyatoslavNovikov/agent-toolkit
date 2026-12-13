"""Exercise routing in a sandbox without installing anything into Cursor."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from workspace_open import select


class Routing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="atk-routing-")
        self.addCleanup(temp.cleanup)
        self.lab = Path(temp.name).resolve()
        self.a = self.lab / "Products" / "Сервис A" / "docs"
        self.b = self.lab / "Products" / "Сервис B" / "docs"
        self.neighbor = self.a.with_name("docs-copy")
        self.service = self.lab / "shared"
        for root in (self.a, self.b, self.neighbor, self.service):
            root.mkdir(parents=True)
            (root / "README.md").write_text("Documentation", encoding="utf-8")
        self.core, self.pa, self.pb = [
            self.lab / "External plugins" / name for name in ("core", "profile-a", "profile-b")
        ]
        for plugin in (self.core, self.pa, self.pb):
            manifest = plugin / ".cursor-plugin" / "plugin.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"name": plugin.name}), encoding="utf-8")
        self.db = {"bindings": [
            {"root": str(self.a), "plugins": [str(self.core), str(self.pa)]},
            {"root": str(self.b), "plugins": [str(self.core), str(self.pb)]},
        ]}

    def paths(self, *roots):
        event = {"hook_event_name": "workspaceOpen", "workspace_roots": list(map(str, roots))}
        return select(event, self.db)["pluginPaths"]

    def test_roundtrip(self):
        for root, plugin in [(self.a, self.pa), (self.b, self.pb), (self.a, self.pa)]:
            self.assertEqual(self.paths(root), [str(self.core), str(plugin)])
            self.assertEqual(list(root.iterdir()), [root / "README.md"])

    @unittest.skipUnless(os.name == "nt", "Cursor drive paths on Windows")
    def test_windows_client_path(self):
        self.assertEqual(self.paths("/" + self.a.as_posix()), [str(self.core), str(self.pa)])
        self.assertEqual(self.paths("/" + self.neighbor.as_posix()), [])
        self.assertEqual(self.paths("//" + self.a.as_posix()), [])

    def test_no_inheritance(self):
        child = self.a / "subfolder"
        child.mkdir()
        for root in (self.a.parent, self.a.parents[1], self.neighbor, child, self.service):
            self.assertEqual(self.paths(root), [])

    def test_workspace_is_optional(self):
        self.db["workspaces"] = {"x": [str(self.a), str(self.service)],
                                 "y": [str(self.b), str(self.service)]}
        self.assertEqual(self.paths(self.service), [])
        self.assertEqual(self.paths(self.a), [str(self.core), str(self.pa)])

    def test_multiple_or_empty_roots(self):
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(self.a, self.b), [])
        self.assertEqual(self.paths(self.a, self.service), [])

    def test_conflicting_bindings(self):
        self.db["bindings"].append({"root": str(self.a), "plugins": [str(self.pb)]})
        self.assertEqual(self.paths(self.a), [])

    def test_missing_profile_does_not_load_partial_set(self):
        self.db["bindings"][0]["plugins"][1] = str(self.lab / "missing")
        self.assertEqual(self.paths(self.a), [])

    def test_plugins_outside_product(self):
        self.db["bindings"][0]["plugins"] = [str(self.a / "plugin")]
        manifest = self.a / "plugin" / ".cursor-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"name":"in-tree"}')
        self.assertEqual(self.paths(self.a), [])

    def test_move_requires_new_binding(self):
        moved = self.lab / "relocated"
        moved.mkdir()
        self.assertEqual(self.paths(moved), [])
        self.db["bindings"][0]["root"] = str(moved)
        self.assertEqual(self.paths(moved), [str(self.core), str(self.pa)])
        self.assertEqual(self.paths(self.a), [])

    def test_json_transport(self):
        path = self.lab / "bindings.json"
        path.write_text(json.dumps(self.db, ensure_ascii=False), encoding="utf-8")
        event = {"hook_event_name": "workspaceOpen", "workspace_roots": [str(self.b)],
                 "user_email": "dummy@example.invalid"}
        for payload, expected in [(json.dumps(event, ensure_ascii=False), [str(self.core), str(self.pb)]),
                                  ("{", []), ('{"hook_event_name":"sessionStart"}', [])]:
            output = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).with_name("workspace_open.py")), str(path)],
                input=payload, capture_output=True, encoding="utf-8", check=True, timeout=10,
            )
            self.assertEqual(json.loads(output.stdout), {"pluginPaths": expected})


if __name__ == "__main__":
    unittest.main()
