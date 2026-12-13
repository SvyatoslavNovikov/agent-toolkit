"""Cursor protocol and client-specific optional checks."""
import hashlib
import re


def permission(action, reason):
    if action == "allow":
        return {"permission": "allow"}
    return {"permission": action, "agent_message": reason, "user_message": reason}


def context(event, message):
    return {"additional_context": message} if message else {}


def subagent(data):
    if data.get("subagent_type") not in ("generalPurpose", "general-purpose"):
        return permission("allow", "")
    if re.match(r"^(grok|composer)(?:[-.\[]|$)", str(data.get("subagent_model", "")), re.I):
        return permission("allow", "")
    return permission("deny", "Укажите согласованную модель Grok или Composer.")


def compact(data, state):
    usage = data.get("context_usage_percent")
    sid = data.get("conversation_id") or data.get("session_id")
    if not sid or not isinstance(usage, (float, int)) or not 70 <= usage <= 100:
        return {}
    state.mkdir(parents=True, exist_ok=True)
    marker = state / hashlib.sha256(str(sid).encode()).hexdigest()
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return {}
    return {"user_message": f"Контекст заполнен на {int(usage)}%. Предложите handoff."}
