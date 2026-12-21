"""Optional Qdrant REST projection.

The canonical SQLite store remains authoritative. Qdrant receives normalized
vectors and small identity payloads only. Every read joins returned identities
back to current SQLite heads before exposing a citation.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import re
import sqlite3
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import hybrid
from .records import encode
from .retrieval import scope

MAX_CHUNK_BYTES = 384
COLLECTION_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


class QdrantUnavailable(RuntimeError):
    """The configured local Qdrant endpoint could not serve a request."""


class QdrantNotFound(QdrantUnavailable):
    pass


def _endpoint(store) -> tuple[str, int]:
    raw = getattr(store, "qdrant", None)
    if not isinstance(raw, str):
        raise QdrantUnavailable("Qdrant URL is not configured")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username
        or parsed.password
    ):
        raise QdrantUnavailable("Qdrant must use loopback HTTP without credentials")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise QdrantUnavailable("Qdrant URL must be a bare loopback endpoint")
    if parsed.port is None or not 1 <= parsed.port <= 65535:
        raise QdrantUnavailable("Qdrant URL must include a valid port")
    return parsed.hostname, parsed.port


def _request(store, method: str, path: str, body: dict | None = None) -> dict:
    host, port = _endpoint(store)
    connection = http.client.HTTPConnection(host, port, timeout=4)
    try:
        payload = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        connection.request(
            method,
            path,
            body=payload,
            headers={"Content-Type": "application/json"} if payload else {},
        )
        response = connection.getresponse()
        raw = response.read(2_000_001)
        if response.status == 404:
            raise QdrantNotFound("Qdrant object not found")
        if response.status < 200 or response.status >= 300:
            raise QdrantUnavailable(f"Qdrant HTTP {response.status}")
        try:
            result = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise QdrantUnavailable("Qdrant returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise QdrantUnavailable("Qdrant returned an invalid response")
        return result
    except (OSError, http.client.HTTPException) as exc:
        raise QdrantUnavailable("Qdrant is unavailable") from exc
    finally:
        connection.close()


def _request_retry(store, method: str, path: str, body: dict | None = None) -> dict:
    last = None
    for _ in range(2):
        try:
            return _request(store, method, path, body)
        except QdrantNotFound:
            raise
        except QdrantUnavailable as exc:
            last = exc
    raise last or QdrantUnavailable("Qdrant is unavailable")


def _point_id(event_id, revision, index):
    digest = hashlib.sha256(encode([event_id, revision, index])).digest()
    return str(uuid.UUID(bytes=digest[:16]))


def _unit_vector(vector):
    try:
        import numpy as np

        values = np.asarray(vector, dtype=np.float32).reshape(-1)
    except (ImportError, TypeError, ValueError) as exc:
        raise QdrantUnavailable("encoder returned an invalid vector") from exc
    norm = float(np.linalg.norm(values))
    if (
        values.size == 0
        or not np.isfinite(values).all()
        or not math.isfinite(norm)
        or norm <= 1e-12
    ):
        raise QdrantUnavailable("encoder returned a non-finite or zero vector")
    return (values / norm).astype(np.float32)


def _chunks(text: str) -> list[tuple[str, int, int]]:
    data = text.encode("utf-8")
    if not data:
        return []
    chunks = []
    start = 0
    while start < len(data):
        end = min(start + MAX_CHUNK_BYTES, len(data))
        while end > start:
            try:
                value = data[start:end].decode("utf-8")
            except UnicodeDecodeError:
                end -= 1
            else:
                chunks.append((value, start, end))
                start = end
                break
        else:
            raise ValueError("text cannot be split into UTF-8 chunks")
    return chunks


def _database_identity(store) -> str:
    # An independent new store at a reused path must get a fresh collection.
    if not store.db.execute("SELECT 1 FROM sqlite_master WHERE name='vector_store_id'").fetchone():
        raise QdrantUnavailable("run project once to create an index identity")
    return store.db.execute("SELECT identity FROM vector_store_id WHERE id=1").fetchone()[0]


def _collection(store, model_key: str) -> str:
    name = f"cortex_{_database_identity(store)}_{model_key[:24]}"
    if not COLLECTION_RE.fullmatch(name):
        raise ValueError("invalid derived collection name")
    return name


def _receipt_schema(db: sqlite3.Connection) -> None:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS vector_store_id (
        id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL
    );
    INSERT OR IGNORE INTO vector_store_id VALUES(1,lower(hex(randomblob(16))));
    CREATE TABLE IF NOT EXISTS vector_attempts (
        event_id TEXT NOT NULL, revision TEXT NOT NULL, model_key TEXT NOT NULL,
        PRIMARY KEY(event_id,revision,model_key)
    );
    CREATE TABLE IF NOT EXISTS qdrant_receipts (
        event_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        model_key TEXT NOT NULL,
        chunks INTEGER NOT NULL CHECK (chunks > 0),
        PRIMARY KEY (event_id, revision, model_key)
    );
    CREATE INDEX IF NOT EXISTS qdrant_receipt_model ON qdrant_receipts(model_key);
    """)


def _counts(store, project: str, sources: list[str], model_key: str) -> tuple[int, int]:
    marks = ",".join("?" for _ in sources)
    params = (project, *sources)
    current = store.db.execute(
        f"SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})",
        params,
    ).fetchone()[0]
    indexed = store.db.execute(
        f"""SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id
        JOIN qdrant_receipts q ON q.event_id=r.event_id AND q.revision=r.revision
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks}) AND q.model_key=?""",
        (*params, model_key),
    ).fetchone()[0]
    return int(current), int(indexed)


def _filter(project, sources, key):
    return {
        "must": [
            {"key": "project", "match": {"value": project}},
            {"key": "model_key", "match": {"value": key}},
            {"key": "source", "match": {"any": sources}},
        ]
    }


def coverage(store, project: str, sources: list[str]) -> dict:
    """Compare local revision receipts with a filtered count from Qdrant."""
    project, *sources = scope(project, sources)
    model = getattr(store, "model_dir", None)
    key = hybrid.model_key(model) if model else getattr(store, "qdrant_model_key", None)
    with_receipts = store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='qdrant_receipts'"
    ).fetchone()
    marks = ",".join("?" for _ in sources)
    if not key or not with_receipts:
        current = store.db.execute(
            f"SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})",
            (project, *sources),
        ).fetchone()[0]
        return dict(
            current=current, indexed=0, remaining=current, missing=current, remote="unknown"
        )
    current, indexed = _counts(store, project, sources, key)
    expected = store.db.execute(
        f"""SELECT coalesce(sum(q.chunks), 0) FROM revisions r JOIN heads h ON h.active=r.id
        JOIN qdrant_receipts q ON q.event_id=r.event_id AND q.revision=r.revision
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks}) AND q.model_key=?""",
        (project, *sources, key),
    ).fetchone()[0]
    remote, count = "unknown", None
    if current or with_receipts:
        try:
            result = _request_retry(
                store,
                "POST",
                f"/collections/{_collection(store, key)}/points/count",
                {"exact": True, "filter": _filter(project, sources, key)},
            )
            count = result["result"]["count"]
            if type(count) is not int:
                raise ValueError("invalid count")
            remote = (
                "loss-detected" if count < expected else "surplus" if count > expected else "ok"
            )
        except (QdrantUnavailable, KeyError, TypeError, ValueError):
            remote = "unavailable"
    return dict(
        current=current,
        indexed=indexed,
        remaining=current - indexed,
        missing=current - indexed,
        expected_points=expected,
        remote_points=count,
        remote=remote,
    )


def _ensure_collection(store, collection: str, dimension: int) -> bool:
    try:
        result = _request_retry(store, "GET", f"/collections/{collection}")
        size = (((result.get("result") or {}).get("config") or {}).get("params") or {}).get(
            "vectors", {}
        )
        if (
            isinstance(size, dict)
            and isinstance(size.get("size"), int)
            and size["size"] != dimension
        ):
            raise QdrantUnavailable("Qdrant collection dimension differs from the encoder")
        return False
    except QdrantNotFound:
        _request_retry(
            store,
            "PUT",
            f"/collections/{collection}",
            {"vectors": {"size": dimension, "distance": "Dot"}},
        )
        return True


def _prune_stale(store, collection, key, project, sources, batch):
    # Only prune stale points for the explicitly maintained sources.
    marks = ",".join("?" for _ in sources)
    stale = store.db.execute(
        f"""SELECT q.event_id,q.revision FROM (SELECT event_id,revision,model_key FROM qdrant_receipts UNION SELECT * FROM vector_attempts) q
        JOIN revisions r ON r.event_id=q.event_id AND r.revision=q.revision
        JOIN heads h ON h.event_id=r.event_id
        WHERE q.model_key=? AND r.project=? AND r.source IN ({marks})
          AND (h.withdrawn=1 OR h.active!=r.id) LIMIT ?""",
        (key, project, *sources, batch),
    ).fetchall()
    for event, revision in stale:
        conditions = {"event_id": event, "revision": revision, "model_key": key}
        _request_retry(
            store,
            "POST",
            f"/collections/{collection}/points/delete?wait=true",
            {
                "filter": {
                    "must": [
                        {"key": field, "match": {"value": value}}
                        for field, value in conditions.items()
                    ]
                }
            },
        )
        with store.db:
            store.db.execute(
                "DELETE FROM vector_attempts WHERE event_id=? AND revision=? AND model_key=?",
                (event, revision, key),
            )
            store.db.execute(
                "DELETE FROM qdrant_receipts WHERE event_id=? AND revision=? AND model_key=?",
                (event, revision, key),
            )


def _invalidate(store, key, project, sources):
    with store.db:
        store.db.execute(
            f"""DELETE FROM qdrant_receipts WHERE model_key=? AND event_id IN
            (SELECT event_id FROM revisions WHERE project=? AND source IN ({",".join("?" for _ in sources)}))""",
            (key, project, *sources),
        )


def build(
    store, model_dir: Path, project: str, sources: list[str], batch: int = 128
) -> dict[str, int]:
    if type(batch) is not int or not 1 <= batch <= 2048:
        raise ValueError("batch must be from 1 to 2048")
    project, *sources = scope(project, sources)
    model_dir = Path(model_dir).expanduser()
    key = hybrid.model_key(model_dir)
    store.qdrant_model_key = key
    model = hybrid.encoder(model_dir)
    _receipt_schema(store.db)
    collection = _collection(store, key)
    dimension = len(_unit_vector(model.encode(["projection check"])[0]))
    if _ensure_collection(store, collection, dimension):
        _invalidate(store, key, project, sources)
    else:
        _prune_stale(store, collection, key, project, sources, batch)
        if coverage(store, project, sources)["remote"] == "loss-detected":
            _invalidate(store, key, project, sources)
    # The head/receipt difference is a durable per-model work queue. Select
    # after reconciliation to repair a lost collection in this very pass.
    todo = store.db.execute(
        f"""SELECT r.id FROM revisions r JOIN heads h ON h.active=r.id
        LEFT JOIN qdrant_receipts q ON q.event_id=r.event_id AND q.revision=r.revision AND q.model_key=?
        WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({",".join("?" for _ in sources)}) AND q.event_id IS NULL
        ORDER BY r.id LIMIT ?""",
        (key, project, *sources, batch),
    ).fetchall()
    indexed_now = 0
    for (row_id,) in todo:
        row = store.db.execute(
            """SELECT r.event_id,r.revision,r.source,r.text FROM revisions r
            JOIN heads h ON h.active=r.id WHERE r.id=? AND h.withdrawn=0""",
            (row_id,),
        ).fetchone()
        if not row:
            continue
        event, revision = row["event_id"], row["revision"]
        with store.db:
            store.db.execute(
                "INSERT OR IGNORE INTO vector_attempts VALUES(?,?,?)", (event, revision, key)
            )
        chunks = _chunks(row["text"])
        for first in range(0, len(chunks), 64):
            parts = chunks[first : first + 64]
            vectors = model.encode([text for text, _, _ in parts])
            points = []
            for index, ((_, start, end), vector) in enumerate(
                zip(parts, vectors, strict=True), first
            ):
                points.append(
                    {
                        "id": _point_id(event, revision, index),
                        "vector": _unit_vector(vector).tolist(),
                        "payload": dict(
                            event_id=event,
                            revision=revision,
                            model_key=key,
                            project=project,
                            source=row["source"],
                            chunk=index,
                            start=start,
                            end=end,
                        ),
                    }
                )
            ack = _request_retry(
                store, "PUT", f"/collections/{collection}/points?wait=true", {"points": points}
            )
            if (
                not isinstance(ack.get("result"), dict)
                or ack["result"].get("status") != "completed"
            ):
                raise QdrantUnavailable("incomplete upsert")
        # Only a complete revision gets a receipt. Failed uploads can be
        # retried idempotently or pruned if withdrawn before retry.
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            store.db.execute(
                "INSERT OR REPLACE INTO qdrant_receipts VALUES (?,?,?,?)",
                (event, revision, key, len(chunks)),
            )
            store.db.execute(
                "DELETE FROM vector_attempts WHERE event_id=? AND revision=? AND model_key=?",
                (event, revision, key),
            )
            indexed_now += int(
                bool(
                    store.db.execute(
                        "SELECT 1 FROM heads WHERE active=? AND withdrawn=0", (row_id,)
                    ).fetchone()
                )
            )
    current, indexed = _counts(store, project, sources, key)
    return dict(
        indexed=indexed_now, current=current, remaining=current - indexed, missing=current - indexed
    )


def rank(
    store,
    model_dir: Path,
    project: str,
    sources: list[str],
    query: str,
    limit: int = 50,
    *,
    state=None,
    eligible=None,
) -> list[dict] | None:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be from 1 to 50")
    project, *sources = scope(project, sources)
    model_key = hybrid.model_key(Path(model_dir).expanduser())
    store.qdrant_model_key = model_key
    info = coverage(store, project, sources)
    if state is not None:
        state.update(
            lagging=bool(info["remaining"]),
            pending_backlog=info["remaining"],
            remote=info["remote"],
        )
    if info["current"] == 0 or eligible == []:
        return []
    if not info["indexed"] or info["remote"] not in {"ok", "surplus"}:
        return None
    collection = _collection(store, model_key)
    conditions = _filter(project, sources, model_key)
    if eligible is not None:
        conditions["must"].append({"key": "event_id", "match": {"any": eligible}})
    try:
        vector = _unit_vector(hybrid.encode_query(Path(model_dir).expanduser(), query)).tolist()
        response = _request_retry(
            store,
            "POST",
            f"/collections/{collection}/points/query",
            {
                "query": vector,
                "limit": 512,
                "score_threshold": hybrid.minimum_score(model_key),
                "with_payload": True,
                "with_vector": False,
                "filter": conditions,
            },
        )
    except (QdrantUnavailable, OSError, ValueError, RuntimeError):
        return None
    raw = response.get("result")
    if isinstance(raw, dict):
        raw = raw.get("points")
    if not isinstance(raw, list):
        return None
    chosen = []
    seen = set()
    for hit in raw:
        payload = hit.get("payload") if isinstance(hit, dict) else None
        if not isinstance(payload, dict):
            continue
        event_id, revision = payload.get("event_id"), payload.get("revision")
        chunk = payload.get("chunk")
        start, end = payload.get("start"), payload.get("end")
        point_id = hit.get("id") if isinstance(hit, dict) else None
        expected_id = (
            _point_id(event_id, revision, chunk)
            if isinstance(event_id, str) and isinstance(revision, str) and isinstance(chunk, int)
            else None
        )
        if (
            payload.get("project") != project
            or payload.get("source") not in sources
            or payload.get("model_key") != model_key
            or (eligible is not None and event_id not in eligible)
            or expected_id is None
            or point_id != expected_id
            or not isinstance(start, int)
            or not isinstance(end, int)
            or not (0 <= start < end)
            or (event_id, revision) in seen
        ):
            continue
        seen.add((event_id, revision))
        chosen.append((event_id, revision, start, end, chunk, payload["source"]))
    if not chosen:
        return []
    output = []
    for event_id, revision, start, end, chunk, source in chosen:
        # A partial upload never counts as evidence. Join one row at a time
        # to bound memory even if every retrieved message is several MiB.
        row = store.db.execute(
            """SELECT r.event_id,r.revision,r.project,r.source,r.thread,
            r.key,r.role,r.at,r.text FROM revisions r JOIN heads h ON h.active=r.id
            JOIN qdrant_receipts q ON q.event_id=r.event_id AND q.revision=r.revision
            WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.event_id=?
            AND r.revision=? AND q.model_key=?""",
            (project, source, event_id, revision, model_key),
        ).fetchone()
        if not row:
            continue
        parts = _chunks(row["text"])
        if not 0 <= chunk < len(parts) or parts[chunk][1:] != (start, end):
            continue
        hit = dict(row)
        if len(hit["text"]) > 1200:
            # Return an exact window around the winning passage even when
            # its wording has no lexical overlap with the query.
            pos = len(hit["text"].encode("utf-8")[:start].decode("utf-8"))
            left = max(0, pos - 300)
            text = hit["text"]
            hit.update(
                text=text[left : left + 1200],
                text_offset=left,
                text_total=len(text),
                next_offset=left + 1200 if left + 1200 < len(text) else None,
                text_complete=False,
            )
        output.append(hit)
        if len(output) >= limit:
            break
    return output
