"""Exercise actual local plugins in disposable CODEX_HOME without signing in."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def check(entry):
    with tempfile.TemporaryDirectory(prefix="atk-check-") as work:
        lab = Path(work)
        home = lab / "home"
        home.mkdir()
        catalog = lab / "catalog"
        manifest = catalog / ".agents/plugins/marketplace.json"
        manifest.parent.mkdir(parents=True)
        plugins, skills = [], []
        for source in map(Path, entry["plugins"]):
            name = json.loads((source / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))["name"]
            if name in ("", ".", "..") or not name.replace("-", "").isalnum():
                raise ValueError("Invalid plugin name")
            shutil.copytree(source, catalog / name)
            skills.extend(name + ":" + s.parent.name for s in source.glob("skills/*/SKILL.md"))
            plugins.append({"name": name, "source": {"source": "local", "path": "./" + name},
                            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}})
        manifest.write_text(json.dumps({"name": "atk-local", "interface": {"displayName": "Local"},
                                        "plugins": plugins}), encoding="utf-8")

        def cli(*args):
            proc = subprocess.run(["codex", *args], cwd=lab, capture_output=True, timeout=40,
                                  encoding="utf-8", env=dict(os.environ, CODEX_HOME=str(home)))
            if proc.returncode:
                raise RuntimeError(proc.stderr[:500])
            return proc.stdout

        cli("plugin", "marketplace", "add", "./catalog", "--json")
        for p in plugins:
            cli("plugin", "add", p["name"] + "@atk-local", "--json")
        config = home / "config.toml"
        prefix = config.read_text(encoding="utf-8").split("[plugins.")[0]
        flags = "".join('[plugins."' + p["name"] + '@atk-local"]\nenabled = false\n' for p in plugins)
        config.write_text(prefix + flags, encoding="utf-8")
        (home / "atk.config.toml").write_text(flags.replace("false", "true"), encoding="utf-8")
        for args in ([], ["--profile", "atk"]):
            output = cli(*args, "debug", "prompt-input", "probe")
            json.loads(output)
            found = sorted(s for s in skills if s in output)
            if not skills or found != (sorted(skills) if args else []):
                raise RuntimeError("Unexpected skills: " + str(found))
            print("profile" if args else "default", found)

        spec = Path(entry["profile"]) / "profile.json"
        if json.loads(spec.read_text(encoding="utf-8")).get("codex_roles") is not True:
            return

        # A standalone agents directory is separate from plugin discovery.
        from adapters.codex.roles import agents
        target = home / "agents"
        target.mkdir(exist_ok=True)
        expected = {}
        for fields, toml in agents(Path(entry["core"]), Path(entry["profile"])):
            name = fields["name"]
            expected[name] = (fields["model"], fields["model_reasoning_effort"])
            (target / (name + ".toml")).write_text(toml, encoding="utf-8", newline="\n")
        output = cli("--profile", "atk", "debug", "prompt-input", "probe")
        # debug prompt-input exposes each role in a separate block of the tool instructions.
        prompt = output.replace("\\n", "\n")
        for name, (model, effort) in expected.items():
            block = re.search(r"(?m)^" + re.escape(name) + r": \{\n([\s\S]*?)\n\}", prompt)
            if not block or not all(f"`{value}`" in block[1] for value in (model, effort)):
                raise RuntimeError(f"Cannot confirm Codex role settings: {name}")
        print("custom agents", sorted(expected))
