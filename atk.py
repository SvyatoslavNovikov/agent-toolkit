"""Local profile registry. Run with python -B atk.py --help."""
import argparse
import json
import hashlib
from urllib.parse import urlsplit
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


def binding(root, profile, modules=()):
    return resolve.binding(root, profile, HERE, sorted(modules))


def project_directory(registry, entry):
    key = hashlib.sha256(os.path.normcase(entry["root"]).encode()).hexdigest()[:20]
    folder = registry.parent / "projects" / key
    if (folder.resolve() != folder or any(folder.is_relative_to(Path(entry[k]))
                                         for k in ("root", "core", "profile"))):
        raise ValueError("Expected a separate machine-local directory")
    return folder


def module_configs(registry, entry):
    # A fresh checkout at the same path must not inherit API destinations.
    stamp = hashlib.sha256(json.dumps([entry["identity"], entry["profile"]]).encode()).hexdigest()[:20]
    folder = project_directory(registry, entry) / "integrations" / stamp
    if folder.resolve() != folder:
        raise ValueError("Unexpected link in local configuration")
    return folder


def integration_config(registry, entry, name):
    config = module_configs(registry, entry) / (name + ".config.json")
    if config.is_symlink() or config.resolve() != config:
        raise ValueError("Unexpected integration config link")
    if not config.exists():
        return config, None
    data = read(config)
    template = read(Path(entry["profile"]) / "integrations" / name / "scripts" / config.name)
    if not isinstance(data, dict) or data.keys() - template.keys():
        raise ValueError("Use only fields from the integration template")
    url = urlsplit(data.get("base_url", ""))
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("Expected HTTPS base_url without credentials, query or fragment")
    return config, url.hostname


def run_integration(registry, entry, name, args):
    profile = Path(entry["profile"])
    if (name not in entry.get("modules", []) or
            read(profile / "profile.json")["integrations"][name] != "cli"):
        raise ValueError("Integration not enabled for this project or no CLI")
    config, host = integration_config(registry, entry, name)
    if not host and args != ["--help"]:
        raise ValueError("Configure the local integration first")
    script = profile / "integrations" / name / "scripts" / (name + "_cli.py")
    env = dict(os.environ, ATK_INTEGRATION_CONFIG=str(config))
    return subprocess.call([sys.executable, "-I", "-B", str(script), *args], cwd=entry["root"], env=env)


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


def update(file, root, entry, replace=False, expected=None):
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
        if expected is not None and old != expected:
            raise ValueError("Binding changed during selection")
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


def application(file, entry, select_path=None, clear=False):
    """Keep the optional association local. Never run application code."""
    folder = project_directory(file, entry)
    path = folder / "application.json"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Unexpected application config link")
    if clear:
        path.unlink(missing_ok=True)
        return None
    if select_path is None and not path.exists():
        return None
    exists = path.exists()
    saved = read(path) if exists else None
    if exists and not isinstance(saved, dict):
        raise ValueError("Invalid application selection")
    app = resolve.directory(str(select_path) if select_path is not None else saved["root"])
    if any(ord(ch) < 32 for ch in str(app)):
        raise ValueError("Invalid application path")
    for other in (file.parent, *(Path(entry[k]) for k in ("root", "core", "profile"))):
        if app.is_relative_to(other) or other.is_relative_to(app):
            raise ValueError("Application must be a separate worktree")
    record = {"root": str(app), "identity": resolve.identity(app),
              "documentation": entry["identity"]}
    if saved != record:
        if select_path is None or saved is not None:
            raise ValueError("Application changed. Review, clear and select again.")
        folder.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump(record, output)
    return str(app)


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
    parser.add_argument("--registry", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    app = commands.add_parser("app", help="Inspect or select a local application repository")
    actions = app.add_mutually_exclusive_group()
    actions.add_argument("--set", type=Path, metavar="ABSOLUTE_PATH")
    actions.add_argument("--clear", action="store_true")
    commands.add_parser("install-resolver").add_argument("--replace", action="store_true")
    for name in ("bind", "unbind", "status", "lint", "sync", "modules", "run", "cursor", "cursor-config", "codex-check", "codex-role"):
        cmd = commands.add_parser(name)
        if name not in ("cursor", "cursor-config"):
            cmd.add_argument("--root", type=Path, default=Path.cwd())
        if name == "codex-role":
            cmd.add_argument("role")
            cmd.add_argument("--complex", action="store_true")
        if name == "modules":
            cmd.add_argument("--set", nargs="*", metavar="NAME", help="Replace the complete selection")
        if name == "run":
            cmd.add_argument("module")
            cmd.add_argument("arguments", nargs=argparse.REMAINDER)
        if name == "bind":
            cmd.add_argument("--modules", nargs="*", default=[])
            cmd.add_argument("--profile", type=Path, required=True)
            cmd.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    file = resolve.runtime_registry(args.registry)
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
    root = Path.cwd() if args.action == "app" else args.root.absolute()
    if args.action == "unbind":
        update(file, root, None)
        return 0
    if args.action == "bind":
        update(file, root, binding(root, args.profile.absolute(), args.modules), args.replace)
    entry = current(root, load(file))
    profile = Path(entry["profile"])
    spec = read(profile / "profile.json")
    if args.action == "app":
        print(json.dumps({"application": application(file, entry, args.set, args.clear)}))
        return 0
    if args.action == "modules":
        if args.set is not None:
            selected = binding(root, profile, args.set)
            if any(entry[k] != selected[k] for k in ("identity", "profile", "root", "core")):
                raise ValueError("Project changed during selection")
            update(file, root, selected, replace=True, expected=entry)
            entry = current(root, load(file))
        print(json.dumps({"modules": entry.get("modules", []), "config_dir": str(module_configs(file, entry))}))
        return 0
    if args.action == "run":
        if root != Path.cwd():
            raise ValueError("Run integrations from the selected project root")
        return run_integration(file, entry, args.module, args.arguments)
    if args.action in ("lint", "sync"):
        command = [sys.executable, "-I", "-B", str(profile / spec["lint"]), "--root", str(root)]
        if args.action == "sync":
            if spec.get("supports_sync") is not True:
                raise ValueError("Profile does not support sync")
            command.append("--sync")
        return subprocess.call(command)
    if args.action == "codex-role":
        from adapters.codex.roles import catalog, launch
        print(json.dumps(launch(catalog(HERE, profile), args.role, args.complex)))
        return 0
    if args.action == "codex-check":
        from check_codex import check
        check(entry)
        return 0
    codex_roles = []
    if spec.get("codex_roles") is True:
        from adapters.codex.roles import catalog
        codex_roles = sorted(catalog(HERE, profile))
    print(json.dumps({"root": str(root), "core": str(HERE), "profile": str(profile), "version": spec["version"],
                      "modules": entry.get("modules", []),
                      "instructions": str(profile / "SETUP.md"), "plugins": entry["plugins"],
                      "skills": sorted(s.parent.name for p in entry["plugins"] for s in Path(p).glob("skills/*/SKILL.md")),
                      "roles": sorted(s.stem for p in entry["plugins"] for s in Path(p).glob("agents/*.md")),
                      "codex_roles": codex_roles,
                      "project_config": (root / ".codex/config.toml").exists()},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as err:
        print("agent-toolkit:", err, file=sys.stderr)
        sys.exit(2)
