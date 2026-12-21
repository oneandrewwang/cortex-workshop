"""Optional reviewed facts backed by current Cortex evidence.

Claims are deliberately separate from the core store. Every write names an
exact project, source, event ID, and revision. Readers join those fields to the
current Cortex heads, so stale or withdrawn evidence disappears automatically.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from pathlib import Path

from .records import encode, slug
from .store import Store

SCHEMA = """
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
);
"""


def _scope(project: str, source: str) -> tuple[str, str]:
    return slug(project), slug(source)


def _triple(subject: str, predicate: str, object_: str) -> tuple[str, str, str]:
    return slug(subject), slug(predicate), slug(object_)


def _claim_id(project: str, source: str, subject: str, predicate: str, object_: str) -> str:
    return hashlib.sha256(encode([project, source, subject, predicate, object_])).hexdigest()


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
        connection = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
        connection.execute(SCHEMA)
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise ValueError("expected an existing Cortex database") from exc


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
    claim_id = _claim_id(project, source, subject, predicate, object_)
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _current_evidence(database, project, source, event_id, revision)
            try:
                connection.execute(
                    """INSERT INTO claims
                       (claim_id, project, subject, predicate, object, source, event_id, revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (claim_id, project, subject, predicate, object_, source, event_id, revision),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("claim already exists, use replace or withdraw") from exc
            connection.commit()
        except BaseException:
            connection.rollback()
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
    """Compare-and-swap a fact and its exact backing citation."""

    project, source = _scope(project, source)
    subject, predicate, object_ = _triple(subject, predicate, object_)
    if not isinstance(claim_id, str) or not claim_id:
        raise ValueError("claim_id is required")
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT revision, withdrawn, event_id FROM claims WHERE claim_id=? AND project=? AND source=?",
                (claim_id, project, source),
            ).fetchone()
            if row is None:
                raise LookupError("unknown claim")
            if row[1]:
                raise ValueError("claim is withdrawn")
            if row[0] != expected_revision:
                raise ValueError("stale claim revision")
            if revision == expected_revision:
                raise ValueError("replacement requires a new evidence revision")
            _current_evidence(database, project, source, event_id, revision)
            changed = connection.execute(
                """UPDATE claims SET subject=?, predicate=?, object=?, event_id=?, revision=?
                   WHERE claim_id=? AND project=? AND source=? AND revision=? AND withdrawn=0""",
                (
                    subject,
                    predicate,
                    object_,
                    event_id,
                    revision,
                    claim_id,
                    project,
                    source,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("stale claim revision")
            connection.commit()
        except BaseException:
            connection.rollback()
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


def withdraw_claim(
    database: Path, claim_id: str, *, project: str, source: str, expected_revision: str
) -> dict[str, object]:
    """Withdraw a fact without deleting its review record."""

    project, source = _scope(project, source)
    if not isinstance(claim_id, str) or not claim_id:
        raise ValueError("claim_id is required")
    connection = _write_connection(database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT revision, withdrawn, event_id FROM claims WHERE claim_id=? AND project=? AND source=?",
                (claim_id, project, source),
            ).fetchone()
            if row is None:
                raise LookupError("unknown claim")
            if row[1]:
                raise ValueError("claim is withdrawn")
            if row[0] != expected_revision:
                raise ValueError("stale claim revision")
            try:
                with Store(database, readonly=True) as store:
                    store.evidence(project, [source], row[2], row[0])
            except LookupError:
                # Withdrawal is still allowed when the backing evidence was
                # already withdrawn. The claim is hidden either way.
                pass
            connection.execute(
                "UPDATE claims SET withdrawn=1 WHERE claim_id=? AND project=? AND source=? AND revision=?",
                (claim_id, project, source, expected_revision),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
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
    project = slug(project)
    if not isinstance(sources, list) or not sources:
        raise ValueError("supply at least one source")
    sources = list(dict.fromkeys(slug(source) for source in sources))
    filters: list[str] = ["c.project=?", "c.source IN ({})".format(",".join("?" for _ in sources))]
    values: list[object] = [project, *sources]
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
