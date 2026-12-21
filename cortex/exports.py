"""Bounded, read-only parsers for reviewed conversation exports.

The parsers return visible turns only. They never extract files or write an
archive. Callers still need to review the returned text before importing it.
"""

from __future__ import annotations

import io
import json
import math
import re
import stat
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from .records import MAX_TEXT_BYTES

FORMATS = ("chatgpt", "muse", "jsonl")
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_TOTAL_MEMBER_BYTES = 16 * 1024 * 1024
MAX_ROWS = 10_000
MAX_CHATGPT_ENTRIES = 100_000


class MissingTimestamp(ValueError):
    """A visible turn with no time can be explicitly omitted during review."""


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


def _members(archive: zipfile.ZipFile, limit: int) -> list[zipfile.ZipInfo]:
    infos = archive.infolist()
    if not infos or len(infos) > limit:
        raise _fail(f"expected a ZIP with 1 to {limit} entries")
    for info in infos:
        path = PurePosixPath(info.filename)
        if path.is_absolute() or ".." in path.parts or "\\" in info.filename:
            raise _fail("unsafe archive path")
    return infos


def chatgpt_parts(archive: zipfile.ZipFile) -> tuple[list[zipfile.ZipInfo], int | None]:
    """Return an ordered series and its first number, or None for an unnumbered file."""
    parts = {}
    directory = None
    for info in _members(archive, MAX_CHATGPT_ENTRIES):
        path = PurePosixPath(info.filename)
        match = re.fullmatch(r"conversations(?:[-_]?([0-9]{1,6}))?\.json", path.name.lower())
        if not match:
            continue
        if (
            (directory is not None and path.parent != directory)
            or info.is_dir()
            or (info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16))
        ):
            raise _fail("ambiguous or unreadable conversation files")
        directory = path.parent
        index = int(match[1]) if match[1] else -1
        if index in parts:
            raise _fail("duplicate conversation file")
        parts[index] = info
    if not parts:
        raise _fail("missing conversation files")
    if -1 in parts:
        if len(parts) != 1:
            raise _fail("mixed conversation files")
        return [parts[-1]], None
    start = min(parts)
    if start not in (0, 1) or max(parts) - start + 1 != len(parts):
        raise _fail("incomplete numbered conversation files")
    return [parts[n] for n in sorted(parts)], start


def _payloads(data: bytes, *, manifest: bool) -> list[bytes]:
    if len(data) > MAX_INPUT_BYTES:
        raise _fail("export exceeds the input size limit")
    if data[:2] != b"PK":
        return [data]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if manifest:
                infos = _members(archive, MAX_ROWS)
                parts = [
                    i for i in infos if PurePosixPath(i.filename).name.lower() == "manifest.json"
                ]
                if len(parts) != 1 or parts[0].flag_bits & 1 or parts[0].is_dir():
                    raise _fail("expected exactly one export manifest")
            else:
                parts, _ = chatgpt_parts(archive)
            checked = infos if manifest else parts
            member_limit = MAX_MEMBER_BYTES if manifest else MAX_INPUT_BYTES
            if any(i.file_size > member_limit for i in checked):
                raise _fail("archive member exceeds the size limit")
            if sum(i.file_size for i in checked) > MAX_TOTAL_MEMBER_BYTES:
                raise _fail("archive exceeds the size limit")
            return [archive.read(part) for part in parts]
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error):
        raise _fail("invalid export archive") from None


_HIDDEN = (
    "hidden",
    "is_hidden",
    "is_hidden_from_conversation",
    "is_visually_hidden",
    "is_visually_hidden_from_conversation",
    "is_control",
    "is_user_system_message",
    "analysis",
    "is_analysis",
)


def _visible(message: dict, channel: str) -> bool:
    metadata = message.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        return False
    for layer in (message, metadata or {}):
        if any(layer.get(flag) for flag in _HIDDEN):
            return False
        if layer.get("channel") not in (None, channel) or layer.get("recipient") not in (
            None,
            "all",
        ):
            return False
    return True


def _chatgpt(data: bytes) -> list[dict[str, str]]:
    conversations = []
    for part in _payloads(data, manifest=False):
        root = _json(part)
        if not isinstance(root, list) or len(root) + len(conversations) > MAX_ROWS:
            raise _fail("expected a bounded conversations array")
        conversations.extend(root)
    rows, _ = chatgpt_rows(conversations)
    return rows


def chatgpt_rows(root: list, *, skip_undated: bool = False) -> tuple[list[dict[str, str]], int]:
    """Use the same branch and visibility rules for direct import and private review."""
    output: list[dict[str, str]] = []
    undated = 0
    for conversation in root:
        if not isinstance(conversation, dict):
            raise _fail("invalid conversation")
        if conversation.get("current_node") is None and conversation.get("mapping") == {}:
            continue
        thread = _id(
            conversation.get("id") or conversation.get("conversation_id"), "conversation id"
        )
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
            if not _visible(message, "final"):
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
            if message.get("create_time") is None:
                if not skip_undated:
                    raise MissingTimestamp("visible message has no timestamp")
                undated += 1
                continue
            key = message.get("id") or node.get("id") or node.get("node_id") or node_id
            output.append(
                _row(thread, role, text, _id(key, "message id"), _at(message.get("create_time")))
            )
            if len(output) > MAX_ROWS:
                raise _fail("export exceeds the row limit")
    return output, undated


def _main_turn(turn: dict) -> bool:
    """An explicit hidden flag always wins over a main-channel label."""
    if turn.get("channels") != ["main"] or turn.get("channel") not in (None, "main", "final"):
        return False
    return _visible(turn, "main")


def _muse(data: bytes) -> list[dict[str, str]]:
    root = _json(_payloads(data, manifest=True)[0])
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
