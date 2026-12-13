"""Local profile registry. Run with python -B atk.py --help."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from workspace_open import directory, root_path, select

HERE = Path(__file__).resolve().parent
REGISTRY = Path.home() / ".agent-toolkit" / "registry.json"
EMPTY = {"pluginPaths": []}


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


def digest(base):
    h = hashlib.sha256()
    names = ["plugin", "SETUP.md", "profile.json"]
    if base == HERE:
        names.extend(["atk.py", "workspace_open.py", "check_codex.py"])
    else:
        names.append(read(base / "profile.json")["lint"])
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
            if path.is_file():
                h.update(path.relative_to(base).as_posix().encode() + b"\0")
                h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def binding(root, profile):
    for folder in (root, HERE, profile):
        directory(str(folder))
    if any(x == y or x in y.parents or y in x.parents
           for x, y in ((root, HERE), (root, profile), (HERE, profile))):
        raise ValueError("Separate repositories required")
    pair = [HERE, profile]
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
    return dict(root=str(root), identity=identity(root), core=str(HERE), profile=str(profile),
                plugins=[str(p / "plugin") for p in pair], hashes=[digest(p) for p in pair])


def current(root, data):
    item = next((b for b in data["bindings"] if Path(b["root"]) == root), None)
    if not item:
        raise ValueError("No matching binding")
    if item["core"] != str(HERE) or item != binding(root, directory(item["profile"])):
        raise ValueError("Worktree or toolkit changed. Review before rebinding.")
    return item


def update(file, root, entry, replace=False):
    if file.is_relative_to(root) or file.is_relative_to(HERE) or (
            entry and file.is_relative_to(Path(entry["profile"]))):
        raise ValueError("Store registry outside all repositories")
    file.parent.mkdir(parents=True, exist_ok=True)
    lock = file.with_suffix(".lock")
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        db = load(file)
        rows = db["bindings"]
        old = next((b for b in rows if Path(b["root"]) == root), None)
        if old == entry:
            return
        if old:
            if entry and not replace:
                raise ValueError("Binding changed. Inspect it before using --replace.")
            rows.remove(old)
        if entry:
            rows.append(entry)
        with tempfile.TemporaryDirectory(dir=file.parent) as stage:
            tmp = Path(stage) / "registry.json"
            tmp.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, file)
    finally:
        lock.unlink()


def cursor(event, file):
    try:
        if not isinstance(event, dict) or event.get("hook_event_name") != "workspaceOpen":
            return EMPTY
        roots = event.get("workspace_roots")
        if not isinstance(roots, list) or len(roots) != 1:
            return EMPTY
        data = load(file)
        current(root_path(roots[0]), data)
        return select(event, data)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, AttributeError):
        return EMPTY


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("bind", "unbind", "status", "lint", "cursor", "cursor-config", "codex-check"):
        cmd = commands.add_parser(name)
        if name not in ("cursor", "cursor-config"):
            cmd.add_argument("--root", type=Path, default=Path.cwd())
        if name == "bind":
            cmd.add_argument("--profile", type=Path, required=True)
            cmd.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    file = args.registry.resolve()
    if args.action == "cursor":
        try:
            print(json.dumps(cursor(json.loads(sys.stdin.buffer.read()), file)))
        except ValueError:
            print(json.dumps(EMPTY))
        return 0
    if args.action == "cursor-config":
        command = [sys.executable, "-B", str(HERE / "atk.py"), "--registry", str(file), "cursor"]
        if os.name == "nt":
            if any(c in str(command) for c in "&|<>^%!"):
                raise ValueError("Unsafe hook path")
            line = subprocess.list2cmdline(command)
        else:
            import shlex
            line = shlex.join(command)
        print(json.dumps({"version": 1, "hooks": {"workspaceOpen": [{"command": line}]}}, indent=2))
        return 0
    root = args.root.absolute()
    if args.action == "unbind":
        update(file, root, None)
        return 0
    if args.action == "bind":
        update(file, root, binding(root, args.profile.absolute()), args.replace)
    entry = current(root, load(file))
    profile = Path(entry["profile"])
    spec = read(profile / "profile.json")
    if args.action == "lint":
        return subprocess.call([sys.executable, "-I", "-B", str(profile / spec["lint"]), "--root", str(root)])
    if args.action == "codex-check":
        from check_codex import check
        check(entry)
        return 0
    print(json.dumps({"root": str(root), "profile": str(profile), "version": spec["version"],
                      "instructions": str(profile / "SETUP.md"), "plugins": entry["plugins"],
                      "skills": sorted(s.parent.name for p in entry["plugins"] for s in Path(p).glob("skills/*/SKILL.md")),
                      "roles": sorted(s.stem for p in entry["plugins"] for s in Path(p).glob("agents/*.md")),
                      "project_config": (root / ".codex/config.toml").exists()},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as err:
        print("agent-toolkit:", err, file=sys.stderr)
        sys.exit(2)
