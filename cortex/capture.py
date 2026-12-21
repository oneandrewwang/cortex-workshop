"""The capture boundary. Only selected message fields can reach the store."""

import hashlib
import os
import re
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
"""

# These patterns are a tripwire, never a proof that text is anonymous.
SENSITIVE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:bearer|basic)\s+\S{8,}|"
    r"\b(?:api[-_ ]?key|password|passwd|access[-_ ]?token|secret)\s*[:=]|"
    r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{8,}|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|/(?:Users|home)/[^/\s]+|[a-z]:\\Users\\",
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


def _accept(store, policy, item, received):
    db = store.db
    project, source = policy["project"], policy["source"]
    role, text = item["role"], item["text"]
    if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
        raise ValueError("invalid visible event")
    at = timestamp(item["at"] if item["at"] is not None else received)
    thread = digest([project, source, item["thread"]])
    native = item["key"]
    if not isinstance(item["thread"], str) or not item["thread"].strip():
        raise ValueError("missing thread")
    # Some clients lack message IDs. Collapse identical text in the same
    # role/thread conservatively. A replay must never unhide a private turn.
    identity = ["native", native] if native is not None else ["content", digest(text)]
    key = digest([thread, role, identity])
    record = dict(
        project=project, source=source, thread=thread, key=key, at=at, role=role, text=text
    )
    event_id = digest([project, source, thread, key])
    fingerprint = digest([text, item["at"] if native is not None else None])
    prior = db.execute("SELECT * FROM deliveries WHERE event_id=?", (event_id,)).fetchone()
    scope = (project, source, thread)
    row = db.execute(
        "SELECT mode FROM privacy WHERE project=? AND source=? AND thread=?", scope
    ).fetchone()
    mode = row["mode"] if row else "normal"
    if native is None and role == "user" and text.strip().lower().startswith("/cortex"):
        # Without a stable message ID each command callback is a new command.
        # The host must deliver commands in order. Hold remains the safe default.
        mode, _ = decision(mode, role, text)
        db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, mode))
        return "skipped"
    if prior:
        if role == "user" and native is None and SENSITIVE.search(text) and mode == "normal":
            db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, "once"))
        if prior["fingerprint"] != fingerprint:
            raise ValueError("changed event with the same identity")
        return "retries"

    mode, allowed = decision(mode, role, text)
    # Honor older privacy controls in an export even if the cutoff falls
    # halfway through a hold. Never import the older message body.
    allowed = allowed and at >= policy["since"]
    db.execute("INSERT OR REPLACE INTO privacy VALUES (?,?,?,?)", (*scope, mode))
    revision = None
    if allowed:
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


def capture(store, project, source, adapter, items, file_digest=None, name_hash=None, ignored=0):
    """Commit the privacy state, accepted revisions and delivery receipts together."""
    db = store.db
    received = now()
    counts = {"accepted": 0, "skipped": ignored, "retries": 0}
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
    return counts


def health(store, project, sources):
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
        rows.append(row)
    return {"project": project, "feeds": rows, "coverage": "observed deliveries only"}
