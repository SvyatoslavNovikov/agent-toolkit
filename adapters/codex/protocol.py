"""Codex has no interactive ask decision for PreToolUse."""


def permission(action, reason):
    if action == "allow":
        return {}
    if action == "ask":
        reason += " Codex не поддерживает ask. Выполнение остановлено."
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
            "permissionDecision": "deny", "permissionDecisionReason": reason}}
