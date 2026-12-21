"""Forward-only Antigravity response capture from one operator-chosen JSONL file.

A trusted per-conversation wrapper runs ``pin`` before each invocation and
``stop`` after it. ``pin`` records the file identity and its current end.
``stop`` reads only complete lines appended since then and emits at most one
final visible response. The prompt already arrives through the enrolled
``PreInvocation`` hook, so both sides share one thread.

Nothing here reads stdin, scans a directory, or stores a path. The file and the
conversation come from the operator's command line, never from a payload.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from pathlib import Path

from .capture import capture, digest, feed, private_path, timestamp
from .records import MAX_TEXT_BYTES, _unique, encode
from .store import Store

ADAPTER = "antigravity"
MAX_FILE = 64 * 1024 * 1024
MAX_DELTA = 26 * 1024 * 1024
MAX_TEXT = MAX_TEXT_BYTES
# Antigravity conversation IDs are opaque. Allow UUIDs as written, but never a
# separator, dot or whitespace that could make the value look like a path.
CONVERSATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
UTC = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]{1,9})?Z")
RESPONSE = {"type", "source", "status", "step_index", "created_at", "content"}
STATE = {"id", "device", "inode", "offset", "prefix", "step"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS delta_pins (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, source TEXT NOT NULL, state TEXT NOT NULL
);
"""


def conversation(value):
    if not isinstance(value, str) or not CONVERSATION.fullmatch(value):
        raise ValueError("expected the exact opaque conversation ID")
    return value


def pin_id(project, source, thread):
    return digest(["antigravity-delta", project, source, thread])


def _load(row_id, raw):
    """Stored state is data, check it as strictly as an export."""
    try:
        state = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("corrupt pin") from None
    if not isinstance(state, dict) or state.keys() != STATE or state["id"] != row_id:
        raise ValueError("corrupt pin")
    for name in ("device", "inode", "offset"):
        if type(state[name]) is not int or state[name] < 0:
            raise ValueError("corrupt pin")
    if not isinstance(state["prefix"], str) or not re.fullmatch(r"[0-9a-f]{64}", state["prefix"]):
        raise ValueError("corrupt pin")
    if state["step"] is not None and (type(state["step"]) is not int or state["step"] < 0):
        raise ValueError("corrupt pin")
    return state


def _open(path):
    """Open one private regular file without following links, then confirm the path."""
    path = Path(path)
    if path.name.startswith(".") or path.suffix.lower() != ".jsonl":
        raise ValueError("expected a visible .jsonl file")
    if Path(path).expanduser().absolute().is_symlink():
        raise ValueError("refusing symbolic link")
    resolved = private_path(path)
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        named = os.lstat(resolved)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or (named.st_dev, named.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise ValueError("file changed while opening")
        if info.st_size > MAX_FILE:
            raise ValueError("transcript too large")
    except BaseException:
        os.close(fd)
        raise
    return fd, info


def _read(fd, start, length):
    chunks = []
    while length > 0:
        chunk = os.pread(fd, min(length, 1024 * 1024), start)
        if not chunk:
            raise ValueError("file shortened while reading")
        chunks.append(chunk)
        start += len(chunk)
        length -= len(chunk)
    return b"".join(chunks)


def _prefix(fd, offset):
    hasher = hashlib.sha256()
    position = 0
    while position < offset:
        chunk = _read(fd, position, min(offset - position, 1024 * 1024))
        hasher.update(chunk)
        position += len(chunk)
    return hasher.hexdigest()


def _snapshot(path, state=None):
    """Return the open file, its size and, for a pin, verified unchanged history."""
    fd, info = _open(path)
    try:
        if state is not None:
            if (info.st_dev, info.st_ino) != (state["device"], state["inode"]):
                raise ValueError("pinned file was replaced")
            if info.st_size < state["offset"]:
                raise ValueError("pinned file was shortened")
            if _prefix(fd, state["offset"]) != state["prefix"]:
                raise ValueError("pinned history changed")
    except BaseException:
        os.close(fd)
        raise
    return fd, info


def _ensure(store, project, source):
    feed(store.db, project, source, ADAPTER)
    store.db.executescript(SCHEMA)


def _claimed(db, row_id, info):
    """One file belongs to one conversation. Reject any other pin on it."""
    for row in db.execute("SELECT id, state FROM delta_pins WHERE id != ?", (row_id,)):
        other = _load(row["id"], row["state"])
        if (other["device"], other["inode"]) == (info.st_dev, info.st_ino):
            raise ValueError("file is pinned to another conversation")


def _current(db, row_id, project, source):
    row = db.execute("SELECT * FROM delta_pins WHERE id=?", (row_id,)).fetchone()
    if row is None:
        return None
    if (row["project"], row["source"]) != (project, source):
        raise ValueError("corrupt pin")
    return _load(row_id, row["state"])


def _write(db, row_id, project, source, state, expected):
    """Compare and swap so a concurrent pin or stop cannot be overwritten."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if _current(db, row_id, project, source) != expected:
            raise ValueError("pin changed concurrently, retry")
        db.execute(
            "INSERT OR REPLACE INTO delta_pins VALUES (?,?,?,?)",
            (row_id, project, source, encode(state).decode()),
        )


def pin(store, project, source, path, thread):
    """Anchor at the current end. Anything appended earlier is never captured."""
    thread = conversation(thread)
    _ensure(store, project, source)
    row_id = pin_id(project, source, thread)
    prior = _current(store.db, row_id, project, source)
    fd, info = _snapshot(path, prior)
    try:
        size = info.st_size
        if size and _read(fd, size - 1, 1) != b"\n":
            raise ValueError("partial line at end, pin again after the write completes")
        prefix = _prefix(fd, size)
        if os.fstat(fd).st_size != size:
            raise ValueError("file grew while pinning, retry")
    finally:
        os.close(fd)
    _claimed(store.db, row_id, info)
    state = {
        "id": row_id,
        "device": info.st_dev,
        "inode": info.st_ino,
        "offset": size,
        "prefix": prefix,
        "step": prior["step"] if prior else None,
    }
    _write(store.db, row_id, project, source, state, prior)
    return {"pinned": True, "unconsumed": bool(prior and size > prior["offset"])}


def _utc(value):
    match = UTC.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("expected a UTC timestamp")
    return timestamp(match.group(1) + "Z")


def _response(record):
    """Return (step, at, text) for one completed visible response, else None."""
    if not isinstance(record, dict):
        return "ambiguous"
    if record.get("type") != "PLANNER_RESPONSE":
        return None
    if (
        record.keys() != RESPONSE
        or record["source"] != "MODEL"
        or record["status"] != "DONE"
        or type(record["step_index"]) is not int
        or record["step_index"] < 0
        or not isinstance(record["content"], str)
    ):
        return "ambiguous"
    try:
        at = _utc(record["created_at"])
    except ValueError:
        return "ambiguous"
    text = record["content"]
    if not text.strip() or "\x00" in text or len(text.encode("utf-8")) > MAX_TEXT:
        return "ambiguous"
    return record["step_index"], at, text


def select(lines, last_step):
    """Choose one unambiguous final response from complete delta lines.

    Return (item_or_None, skipped). A response only counts as final when it is
    the last record of the delta. A later record means the turn continued.
    """
    found = []
    ambiguous = 0
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError(f"delta line {number}: invalid UTF-8 JSON") from None
        result = _response(record)
        if result == "ambiguous":
            ambiguous += 1
        elif result is not None:
            found.append((number, *result))
    if not found:
        return None, int(ambiguous > 0)
    number, step, at, text = found[-1]
    steps = [entry[1] for entry in found]
    if (
        ambiguous
        or number != len(lines)
        or len(set(steps)) != len(steps)
        or steps != sorted(steps)
        or (last_step is not None and step <= last_step)
    ):
        return None, 1
    return {"role": "assistant", "text": text, "key": f"step:{step}", "at": at}, 0


def stop(store, project, source, path, thread):
    """Consume complete lines after the pin, capture, then advance the pin."""
    thread = conversation(thread)
    _ensure(store, project, source)
    row_id = pin_id(project, source, thread)
    prior = _current(store.db, row_id, project, source)
    if prior is None:
        raise ValueError("not pinned, run pin before the invocation")
    fd, info = _snapshot(path, prior)
    try:
        _claimed(store.db, row_id, info)
        start = prior["offset"]
        length = info.st_size - start
        if length > MAX_DELTA:
            raise ValueError("delta too large")
        data = _read(fd, start, length)
        end = data.rfind(b"\n") + 1
        complete = data[:end]
        prefix = _prefix(fd, start + end) if end else prior["prefix"]
    finally:
        os.close(fd)
    lines = complete.split(b"\n")[:-1] if complete else []
    item, skipped = select(lines, prior["step"])
    if item is not None:
        item["thread"] = thread
    counts = capture(store, project, source, ADAPTER, [item] if item else [], ignored=skipped)
    state = {
        **prior,
        "offset": start + end,
        "prefix": prefix,
        "step": int(item["key"][5:]) if item else prior["step"],
    }
    if state != prior:
        _write(store.db, row_id, project, source, state, prior)
    return {**counts, "records": len(lines), "held": end != len(data)}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m cortex.delta",
        description="Capture new final Antigravity responses from one chosen file.",
    )
    parser.add_argument("--db", type=Path, required=True, help="private SQLite file")
    parser.add_argument("--project", required=True)
    parser.add_argument("--source", required=True, help="the enrolled antigravity source")
    parser.add_argument("--file", type=Path, required=True, help="one private .jsonl file")
    parser.add_argument("--conversation", required=True, help="exact conversation ID")
    parser.add_argument("action", choices=("pin", "stop"))
    return parser.parse_args(argv)


def run(args):
    path = private_path(args.db)
    from .host_hook import gate

    with gate(path, args.project, args.source) as fd, Store(path) as store:
        if os.fstat(fd).st_size:
            raise ValueError("prompt hook paused, check the source before reading a delta")
        action = pin if args.action == "pin" else stop
        return action(store, args.project, args.source, args.file, args.conversation)


def main(argv=None):
    args = parse_args(argv)
    try:
        result = run(args)
    except (OSError, ValueError, LookupError, sqlite3.Error) as exc:
        # Never echo the file path or message text to the host.
        print(f"cortex.delta: {type(exc).__name__}: {_safe(exc)}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(encode(result) + b"\n")
    return 0


def _safe(exc):
    if isinstance(exc, OSError):
        return os.strerror(exc.errno) if exc.errno else "file error"
    return str(exc)


if __name__ == "__main__":
    sys.exit(main())
