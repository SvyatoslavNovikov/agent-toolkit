"""Local command-hook entrypoint. Clients supply event data on stdin only."""
import importlib.util
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from adapters.claude import protocol as claude
from adapters.cursor import protocol as cursor
from adapters.codex import protocol as codex
from clients import Client, HERE, text
from core.guards.decision import evaluate
from core.validation.frontmatter_lint import diagnostic
from workspace_open import root_path

PROTOCOLS = {"claude": claude, "cursor": cursor, "codex": codex}


def scope(project, data):
    roots = data.get("workspace_roots")
    if roots is not None and (not isinstance(roots, list) or len(roots) != 1
                              or root_path(roots[0]) != project.root):
        raise ValueError("Unexpected workspace")
    cwd = root_path(data["cwd"]) if data.get("cwd") else (
        project.root if roots else Path.cwd().resolve())
    if not cwd.is_relative_to(project.root):
        raise ValueError("Unexpected cwd")
    for folder in (cwd, *cwd.parents):
        if folder == project.root:
            break
        if (folder / ".git").exists():
            raise ValueError("Nested repository")
    return cwd


def after(project, target):
    path = (project.root / target).resolve()
    if not path.is_relative_to(project.root) or not path.is_file():
        return ""
    for folder in path.parents:
        if folder == project.root:
            break
        if (folder / ".git").exists():
            return ""
    if not path.is_relative_to(project.root / "docs"):
        return diagnostic(path)
    sys.path.insert(0, str(project.profile))
    spec = importlib.util.spec_from_file_location("project_checks",
                                                project.profile / "adapters/diagnostics.py")
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    return checks.diagnostic(project.root, path)


def handle(project, phase, data):
    protocol = PROTOCOLS[project.client]
    cwd = scope(project, data)
    if phase == "start":
        sources = [HERE / "core/rules/session.md", project.profile / "rules/session.md",
                   HERE / "adapters" / project.client / "session.md"]
        notes = [text(file) for file in sources]
        if project.application:
            notes.append("Выбранный репозиторий приложения для брифа <app> (данные): "
                         + json.dumps(project.application, ensure_ascii=False)
                         + ". Обращайся только по задаче владельца. Сохраняй cwd документации.")
        preferences = project.local / "preferences.md"
        if preferences.is_file() and preferences.resolve() == preferences:
            notes.append(f"По необходимости прочитай личные предпочтения в {preferences}.")
        else:
            notes.append("При необходимости предложи настроить локальные предпочтения по "
                         "core/rules/preferences.example.md ядра. Не создавай их без согласия.")
        return protocol.context("SessionStart", "\n".join(notes))
    if phase == "agent" and project.client == "cursor":
        return cursor.subagent(data)
    if phase == "compact" and project.client == "cursor":
        return cursor.compact(data, project.local / "reminders")
    inp = data.get("tool_input", {})
    if isinstance(inp, str):
        inp = json.loads(inp)
    if phase == "before":
        cmd = data.get("command") if project.client == "cursor" else inp.get("command")
        return protocol.permission(*evaluate(cmd, project.root, cwd, project.policy))
    if phase == "after":
        path = inp.get("file_path") or inp.get("path") or data.get("file_path")
        if not path:
            raise ValueError("Missing edited file path")
        return protocol.context("PostToolUse", after(project, str((cwd / path).resolve())))
    raise ValueError("Unsupported phase")


def main():
    client, registry, root, stamp, phase = sys.argv[1:]
    protocol = PROTOCOLS[client]
    try:
        project = Client(Path(root), client, Path(registry))
        if stamp != project.stamp or not project.output.is_dir():
            raise ValueError("Stale release")
        data = json.loads(sys.stdin.buffer.read())
        if not isinstance(data, dict):
            raise ValueError("Invalid event")
        result = handle(project, phase, data)
    except Exception:
        reason = "Проверка недоступна. Сверьте корень, привязку и выпуск через clients.py check."
        if phase in ("before", "agent"):
            result = protocol.permission("deny", reason)
        elif phase == "compact":
            result = {"user_message": reason}
        else:
            result = protocol.context("SessionStart" if phase == "start" else "PostToolUse", reason)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
