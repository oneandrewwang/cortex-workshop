"""Lesson 1. Decide what a reader is allowed to remember."""

import hashlib
import json
import re
from datetime import datetime
from typing import BinaryIO

IDENTITY = ("project", "source", "thread", "key")
FIELDS = {*IDENTITY, "role", "at", "text"}
MAX_ROWS = 1_000
MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024


def encode(value: object) -> bytes:
    """Use the same representation for hashing, measuring and printing."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def slug(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("expected a lowercase identifier of 1 to 64 characters")
    return value


def validate(record: dict) -> None:
    # An allowlist prevents accidental ingestion of extra transcript fields.
    # The caller must still review the visible text itself.
    if not isinstance(record, dict) or record.keys() != FIELDS:
        raise ValueError("expected exactly project, source, thread, key, role, at, text")
    if not all(isinstance(v, str) for v in record.values()):
        raise ValueError("every field must be a string")
    for field in IDENTITY:
        slug(record[field])
    if record["role"] not in ("user", "assistant"):
        raise ValueError("expected a visible user or assistant message")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["at"]):
        raise ValueError("expected a UTC timestamp like 2025-01-01T00:00:00Z")
    try:
        datetime.fromisoformat(record["at"])
    except ValueError:
        raise ValueError("invalid calendar date") from None
    text = record["text"]
    if not text.strip() or "\x00" in text or len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError("expected nonblank text up to 4 MiB of UTF-8 without NUL")


def identify(record: dict) -> tuple[str, str]:
    """The address survives edits. The fingerprint changes with the content."""
    validate(record)
    address = [record[field] for field in IDENTITY]
    return hashlib.sha256(encode(address)).hexdigest(), hashlib.sha256(encode(record)).hexdigest()


def _unique(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def read_batch(stream: BinaryIO) -> list[dict]:
    """Parse the whole small batch before opening a database for writing."""
    data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("split this export into files of at most 16 MiB")
    lines = data.rstrip(b"\n").split(b"\n")
    if not data.strip() or len(lines) > MAX_ROWS:
        raise ValueError("expected 1 to 1000 JSON lines")
    records = []
    seen = {}
    for number, line in enumerate(lines, start=1):
        try:
            item = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
            event_id, revision = identify(item)
            if seen.setdefault(event_id, revision) != revision:
                raise ValueError("conflicting versions of one event in this batch")
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            raise ValueError(f"line {number}: invalid UTF-8 JSON") from None
        except ValueError as exc:
            raise ValueError(f"line {number}: {exc}") from None
        records.append(item)
    return records
