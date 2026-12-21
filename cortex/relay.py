"""Optional, one-way delivery of newly captured events via an SSH forced command."""

import json
import os
import subprocess

from .capture import SENSITIVE, feed, now
from .records import _unique, encode, identify, slug

MAX_PACKET = 26 * 1024 * 1024  # Includes escaped JSON and its envelope.


def receive(store, project, source, stream):
    """The server chooses the scope. A packet cannot grant its own scope."""
    policy = feed(store.db, project, source, "receiver")
    raw = stream.read(MAX_PACKET + 1)
    if len(raw) > MAX_PACKET:
        raise ValueError("oversized packet")
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    event, revision = identify(record)
    if record["at"] < policy["since"] or SENSITIVE.search(record["text"]):
        raise ValueError("record outside receiver policy")
    if (record["project"], record["source"]) != (project, source):
        raise ValueError("delivery scope mismatch")
    # IDs have already been normalized at the edge. Preserve them so both
    # machines agree on the citation, even on retry after a lost response.
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        if not store._known(event, revision):
            if store.db.execute("SELECT 1 FROM heads WHERE event_id=?", (event,)).fetchone():
                raise ValueError("revision conflict")
            store._append(record, event, revision)
            store.db.execute(
                "UPDATE feeds SET accepted=accepted+1,last_event=? WHERE project=? AND source=?",
                (now(), project, source),
            )
        store.db.execute(
            "UPDATE feeds SET last_check=? WHERE project=? AND source=?", (now(), project, source)
        )
    return {"event_id": event, "revision": revision}


def send(alias, packet):
    """No shell interpolation, remote script, or private key in the repository."""
    result = subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ForwardAgent=no",
            slug(alias),
            "cortex-receive",
        ],
        input=packet,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_unique)


def head(store, project, source):
    """Inspect the pending reference without returning the message or SSH details."""
    if not feed(store.db, project, source)["destination"]:
        raise ValueError("forwarding disabled")
    row = store.db.execute(
        """SELECT event_id,revision,received FROM deliveries
           WHERE project=? AND source=? AND pending=1 ORDER BY rowid LIMIT 1""",
        (project, source),
    ).fetchone()
    return dict(row) if row else None


def deliver(store, project, source, limit=50, *, cancel_head=None):
    """Send a bounded batch. Failed sends stay queued until the next invocation."""
    import fcntl

    # Never hold a SQLite transaction across an SSH call. The OS releases
    # this advisory lock when the descriptor closes, even after a crash.
    filename = store.db.execute("PRAGMA database_list").fetchone()[2]
    fd = os.open(filename + ".delivery.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("delivery already in progress") from exc
        if cancel_head is not None:
            # Compare again under both locks. A lost SSH receipt is never
            # grounds for automatically discarding a pending transfer.
            with store.db:
                store.db.execute("BEGIN IMMEDIATE")
                row = head(store, project, source)
                if not row or tuple(cancel_head) != (row["event_id"], row["revision"]):
                    raise ValueError("pending head changed")
                store.db.execute(
                    """UPDATE deliveries SET pending=-1
                       WHERE project=? AND source=? AND event_id=? AND revision=? AND pending=1""",
                    (project, source, *cancel_head),
                )
            return {"acknowledged": 0, "cancelled": 1}
        return _deliver(store, project, source, limit)
    finally:
        os.close(fd)


def _deliver(store, project, source, limit):
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("invalid batch size")
    alias = feed(store.db, project, source)["destination"]
    if not alias:
        raise ValueError("forwarding disabled")
    pending = store.db.execute(
        """SELECT event_id,revision FROM deliveries
           WHERE project=? AND source=? AND pending=1 ORDER BY rowid LIMIT ?""",
        (project, source, limit),
    ).fetchall()
    sent = held = 0
    for event, revision in pending:
        try:
            evidence = store.evidence(project, [source], event, revision)
        except LookupError:
            evidence = None
        if not evidence or not evidence.pop("current"):
            # Never replay stale text. Record cancellation without losing the receipt.
            state = -1
            held += 1
        else:
            evidence.pop("event_id")
            evidence.pop("revision")
            receipt = send(alias, encode(evidence))
            if receipt != {"event_id": event, "revision": revision}:
                raise ValueError("delivery receipt mismatch")
            state = 0
            sent += 1
        with store.db:
            store.db.execute(
                "UPDATE deliveries SET pending=? WHERE event_id=? AND pending=1", (state, event)
            )
    return {"acknowledged": sent, "cancelled": held}
