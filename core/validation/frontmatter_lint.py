"""Validate agent and skill frontmatter in source trees and built plugins."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = re.compile(r"(^|/)(\.claude|\.cursor|plugin|optional/[^/]+|integrations/[^/]+)/(agents/[^/]+\.md|skills/[^/]+/SKILL\.md)$")
KEY = re.compile(r"^([A-Za-z][\w-]*):(?:\s+(.*))?$")

try:
    import yaml
except ImportError:  # без PyYAML остаётся построчная проверка
    yaml = None


def is_target(path: Path) -> bool:
    return bool(TARGET.search(path.as_posix()))


def frontmatter(text: str) -> tuple[str, int] | None:
    """Текст заголовка и номер его первой строки в файле, либо None."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for n, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "\n".join(lines[1:n]), 2
    return None


def plain_value_issue(value: str) -> str | None:
    """Чем однострочное значение без кавычек ломает YAML."""
    if not value or value[0] in "'\"|>":
        return None
    if value[0] in "&*!%@`{[":
        return f"значение начинается с «{value[0]}»: взять в кавычки"
    if ": " in value or value.endswith(":"):
        return "в значении без кавычек «: », YAML примет это за новый ключ: заменить на тире или запятую либо взять значение в кавычки"
    if " #" in value:
        return "в значении без кавычек « #», дальше YAML считает комментарий: взять в кавычки"
    return None


def lint_text(text: str, path: Path) -> list[tuple[int, str]]:
    fm = frontmatter(text)
    if fm is None:
        return [(1, "нет заголовка между строками «---»: агент или скилл не зарегистрируется")]
    body, first = fm
    issues: list[tuple[int, str]] = []
    keys: dict[str, str] = {}
    for n, line in enumerate(body.splitlines(), start=first):
        m = KEY.match(line)
        if not m:
            continue
        key, value = m.group(1), (m.group(2) or "").strip()
        keys[key] = value
        problem = plain_value_issue(value)
        if problem:
            issues.append((n, f"{key}: {problem}"))
    if yaml is not None and not issues:
        try:
            data = yaml.safe_load(body)
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            line = first + mark.line if mark else first
            return [(line, f"YAML не разбирается: {getattr(e, 'problem', None) or e}")]
        if not isinstance(data, dict):
            return [(first, "заголовок не является набором «ключ: значение»")]
        keys = {k: v.strip() if isinstance(v, str) else "" for k, v in data.items()}
    for key in ("name", "description"):
        if not keys.get(key):
            issues.append((first, f"нет поля «{key}»"))
    expected = path.parent.name if path.name == "SKILL.md" else path.stem
    if keys.get("name") and keys["name"] != expected:
        issues.append((first, f"name «{keys['name']}» не совпадает с именем файла или каталога «{expected}»"))
    return issues


def lint_file(path: Path) -> list[tuple[int, str]]:
    return lint_text(path.read_text(encoding="utf-8"), path)


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def diagnostic(path: Path) -> str:
    if not path.is_file() or not is_target(path):
        return ""
    issues = lint_file(path)
    return "\n".join(f"{rel(path)}: строка {line}: {msg}" for line, msg in issues)


def all_targets(root: Path = ROOT) -> list[Path]:
    bases = [root, root / "plugin", root / ".claude", root / ".cursor", *sorted((root / "optional").glob("*/")),
             *sorted((root / "integrations").glob("*/"))]
    return [p for base in bases for pat in ("agents/*.md", "skills/*/SKILL.md") for p in sorted(base.glob(pat))]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    files = all_targets(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT)
    if not files:
        sys.exit("No component files")
    errors = [f"{rel(p)}:{line}: {msg}" for p in files for line, msg in lint_file(p)]
    print("\n".join(errors) or "OK")
    sys.exit(int(bool(errors)))
