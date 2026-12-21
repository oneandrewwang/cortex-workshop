"""The capture boundary. Only selected message fields can reach the store."""

import hashlib
import os
import re
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path

from .records import encode, identify, slug

# Additive tables keep the original lab database readable. No paths, prompts,
# tool output, or original session identifiers belong in operational receipts.
SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds (
    project TEXT, source TEXT, adapter TEXT NOT NULL, since TEXT NOT NULL,
    destination TEXT, last_check TEXT, last_event TEXT,
    accepted INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, retries INTEGER DEFAULT 0,
    PRIMARY KEY(project,source)
);
CREATE TABLE IF NOT EXISTS privacy (
    project TEXT, source TEXT, thread TEXT, mode TEXT NOT NULL,
    PRIMARY KEY(project,source,thread)
);
CREATE TABLE IF NOT EXISTS deliveries (
    event_id TEXT PRIMARY KEY, project TEXT, source TEXT, fingerprint TEXT,
    disposition TEXT NOT NULL, revision TEXT, received TEXT NOT NULL, pending INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS queue ON deliveries(project,source,pending);
CREATE TABLE IF NOT EXISTS files (
    project TEXT, source TEXT, name_hash TEXT, digest TEXT, completed TEXT,
    PRIMARY KEY(project,source,name_hash)
);
CREATE TABLE IF NOT EXISTS callbacks (
    project TEXT, source TEXT, thread TEXT, role TEXT NOT NULL, fingerprint TEXT NOT NULL,
    seen TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(project,source,thread)
);
CREATE TABLE IF NOT EXISTS suppressed (
    project TEXT, source TEXT, thread TEXT, fingerprint TEXT,
    PRIMARY KEY(project,source,thread,fingerprint)
);
CREATE TABLE IF NOT EXISTS feed_state (
    project TEXT, source TEXT, failing INTEGER NOT NULL DEFAULT 0, stage TEXT, reason TEXT,
    first_failure TEXT, last_failure TEXT, failures INTEGER NOT NULL DEFAULT 0,
    last_success TEXT, last_retry TEXT, PRIMARY KEY(project,source)
);
"""

# A callback without a message ID is a replay only when it repeats the latest
# callback in its thread, with the same role and text, within this window.
REPLAY_WINDOW = 120
STRICTNESS = {"normal": 0, "once": 1, "hold": 2}
# Failure reasons are fixed codes. Exception text can quote a payload.
REASONS = ("unreadable", "oversize", "malformed", "unsupported", "changed", "rejected", "error")

# These patterns are a tripwire, never a proof that text is anonymous.
SENSITIVE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:bearer|basic)\s+\S{8,}|"
    r"\b(?:api[-_ ]?key|password|passwd|access[-_ ]?token|secret)\s*[:=]|"
    r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{8,}|"
    r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}|/(?:Users|home)/[^/\s]+|[a-z]:\\Users\\",
    re.IGNORECASE,
)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", value
    ):
        raise ValueError("expected YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid UTC time") from None
    return value


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def private_path(path: Path, *, directory=False, new=False):
    """Require a dedicated owner-only location on macOS or Linux."""
    path = Path(path).expanduser().absolute()
    if path.is_symlink():
        raise ValueError("refusing symbolic link")
    path = path.resolve()
    if path.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("keep automatic capture outside the checkout")
    if not directory:
        private_path(path.parent, directory=True)
    if new and not path.exists():
        return path
    info = path.lstat()
    kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not kind_ok or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("use an owner-only directory (700) and private files (600)")
    if not directory and info.st_nlink != 1:
        raise ValueError("refusing linked file")
    return path


def enroll(store, project, source, adapter, since=None, destination=None):
    """An enrollment is immutable. Retrying must never move its cutoff."""
    slug(project)
    slug(source)
    if destination is not None:
        slug(destination)  # Only a simple, operator-chosen SSH alias.
    store.db.executescript(SCHEMA)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        existing = store.db.execute(
            "SELECT * FROM feeds WHERE project=? AND source=?", (project, source)
        ).fetchone()
        if existing:
            if (existing["adapter"], existing["destination"]) != (adapter, destination) or (
                since is not None and existing["since"] != since
            ):
                raise ValueError("enrollment differs, use a separate source")
            since = existing["since"]
        else:
            since = timestamp(since or now())
            store.db.execute(
                "INSERT INTO feeds(project,source,adapter,since,destination) VALUES (?,?,?,?,?)",
                (project, source, adapter, since, destination),
            )
    return {
        "project": project,
        "source": source,
        "adapter": adapter,
        "since": since,
        "forwarding": destination is not None,
    }


def feed(db, project, source, adapter=None):
    row = db.execute(
        "SELECT * FROM feeds WHERE project=? AND source=?", (project, source)
    ).fetchone()
    if not row or (adapter is not None and row["adapter"] != adapter):
        raise ValueError("missing or mismatched enrollment")
    return row


def decision(mode, role, text):
    """A malformed or unknown control starts a persistent hold. Fail closed."""
    command = text.strip()
    if role == "user" and command.lower().startswith("/cortex"):
        if command == "/cortex resume":
            return "normal", False
        if mode != "hold" and re.match(r"^/cortex once(?:\s|$)", command):
            return "once", False
        return "hold", False
    if mode == "hold":
        return "hold", False
    if mode == "once":
        return ("normal" if role == "assistant" else "once"), False
    if SENSITIVE.search(text):
        return ("once" if role == "user" else "normal"), False
    return "normal", True


def _seconds(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _commit(store, policy, scope, item, at, key, fingerprint, mode, received, hidden=False):
    """Apply the privacy decision, then append or skip with one delivery receipt."""
    db = store.db
    project, source, thread = scope
    role, text = item["role"], item["text"]
    event_id = digest([project, source, thread, key])
    mode, allowed = decision(mode, role, text)
    # Honor older privacy controls in an export even if the cutoff falls
    # halfway through a hold. Never import the older message body.
    allowed = allowed and not hidden and at >= policy["since"]
    db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, mode))
    revision = None
    if allowed:
        record = dict(
            project=project, source=source, thread=thread, key=key, at=at, role=role, text=text
        )
        _, revision = identify(record)
        if db.execute("SELECT 1 FROM heads WHERE event_id=?", (event_id,)).fetchone():
            raise ValueError("event identity collision")
        store._append(record, event_id, revision)
    result = "accepted" if allowed else "skipped"
    pending = int(allowed and policy["destination"] is not None)
    db.execute(
        "INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?)",
        (event_id, project, source, fingerprint, result, revision, received, pending),
    )
    return result


def _callback(store, policy, scope, item, at, mode, received):
    """Some clients lack message IDs. Each callback is a new utterance unless it
    repeats the latest one in the thread. Suppressed text stays suppressed."""
    db = store.db
    project, source, thread = scope
    role, text = item["role"], item["text"]
    # Opaque and scoped to one thread and role. No body is kept here.
    mark = digest([thread, role, text])
    latest = db.execute(
        "SELECT * FROM callbacks WHERE project=? AND source=? AND thread=?", scope
    ).fetchone()
    if (
        latest
        and (latest["role"], latest["fingerprint"]) == (role, mark)
        and abs(_seconds(at) - _seconds(latest["seen"])) <= REPLAY_WINDOW
    ):
        return "retries"
    # v0.3 keyed these callbacks by content. Honor its receipts.
    legacy = db.execute(
        "SELECT disposition FROM deliveries WHERE event_id=?",
        (digest([project, source, thread, digest([thread, role, ["content", digest(text)]])]),),
    ).fetchone()
    if legacy and legacy["disposition"] == "accepted" and latest is None:
        return "retries"  # Ambiguous at the upgrade boundary, so treat it as a replay.
    seq = (latest["seq"] if latest else 0) + 1
    db.execute(
        "INSERT OR REPLACE INTO callbacks VALUES (?,?,?,?,?,?,?)", (*scope, role, mark, at, seq)
    )
    if role == "user" and text.strip().lower().startswith("/cortex"):
        # Without a stable message ID each command callback is a new command.
        # The host must deliver commands in order. Hold remains the safe default.
        mode, _ = decision(mode, role, text)
        db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, mode))
        return "skipped"
    hidden = bool(legacy and legacy["disposition"] != "accepted") or bool(
        db.execute(
            "SELECT 1 FROM suppressed WHERE project=? AND source=? AND thread=? AND fingerprint=?",
            (*scope, mark),
        ).fetchone()
    )
    key = digest([thread, role, ["callback", seq]])
    result = _commit(
        store, policy, scope, item, at, key, digest([text, None]), mode, received, hidden
    )
    if result == "skipped":
        db.execute("INSERT OR IGNORE INTO suppressed VALUES (?,?,?,?)", (*scope, mark))
    return result


def _scope(policy, item):
    role, text = item["role"], item["text"]
    if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
        raise ValueError("invalid visible event")
    if not isinstance(item["thread"], str) or not item["thread"].strip():
        raise ValueError("missing thread")
    project, source = policy["project"], policy["source"]
    return (project, source, digest([project, source, item["thread"]]))


def _mode(db, scope):
    row = db.execute(
        "SELECT mode FROM privacy WHERE project=? AND source=? AND thread=?", scope
    ).fetchone()
    return row["mode"] if row else "normal"


def _accept(store, policy, item, received):
    db = store.db
    scope = _scope(policy, item)
    at = timestamp(item["at"] if item["at"] is not None else received)
    mode = _mode(db, scope)
    native = item["key"]
    continuation = (
        policy["adapter"] in ("claude", "codex")
        and item.get("continued")
        and item["role"] == "assistant"
    )
    if continuation and native is None:
        return "skipped"  # No way to establish whether the first reply was private.
    if native is None:
        return _callback(store, policy, scope, item, at, mode, received)
    key = digest([scope[2], item["role"], ["native", native]])
    fingerprint = digest([item["text"], item["at"]])
    prior = db.execute(
        "SELECT fingerprint,disposition FROM deliveries WHERE event_id=?", (digest([*scope, key]),)
    ).fetchone()
    if continuation:
        # A blocking Stop hook can elicit another visible answer under the
        # same prompt ID. A suppressed first answer keeps the whole turn private.
        if not prior or prior["disposition"] != "accepted":
            return "skipped"
        if prior["fingerprint"] == fingerprint:
            return "retries"
        key = digest([scope[2], "assistant", ["continuation", native, fingerprint]])
        prior = db.execute(
            "SELECT fingerprint FROM deliveries WHERE event_id=?", (digest([*scope, key]),)
        ).fetchone()
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise ValueError("changed event with the same identity")
        return "retries"
    return _commit(store, policy, scope, item, at, key, fingerprint, mode, received)


def contain(store, project, source, adapter, item):
    """After a failed callback, keep or tighten privacy. Never relax it.

    If the callback would have been suppressed, record that so a later retry
    cannot import its text. Returns False when nothing could be recorded."""
    db = store.db
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            policy = feed(db, project, source, adapter)
            scope = _scope(policy, item)
            mode = _mode(db, scope)
            role, text, native = item["role"], item["text"], item["key"]
            new, allowed = decision(mode, role, text)
            if STRICTNESS[new] > STRICTNESS[mode]:
                db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, new))
            if allowed:
                return True
            if native is None:
                db.execute(
                    "INSERT OR IGNORE INTO suppressed VALUES (?,?,?,?)",
                    (*scope, digest([scope[2], role, text])),
                )
            else:
                key = digest([scope[2], role, ["native", native]])
                db.execute(
                    "INSERT OR IGNORE INTO deliveries VALUES (?,?,?,?,?,?,?,?)",
                    (
                        digest([*scope, key]),
                        project,
                        source,
                        digest([text, item["at"]]),
                        "skipped",
                        None,
                        now(),
                        0,
                    ),
                )
        return True
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        return False


def _state(store, project, source, failure):
    """Record the latest outcome. Recording must never mask the original error."""
    db = store.db
    at = now()
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            feed(db, project, source)
            db.execute(
                "INSERT OR IGNORE INTO feed_state(project,source) VALUES (?,?)", (project, source)
            )
            if failure is None:
                db.execute(
                    "UPDATE feed_state SET failing=0, last_success=? WHERE project=? AND source=?",
                    (at, project, source),
                )
            else:
                stage, reason = failure
                db.execute(
                    """UPDATE feed_state SET first_failure=CASE WHEN failing THEN first_failure
                       ELSE ? END, failing=1, stage=?, reason=?, last_failure=?,
                       failures=failures+1 WHERE project=? AND source=?""",
                    (at, stage, reason if reason in REASONS else "error", at, project, source),
                )
        return True
    except (ValueError, sqlite3.Error):
        return False


def failed(store, project, source, stage, reason):
    return _state(store, project, source, (stage, reason))


def succeeded(store, project, source):
    return _state(store, project, source, None)


def capture(
    store,
    project,
    source,
    adapter,
    items,
    file_digest=None,
    name_hash=None,
    ignored=0,
    *,
    checkpoint=None,
):
    """Commit the privacy state, accepted revisions and delivery receipts together."""
    db = store.db
    received = now()
    counts = {"accepted": 0, "skipped": ignored, "retries": 0}
    db.executescript(SCHEMA)  # Additive tables for a v0.3 database.
    with db:
        db.execute("BEGIN IMMEDIATE")
        policy = feed(db, project, source, adapter)
        if file_digest:
            db.execute(
                "INSERT INTO files VALUES (?,?,?,?,?)",
                (project, source, name_hash, file_digest, received),
            )
        for item in items:
            counts[_accept(store, policy, item, received)] += 1
        db.execute(
            """UPDATE feeds SET last_check=?, last_event=CASE WHEN ? THEN ? ELSE last_event END,
               accepted=accepted+?,skipped=skipped+?,retries=retries+?
               WHERE project=? AND source=?""",
            (
                received,
                counts["accepted"],
                received,
                counts["accepted"],
                counts["skipped"],
                counts["retries"],
                project,
                source,
            ),
        )
        if checkpoint is not None:
            checkpoint(db)
        if counts["retries"]:
            db.execute(
                "INSERT OR IGNORE INTO feed_state(project,source) VALUES (?,?)", (project, source)
            )
            db.execute(
                "UPDATE feed_state SET last_retry=? WHERE project=? AND source=?",
                (received, project, source),
            )
    return counts


def health(store, project, sources):
    from .host_hook import paused

    database = store.db.execute("PRAGMA database_list").fetchone()[2]
    rows = []
    for source in sources:
        policy = feed(store.db, project, source)
        row = {
            k: policy[k]
            for k in (
                "source",
                "adapter",
                "since",
                "last_check",
                "last_event",
                "accepted",
                "skipped",
                "retries",
            )
        }
        for name, sql in (
            (
                "held_threads",
                "SELECT count(*) FROM privacy WHERE project=? AND source=? AND mode!='normal'",
            ),
            (
                "pending",
                "SELECT count(*) FROM deliveries WHERE project=? AND source=? AND pending=1",
            ),
            ("files", "SELECT count(*) FROM files WHERE project=? AND source=?"),
        ):
            row[name] = store.db.execute(sql, (project, source)).fetchone()[0]
        if database and paused(database, project, source):
            row["hook_paused"] = True
        if row["adapter"] == "t3":
            state = store.db.execute(
                "SELECT failing,reason FROM feed_state WHERE project=? AND source=?",
                (project, source),
            ).fetchone()
            if state and state["failing"]:
                row["sync_failed"] = state["reason"]
        if row["adapter"] == "antigravity":
            from .antigravity import counters

            row.update(counters(store.db, project, source))
            if row["held_threads"] and "pending_replies" not in row:
                row["prompt_only"] = "Holds require /cortex resume in the same thread"
        rows.append(row)
    return {"project": project, "feeds": rows, "coverage": "observed deliveries only"}
