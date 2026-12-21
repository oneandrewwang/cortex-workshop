"""Experimental standalone Antigravity hooks. The host runs both commands.

The operator selects one workspace and one private brain directory. A callback
can confirm a path, never choose it. Only the append after the first invocation
of a top-level turn is eligible. No watcher, transcript discovery or backfill.
"""

import json
import os
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from . import adapters, capture, delta
from .records import _unique

# Keep one cursor per conversation. No plaintext identifiers, paths or bodies.
SCHEMA = """
CREATE TABLE IF NOT EXISTS agy_turns (
    thread TEXT PRIMARY KEY, binding TEXT NOT NULL, initial INTEGER NOT NULL,
    prompt TEXT NOT NULL, device INTEGER, inode INTEGER, start INTEGER,
    prefix TEXT, pending INTEGER NOT NULL, missed INTEGER NOT NULL, began TEXT NOT NULL
);
"""
METRICS = {"input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"}


def counters(db, project, source):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agy_turns'"
    ).fetchone():
        return {}
    row = db.execute(
        """SELECT sum(a.pending),sum(a.missed) FROM agy_turns a JOIN privacy p USING(thread)
           WHERE p.project=? AND p.source=?""",
        (project, source),
    ).fetchone()
    return {} if row[0] is None else {"pending_replies": row[0], "missed_replies": row[1]}


def abandon(db, project, source):
    """An explicit rearm drops unmatched pins. Privacy state is independent."""
    if counters(db, project, source).get("pending_replies"):
        with db:
            db.execute(
                """UPDATE agy_turns SET pending=0,missed=missed+1
                       WHERE pending=1 AND thread IN
                       (SELECT thread FROM privacy WHERE project=? AND source=?)""",
                (project, source),
            )


def locations(brain_root, workspace):
    root, work = Path(brain_root), Path(workspace)
    if any(p != p.resolve(strict=True) or not p.is_dir() for p in (root, work)):
        raise ValueError("use real absolute directories")
    if root.is_relative_to(work) or work.is_relative_to(root):
        raise ValueError("keep transcripts separate from the workspace")
    return capture.private_path(root, directory=True), work


@contextmanager
def transcript(root, parts):
    """Walk a fixed path by descriptor. A link at any level must fail."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != os.getuid() or os.fstat(fd).st_mode & 0o077:
            raise ValueError("untrusted root")
        for name in parts:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if name != parts[-1]:
                flags |= os.O_DIRECTORY
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("untrusted transcript component")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > delta.MAX_FILE:
            raise ValueError("unsupported transcript")
        yield fd, info
        after = os.fstat(fd)
        if after.st_nlink != 1 or (after.st_size, after.st_mtime_ns) != (
            info.st_size,
            info.st_mtime_ns,
        ):
            raise ValueError("transcript changed during callback")
    finally:
        os.close(fd)


def _pin(root, parts, initial):
    try:
        return _snapshot(root, parts)
    except FileNotFoundError:
        if initial > 1:
            raise
        # Only a fresh chat can start without a file. At Stop it must
        # begin with this exact prompt at step zero and a new reply.
        return None, None, 0, None


def _snapshot(root, parts):
    with transcript(root, parts) as (fd, info):
        size = info.st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            raise ValueError("partial line before turn")
        return info.st_dev, info.st_ino, size, delta._prefix(fd, size)


class UnsupportedReply(ValueError):
    """A complete line with no usable visible answer. Keep the next turn usable."""


class PendingWrite(ValueError):
    """The host may still be flushing its last JSON line."""


def _final(root, parts, turn):
    for pause in (0.05, 0.15, 0.3):
        try:
            return _read_final(root, parts, turn)
        except (PendingWrite, FileNotFoundError):
            time.sleep(pause)
    return _read_final(root, parts, turn)


def _read_final(root, parts, turn):
    """An idle Stop alone cannot establish that the last line is a reply."""
    with transcript(root, parts) as (fd, info):
        start = turn["start"]
        size = info.st_size - start
        fresh = turn["inode"] is None
        if not 0 <= size <= delta.MAX_DELTA or (
            not fresh
            and (
                (info.st_dev, info.st_ino) != (turn["device"], turn["inode"])
                or delta._prefix(fd, start) != turn["prefix"]
            )
        ):
            raise ValueError("missing or changed append")
        data = delta._read(fd, start, size)
    if not data.endswith(b"\n"):
        raise PendingWrite("incomplete reply")
    previous = turn["initial"] - 1
    for i, raw in enumerate(data[:-1].split(b"\n")):
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            raise ValueError("ambiguous turn")
        step = row.get("step_index")
        if type(step) is not int or step < 0:
            raise ValueError("ambiguous step")
        if row["type"] == "USER_INPUT":
            # Hosts may count the new user step before or after the hook.
            body = row.get("content")
            if (
                i
                or step not in ({0} if fresh else {previous, turn["initial"]})
                or not isinstance(body, str)
                or row.get("truncated_fields")
                or row.get("status", "DONE") != "DONE"
                or capture.digest([turn["thread"], adapters._prompt(body.strip())])
                != turn["prompt"]
            ):
                raise ValueError("unexpected prompt in append")
        elif (
            (fresh and not i)
            or row["type"] == "USER_MESSAGE"
            or row.get("source") in ("USER", "USER_EXPLICIT")
            or step <= previous
        ):
            raise ValueError("ambiguous step sequence")
        previous = step
    # Validate only the last record as a final answer. A tool iteration
    # earlier in this append must never supply fallback text.
    if (
        row.get("type") != "PLANNER_RESPONSE"
        or row.get("status") == "RUNNING"
        or row.get("tool_calls")
    ):
        raise PendingWrite("no completed response yet")
    # Discard known side fields. Never join thinking to content or read
    # a second file to recover a truncated answer.
    for name in ("model", "thinking"):
        if name in row and not isinstance(row.pop(name), str):
            raise UnsupportedReply("unexpected model metadata")
    if row.pop("tool_calls", []) != [] or row.pop("truncated_fields", []) not in ([], ["thinking"]):
        raise UnsupportedReply("tool call or truncated answer")
    if row.pop("error", "") != "" or row.pop("media", []) != []:
        raise UnsupportedReply("error or media in reply")
    at = row.get("created_at")
    if isinstance(at, str) and at.endswith("+00:00"):
        row["created_at"] = at[:-6] + "Z"
    for name in METRICS.intersection(row):
        if type(row.pop(name)) is not int:
            raise UnsupportedReply("unexpected token metadata")
    result = delta._response(row)
    if not isinstance(result, tuple):
        raise UnsupportedReply("no unambiguous final reply")
    step, at, text = result
    if fresh and at < turn["began"]:
        raise ValueError("old reply in new file")
    return dict(role="assistant", key=f"step:{step}", text=text, at=at)


def receive(store, project, source, payload, brain_root, workspace):
    """Called under the host's per-source gate. Commit each checkpoint with its event."""
    db = store.db
    capture.feed(db, project, source, "antigravity")
    if not adapters._visible_event(payload, "antigravity"):
        return
    kind = payload.get("hookEventName")
    if kind not in ("PreInvocation", "Stop"):
        return
    root, work = locations(brain_root, workspace)
    thread = payload.get("conversationId")
    if not isinstance(thread, str) or str(UUID(thread)) != thread:
        raise ValueError("expected a canonical conversation UUID")
    if payload.get("rootConversationId") != thread:
        return
    paths = payload.get("workspacePaths")
    if not isinstance(paths, list) or str(work) not in paths:
        return
    if paths != [str(work)]:
        raise ValueError("workspace scope changed")
    parts = (thread, ".system_generated", "logs", "transcript.jsonl")
    reported = payload.get("transcriptPath")
    if isinstance(reported, str) and reported.startswith("~/"):
        reported = str(Path.home()) + reported[1:]
    if reported != str(root.joinpath(*parts)):
        raise ValueError("unexpected transcript path")
    scope = (project, source, capture.digest([project, source, thread]))
    binding = capture.digest([str(root), str(work)])
    db.executescript(SCHEMA)
    turn = db.execute("SELECT * FROM agy_turns WHERE thread=?", (scope[2],)).fetchone()
    if turn and turn["binding"] != binding:
        raise ValueError("changed enrollment scope")

    if kind == "PreInvocation":
        item = adapters.parse("antigravity", payload)
        initial, invocation = payload.get("initialNumSteps"), payload.get("invocationNum")
        if not item or any(type(n) is not int or n < 0 for n in (initial, invocation)):
            raise ValueError("missing prompt or invocation counters")
        prompt = capture.digest([scope[2], item["text"]])
        if invocation > 0:
            if turn and turn["pending"] and turn["prompt"] != prompt:
                raise ValueError("prompt changed during turn")
            return
        if turn and initial == turn["initial"] and turn["prompt"] == prompt:
            return
        if turn and (turn["pending"] or initial <= turn["initial"]):
            raise ValueError("overlapping or out-of-order turns")
        item["key"] = f"prompt:{initial}"
        # Privacy commands and filtered prompts do not require any file access.
        _, allowed = capture.decision(capture._mode(db, scope), "user", item["text"])
        began = capture.now()
        pin = _pin(root, parts, initial) if allowed else (None,) * 4

        def begin(conn):
            conn.execute(
                "INSERT OR REPLACE INTO agy_turns VALUES (?,?,?,?,?,?,?,?,1,?,?)",
                (scope[2], binding, initial, prompt, *pin, turn["missed"] if turn else 0, began),
            )

        capture.capture(store, project, source, "antigravity", [item], checkpoint=begin)
        return

    if not turn or not turn["pending"]:
        return
    reason = payload.get("terminationReason")
    complete = reason == "NO_TOOL_CALL" and not payload.get("error")
    if complete and (
        payload.get("fullyIdle") is not True or payload.get("continuationActive") is not False
    ):
        return
    if (
        reason
        not in {
            "USER_CANCELED",
            "ERROR",
            "MAX_INVOCATIONS",
            "MAX_FORCED_INVOCATIONS",
            "MAX_TOKEN_BUDGET_EXCEEDED",
            "TERMINAL_STEP_TYPE",
            "TERMINAL_CUSTOM_HOOK",
            "INJECTED_RESPONSE",
        }
        and not complete
    ):
        raise ValueError("unsupported stop")
    if payload.get("lastUserInput"):
        prompt = adapters._prompt(payload["lastUserInput"].strip())
        if turn["prompt"] != capture.digest([scope[2], prompt]):
            raise ValueError("stop does not match prompt")
    held = capture._mode(db, scope)
    items = []
    missed = reason in {"TERMINAL_STEP_TYPE", "TERMINAL_CUSTOM_HOOK", "INJECTED_RESPONSE"}
    if complete and held == "normal" and turn["start"] is not None:
        try:
            items.append({**_final(root, parts, turn), "thread": thread})
        except UnsupportedReply:
            missed = True

    def finish(conn):
        # A successful, idle Stop can end a one-turn hold without ever
        # reading the suppressed reply. Cancellation leaves the hold in place.
        if complete and held == "once":
            conn.execute(
                "UPDATE privacy SET mode='normal' WHERE project=? AND source=? AND thread=?", scope
            )
        conn.execute(
            "UPDATE agy_turns SET pending=0, missed=missed+? WHERE thread=?",
            (int(missed), scope[2]),
        )

    capture.capture(
        store, project, source, "antigravity", items, ignored=int(not items), checkpoint=finish
    )
