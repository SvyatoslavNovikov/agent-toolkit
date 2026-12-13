"""Exercise actual local plugins in disposable CODEX_HOME without signing in."""
import json
import os
from pathlib import Path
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
