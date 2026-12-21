"""Read completed T3 turns. A provider hook is a wake-up, never a message source."""

import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from . import capture
from .adapters import _prompt
from .records import MAX_TEXT_BYTES, _unique, slug
from .store import Store

# Keep host identifiers out of the database. A binding cannot follow a
# different project just because the working directory or an alias changed.
SCHEMA = """
CREATE TABLE IF NOT EXISTS t3_projects (
    project TEXT, source TEXT, binding TEXT UNIQUE NOT NULL, cutoff TEXT NOT NULL,
    PRIMARY KEY(project,source)
);
CREATE TABLE IF NOT EXISTS t3_threads (
    project TEXT, source TEXT, thread TEXT, last_run TEXT,
    PRIMARY KEY(project,source,thread)
);
"""
MAX_MESSAGES = 4096
HOSTS = {"antigravity": "Stop", "claude": "Stop", "codex": "Stop", "gemini": "AfterAgent"}


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.:%-]{0,1023}", value
    ):
        raise ValueError("invalid host identifier")
    return value


def _project(value):
    if str(UUID(value)) != value:
        raise ValueError("an exact T3 project UUID is required")
    return capture.digest(value)


def _cli(binary, *args):
    # An unresolved T3 project argument can be interpreted as a relative path.
    # Do not run in another registered checkout. Check every returned scope too.
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(
            [binary, "thread", *args, "--json"],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
    if len(result.stdout) > 32 * 1024 * 1024:
        raise ValueError("oversized snapshot")
    return json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_unique)


def _top(row, target):
    if row["projectId"] != target:
        raise ValueError("T3 project mismatch")
    _id(row["threadId"])
    return (
        row["parentThreadId"] is None
        and row["relationshipToParent"] is None
        and not row.get("delegatedFrom")
        and not row.get("archived")
    )


def _list(binary, target):
    rows = _cli(binary, "list", "--project", target)
    if not isinstance(rows, list):
        raise ValueError("invalid thread list")
    # Finish validating the entire listing before fetching a single body.
    return [row for row in rows if _top(row, target)]


def _owned(thread, run):
    # The public CLI includes the URL-encoded origin in each T3 v2 run ID.
    # Copied or forked history can appear even if lineage fields are absent.
    return _id(run).startswith("run:thread:" + quote(_id(thread), safe="") + ":")


def _run(row):
    run = row["latestRunId"]
    if run is None:
        return None
    if not _owned(row["threadId"], run):
        raise ValueError("different run origin")
    return capture.digest(run)


def _bound(store, project, source, target):
    row = store.db.execute(
        "SELECT binding,cutoff FROM t3_projects WHERE project=? AND source=?", (project, source)
    ).fetchone()
    if not row or row["binding"] != _project(target):
        raise ValueError("wrong binding")
    capture.feed(store.db, project, source, "t3")
    return datetime.fromisoformat(row["cutoff"])


def enroll(store, project, source, target, binary, *, include_existing=False):
    binding = _project(target)
    db = store.db
    db.executescript(capture.SCHEMA + SCHEMA)
    if db.execute("SELECT 1 FROM feeds WHERE project=? AND source=?", (project, source)).fetchone():
        _bound(store, project, source, target)
        return {"enrolled": True, "existing": True}
    rows = _list(binary, target)
    # A preexisting thread could have been on a privacy hold. Following
    # its future turns requires an explicit choice, even for an empty tail.
    if not include_existing:
        rows = []
    elif any(row["status"] not in ("completed", "idle") for row in rows):
        raise ValueError("enroll existing threads only when settled")
    cutoff = datetime.now(timezone.utc)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO t3_projects VALUES (?,?,?,?)",
            (project, source, binding, cutoff.isoformat()),
        )
        db.execute(
            "INSERT INTO feeds(project,source,adapter,since) VALUES (?,?,'t3',?)",
            (project, source, cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")),
        )
        for row in rows:
            db.execute(
                "INSERT INTO t3_threads VALUES (?,?,?,?)",
                (project, source, capture.digest(_id(row["threadId"])), _run(row)),
            )
    return {"enrolled": True, "pinned_threads": len(rows)}


def _messages(binary, target, row, previous):
    # Request only a short tail in the common case. Never silently skip a gap.
    tid = _id(row["threadId"])
    for limit in (16, 128, 1024, MAX_MESSAGES):
        view = _cli(binary, "show", tid, "--messages", str(limit))
        thread = view["thread"]
        if not _top(thread, target) or thread["threadId"] != tid or thread["archived"]:
            raise ValueError("thread outside enrollment")
        if (
            thread["status"] != "completed"
            or thread["activeRunId"] is not None
            or _run(thread) != _run(row)
            or view["error"] is not None
        ):
            return None  # A new run started between list and show.
        messages = view["messages"]
        if not isinstance(messages, list) or len(messages) > limit:
            raise ValueError("invalid snapshot")
        if previous is None:
            if len(messages) < limit:
                return messages
        else:
            for index in range(len(messages) - 1, -1, -1):
                if capture.digest(messages[index].get("runId")) == previous:
                    return messages[index + 1 :]
            if len(messages) < limit:
                break
    raise ValueError("cannot prove continuity")


def _events(row, messages):
    """Join only within a host run. Ignore system text and intermediate replies."""
    groups = {}
    last = None
    for message in messages:
        role = message["role"]
        if role == "system" or not _owned(row["threadId"], message["runId"]):
            continue
        run = _id(message["runId"])
        if run != last and run in groups:
            raise ValueError("interleaved runs")
        last = run
        text = message["text"]
        if role not in ("user", "assistant") or not isinstance(text, str):
            raise ValueError("unexpected message")
        groups.setdefault(run, []).append((role, text.strip()))
    if not messages:
        return None
    if last != row["latestRunId"] and not any(
        msg["role"] == "system" and msg.get("runId") == row["latestRunId"] for msg in messages
    ):
        raise ValueError("missing completion")
    events = []
    for run, group in groups.items():
        prompts = [_prompt(text) for role, text in group if role == "user" and text]
        if not prompts:
            continue  # Never attach an autonomous reply to a different prompt.
        role, final = group[-1]
        if run == last and last == row["latestRunId"] and (role != "assistant" or not final):
            return None  # A final message has not reached the public view yet.
        if any(
            "\x00" in text or len(text.encode("utf-8")) > MAX_TEXT_BYTES
            for text in [*prompts, final]
        ):
            # A damaged turn may contain a privacy command. Never advance
            # past it while leaving later messages unprotected.
            prompts, final = ["/cortex temporary"], ""
        for index, text in enumerate(prompts):
            events.append(
                dict(
                    thread=row["threadId"],
                    key=capture.digest([run, index]),
                    role="user",
                    text=text,
                    at=None,
                )
            )
        if role == "assistant" and final:
            events.append(
                dict(
                    thread=row["threadId"],
                    key=capture.digest([run, 0]),
                    role="assistant",
                    text=final,
                    at=None,
                )
            )
    return events


def repin(path, project, source, target, binary, thread):
    """Explicitly skip a discontinuity. Hold the thread until a visible resume."""
    _id(thread)
    with Store(path) as store:
        _bound(store, project, source, target)
        row = next(r for r in _list(binary, target) if r["threadId"] == thread)
        if row["status"] != "completed" or not _run(row):
            raise ValueError("thread not complete")
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            changed = store.db.execute(
                "UPDATE t3_threads SET last_run=? WHERE project=? AND source=? AND thread=?",
                (_run(row), project, source, capture.digest(thread)),
            )
            if changed.rowcount != 1:
                raise ValueError("not previously pinned")
            store.db.execute(
                "INSERT OR REPLACE INTO privacy VALUES (?,?,?,'hold')",
                (project, source, capture.digest([project, source, thread])),
            )
    return {"repinned": True, "held": True}


def scan(store, project, source, target, binary):
    cutoff = _bound(store, project, source, target)
    counts = dict(accepted=0, skipped=0, retries=0, pending=0, errors=0)
    try:
        rows = _list(binary, target)
    except Exception:
        capture.failed(store, project, source, "t3", "unreadable")
        raise
    for row in rows:
        try:
            key = (project, source, capture.digest(_id(row["threadId"])))
            cursor = store.db.execute(
                "SELECT last_run FROM t3_threads WHERE project=? AND source=? AND thread=?", key
            ).fetchone()
            if cursor is None and datetime.fromisoformat(row["createdAt"]) < cutoff:
                continue  # An older thread may just have been unarchived.
            previous = cursor["last_run"] if cursor else None
            current = _run(row)
            if not current or current == previous:
                continue
            if row["status"] != "completed":
                if row["status"] in ("running", "queued", "starting", "preparing", "waiting"):
                    counts["pending"] += 1
                continue
            messages = _messages(binary, target, row, previous)
            if messages is None:
                counts["pending"] += 1
                continue
            events = _events(row, messages)
            if events is None:
                counts["pending"] += 1
                continue

            def advance(db, key=key, current=current):
                db.execute("INSERT OR REPLACE INTO t3_threads VALUES (?,?,?,?)", (*key, current))

            result = capture.capture(store, project, source, "t3", events, checkpoint=advance)
            for name, value in result.items():
                counts[name] += value
        except Exception:
            counts["errors"] += 1  # One damaged thread must not block the project.
    capture.capture(store, project, source, "t3", [])
    if counts["errors"]:
        capture.failed(store, project, source, "t3", "changed")
    else:
        capture.succeeded(store, project, source)
    return counts


@contextmanager
def _lock(path, project, source):
    # Serialize stop hooks with scheduled checks. No SQLite write lock spans a CLI call.
    lock = path.with_name("t3-" + capture.digest([path.name, project, source]) + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        capture.private_path(lock)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def sync(path, project, source, target, binary, *, settle=False):
    path = capture.private_path(path)
    # Let concurrent completions synchronize during the wait instead of
    # queueing one entire retry budget behind another.
    for delay in (0, 1, 2, 4, 6) if settle else (0,):
        if delay:
            time.sleep(delay)
        with _lock(path, project, source), Store(path) as store:
            result = scan(store, project, source, target, binary)
        if not result["pending"]:
            break
    return result


def executable():
    binary = shutil.which("t3")
    if not binary or not os.path.isabs(binary):
        raise ValueError("absolute T3 executable required")
    return binary


def recipe(path, project, source, target, binary, host):
    launcher = Path(__file__).resolve().parents[1] / "examples" / "t3-hook.sh"
    command = shlex.join([str(launcher), str(path), project, source, target, binary, host])
    run = {"type": "command", "command": command}
    if host == "antigravity":
        return {"cortex-workshop": {"Stop": [run]}}
    return {"hooks": {HOSTS[host]: [{"hooks": [run]}]}}


def command(args):
    try:
        project, source = slug(args.project), slug(args.source)
        target = args.t3_project
        _project(target)
        binary = executable()
        path = capture.private_path(args.db, new=args.action == "enroll")
        if args.action == "repin":
            with _lock(path, project, source):
                return repin(path, project, source, target, binary, args.thread)
        if args.action == "sync":
            result = sync(path, project, source, target, binary)
            if result["errors"]:
                raise ValueError("incomplete snapshot")
            return result
        with Store(path, readonly=args.action == "recipe") as store:
            if args.action == "enroll":
                return enroll(
                    store, project, source, target, binary, include_existing=args.include_existing
                )
            _bound(store, project, source, target)
            return recipe(path, project, source, target, binary, args.host)
    except Exception:
        raise ValueError("T3 capture failed. Check project ID, binding, CLI and health.") from None


def main(args):
    # The Stop event may precede T3's final commit. Return immediately so the
    # host can finish; let a short-lived child wait for completion. No stdin
    # payload, transcript path, provider credentials or model call is needed.
    try:
        if args[0] == "finish":
            _, path, project, source, target, binary = args
            time.sleep(1)
            sync(path, project, source, target, binary, settle=True)
        else:
            path, project, source, target, binary, host = args
            if host not in HOSTS or not os.path.isabs(binary) or not os.path.isabs(path):
                return 1
            slug(project)
            slug(source)
            _project(target)
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "cortex.t3",
                    "finish",
                    path,
                    project,
                    source,
                    target,
                    binary,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            if host in ("antigravity", "gemini"):
                print("{}")
    except Exception:
        # A detached check has no operator terminal. Leave a fixed failure
        # code only if this is the exact enrolled destination.
        try:
            with Store(capture.private_path(path)) as store:
                _bound(store, project, source, target)
                capture.failed(store, project, source, "t3", "error")
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
