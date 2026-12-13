"""Shared shell policy. Never run or echo the inspected command."""
import re
from core.config.guards import validate
from . import external_write_guard, secret_guard


def evaluate(command, root, cwd, policy):
    if not isinstance(command, str) or not command.strip():
        return "deny", "Отсутствует команда для проверки."
    try:
        config = validate(policy)
        reason = secret_guard.check(command, config)
        if reason:
            return "deny", reason
        reason = external_write_guard.check(command, root, str(cwd), config)
        if reason:
            return "ask", reason + " Требуется явное подтверждение пользователя."
        return "allow", ""
    except (OSError, ValueError, re.error, RuntimeError):
        return "deny", "Не удалось проверить команду или настройки защиты."
