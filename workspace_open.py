"""Offline prototype for the Grok Build workspaceOpen JSON contract.

The registry comes from a local trusted source, never from an opened project.
No hook installation, project writes, shell commands, or network access.
"""
import json
import os
from pathlib import Path
import re
import sys


def root_path(value):
    """Cursor on Windows uses URI-style /C:/... for workspace_roots."""
    if os.name == "nt" and isinstance(value, str) and re.match(r"^/[A-Za-z]:/", value):
        value = value[1:]
    return directory(value)


def directory(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Expected an absolute local path")
    path = Path(value)
    if os.name == "nt" and path.drive.startswith("\\\\"):
        raise ValueError("Network and device roots are outside the local probe")
    if not path.is_dir() or path.is_symlink() or path.resolve(strict=True) != path:
        raise ValueError("Expected an existing, canonical directory")
    return path


def select(event, registry):
    empty = {"pluginPaths": []}
    if not isinstance(event, dict) or event.get("hook_event_name") != "workspaceOpen":
        return empty
    roots = event.get("workspace_roots")
    if not isinstance(roots, list) or len(roots) != 1 or not isinstance(registry, dict):
        return empty
    try:
        root = root_path(roots[0])
        bindings = registry["bindings"]
        if not isinstance(bindings, list):
            return empty
        matches = [item for item in bindings if isinstance(item, dict)
                   and isinstance(item.get("root"), str) and Path(item["root"]) == root]
        if len(matches) != 1:
            return empty
        paths = matches[0]["plugins"]
        if not isinstance(paths, list):
            return empty
        plugins = [directory(path) for path in paths]
        if len(plugins) != len(set(plugins)):
            return empty
        for plugin in plugins:
            if plugin == root or root in plugin.parents or plugin in root.parents:
                return empty
            manifest = plugin / ".cursor-plugin" / "plugin.json"
            if not manifest.is_file() or manifest.resolve(strict=True) != manifest:
                return empty
        return {"pluginPaths": [str(path) for path in plugins]}
    except (KeyError, OSError, ValueError, RuntimeError):
        return empty


if __name__ == "__main__":
    try:
        registry = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        result = select(json.loads(sys.stdin.buffer.read()), registry)
    except (OSError, ValueError, IndexError):
        result = {"pluginPaths": []}
    print(json.dumps(result))
