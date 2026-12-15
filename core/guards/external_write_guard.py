"""Classify likely external writes without executing the inspected command."""
import re
from pathlib import Path
from .command_parse import powershell_script, python_target, segments

HTTP_WRITE_RE = re.compile(
    r"""(["'](POST|PUT|PATCH|DELETE)["']|-Method\s+["']?(Post|Put|Patch|Delete)\b|-X\s*(POST|PUT|PATCH|DELETE)\b"""
    r"""|--request\s+(POST|PUT|PATCH|DELETE)\b|\b(requests|httpx)\.(post|put|patch|delete)\(|\._(post|put|delete)\()""",
    re.IGNORECASE,
)
CURL_WRITE_RE = re.compile(r"(^|\s)(-d|--data\S*|-F|--form|-T|--upload-file)(\s|=|$)")
HTTP_CLIENTS = {"curl", "invoke-restmethod", "invoke-webrequest", "irm", "iwr"}


class Confirm(Exception):
    """External change requires explicit confirmation."""


class Rules:
    def __init__(self, root: Path, config: dict[str, list[str]]):
        self.root = root
        self.hosts = "|".join(f"(?:{h})" for h in config["write_hosts"])
        self.apply_scripts = {p.replace("\\", "/").removeprefix("./") for p in config["apply_scripts"]}
        self.client_stems = [Path(p).stem for p in config["client_files"]]
        self.methods = self.client_write_methods(config["client_files"])

    def client_write_methods(self, files: list[str]) -> set[str]:
        """Методы клиентов, которые пишут: тело содержит _post/_put/_delete или POST/PUT/DELETE."""
        names: set[str] = set()
        for client in files:
            try:
                file = (self.root / client).resolve()
                if not file.is_relative_to(self.root):
                    raise ValueError("Client outside root")
                text = file.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError("Configured client is unavailable") from exc
            for match in re.finditer(r"^    def (\w+)\(.*?(?=^    def |\Z)", text, re.S | re.M):
                name = match.group(1)
                if name.startswith(("_", "get_", "search_")):  # поиск бывает POST-ом, но это чтение
                    continue
                if re.search(r"self\._(post|put|delete)\(|[\"'](POST|PUT|PATCH|DELETE)[\"']", match.group(0)):
                    names.add(name)
        return names

    def mentions_system(self, text: str) -> bool:
        if self.hosts and re.search(self.hosts, text):
            return True
        return any(stem in text for stem in self.client_stems)

    def writes_found(self, text: str) -> str | None:
        """Первая найденная примета записи в коде скрипта."""
        if self.methods:
            m = re.search(r"\.(" + "|".join(sorted(self.methods)) + r")\(", text)
            if m:
                return f"вызов {m.group(1)}()"
        m = HTTP_WRITE_RE.search(text)
        if m and self.mentions_system(text):
            return f"запрос на запись ({m.group(0).strip()})"
        return None


def resolve(path: str, cwd: str, root: Path) -> Path | None:
    for base in (Path(cwd or root), root):
        candidate = Path(path) if Path(path).is_absolute() else base / path
        try:
            candidate = candidate.resolve()
            candidate.relative_to(root)
        except (OSError, ValueError):
            continue
        if candidate.is_file():
            return candidate
    return None


def check_script(script: Path, args: list[str], rules: Rules) -> None:
    rel = script.relative_to(rules.root).as_posix()
    if rel in rules.apply_scripts:
        if "--apply" in args:
            raise Confirm(f"Запись во внешнюю систему: {rel} с --apply.")
        return
    text = script.read_text(encoding="utf-8-sig", errors="replace")
    if "--dry-run" in args and "--dry-run" in text:
        return
    found = rules.writes_found(text)
    if found:
        raise Confirm(f"Скрипт {rel} пишет во внешнюю систему ({found}).")


def check(command: str, root: Path, cwd: str, config: dict) -> str | None:
    rules = Rules(root, config)
    try:
        inspect_command(command, root, cwd, rules)
    except Confirm as exc:
        return str(exc)
    return None


def inspect_command(command: str, root: Path, cwd: str, rules: Rules) -> None:
    for seg in segments(command):
        kind, target, args = python_target(seg)
        if kind == "script" and target and "--apply" in args:
            filename = target.replace("\\", "/").split("/")[-1].lower()
            if (filename == "atk.py" and "run" in args) or filename.endswith("_cli.py"):
                raise Confirm("Запись через интеграцию с --apply.")
        if not (rules.hosts or rules.apply_scripts or rules.client_stems):
            continue
        if kind == "script" and target:
            script = resolve(target, cwd, root)
            if script is not None:
                check_script(script, args, rules)
        elif kind in ("code", "stdin") and target:
            found = rules.writes_found(target)
            if found:
                raise Confirm(f"Python-код в команде пишет во внешнюю систему ({found}).")

        ps1 = powershell_script(seg)
        if ps1 and rules.hosts:
            script = resolve(ps1, cwd, root)
            if script is not None:
                text = script.read_text(encoding="utf-8-sig", errors="replace")
                if re.search(rules.hosts, text) and HTTP_WRITE_RE.search(text):
                    raise Confirm(f"Скрипт {script.relative_to(root).as_posix()} пишет во внешнюю систему.")

        if seg.exe in HTTP_CLIENTS and rules.hosts and re.search(rules.hosts, seg.text):
            if HTTP_WRITE_RE.search(seg.text) or (seg.exe == "curl" and CURL_WRITE_RE.search(seg.text)):
                raise Confirm("Прямой HTTP-запрос на запись во внешнюю систему.")
