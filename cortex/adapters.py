"""Pure parsers for public agent hook payloads.

Adapters only inspect the JSON object supplied by a hook. They never open a
transcript, inspect a directory, or use a path, source, or project value from
the event. The caller supplies those enrollment values separately.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

ADAPTERS = ("codex", "claude", "gemini", "cursor", "antigravity", "generic")
_OUTPUT_KEYS = ("thread", "role", "text", "key", "at")


def _string(payload: dict[str, Any], name: str) -> str | None:
    value = payload.get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _utc(payload: dict[str, Any]) -> str | None:
    """Return a normalized UTC timestamp, or None for absent/invalid values."""

    value = _string(payload, "at") or _string(payload, "timestamp")
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(None):
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _visible_event(payload: dict[str, Any]) -> bool:
    """Reject subagent, hidden, and analysis payloads before parsing text."""

    if any(
        payload.get(name)
        for name in ("agent_id", "agent_type", "subagent_id", "subagent_type", "subagent")
    ):
        return False
    return not any(
        payload.get(name)
        for name in (
            "is_subagent",
            "isSubagent",
            "hidden",
            "is_hidden",
            "analysis",
            "is_analysis",
            "hidden_reasoning",
        )
    )


def _result(
    thread: str | None, role: str, text: str | None, key: str | None, at: str | None
) -> dict[str, Any] | None:
    if thread is None or text is None or role not in {"user", "assistant"}:
        return None
    return {"thread": thread, "role": role, "text": text, "key": key, "at": at}


def _generic(payload: dict[str, Any]) -> dict[str, Any] | None:
    if set(payload) != set(_OUTPUT_KEYS):
        return None
    thread = _string(payload, "thread")
    role = payload.get("role")
    text = _string(payload, "text")
    key = _string(payload, "key")
    at = _utc(payload)
    if (
        thread is None
        or not isinstance(role, str)
        or role not in {"user", "assistant"}
        or text is None
        or key is None
        or key == thread
        or at is None
    ):
        return None
    return {"thread": thread, "role": role, "text": text, "key": key, "at": at}


def _codex(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = _string(payload, "hook_event_name")
    thread = _string(payload, "session_id")
    key = _string(payload, "turn_id")
    if event == "UserPromptSubmit":
        return _result(thread, "user", _string(payload, "prompt"), key, _utc(payload))
    if event == "Stop":
        return _result(
            thread, "assistant", _string(payload, "last_assistant_message"), key, _utc(payload)
        )
    return None


def _claude(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = _string(payload, "hook_event_name")
    thread = _string(payload, "session_id")
    # The documented prompt and Stop payloads do not expose a per-message ID.
    if event == "UserPromptSubmit":
        return _result(thread, "user", _string(payload, "prompt"), None, _utc(payload))
    if event == "Stop":
        return _result(
            thread, "assistant", _string(payload, "last_assistant_message"), None, _utc(payload)
        )
    return None


def _gemini(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = _string(payload, "hook_event_name")
    thread = _string(payload, "session_id")
    if event == "BeforeAgent":
        return _result(thread, "user", _string(payload, "prompt"), None, _utc(payload))
    if event == "AfterAgent":
        return _result(
            thread, "assistant", _string(payload, "prompt_response"), None, _utc(payload)
        )
    return None


def _cursor(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = _string(payload, "hook_event_name")
    thread = _string(payload, "conversation_id") or _string(payload, "session_id")
    key = _string(payload, "generation_id")
    if event == "beforeSubmitPrompt":
        return _result(thread, "user", _string(payload, "prompt"), key, _utc(payload))
    if event == "afterAgentResponse":
        return _result(thread, "assistant", _string(payload, "text"), key, _utc(payload))
    # afterAgentThought is hidden reasoning and is intentionally excluded.
    return None


def _antigravity(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = _string(payload, "hookEventName") or _string(payload, "hook_event_name")
    thread = _string(payload, "conversationId") or _string(payload, "conversation_id")
    if payload.get("rootConversationId", thread) != thread:
        return None
    # An invocation number is not a stable message ID. Model loops can
    # repeat lastUserInput across several iterations of the same turn.
    key = None
    # Official Antigravity hook docs expose lastUserInput on PreInvocation and
    # PostInvocation. They do not expose final assistant text on a public hook.
    if event in {"PreInvocation", "PostInvocation"}:
        return _result(thread, "user", _string(payload, "lastUserInput"), key, _utc(payload))
    return None


def parse(adapter: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Parse one enrolled hook event into Cortex's visible-message shape."""

    if adapter not in ADAPTERS or not isinstance(payload, dict):
        return None
    if adapter == "generic":
        return _generic(payload)
    if not _visible_event(payload):
        return None
    parser = {
        "codex": _codex,
        "claude": _claude,
        "gemini": _gemini,
        "cursor": _cursor,
        "antigravity": _antigravity,
    }[adapter]
    return parser(payload)
