"""Bounded, read-only parsers for reviewed conversation exports.

The parsers return visible turns only. They never extract files or write an
archive. Callers still need to review the returned text before importing it.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from .records import MAX_TEXT_BYTES

FORMATS = ("chatgpt", "muse", "jsonl")
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_TOTAL_MEMBER_BYTES = 16 * 1024 * 1024
MAX_ROWS = 10_000


def _unique(pairs: list[tuple[Any, Any]]) -> dict[Any, Any]:
    result: dict[Any, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _fail("duplicate JSON key")
        result[key] = value
    return result


def _fail(message: str = "invalid export") -> ValueError:
    # Error text intentionally never includes payload content or native IDs.
    return ValueError(message)


def _json(data: bytes) -> Any:
    if len(data) > MAX_INPUT_BYTES:
        raise _fail("export exceeds the input size limit")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise _fail("export is not valid UTF-8 JSON") from None


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise _fail(f"missing or invalid {field}")
    return value


def _at(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise _fail("missing or invalid timestamp")
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            raise _fail("invalid timestamp")
        try:
            instant = datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise _fail("invalid timestamp") from None
    else:
        text = value.strip()
        if not text:
            raise _fail("invalid timestamp")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            instant = datetime.fromisoformat(text)
        except ValueError:
            raise _fail("invalid timestamp") from None
        if instant.tzinfo is None:
            raise _fail("timestamp must include a timezone")
        instant = instant.astimezone(timezone.utc)
    return instant.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(parts: Any) -> str | None:
    if not isinstance(parts, list):
        raise _fail("invalid message content")
    strings = [part for part in parts if isinstance(part, str)]
    if not strings:
        return None
    value = "".join(strings).strip()
    if not value:
        return None
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise _fail("message exceeds the text size limit")
    return value


def _text_value(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise _fail("message exceeds the text size limit")
        return text
    return _text(value)


def _row(thread: str, role: str, text: str, key: str, at: str) -> dict[str, str]:
    if role not in ("user", "assistant"):
        raise _fail("unsupported message role")
    return {
        "thread": _id(thread, "thread"),
        "role": role,
        "text": text,
        "key": _id(key, "turn id"),
        "at": at,
    }


def _zip_member(data: bytes, *, manifest: bool) -> bytes:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (OSError, zipfile.BadZipFile, RuntimeError):
        raise _fail("invalid export archive") from None
    if not infos or len(infos) > MAX_ROWS:
        raise _fail("invalid export archive")
    total = 0
    choices: list[zipfile.ZipInfo] = []
    for info in infos:
        name = info.filename
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name:
            raise _fail("unsafe archive path")
        if info.is_dir() or info.flag_bits & 0x1:
            continue
        if info.file_size < 0 or info.file_size > MAX_MEMBER_BYTES:
            raise _fail("archive member exceeds the size limit")
        total += info.file_size
        if total > MAX_TOTAL_MEMBER_BYTES:
            raise _fail("archive exceeds the size limit")
        base = path.name.lower()
        if (manifest and base == "manifest.json") or (
            not manifest and base == "conversations.json"
        ):
            choices.append(info)
    if len(choices) != 1:
        raise _fail("expected exactly one export manifest")
    try:
        payload = archive.read(choices[0])
    except (OSError, RuntimeError, zipfile.BadZipFile):
        raise _fail("cannot read export member") from None
    if len(payload) > MAX_MEMBER_BYTES:
        raise _fail("export member exceeds the size limit")
    return payload


def _payload(data: bytes, *, manifest: bool) -> bytes:
    if len(data) > MAX_INPUT_BYTES:
        raise _fail("export exceeds the input size limit")
    if data[:2] == b"PK":
        return _zip_member(data, manifest=manifest)
    return data


def _chatgpt(data: bytes) -> list[dict[str, str]]:
    root = _json(_payload(data, manifest=False))
    if not isinstance(root, list) or len(root) > MAX_ROWS:
        raise _fail("expected a bounded conversations array")
    output: list[dict[str, str]] = []
    for conversation in root:
        if not isinstance(conversation, dict):
            raise _fail("invalid conversation")
        thread = _id(conversation.get("id"), "conversation id")
        mapping = conversation.get("mapping")
        current = conversation.get("current_node")
        if not isinstance(mapping, dict) or not isinstance(current, str) or current not in mapping:
            raise _fail("conversation branch is incomplete")
        branch: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        node_id: str | None = current
        while node_id is not None:
            if node_id in seen or node_id not in mapping or not isinstance(mapping[node_id], dict):
                raise _fail("conversation branch is malformed")
            seen.add(node_id)
            node = mapping[node_id]
            branch.append((node_id, node))
            parent = node.get("parent")
            if parent is not None and not isinstance(parent, str):
                raise _fail("conversation branch is malformed")
            node_id = parent
            if len(branch) > MAX_ROWS:
                raise _fail("conversation branch exceeds the row limit")
        for node_id, node in reversed(branch):
            message = node.get("message")
            if message is None:
                continue
            if not isinstance(message, dict):
                raise _fail("invalid visible message")
            author = message.get("author")
            role = author.get("role") if isinstance(author, dict) else None
            if role not in ("user", "assistant"):
                continue
            metadata = message.get("metadata")
            if isinstance(metadata, dict) and any(
                metadata.get(flag) is True
                for flag in (
                    "is_visually_hidden",
                    "is_visually_hidden_from_conversation",
                    "is_hidden",
                    "is_hidden_from_conversation",
                    "is_control",
                )
            ):
                continue
            if (
                message.get("hidden") is True
                or message.get("is_visually_hidden_from_conversation") is True
            ):
                continue
            channel = message.get("channel")
            if channel is not None and channel != "final":
                continue
            recipient = message.get("recipient")
            if recipient not in (None, "all"):
                continue
            content = message.get("content")
            if not isinstance(content, dict) or content.get("content_type") not in (
                "text",
                "multimodal_text",
            ):
                continue
            text = _text(content.get("parts"))
            if text is None:
                continue
            key = message.get("id") or node.get("id") or node.get("node_id") or node_id
            output.append(
                _row(thread, role, text, _id(key, "message id"), _at(message.get("create_time")))
            )
            if len(output) > MAX_ROWS:
                raise _fail("export exceeds the row limit")
    return output


def _main_turn(turn: dict) -> bool:
    """An explicit hidden flag always wins over a main-channel label."""
    if turn.get("channels") != ["main"] or turn.get("channel") not in (None, "main", "final"):
        return False
    metadata = turn.get("metadata") or {}
    if not isinstance(metadata, dict) or turn.get("recipient") not in (None, "all"):
        return False
    flags = ("hidden", "is_hidden", "is_control", "analysis", "is_analysis", "is_visually_hidden")
    return not any(turn.get(name) or metadata.get(name) for name in flags)


def _muse(data: bytes) -> list[dict[str, str]]:
    root = _json(_payload(data, manifest=True))
    if (
        not isinstance(root, dict)
        or not isinstance(root.get("turns"), list)
        or len(root["turns"]) > MAX_ROWS
    ):
        raise _fail("expected a bounded turns manifest")
    default_thread = root.get("thread_id", root.get("conversation_id", "muse"))
    output = []
    for turn in root["turns"]:
        if not isinstance(turn, dict):
            raise _fail("invalid turn")
        if not _main_turn(turn):
            continue
        role = turn.get("role")
        if role not in ("user", "assistant"):
            continue
        content = turn.get("content")
        text = _text_value(content)
        if not text:
            continue
        thread = turn.get("thread_id", default_thread)
        output.append(_row(thread, role, text, turn.get("turn_id"), _at(turn.get("created_at"))))
        if len(output) > MAX_ROWS:
            raise _fail("export exceeds the row limit")
    return output


def _jsonl(data: bytes) -> list[dict[str, str]]:
    if len(data) > MAX_INPUT_BYTES:
        raise _fail("export exceeds the input size limit")
    output = []
    lines = data.splitlines()
    if len(lines) > MAX_ROWS:
        raise _fail("export exceeds the row limit")
    for line in lines:
        if not line.strip():
            continue
        item = _json(line)
        if not isinstance(item, dict):
            raise _fail("each JSONL line must be an object")
        if not _main_turn(item):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        text_value = item.get("text", item.get("content"))
        text = _text_value(text_value)
        if not text:
            continue
        thread = item.get("thread", item.get("thread_id", item.get("conversation_id")))
        key = item.get("key", item.get("turn_id", item.get("message_id", item.get("id"))))
        at = item.get("at", item.get("created_at", item.get("timestamp")))
        output.append(_row(thread, role, text, key, _at(at)))
    return output


def parse_export(format_name: str, data: bytes) -> list[dict[str, str]]:
    """Parse one supported export into visible, reviewable turns."""

    if format_name not in FORMATS or not isinstance(data, bytes):
        raise _fail("unsupported export format")
    if format_name == "chatgpt":
        return _chatgpt(data)
    if format_name == "muse":
        return _muse(data)
    return _jsonl(data)
