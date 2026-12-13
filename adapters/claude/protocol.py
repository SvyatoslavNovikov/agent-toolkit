"""Claude Code JSON adapter. No allow override on a passing check."""


def permission(action, reason):
    if action == "allow":
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
            "permissionDecision": action, "permissionDecisionReason": reason}}


def context(event, message):
    if not message:
        return {}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
