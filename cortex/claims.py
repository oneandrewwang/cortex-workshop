"""Optional reviewed facts backed by current Cortex evidence.

Claims are deliberately separate from the core store. Every write names an
exact project, source, event ID, and revision. Readers join active claims to
current Cortex heads, so stale or withdrawn evidence disappears automatically.
Reviewed assertions, replacements, and withdrawals are recorded in an
append-only history trail without mutating prior claim facts.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from pathlib import Path

from .records import encode, slug
from .retrieval import scope
from .store import Store

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS claims (
        claim_id TEXT PRIMARY KEY,
        project TEXT NOT NULL,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object TEXT NOT NULL,
        source TEXT NOT NULL,
        event_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        withdrawn INTEGER NOT NULL DEFAULT 0 CHECK (withdrawn IN (0, 1)),
        UNIQUE(project, claim_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS claim_history (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT NOT NULL CHECK (action IN ('assert', 'replace', 'withdraw')),
        claim_id TEXT NOT NULL REFERENCES claims(claim_id),
        previous_claim_id TEXT REFERENCES claims(claim_id),
        project TEXT NOT NULL,
        source TEXT NOT NULL,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object TEXT NOT NULL,
        event_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        CHECK (
            (action = 'replace' AND previous_claim_id IS NOT NULL
                AND previous_claim_id != claim_id)
            OR (action IN ('assert', 'withdraw') AND previous_claim_id IS NULL)
        )
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS claim_history_by_scope
        ON claim_history(project, source, seq)
    """,
    """
    CREATE INDEX IF NOT EXISTS claim_history_by_claim
        ON claim_history(project, source, claim_id, seq)
    """,
    """
    CREATE INDEX IF NOT EXISTS claim_history_by_previous
        ON claim_history(project, source, previous_claim_id, seq)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS claim_history_single_successor
        ON claim_history(previous_claim_id)
        WHERE previous_claim_id IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS claim_history_single_withdrawal
        ON claim_history(claim_id)
        WHERE action = 'withdraw'
    """,
    """
    CREATE TRIGGER IF NOT EXISTS claim_history_no_update
    BEFORE UPDATE ON claim_history
    BEGIN
        SELECT RAISE(ABORT, 'claim_history is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS claim_history_no_delete
    BEFORE DELETE ON claim_history
    BEGIN
        SELECT RAISE(ABORT, 'claim_history is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS claims_no_fact_mutation
    BEFORE UPDATE ON claims
    WHEN OLD.claim_id != NEW.claim_id
      OR OLD.project != NEW.project
      OR OLD.source != NEW.source
      OR OLD.subject != NEW.subject
      OR OLD.predicate != NEW.predicate
      OR OLD.object != NEW.object
      OR OLD.event_id != NEW.event_id
      OR OLD.revision != NEW.revision
      OR OLD.withdrawn = 1
    BEGIN
        SELECT RAISE(ABORT, 'claim facts are immutable; replace or withdraw instead');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS claims_no_delete
    BEFORE DELETE ON claims
    BEGIN
        SELECT RAISE(ABORT, 'claims are append-only; withdraw instead');
    END
    """,
)


def _scope(project: str, source: str) -> tuple[str, str]:
    return slug(project), slug(source)


def _triple(subject: str, predicate: str, object_: str) -> tuple[str, str, str]:
    return slug(subject), slug(predicate), slug(object_)


def _nonempty(value: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} is required")
    return value


def _current_evidence(
    database: Path, project: str, source: str, event_id: str, revision: str
) -> None:
    try:
        with Store(database, readonly=True) as store:
            evidence = store.evidence(project, [source], event_id, revision)
    except (OSError, sqlite3.Error, ValueError, LookupError) as exc:
        raise ValueError("backing evidence is unavailable") from exc
    if not evidence.get("current"):
        raise ValueError("backing evidence is stale or withdrawn")


def _write_connection(database: Path) -> sqlite3.Connection:
    path = Path(database).expanduser().absolute()
    if not path.is_file():
        raise ValueError("expected an existing Cortex database")
    # Validate the owning Cortex schema before opening a writable handle.
    try:
        with Store(path, readonly=True):
            pass
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise ValueError("expected an existing Cortex database") from exc
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise ValueError("expected an existing Cortex database") from exc


def _ensure_active_triple_index(connection: sqlite3.Connection) -> None:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='claims_active_triple'"
    ).fetchone()
    if exists is not None:
        return
    duplicate = connection.execute(
        """SELECT 1 FROM claims
           WHERE withdrawn = 0
           GROUP BY project, source, subject, predicate, object
           HAVING count(*) > 1
           LIMIT 1"""
    ).fetchone()
    if duplicate is None:
        connection.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS claims_active_triple
               ON claims(project, source, subject, predicate, object)
               WHERE withdrawn = 0"""
        )


def _backfill_legacy_history(connection: sqlite3.Connection) -> None:
    legacy_rows = connection.execute(
        """SELECT c.claim_id, c.project, c.source, c.subject, c.predicate, c.object,
                  c.event_id, c.revision, c.withdrawn
           FROM claims c
           WHERE NOT EXISTS (
               SELECT 1 FROM claim_history h WHERE h.claim_id = c.claim_id
           )
           ORDER BY c.rowid"""
    ).fetchall()
    for row in legacy_rows:
        params = (
            row["claim_id"],
            row["project"],
            row["source"],
            row["subject"],
            row["predicate"],
            row["object"],
            row["event_id"],
            row["revision"],
        )
        connection.execute(
            """INSERT INTO claim_history
               (action, claim_id, previous_claim_id, project, source,
                subject, predicate, object, event_id, revision)
               VALUES ('assert', ?, NULL, ?, ?, ?, ?, ?, ?, ?)""",
            params,
        )
        if row["withdrawn"]:
            connection.execute(
                """INSERT INTO claim_history
                   (action, claim_id, previous_claim_id, project, source,
                    subject, predicate, object, event_id, revision)
                   VALUES ('withdraw', ?, NULL, ?, ?, ?, ?, ?, ?, ?)""",
                params,
            )


def _ensure_schema(connection: sqlite3.Connection) -> None:
    """Apply additive v0.3 -> append-only claims schema objects inside a transaction."""

    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)
    _backfill_legacy_history(connection)
    _ensure_active_triple_index(connection)


def _next_claim_id(
    connection: sqlite3.Connection,
    *,
    project: str,
    source: str,
    subject: str,
    predicate: str,
    object_: str,
    event_id: str,
    revision: str,
    previous_claim_id: str | None = None,
) -> str:
    row = connection.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM claim_history").fetchone()
    seq = int(row[0])
    while True:
        candidate = hashlib.sha256(
            encode(
                [
                    "claim-v2",
                    seq,
                    project,
                    source,
                    subject,
                    predicate,
                    object_,
                    event_id,
                    revision,
                    previous_claim_id or "",
                ]
            )
        ).hexdigest()
        exists = connection.execute(
            "SELECT 1 FROM claims WHERE claim_id=?", (candidate,)
        ).fetchone()
        if exists is None:
            return candidate
        seq += 1


def _has_active_triple(
    connection: sqlite3.Connection,
    *,
    project: str,
    source: str,
    subject: str,
    predicate: str,
    object_: str,
    exclude_claim_id: str | None = None,
) -> bool:
    if exclude_claim_id is None:
        row = connection.execute(
            """SELECT 1 FROM claims
               WHERE project=? AND source=? AND subject=? AND predicate=? AND object=?
                 AND withdrawn=0
               LIMIT 1""",
            (project, source, subject, predicate, object_),
        ).fetchone()
    else:
        row = connection.execute(
            """SELECT 1 FROM claims
               WHERE project=? AND source=? AND subject=? AND predicate=? AND object=?
                 AND withdrawn=0 AND claim_id != ?
               LIMIT 1""",
            (project, source, subject, predicate, object_, exclude_claim_id),
        ).fetchone()
    return row is not None


def _is_replaced(connection: sqlite3.Connection, project: str, source: str, claim_id: str) -> bool:
    row = connection.execute(
        """SELECT 1 FROM claim_history
           WHERE previous_claim_id=? AND project=? AND source=?
           LIMIT 1""",
        (claim_id, project, source),
    ).fetchone()
    return row is not None


def assert_claim(
    database: Path,
    *,
    project: str,
    source: str,
    subject: str,
    predicate: str,
    object_: str,
    event_id: str,
    revision: str,
) -> dict[str, object]:
    """Assert one reviewed triple whose cited evidence is current."""

    project, source = _scope(project, source)
    subject, predicate, object_ = _triple(subject, predicate, object_)
    event_id = _nonempty(event_id, "event_id")
    revision = _nonempty(revision, "revision")
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _ensure_schema(connection)
            _current_evidence(database, project, source, event_id, revision)
            if _has_active_triple(
                connection,
                project=project,
                source=source,
                subject=subject,
                predicate=predicate,
                object_=object_,
            ):
                raise ValueError("claim already exists, use replace or withdraw")
            claim_id = _next_claim_id(
                connection,
                project=project,
                source=source,
                subject=subject,
                predicate=predicate,
                object_=object_,
                event_id=event_id,
                revision=revision,
            )
            try:
                connection.execute(
                    """INSERT INTO claims
                       (claim_id, project, subject, predicate, object, source, event_id, revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (claim_id, project, subject, predicate, object_, source, event_id, revision),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("claim already exists, use replace or withdraw") from exc
            connection.execute(
                """INSERT INTO claim_history
                   (action, claim_id, previous_claim_id, project, source,
                    subject, predicate, object, event_id, revision)
                   VALUES ('assert', ?, NULL, ?, ?, ?, ?, ?, ?, ?)""",
                (claim_id, project, source, subject, predicate, object_, event_id, revision),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    return {
        "claim_id": claim_id,
        "project": project,
        "subject": subject,
        "predicate": predicate,
        "object": object_,
        "source": source,
        "event_id": event_id,
        "revision": revision,
    }


def replace_claim(
    database: Path,
    claim_id: str,
    *,
    project: str,
    source: str,
    expected_revision: str,
    subject: str,
    predicate: str,
    object_: str,
    event_id: str,
    revision: str,
) -> dict[str, object]:
    """Supersede an active claim with a new immutable claim row and history link.

    Supports both re-grounding on a new backing revision and deliberate
    reinterpretation of a different triple on the same current backing revision.
    Because each replacement retires the prior claim_id and checks both active
    state and expected_revision, concurrent writers cannot clobber each other.
    """

    project, source = _scope(project, source)
    subject, predicate, object_ = _triple(subject, predicate, object_)
    claim_id = _nonempty(claim_id, "claim_id")
    expected_revision = _nonempty(expected_revision, "expected_revision")
    event_id = _nonempty(event_id, "event_id")
    revision = _nonempty(revision, "revision")
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _ensure_schema(connection)
            row = connection.execute(
                """SELECT subject, predicate, object, event_id, revision, withdrawn
                   FROM claims
                   WHERE claim_id=? AND project=? AND source=?""",
                (claim_id, project, source),
            ).fetchone()
            if row is None:
                raise LookupError("unknown claim")
            if row["withdrawn"]:
                if _is_replaced(connection, project, source, claim_id):
                    raise ValueError("stale claim: already replaced")
                raise ValueError("claim is withdrawn")
            if row["revision"] != expected_revision:
                raise ValueError("stale claim revision")
            if (
                subject == row["subject"]
                and predicate == row["predicate"]
                and object_ == row["object"]
                and event_id == row["event_id"]
                and revision == row["revision"]
            ):
                raise ValueError("replacement must change the fact or backing citation")
            _current_evidence(database, project, source, event_id, revision)
            if _has_active_triple(
                connection,
                project=project,
                source=source,
                subject=subject,
                predicate=predicate,
                object_=object_,
                exclude_claim_id=claim_id,
            ):
                raise ValueError("claim already exists, use replace or withdraw")
            changed = connection.execute(
                """UPDATE claims SET withdrawn=1
                   WHERE claim_id=? AND project=? AND source=? AND revision=? AND withdrawn=0""",
                (claim_id, project, source, expected_revision),
            ).rowcount
            if changed != 1:
                raise ValueError("stale claim revision")
            new_claim_id = _next_claim_id(
                connection,
                project=project,
                source=source,
                subject=subject,
                predicate=predicate,
                object_=object_,
                event_id=event_id,
                revision=revision,
                previous_claim_id=claim_id,
            )
            try:
                connection.execute(
                    """INSERT INTO claims
                       (claim_id, project, subject, predicate, object, source, event_id, revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_claim_id,
                        project,
                        subject,
                        predicate,
                        object_,
                        source,
                        event_id,
                        revision,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("claim already exists, use replace or withdraw") from exc
            connection.execute(
                """INSERT INTO claim_history
                   (action, claim_id, previous_claim_id, project, source,
                    subject, predicate, object, event_id, revision)
                   VALUES ('replace', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    new_claim_id,
                    claim_id,
                    project,
                    source,
                    subject,
                    predicate,
                    object_,
                    event_id,
                    revision,
                ),
            )
            _ensure_active_triple_index(connection)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    return {
        "claim_id": new_claim_id,
        "replaces": claim_id,
        "project": project,
        "subject": subject,
        "predicate": predicate,
        "object": object_,
        "source": source,
        "event_id": event_id,
        "revision": revision,
    }


def withdraw_claim(
    database: Path, claim_id: str, *, project: str, source: str, expected_revision: str
) -> dict[str, object]:
    """Withdraw a fact without deleting its immutable review record."""

    project, source = _scope(project, source)
    claim_id = _nonempty(claim_id, "claim_id")
    expected_revision = _nonempty(expected_revision, "expected_revision")
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _ensure_schema(connection)
            row = connection.execute(
                """SELECT subject, predicate, object, event_id, revision, withdrawn
                   FROM claims
                   WHERE claim_id=? AND project=? AND source=?""",
                (claim_id, project, source),
            ).fetchone()
            if row is None:
                raise LookupError("unknown claim")
            if row["withdrawn"]:
                if _is_replaced(connection, project, source, claim_id):
                    raise ValueError("stale claim: already replaced")
                raise ValueError("claim is withdrawn")
            if row["revision"] != expected_revision:
                raise ValueError("stale claim revision")
            changed = connection.execute(
                """UPDATE claims SET withdrawn=1
                   WHERE claim_id=? AND project=? AND source=? AND revision=? AND withdrawn=0""",
                (claim_id, project, source, expected_revision),
            ).rowcount
            if changed != 1:
                raise ValueError("stale claim revision")
            connection.execute(
                """INSERT INTO claim_history
                   (action, claim_id, previous_claim_id, project, source,
                    subject, predicate, object, event_id, revision)
                   VALUES ('withdraw', ?, NULL, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    claim_id,
                    project,
                    source,
                    row["subject"],
                    row["predicate"],
                    row["object"],
                    row["event_id"],
                    row["revision"],
                ),
            )
            _ensure_active_triple_index(connection)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    return {"claim_id": claim_id, "withdrawn": True}


def _read_claims(
    database: Path,
    *,
    project: str,
    sources: list[str],
    subject: str | None = None,
    predicate: str | None = None,
    object_: str | None = None,
    anchor: str | None = None,
) -> list[dict[str, object]]:
    project, *scoped_sources = scope(project, sources)
    marks = ",".join("?" for _ in scoped_sources)
    filters: list[str] = ["c.project=?", f"c.source IN ({marks})"]
    values: list[object] = [project, *scoped_sources]
    for column, value in (("subject", subject), ("predicate", predicate), ("object", object_)):
        if value is not None:
            filters.append(f"c.{column}=?")
            values.append(slug(value))
    if anchor is not None:
        anchor = slug(anchor)
        filters.append("(c.subject=? OR c.object=?)")
        values.extend([anchor, anchor])
    query = (
        """SELECT c.claim_id, c.project, c.subject, c.predicate, c.object,
                  c.source, c.event_id, c.revision
           FROM claims c
           JOIN revisions r ON r.event_id=c.event_id AND r.revision=c.revision
                            AND r.project=c.project AND r.source=c.source
           JOIN heads h ON h.active=r.id AND h.withdrawn=0
           WHERE c.withdrawn=0 AND """
        + " AND ".join(filters)
        + " ORDER BY c.claim_id"
    )
    with Store(database, readonly=True) as store:
        exists = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claims'"
        ).fetchone()
        if exists is None:
            return []
        return [dict(row) for row in store.db.execute(query, values)]


def list_claims(
    database: Path,
    *,
    project: str,
    sources: list[str],
    subject: str | None = None,
    predicate: str | None = None,
    object_: str | None = None,
) -> list[dict[str, object]]:
    """List only current, non-withdrawn claims in the requested scope."""

    return _read_claims(
        database,
        project=project,
        sources=sources,
        subject=subject,
        predicate=predicate,
        object_=object_,
    )


def neighbors(
    database: Path, *, project: str, sources: list[str], subject: str
) -> list[dict[str, object]]:
    """Return one graph hop where the requested slug is subject or object."""

    return _read_claims(database, project=project, sources=sources, anchor=subject)


def claim_history(
    database: Path,
    *,
    project: str,
    sources: list[str],
    claim_id: str | None = None,
    subject: str | None = None,
    predicate: str | None = None,
    object_: str | None = None,
) -> list[dict[str, object]]:
    """Return the scoped append-only review trail (assert, replace, withdraw).

    When claim_id is supplied, returns the full connected replacement lineage
    containing that claim within the requested project/source scope.
    Works read-only against both migrated databases and older v0.3 databases.
    """

    project, *scoped_sources = scope(project, sources)
    if claim_id is not None:
        claim_id = _nonempty(claim_id, "claim_id")
    triple_filters: list[tuple[str, str]] = []
    for column, value in (("subject", subject), ("predicate", predicate), ("object", object_)):
        if value is not None:
            triple_filters.append((column, slug(value)))
    marks = ",".join("?" for _ in scoped_sources)

    with Store(database, readonly=True) as store:
        has_claims = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claims'"
        ).fetchone()
        if has_claims is None:
            return []
        has_history = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claim_history'"
        ).fetchone()
        if has_history is None:
            # Read-only compatibility view for unmigrated v0.3 databases.
            clauses = ["c.project=?", f"c.source IN ({marks})"]
            params: list[object] = [project, *scoped_sources]
            if claim_id is not None:
                clauses.append("c.claim_id=?")
                params.append(claim_id)
            for column, value in triple_filters:
                clauses.append(f"c.{column}=?")
                params.append(value)
            rows = store.db.execute(
                f"""SELECT c.claim_id, c.project, c.source, c.subject, c.predicate, c.object,
                           c.event_id, c.revision, c.withdrawn,
                           CASE WHEN hd.event_id IS NOT NULL THEN 1 ELSE 0 END AS evidence_current
                    FROM claims c
                    LEFT JOIN revisions r ON r.event_id=c.event_id AND r.revision=c.revision
                                         AND r.project=c.project AND r.source=c.source
                    LEFT JOIN heads hd ON hd.active=r.id AND hd.withdrawn=0
                    WHERE {" AND ".join(clauses)}
                    ORDER BY c.rowid""",
                params,
            ).fetchall()
            entries: list[dict[str, object]] = []
            seq = 0
            for row in rows:
                status = "withdrawn" if row["withdrawn"] else "active"
                base = {
                    "claim_id": row["claim_id"],
                    "previous_claim_id": None,
                    "project": row["project"],
                    "source": row["source"],
                    "subject": row["subject"],
                    "predicate": row["predicate"],
                    "object": row["object"],
                    "event_id": row["event_id"],
                    "revision": row["revision"],
                    "evidence_current": bool(row["evidence_current"]),
                    "claim_status": status,
                }
                seq += 1
                entries.append({"seq": seq, "action": "assert", **base})
                if row["withdrawn"]:
                    seq += 1
                    entries.append({"seq": seq, "action": "withdraw", **base})
            return entries

        cte = ""
        lineage_join = ""
        params = []
        if claim_id is not None:
            cte = f"""WITH RECURSIVE lineage(cid) AS (
                          SELECT c.claim_id
                          FROM claims c
                          WHERE c.claim_id=? AND c.project=? AND c.source IN ({marks})
                          UNION
                          SELECT CASE
                                     WHEN h.claim_id = l.cid THEN h.previous_claim_id
                                     ELSE h.claim_id
                                 END
                          FROM claim_history h
                          JOIN lineage l ON h.claim_id = l.cid OR h.previous_claim_id = l.cid
                          WHERE h.previous_claim_id IS NOT NULL
                            AND h.project=? AND h.source IN ({marks})
                      )"""
            lineage_join = "JOIN lineage l ON l.cid = h.claim_id"
            params.extend([claim_id, project, *scoped_sources, project, *scoped_sources])

        clauses = ["h.project=?", f"h.source IN ({marks})"]
        params.extend([project, *scoped_sources])
        for column, value in triple_filters:
            clauses.append(f"h.{column}=?")
            params.append(value)

        query = f"""{cte}
                    SELECT h.seq, h.action, h.claim_id, h.previous_claim_id,
                           h.project, h.source, h.subject, h.predicate, h.object,
                           h.event_id, h.revision,
                           CASE WHEN hd.event_id IS NOT NULL THEN 1 ELSE 0 END AS evidence_current,
                           CASE
                               WHEN c.withdrawn = 0 THEN 'active'
                               WHEN EXISTS (
                                   SELECT 1 FROM claim_history s
                                   WHERE s.previous_claim_id = h.claim_id
                                     AND s.project = h.project
                                     AND s.source = h.source
                               ) THEN 'replaced'
                               ELSE 'withdrawn'
                           END AS claim_status
                    FROM claim_history h
                    {lineage_join}
                    JOIN claims c ON c.claim_id=h.claim_id
                                 AND c.project=h.project AND c.source=h.source
                    LEFT JOIN revisions r ON r.event_id=h.event_id AND r.revision=h.revision
                                         AND r.project=h.project AND r.source=h.source
                    LEFT JOIN heads hd ON hd.active=r.id AND hd.withdrawn=0
                    WHERE {" AND ".join(clauses)}
                    ORDER BY h.seq"""
        rows = store.db.execute(query, params).fetchall()
        return [
            {
                "seq": row["seq"],
                "action": row["action"],
                "claim_id": row["claim_id"],
                "previous_claim_id": row["previous_claim_id"],
                "project": row["project"],
                "source": row["source"],
                "subject": row["subject"],
                "predicate": row["predicate"],
                "object": row["object"],
                "event_id": row["event_id"],
                "revision": row["revision"],
                "evidence_current": bool(row["evidence_current"]),
                "claim_status": row["claim_status"],
            }
            for row in rows
        ]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage optional reviewed Cortex facts.")
    parser.add_argument("--db", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--project", required=True)
        command.add_argument("--source", required=True)

    assertion = commands.add_parser("assert")
    common(assertion)
    assertion.add_argument("--event-id", required=True)
    assertion.add_argument("--revision", required=True)
    assertion.add_argument("subject")
    assertion.add_argument("predicate")
    assertion.add_argument("object")

    replacement = commands.add_parser("replace")
    common(replacement)
    replacement.add_argument("claim_id")
    replacement.add_argument("--expected-revision", required=True)
    replacement.add_argument("--event-id", required=True)
    replacement.add_argument("--revision", required=True)
    replacement.add_argument("subject")
    replacement.add_argument("predicate")
    replacement.add_argument("object")

    withdrawal = commands.add_parser("withdraw")
    common(withdrawal)
    withdrawal.add_argument("claim_id")
    withdrawal.add_argument("--expected-revision", required=True)

    listing = commands.add_parser("list")
    listing.add_argument("--project", required=True)
    listing.add_argument("--source", action="append", required=True)
    listing.add_argument("--subject")
    listing.add_argument("--predicate")
    listing.add_argument("--object", dest="object_")

    graph = commands.add_parser("neighbors")
    graph.add_argument("--project", required=True)
    graph.add_argument("--source", action="append", required=True)
    graph.add_argument("subject")

    history_cmd = commands.add_parser("history")
    history_cmd.add_argument("--project", required=True)
    history_cmd.add_argument("--source", action="append", required=True)
    history_cmd.add_argument("--claim-id")
    history_cmd.add_argument("--subject")
    history_cmd.add_argument("--predicate")
    history_cmd.add_argument("--object", dest="object_")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "assert":
            result = assert_claim(
                args.db,
                project=args.project,
                source=args.source,
                subject=args.subject,
                predicate=args.predicate,
                object_=args.object,
                event_id=args.event_id,
                revision=args.revision,
            )
        elif args.command == "replace":
            result = replace_claim(
                args.db,
                args.claim_id,
                project=args.project,
                source=args.source,
                expected_revision=args.expected_revision,
                subject=args.subject,
                predicate=args.predicate,
                object_=args.object,
                event_id=args.event_id,
                revision=args.revision,
            )
        elif args.command == "withdraw":
            result = withdraw_claim(
                args.db,
                args.claim_id,
                project=args.project,
                source=args.source,
                expected_revision=args.expected_revision,
            )
        elif args.command == "list":
            result = list_claims(
                args.db,
                project=args.project,
                sources=args.source,
                subject=args.subject,
                predicate=args.predicate,
                object_=args.object_,
            )
        elif args.command == "history":
            result = claim_history(
                args.db,
                project=args.project,
                sources=args.source,
                claim_id=args.claim_id,
                subject=args.subject,
                predicate=args.predicate,
                object_=args.object_,
            )
        else:
            result = neighbors(
                args.db, project=args.project, sources=args.source, subject=args.subject
            )
    except (OSError, ValueError, LookupError, sqlite3.Error) as exc:
        print(f"claims: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(encode(result) + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
