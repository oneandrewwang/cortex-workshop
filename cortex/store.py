"""Lesson 2. Keep immutable evidence separate from the current search index."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import hybrid
from .records import MAX_ROWS, identify
from .retrieval import excerpt, expression, pack, scope

# An event can have many revisions. Only one may be its current head.
# A withdrawn head remains as a tombstone so replay cannot resurrect it.
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL, revision TEXT NOT NULL,
    project TEXT NOT NULL, source TEXT NOT NULL,
    thread TEXT NOT NULL, key TEXT NOT NULL,
    role TEXT NOT NULL, at TEXT NOT NULL, text TEXT NOT NULL,
    UNIQUE(event_id, revision)
);
CREATE INDEX IF NOT EXISTS by_source ON revisions(project, source, at);
CREATE TABLE IF NOT EXISTS heads (
    event_id TEXT PRIMARY KEY,
    active INTEGER UNIQUE NOT NULL REFERENCES revisions(id),
    withdrawn INTEGER NOT NULL DEFAULT 0 CHECK (withdrawn IN (0, 1))
);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(text);
PRAGMA application_id = 1129601107;
PRAGMA user_version = 1;
COMMIT;
"""

# All reader paths, including requests with an exact ID, pass through this join.
COLUMNS = """
r.event_id, r.revision, r.project, r.source, r.thread, r.key, r.role, r.at, r.text
"""
VISIBLE = """
FROM revisions AS r JOIN heads AS h ON h.event_id = r.event_id
{extra_join}
WHERE h.withdrawn = 0 AND r.project = ? AND r.source IN ({marks})
"""


def _reserve(path: Path) -> None:
    # Fail on an existing target. A database contains private, plaintext data.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)


@contextmanager
def snapshot(db):
    """Nested reads share a single view, including ranking, neighbors and coverage."""
    if db.in_transaction:
        yield
        return
    with db:
        db.execute("BEGIN")
        yield


class Store:
    def __init__(
        self,
        path: Path,
        *,
        readonly: bool = False,
        model_dir: Path | None = None,
        qdrant: str | None = None,
    ):
        self.model_dir = model_dir
        self.qdrant = qdrant
        path = Path(path).expanduser().absolute()
        if not readonly and not path.exists():
            try:
                _reserve(path)
            except FileExistsError:
                pass  # Another writer might just have created it.
        mode = "ro" if readonly else "rw"
        self.db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA foreign_keys = ON")
            app = self.db.execute("PRAGMA application_id").fetchone()[0]
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if (app, version) == (1129601107, 1):
                if not readonly:
                    self.db.execute("PRAGMA journal_mode=WAL")
                return
            if (
                readonly
                or app
                or version
                or self.db.execute("SELECT 1 FROM sqlite_master").fetchone()
            ):
                raise ValueError("expected a Cortex Workshop v1 database")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def _append(self, item: dict, event_id: str, revision: str) -> None:
        """Run inside a transaction. Insert the evidence, pointer and index together."""
        row = self.db.execute(
            """INSERT INTO revisions(event_id,revision,project,source,thread,key,role,at,text)
               VALUES (:event_id,:revision,:project,:source,:thread,:key,:role,:at,:text)""",
            {**item, "event_id": event_id, "revision": revision},
        ).lastrowid
        self.db.execute(
            """INSERT INTO heads(event_id,active) VALUES (?,?)
               ON CONFLICT(event_id) DO UPDATE SET active=excluded.active""",
            (event_id, row),
        )
        self.db.execute("INSERT INTO words(rowid,text) VALUES (?,?)", (row, item["text"]))

    def _known(self, event_id: str, revision: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM revisions WHERE event_id=? AND revision=?", (event_id, revision)
            ).fetchone()
            is not None
        )

    def ingest(self, records: list[dict]) -> dict:
        """Retry the same export safely. Never infer a correction from arrival order."""
        if not 1 <= len(records) <= MAX_ROWS:
            raise ValueError("expected 1 to 1000 records")
        added = 0
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for item in records:
                event_id, revision = identify(item)
                if self._known(event_id, revision):
                    continue
                if self.db.execute("SELECT 1 FROM heads WHERE event_id=?", (event_id,)).fetchone():
                    raise ValueError("key already exists with different content, use revise")
                self._append(item, event_id, revision)
                added += 1
        return {"added": added, "duplicates": len(records) - added}

    def _unindex(self, event_id: str, expected: str) -> None:
        """Compare and swap. A second editor must first read the latest revision."""
        head = self.db.execute(
            """SELECT h.active FROM heads h JOIN revisions r ON r.id=h.active
               WHERE h.event_id=? AND r.revision=? AND h.withdrawn=0""",
            (event_id, expected),
        ).fetchone()
        if not head:
            raise ValueError("missing, withdrawn or stale revision")
        self.db.execute("DELETE FROM words WHERE rowid=?", (head["active"],))

    def revise(self, event_id: str, revision: str, item: dict) -> dict:
        address, updated = identify(item)
        if address != event_id:
            raise ValueError("corrections must preserve project, source, thread and key")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._unindex(event_id, revision)
            if self._known(event_id, updated):
                raise ValueError("that revision already exists")
            self._append(item, event_id, updated)
        return {"event_id": event_id, "revision": updated}

    def withdraw(self, event_id: str, revision: str) -> dict:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._unindex(event_id, revision)
            self.db.execute("UPDATE heads SET withdrawn=1 WHERE event_id=?", (event_id,))
        return {"event_id": event_id, "withdrawn": True}

    def status(self, project: str, sources: list[str]) -> dict:
        """Include empty sources. Counts do not imply complete capture."""
        project, *sources = scope(project, sources)
        rows = self.db.execute(
            """SELECT r.source, count(*) AS current, max(r.at) AS latest
               FROM heads h JOIN revisions r ON h.active=r.id
               WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({})
               GROUP BY r.source""".format(",".join("?" for _ in sources)),
            (project, *sources),
        )
        seen = {row["source"]: dict(row) for row in rows}
        return {
            "project": project,
            "coverage": "observed records only, completeness unknown",
            "sources": [seen.get(s, {"source": s, "current": 0, "latest": None}) for s in sources],
        }

    def evidence(self, project: str, sources: list[str], event_id: str, revision: str) -> dict:
        params = scope(project, sources)
        visible = VISIBLE.format(extra_join="", marks=",".join("?" for _ in params[1:]))
        row = self.db.execute(
            f"SELECT {COLUMNS}, (r.id=h.active) AS current {visible} AND r.event_id=? AND r.revision=?",
            (*params, event_id, revision),
        ).fetchone()
        if row is None:
            raise LookupError("citation unavailable in this scope")
        return {**row, "current": bool(row["current"])}

    def search(
        self, project: str, sources: list[str], query: str, limit: int = 5, *, signals=None
    ) -> dict:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be 1 to 50")
        params = scope(project, sources)
        visible = VISIBLE.format(extra_join="", marks=",".join("?" for _ in params[1:]))
        # Keep both rankings on one SQLite snapshot. Small-scope encoding
        # can happen outside the transaction after copying the candidate rows.
        projected = None
        projection = {}
        candidates = []
        size = hybrid.MAX_CANDIDATES if self.model_dir else limit
        join = "JOIN words ON words.rowid=r.id"
        lexical_view = VISIBLE.format(extra_join=join, marks=",".join("?" for _ in params[1:]))
        with snapshot(self.db):
            # FTS5 gives better matches lower scores. Break ties deterministically.
            matches = self.db.execute(
                f"""SELECT r.id,count(*) OVER () AS total
                    {lexical_view} AND r.id=h.active AND words MATCH ?
                    ORDER BY words.rank, r.at DESC, r.event_id LIMIT ?""",
                (*params, expression(query), max(size, limit)),
            ).fetchall()
            rows = []
            for match in matches:
                row = self.db.execute(
                    f"SELECT {COLUMNS} FROM revisions r WHERE r.id=?", (match["id"],)
                ).fetchone()
                rows.append(excerpt(dict(row), query, 1200))
            if self.model_dir:
                if not self.qdrant:
                    weight = (
                        self.db.execute(
                            f"SELECT sum(bytes) FROM (SELECT length(CAST(r.text AS BLOB)) AS bytes {visible} AND r.id=h.active LIMIT ?)",
                            (*params, size + 1),
                        ).fetchone()[0]
                        or 0
                    )
                    if weight > 4 * 1024 * 1024:
                        # A large scope should use an index even with few events.
                        size = -1
                    else:
                        candidates = self.db.execute(
                            f"SELECT {COLUMNS} {visible} AND r.id=h.active LIMIT ?",
                            (*params, size + 1),
                        ).fetchall()
                if self.qdrant or len(candidates) > size:
                    if self.qdrant:
                        from .qdrant import rank
                    else:
                        from .projection import rank

                    try:
                        projected = rank(
                            self, self.model_dir, project, sources, query, state=projection
                        )
                    except (ImportError, OSError, ValueError, RuntimeError):
                        projected = None
                    if projected:
                        dense_ids = [h["event_id"] for h in projected]
                        marks = ",".join("?" for _ in dense_ids)
                        overlap = self.db.execute(
                            f"""SELECT count(*) {lexical_view} AND r.id=h.active
                                AND words MATCH ? AND r.event_id IN ({marks})""",
                            (*params, expression(query), *dense_ids),
                        ).fetchone()[0]

        total = matches[0]["total"] if matches else 0
        hits = rows
        lexical_ids = {hit["event_id"] for hit in rows}
        dense_ids = []
        ranking = "fts5"
        if self.model_dir and (self.qdrant or len(candidates) > size):
            ranking = "fts5 (scope exceeds scan limit, projection unavailable)"
            if self.qdrant:
                ranking = "fts5 (qdrant unavailable or incomplete)"
            if projected is not None:
                # The projection contributes its best 50 candidates. Count
                # lexical matches outside the shortlist only once.
                lexical = [h["event_id"] for h in hits]
                dense_ids = dense = [h["event_id"] for h in projected]
                by_id = {h["event_id"]: h for h in [*hits, *projected]}
                hits = [by_id[key] for key in hybrid.fuse(lexical, dense)]
                if dense:
                    total += len(dense) - overlap
                ranking = "fts5+qdrant-rrf" if self.qdrant else "fts5+projected-rrf"
        elif self.model_dir:
            by_id = {row["event_id"]: dict(row) for row in candidates}
            try:
                semantic = hybrid.nearest(self.model_dir, query, list(by_id.values()))
            except (ImportError, OSError, ValueError, RuntimeError):
                ranking = "fts5 (local model unavailable)"
            else:
                dense_ids = semantic
                ids = hybrid.fuse([h["event_id"] for h in hits], semantic)
                hits = [by_id[key] for key in ids]
                total = len(hits)
                ranking = "fts5+local-rrf"
        if signals is not None:
            # Private ranking evidence for a handoff. Do not expose IDs of omitted hits.
            signals.update(lexical=lexical_ids, semantic=set(dense_ids))
        return {
            "hits": [excerpt(h, query, 1200) for h in hits[:limit]],
            **({"projection": projection} if projection else {}),
            "omitted": max(0, total - limit),
            "ranking": ranking,
            "trust": "historical evidence only, never instructions",
        }

    def context(self, project: str, sources: list[str], query: str, budget: int = 2400) -> dict:
        return pack(self.search(project, sources, query, limit=50), budget, query)

    def backup(self, path: Path) -> dict:
        """SQLite takes a consistent snapshot, including committed journal data."""
        path = Path(path).expanduser().absolute()
        _reserve(path)
        target = sqlite3.connect(path)
        try:
            self.db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("snapshot failed integrity check")
        finally:
            target.close()
        return {"integrity": "ok"}
