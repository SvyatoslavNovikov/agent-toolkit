"""Build optional local client bundles for an existing, verified Git Docs binding."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import atk
from core.config.guards import validate
from core.validation import frontmatter_lint as fm
from workspace_open import directory, root_path

HERE = atk.HERE
CLIENTS = ("claude", "cursor", "codex")


def text(path):
    if path.resolve(strict=True) != path:
        raise ValueError("Unexpected link")
    return path.read_text(encoding="utf-8")


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(data.rstrip() + "\n", encoding="utf-8", newline="\n")


def checksum(folder):
    h = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or path.resolve(strict=True) != path:
            raise ValueError("Links in release")
        if path.is_file() and "__pycache__" not in path.parts:
            h.update(path.relative_to(folder).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


class Client:
    def __init__(self, root, client, registry):
        self.client = client
        self.root = directory(str(root.absolute()))
        self.registry = atk.resolve.runtime_registry(registry)
        self.entry = atk.current(self.root, atk.load(self.registry))
        self.profile = Path(self.entry["profile"])
        self.application = atk.application(self.registry, self.entry)
        self.names = [atk.read(repo / "profile.json")["name"] for repo in (HERE, self.profile)]
        if len(set(self.names)) != 2 or not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", n) for n in self.names):
            raise ValueError("Expected distinct plugin names")
        self.local = atk.project_directory(self.registry, self.entry)
        config = self.local / "guards.json"
        self.policy = validate(json.loads(text(config)) if config.exists() or config.is_symlink() else {})
        self.modules = []
        kinds = atk.read(self.profile / "profile.json").get("integrations", {})
        for name in self.entry.get("modules", []):
            source = self.profile / "integrations" / name
            if kinds[name] == "cli":
                policy = validate(atk.read(source / "config.json"))
                self.policy["secret_env"].extend(policy["secret_env"])
                _, host = atk.integration_config(self.registry, self.entry, name)
                if host:
                    self.policy["write_hosts"].append(re.escape(host))
            elif client != "claude":
                continue
            self.modules.append(source)
        # Extra adapters have a separate release fingerprint, preserving the base bindings.
        inputs = [self.entry, self.application, self.policy, client, str(self.registry), sys.executable,
                  text(HERE / "clients.py"), text(HERE / "run_hook.py")]
        for folder in (HERE / "core", HERE / "adapters", self.profile / "adapters",
                       self.profile / "rules"):
            if not folder.is_dir():
                raise ValueError("Missing client sources")
            inputs.append(checksum(folder))
        self.stamp = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        self.output = self.local / client / self.stamp[:20]
        if self.output.resolve() != self.output:
            raise ValueError("Unexpected link in bundle destination")

    def hooks(self):
        def command(phase, matcher=None):
            args = ["-I", "-B", str(HERE / "run_hook.py"), self.client, str(self.registry),
                    str(self.root), self.stamp, phase]
            if self.client == "claude":
                hook = {"type": "command", "command": sys.executable, "args": args, "timeout": 15}
                item = {"hooks": [hook]}
            else:
                argv = [sys.executable, *args]
                if os.name == "nt":
                    if any(re.search(r'[&|<>^%$\x60"\r\n]', s) for s in argv):
                        raise ValueError("Unsupported shell path")
                    line = " ".join('"' + s.replace("\\", "/") + '"' for s in argv)
                else:
                    import shlex
                    line = shlex.join(argv)
                if self.client == "cursor":
                    item = {"command": line, "timeout": 15}
                    if phase in ("before", "agent"):
                        item["failClosed"] = True
                else:
                    item = {"hooks": [{"type": "command", "command": line, "timeout": 15}]}
            if matcher:
                item["matcher"] = matcher
            return [item]

        if self.client == "cursor":
            events = {"sessionStart": command("start"), "beforeShellExecution": command("before"),
                      "postToolUse": command("after", "^(Write|StrReplace|Edit)$"),
                      "subagentStart": command("agent", "^(generalPurpose|general-purpose)$"),
                      "preCompact": command("compact")}
        elif self.client == "claude":
            events = {"SessionStart": command("start", "startup|resume|clear|compact"),
                      "PreToolUse": command("before", "^(Bash|PowerShell)$"),
                      "PostToolUse": command("after", "^(Write|Edit|MultiEdit)$")}
        else:
            events = {"PreToolUse": command("before", "^Bash$")}
        return {"hooks": events}

    def render(self, dest):
        client = self.client
        if client == "codex" and atk.read(self.profile / "profile.json").get("codex_roles") is True:
            from adapters.codex.roles import agents
            for fields, toml in agents(HERE, self.profile):
                write(dest / "agents" / (fields["name"] + ".toml"), toml)
        for repo in (HERE, self.profile):
            source = repo / "plugin"
            overrides = repo / "adapters" / client
            manifest = "." + client + "-plugin/plugin.json"
            meta = atk.read(overrides / "plugin.json" if client == "claude" else source / manifest)
            spec = atk.read(repo / "profile.json")
            if (meta["name"], meta["version"]) != (spec["name"], spec["version"]):
                raise ValueError("Plugin name/version mismatch")
            out = dest / meta["name"]
            write(out / manifest, meta)
            if client == "claude":
                write(out / "README.md", text(overrides / "README.md"))
            if repo == HERE:
                write(out / "hooks/hooks.json", self.hooks())
            roles, edits = {}, {}
            if repo == self.profile and client != "codex":
                roles = atk.read(overrides / "roles.json")
                edits = atk.read(overrides / "edits.json")
            for file in fm.all_targets(source):
                rel = file.relative_to(source)
                contents = text(file)
                if file.parent.name == "agents" and client != "codex":
                    if fm.yaml is None:
                        raise ValueError("Install PyYAML in the toolkit interpreter")
                    _, header, body = contents.split("---", 2)
                    fields = fm.yaml.safe_load(header)
                    fields.update(roles.pop(file.stem))
                    if fields.keys() - {"name", "description", "model", "tools", "effort", "maxTurns"}:
                        raise ValueError("Unexpected agent metadata")
                    header = fm.yaml.safe_dump(fields, allow_unicode=True, sort_keys=False, width=1000)
                    contents = "---\n" + header + "---" + body
                for old, new in edits.pop(rel.as_posix(), []):
                    if contents.count(old) != 1:
                        raise ValueError("Review stale client override for " + str(rel))
                    contents = contents.replace(old, new)
                issues = fm.lint_text(contents, file)
                if issues:
                    raise ValueError(f"{rel}: {issues}")
                write(out / rel, contents)
            if repo == self.profile:
                for module in self.modules:
                    for file in fm.all_targets(module):
                        rel = file.relative_to(module)
                        contents = text(file)
                        if (out / rel).exists() or fm.lint_text(contents, file):
                            raise ValueError("Invalid or duplicate integration instruction " + str(rel))
                        write(out / rel, contents)
            if roles or edits:
                raise ValueError("Stale adapter entries")

    def build(self):
        parent = self.output.parent
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as work:
            staging = Path(work) / "bundle"
            self.render(staging)
            if self.output.exists():
                if checksum(staging) != checksum(self.output):
                    raise ValueError("Bundle differs from source. Preserve changes before rebuilding.")
            else:
                staging.rename(self.output)
        return self.paths()

    def paths(self):
        return [self.output / name for name in self.names]

    def verify(self):
        if not self.output.is_dir():
            raise ValueError("No matching client release")
        with tempfile.TemporaryDirectory() as work:
            expected = Path(work)
            self.render(expected)
            if checksum(expected) != checksum(self.output):
                raise ValueError("Bundle has been modified")
        return self.paths()


def cursor_open(data, registry):
    try:
        roots = data["workspace_roots"]
        if (data["hook_event_name"] == "workspaceOpen" and
                isinstance(roots, list) and len(roots) == 1):
            return {"pluginPaths": list(map(str, Client(root_path(roots[0]), "cursor", registry).verify()))}
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, re.error):
        pass
    return {"pluginPaths": []}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("build", "check", "cursor-open"))
    parser.add_argument("--client", choices=CLIENTS)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--registry", type=Path)
    args = parser.parse_args()
    args.registry = atk.resolve.runtime_registry(args.registry)
    if args.action == "cursor-open":
        try:
            print(json.dumps(cursor_open(json.loads(sys.stdin.buffer.read()), args.registry)))
        except Exception:
            print(json.dumps({"pluginPaths": []}))
        return
    if not args.client:
        parser.error("--client is required")
    target = Client(args.root, args.client, args.registry)
    paths = target.build() if args.action == "build" else target.verify()
    result = {"plugins": list(map(str, paths)), "local": str(target.local)}
    if args.client == "codex" and (target.output / "agents").is_dir():
        result["agents"] = str(target.output / "agents")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, re.error) as error:
        sys.exit(f"Client setup failed: {error}")
