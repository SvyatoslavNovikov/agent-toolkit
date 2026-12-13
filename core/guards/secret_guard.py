"""Detect literal credentials and explicitly staged export paths."""
import re
from .command_parse import git_paths, segments

LITERAL = r"\s*=\s*['\"]?[A-Za-z0-9_\-\.]{10,}"
GENERIC_SECRET = re.compile(r"\b[A-Z][A-Z0-9_]*(TOKEN|SECRET|PASSWORD|API_KEY)" + LITERAL)
AUTH_HEADER_LITERAL = re.compile(r"(Bearer|PrivateToken)\s+[A-Za-z0-9_\-\.]{15,}")


def check(command: str, config: dict) -> str | None:
    names = [re.escape(n) for n in config["secret_env"]]
    named = re.compile(r"\b(" + "|".join(names) + r")" + LITERAL) if names else None
    if GENERIC_SECRET.search(command) or (named and named.search(command)):
        return (
            "Похоже на хардкод токена прямо в команде. Используйте переменную окружения "
            "(в PowerShell: $env:ИМЯ), не значение литералом."
        )

    if AUTH_HEADER_LITERAL.search(command):
        return (
            "В команде похоже на настоящее значение заголовка Authorization "
            "(Bearer/PrivateToken ...). Не печатать и не коммитить токены."
        )

    dirs = [d.strip("/") for d in config["export_dirs"] if d.strip("/")]
    if dirs:
        dirs_re = re.compile(r"(^|/)(" + "|".join(re.escape(d) for d in dirs) + r")(/|$)")
        # Только пути-аргументы git add/commit, а не упоминания в тексте коммита или here-doc.
        found = [
            path
            for seg in segments(command)
            for path in git_paths(seg)[1]
            if dirs_re.search(path.replace("\\", "/"))
        ]
        if found:
            return (
                "Команда добавляет в git каталог сырых выгрузок ("
                + ", ".join(dirs)
                + "): они в .gitignore намеренно и могут содержать чувствительные данные. "
                "Если это осознанно — уберите путь из команды и спросите пользователя."
            )

    return None
