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


def _visible_event(payload: dict[str, Any], adapter: str) -> bool:
    """Reject subagent, hidden, and analysis payloads before parsing text."""

    # Claude Code sets agent_type on named top-level sessions too. A child
    # carries its own agent_id. Keep the stricter rule for other hosts.
    if payload.get("agent_type") and adapter != "claude":
        return False
    if any(payload.get(name) for name in ("agent_id", "subagent_id", "subagent_type", "subagent")):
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


# A T3-initiated turn can arrive with application instructions before the
# prompt and a machine description after it. Neither belongs in a memory.
_TOOL_NOTICE = (
    "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]"
)


def _without_metadata(text: str) -> str:
    # Only trim complete suffix blocks. Quoted examples inside prose stay intact.
    for _ in range(4):
        for tag in ("runtime_info", "workspace_folders"):
            if text.endswith(f"</{tag}>"):
                start, separator, _ = text.rpartition(f"<{tag}>")
                if not separator:
                    return "/cortex temporary"
                text = start.rstrip()
                break
        else:
            return text
    return "/cortex temporary"


def _prompt(text: str) -> str:
    """Recognize host wrappers before checking privacy controls.

    A damaged envelope could hide a hold. Treat it like a temporary hold
    on just that thread, without dropping subsequent events from other threads.
    """
    hold = "/cortex temporary"
    wrapped = text.startswith("<t3_code_instructions>")
    if wrapped:
        _, end, text = text.partition("</t3_code_instructions>")
        if not end or not text.strip().startswith("<user_request>"):
            return hold
        text = text.strip()

    text = _without_metadata(text)
    if text.startswith("<USER_REQUEST>"):
        body, end, extra = text.removeprefix("<USER_REQUEST>").partition("</USER_REQUEST>")
        if not end or extra.strip() or "<USER_REQUEST>" in body:
            return hold
        text = _without_metadata(body.strip())
    if text.startswith("<user_request>"):
        body, end, extra = text.removeprefix("<user_request>").partition("</user_request>")
        if end:
            if extra.strip() or "<user_request>" in body:
                return hold
            text = _without_metadata(body.strip())
        elif wrapped or _TOOL_NOTICE in text:
            return hold
        # A literal opening tag on its own is also legitimate user prose.
    text = text.removeprefix(_TOOL_NOTICE).strip()
    if not text or text.startswith(
        ("<t3_code_instructions>", "<runtime_info>", "<workspace_folders>")
    ):
        return hold
    return text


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
    # Newer builds expose a shared prompt_id. The writer scopes keys by role.
    key = _string(payload, "prompt_id")
    if event == "UserPromptSubmit":
        return _result(thread, "user", _string(payload, "prompt"), key, _utc(payload))
    if event == "Stop":
        return _result(
            thread, "assistant", _string(payload, "last_assistant_message"), key, _utc(payload)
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
    for name in ("rootConversationId", "root_conversation_id"):
        root = payload.get(name)
        if root is not None and (not isinstance(root, str) or root.strip() not in ("", thread)):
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
    if not _visible_event(payload, adapter):
        return None
    parser = {
        "generic": _generic,
        "codex": _codex,
        "claude": _claude,
        "gemini": _gemini,
        "cursor": _cursor,
        "antigravity": _antigravity,
    }[adapter]
    event = parser(payload)
    if event and event["role"] == "user":
        event["text"] = _prompt(event["text"])
    return event
