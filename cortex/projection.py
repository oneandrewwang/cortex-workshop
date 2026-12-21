"""Optional, local dense projection for larger Cortex collections.

The canonical rows remain in ``revisions`` and ``heads``.  This module stores
only normalized model vectors in the same SQLite file.  Every read joins the
current head, so a correction or withdrawal cannot leave an old vector visible.
"""

from __future__ import annotations

import heapq
import math
import sqlite3
from pathlib import Path
from typing import Any

from . import hybrid
from .retrieval import scope

VECTOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS cortex_vectors (
    event_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    model_key TEXT NOT NULL,
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    vector BLOB NOT NULL,
    PRIMARY KEY (event_id, revision, model_key)
);
CREATE INDEX IF NOT EXISTS cortex_vectors_model ON cortex_vectors(model_key);
"""

MODEL_KEY = hybrid.manifest_key(hybrid.FILES)  # Original Potion index identity.


def _matrix(model_dir: Path, texts: list[str]):
    """Encode and validate a batch, returning finite unit rows."""
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - model2vec supplies numpy
        raise RuntimeError("the vector extra needs numpy") from exc

    if not texts:
        return np.empty((0, 0), dtype=np.float32)
    values = np.asarray(
        hybrid.encoder(Path(model_dir).expanduser()).encode(texts), dtype=np.float32
    )
    if values.ndim != 2 or values.shape[0] != len(texts) or values.shape[1] < 1:
        raise ValueError("encoder returned an invalid matrix")
    if not np.isfinite(values).all():
        raise ValueError("encoder returned a non-finite vector")
    norms = np.linalg.norm(values, axis=1)
    if not np.isfinite(norms).all() or np.any(norms <= 1e-12):
        raise ValueError("encoder returned a zero vector")
    values = values / norms[:, None]
    if not np.isfinite(values).all():
        raise ValueError("normalized vector is non-finite")
    return np.asarray(values, dtype=np.float32)


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.executescript(VECTOR_SCHEMA)


def _counts(
    db: sqlite3.Connection, project: str, sources: list[str], model_key: str
) -> tuple[int, int]:
    marks = ",".join("?" for _ in sources)
    params = (project, *sources)
    current = db.execute(
        f"""SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})""",
        params,
    ).fetchone()[0]
    indexed = db.execute(
        f"""SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id
        JOIN cortex_vectors v ON v.event_id=r.event_id AND v.revision=r.revision
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})
        AND v.model_key=?""",
        (*params, model_key),
    ).fetchone()[0]
    return int(current), int(indexed)


def build(
    store: Any, model_dir: Path, project: str, sources: list[str], batch: int = 128
) -> dict[str, int]:
    """Index at most ``batch`` current rows and report what remains.

    Encoding happens before the write transaction.  The final conditional
    insert compares each candidate with the current head.  A correction or
    withdrawal that commits during encoding is therefore skipped, never left
    as the vector for the new head.
    """
    if type(batch) is not int or not 1 <= batch <= 2048:
        raise ValueError("batch must be from 1 to 2048")
    project, *sources = scope(project, sources)
    database = Path(model_dir).expanduser()
    key = hybrid.model_key(model_dir)
    # Load and verify the model before changing the database schema.
    hybrid.encoder(database)
    _ensure_schema(store.db)
    marks = ",".join("?" for _ in sources)
    with store.db:
        store.db.execute(
            f"""DELETE FROM cortex_vectors WHERE model_key=? AND (event_id,revision) IN
            (SELECT r.event_id,r.revision FROM revisions r JOIN heads h ON h.event_id=r.event_id
            WHERE r.project=? AND r.source IN ({marks}) AND (h.withdrawn=1 OR h.active!=r.id))""",
            (key, project, *sources),
        )
    candidates = store.db.execute(
        f"""SELECT r.event_id, r.revision, r.text FROM revisions r
        JOIN heads h ON h.active=r.id
        LEFT JOIN cortex_vectors v ON v.event_id=r.event_id AND v.revision=r.revision
            AND v.model_key=?
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})
            AND v.event_id IS NULL
        ORDER BY r.id LIMIT ?""",
        (key, project, *sources, batch),
    )
    rows, weight = [], 0
    for row in candidates:
        weight += len(row["text"].encode("utf-8"))
        if rows and weight > 4 * 1024 * 1024:
            break
        rows.append(row)
    candidates.close()
    vectors = _matrix(database, [row["text"] for row in rows])
    inserted = 0
    if rows:
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            for row, vector in zip(rows, vectors, strict=True):
                # The write lock prevents a concurrent writer after BEGIN.
                # This predicate handles a writer that committed before us
                # acquired the lock.
                result = store.db.execute(
                    """INSERT OR IGNORE INTO cortex_vectors
                    (event_id, revision, model_key, dimension, vector)
                    SELECT ?, ?, ?, ?, ?
                    WHERE EXISTS (
                        SELECT 1 FROM revisions r JOIN heads h ON h.active=r.id
                        WHERE h.withdrawn=0 AND r.event_id=? AND r.revision=?
                    )""",
                    (
                        row["event_id"],
                        row["revision"],
                        key,
                        int(vector.size),
                        vector.tobytes(),
                        row["event_id"],
                        row["revision"],
                    ),
                )
                inserted += max(0, int(result.rowcount))
    current, indexed = _counts(store.db, project, sources, key)
    return {
        "indexed": inserted,
        "current": current,
        "missing": max(0, current - indexed),
        "remaining": max(0, current - indexed),
    }


def rank(
    store: Any,
    model_dir: Path,
    project: str,
    sources: list[str],
    query: str,
    limit: int = 50,
    *,
    state=None,
) -> list[dict] | None:
    """Return dense hits for indexed current heads, or ``None`` if unavailable."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be from 1 to 50")
    project, *sources = scope(project, sources)
    key = hybrid.model_key(model_dir)
    table = store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cortex_vectors'"
    ).fetchone()
    if table is None:
        return None
    current, indexed = _counts(store.db, project, sources, key)
    if state is not None:
        state.update(lagging=indexed < current, pending_backlog=current - indexed)
    if current and not indexed:
        return None
    if current == 0:
        return []
    query_vector = hybrid.encode_query(Path(model_dir).expanduser(), query)
    rows = store.db.execute(
        f"""SELECT r.event_id, r.revision, v.dimension, v.vector
        FROM revisions r JOIN heads h ON h.active=r.id
        JOIN cortex_vectors v ON v.event_id=r.event_id AND v.revision=r.revision
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({",".join("?" for _ in sources)})
          AND v.model_key=?""",
        (project, *sources, key),
    )
    import numpy as np

    # Keep only the top ``limit`` scores while streaming vectors.  Text is
    # fetched in a second query after ranking, so a large projection does not
    # materialize every message body in memory.
    top: list[tuple[float, int, str, str]] = []
    cutoff = hybrid.minimum_score(key)
    ordinal = 0
    for row in rows:
        dimension = int(row["dimension"])
        if dimension != len(query_vector) or dimension <= 0 or len(row["vector"]) != dimension * 4:
            return None
        vector = np.frombuffer(row["vector"], dtype=np.float32)
        if not np.isfinite(vector).all():
            return None
        norm = float(np.linalg.norm(vector))
        if not math.isfinite(norm) or abs(norm - 1.0) > 0.02:
            return None
        score = float(vector @ query_vector)
        if math.isfinite(score) and score >= cutoff:
            entry = (score, ordinal, row["event_id"], row["revision"])
            ordinal += 1
            if len(top) < limit:
                heapq.heappush(top, entry)
            elif entry > top[0]:
                heapq.heapreplace(top, entry)
    if not top:
        return []
    selected = {event_id: (score, revision) for score, _, event_id, revision in top}
    marks = ",".join("?" for _ in selected)
    text_rows = store.db.execute(
        f"""SELECT r.event_id, r.revision, r.project, r.source, r.thread,
        r.key, r.role, r.at, r.text
        FROM revisions r JOIN heads h ON h.active=r.id
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({",".join("?" for _ in sources)})
          AND r.event_id IN ({marks})""",
        (project, *sources, *selected),
    )
    from .retrieval import excerpt

    ranked: list[tuple[float, dict]] = []
    for row in text_rows:
        score, revision = selected.get(row["event_id"], (-1.0, ""))
        if row["revision"] != revision:
            continue
        ranked.append((score, excerpt(dict(row), query, 1200)))
    ranked.sort(key=lambda item: (-item[0], item[1]["event_id"]))
    return [item[1] for item in ranked]
