"""Shared binding validation and standalone, current-directory-only lookup.

Install next to the machine registry. Keep this file standard-library only.
"""
import hashlib
import json
import os
import re
from pathlib import Path
import sys


def directory(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Expected an absolute local path")
    path = Path(value)
    if os.name == "nt" and path.drive.startswith("\\\\"):
        raise ValueError("Network and device roots are outside the local probe")
    if not path.is_dir() or path.is_symlink() or path.resolve(strict=True) != path:
        raise ValueError("Expected an existing, canonical directory")
    return path


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


def load(file):
    data = read(file) if file.exists() else {"version": 1, "bindings": []}
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("bindings"), list):
        raise ValueError("Unsupported registry")
    seen = set()
    for item in data["bindings"]:
        if not isinstance(item, dict) or not isinstance(item.get("root"), str):
            raise ValueError("Bad binding")
        key = Path(item["root"])
        if not key.is_absolute() or key in seen:
            raise ValueError("Ambiguous registry")
        seen.add(key)
    return data


def identity(root):
    git = root / ".git"
    if not (git.is_file() or git.is_dir()) or git.resolve(strict=True) != git:
        raise ValueError("Expected the Git worktree root")
    stamp = git.stat()
    if not stamp.st_ino:
        raise ValueError("Cannot identify Git directory")
    return [stamp.st_dev, stamp.st_ino, git.read_text(encoding="utf-8") if git.is_file() else ""]


def digest(base, *, is_core, modules=()):
    h = hashlib.sha256()
    names = ["plugin", "SETUP.md", "profile.json"]
    # Older installations lack the opt-in flag and keep their original fingerprints.
    if read(base / "profile.json").get("codex_roles") is True:
        names.append("adapters/codex")
        if is_core:
            names.append("adapters/__init__.py")
    if is_core:
        names.extend(["resolve.py", "atk.py", "workspace_open.py", "check_codex.py"])
    else:
        spec = read(base / "profile.json")
        names.append(spec["lint"])
        if modules:
            if not isinstance(modules, (tuple, list)) or sorted(set(modules)) != list(modules):
                raise ValueError("Expected distinct sorted module names")
            for name in modules:
                if (not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name == "common"
                        or spec.get("integrations", {}).get(name) not in ("cli", "claude")):
                    raise ValueError("Unknown integration")
                names.append("integrations/" + name)
            if any(spec["integrations"][name] == "cli" for name in modules):
                names.append("integrations/common")
    for name in names:
        target = base / name
        if not target.is_relative_to(base):
            raise ValueError("Invalid release path")
        if target.resolve(strict=True) != target:
            raise ValueError("Unexpected link")
        paths = sorted(target.rglob("*")) if target.is_dir() else [target]
        for path in paths:
            if path.resolve(strict=True) != path or path.is_symlink():
                raise ValueError("Links in release")
            if path.is_file() and not ("__pycache__" in path.parts and path.suffix == ".pyc"):
                h.update(path.relative_to(base).as_posix().encode() + b"\0")
                h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def binding(root, profile, core_dir, modules=()):
    for folder in (root, core_dir, profile):
        directory(str(folder))
    if any(x == y or x in y.parents or y in x.parents
           for x, y in ((root, core_dir), (root, profile), (core_dir, profile))):
        raise ValueError("Separate repositories required")
    pair = [core_dir, profile]
    core, method = [read(folder / "profile.json") for folder in pair]
    if core["kind"] != "core" or method["kind"] != "method" or core["api"] != method["requires"]:
        raise ValueError("Incompatible toolkit API")
    if Path(method["lint"]).name != method["lint"] or not (profile / method["lint"]).is_file():
        raise ValueError("Invalid linter")
    for marker in method["markers"]:
        file = root / marker
        if not file.is_relative_to(root) or file.resolve(strict=True) != file or not file.is_file():
            raise ValueError("Missing or invalid project marker")
    for folder, spec in zip(pair, [core, method]):
        for client in ("cursor", "codex"):
            manifest = read(folder / "plugin" / ("." + client + "-plugin") / "plugin.json")
            if (manifest["name"], manifest["version"]) != (spec["name"], spec["version"]):
                raise ValueError("Unexpected plugin manifest")
    entry = dict(root=str(root), identity=identity(root), core=str(core_dir), profile=str(profile),
                 plugins=[str(p / "plugin") for p in pair],
                 hashes=[digest(core_dir, is_core=True), digest(profile, is_core=False, modules=modules)])
    if modules:
        entry["modules"] = list(modules)
    return entry


class UnboundRoot(ValueError):
    """No entry for this exact worktree in a readable registry."""


def current(root, data, expected_core=None):
    item = next((b for b in data["bindings"] if Path(b["root"]) == root), None)
    if not item:
        # A nested directory must never be offered initial setup.
        identity(root)
        raise UnboundRoot("No matching binding")
    if item.get("identity") != identity(root):
        raise ValueError("Worktree changed. Review before rebinding.")
    if expected_core is not None and item["core"] != str(expected_core):
        raise ValueError("Unexpected toolkit core")
    core = directory(item["core"])
    if item != binding(root, directory(item["profile"]), core, item.get("modules", ())):
        raise ValueError("Worktree or toolkit changed. Review before rebinding.")
    return item


def runtime_registry(explicit=None):
    """Use one location for a standalone resolver, CLI and client hooks."""
    configured = os.environ.get("ATK_RUNTIME_DIR")
    if configured is None:
        return (Path(explicit) if explicit is not None else
                Path.home() / ".agent-toolkit" / "registry.json").resolve()
    folder = Path(configured)
    if (not folder.is_absolute() or folder.drive.startswith(chr(92))
            or folder.resolve() != folder
            or any((p / ".git").exists() for p in (folder, *folder.parents))):
        raise ValueError("Expected an absolute local runtime outside Git")
    selected = folder / "registry.json"
    if selected.resolve() != selected or (explicit is not None and Path(explicit).resolve() != selected):
        raise ValueError("Registry does not match ATK_RUNTIME_DIR")
    return selected


def main():
    if len(sys.argv) != 1:
        print("Run resolve.py without arguments from the project root.", file=sys.stderr)
        return 2
    try:
        # Never import or execute a project's or a registered toolkit's code.
        registry = runtime_registry(Path(__file__).resolve().with_name("registry.json"))
        entry = current(Path.cwd(), load(registry))
    except UnboundRoot:
        print("No valid binding [UNBOUND]. Set up this root with a trusted toolkit.", file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, AttributeError):
        # Even filesystem errors can contain paths from an invalid binding.
        print("No valid binding [INVALID]. Check root and setup before rebinding.", file=sys.stderr)
        return 2
    print(json.dumps({key: entry[key] for key in ("root", "core", "profile")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
