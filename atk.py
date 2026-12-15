"""Local profile registry. Run with python -B atk.py --help."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# Isolated Python (-I) does not put the script directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import resolve
from resolve import load, read
from workspace_open import root_path, select

HERE = Path(__file__).resolve().parent
REGISTRY = Path.home() / ".agent-toolkit" / "registry.json"
EMPTY = {"pluginPaths": []}


def binding(root, profile):
    return resolve.binding(root, profile, HERE)


def current(root, data):
    return resolve.current(root, data, HERE)


def install_resolver(registry, replace=False):
    if registry.name != "registry.json":
        raise ValueError("Resolver requires registry.json in a dedicated machine directory")
    folder = registry.parent
    if folder.is_relative_to(HERE) or any((p / ".git").exists() for p in (folder, *folder.parents)):
        raise ValueError("Install the resolver outside Git repositories")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "resolve.py"
    source = (HERE / "resolve.py").read_bytes()
    if target.is_symlink() or target.resolve() != target:
        raise ValueError("Unexpected resolver link")
    if target.exists():
        if target.read_bytes() == source:
            return
        if not replace:
            raise ValueError("Resolver changed. Review before using --replace.")
    with tempfile.TemporaryDirectory(dir=folder) as stage:
        tmp = Path(stage) / "resolve.py"
        tmp.write_bytes(source)
        if replace:
            os.replace(tmp, target)
        elif os.name == "nt":
            # Windows rename fails if the destination appeared during staging.
            tmp.rename(target)
        else:
            os.link(tmp, target)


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
    commands.add_parser("install-resolver").add_argument("--replace", action="store_true")
    for name in ("bind", "unbind", "status", "lint", "sync", "cursor", "cursor-config", "codex-check"):
        cmd = commands.add_parser(name)
        if name not in ("cursor", "cursor-config"):
            cmd.add_argument("--root", type=Path, default=Path.cwd())
        if name == "bind":
            cmd.add_argument("--profile", type=Path, required=True)
            cmd.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    file = args.registry.resolve()
    if args.action == "install-resolver":
        install_resolver(file, args.replace)
        return 0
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
    if args.action in ("lint", "sync"):
        command = [sys.executable, "-I", "-B", str(profile / spec["lint"]), "--root", str(root)]
        if args.action == "sync":
            if spec.get("supports_sync") is not True:
                raise ValueError("Profile does not support sync")
            command.append("--sync")
        return subprocess.call(command)
    if args.action == "codex-check":
        from check_codex import check
        check(entry)
        return 0
    print(json.dumps({"root": str(root), "core": str(HERE), "profile": str(profile), "version": spec["version"],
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
