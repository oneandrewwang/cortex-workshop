"""Prove that the web reader can authenticate, find and open a real citation.

Run with python -m examples.reader_lab. The standalone lab uses two disposable
fixture databases and a private in-memory key. No browser or terminal required.
"""

import http.client
import json
import secrets
import tempfile
import threading
from pathlib import Path

from cortex import history
from cortex.records import read_batch
from cortex.search_server import make_server
from cortex.store import Store


def exercise(db, archive, model=None, endpoint=None):
    """Use only the reader started by this exercise, on a disposable port."""
    key = secrets.token_urlsafe(32)
    with make_server(
        db,
        "sky",
        ["planner", "builder"],
        key=key,
        archive=archive,
        model_dir=model,
        qdrant=endpoint,
    ) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()

        def post(path, body, *, authenticated=True):
            connection = http.client.HTTPConnection(*server.server_address, timeout=30)
            headers = {"Content-Type": "application/json"}
            if authenticated:
                headers["Authorization"] = "Bearer " + key
            try:
                connection.request("POST", path, json.dumps(body), headers)
                reply = connection.getresponse()
                if reply.status != (200 if authenticated else 401):
                    raise RuntimeError(f"{path} returned unexpected HTTP {reply.status}")
                return json.load(reply)
            finally:
                connection.close()

        try:
            post("/api/status", {}, authenticated=False)
            if not post("/api/status", {})["history"]:
                raise RuntimeError("archive switch missing")
            if post("/api/search", {"query": "brass", "mode": "text"})["hits"]:
                raise RuntimeError("archive fixture leaked into current results")
            for archived, query, expected in (
                (False, "camera", "sensor-decision"),
                (True, "brass", "prototype"),
            ):
                result = post("/api/search", {"query": query, "history": archived})
                if endpoint and result["ranking"] != "fts5+qdrant-rrf":
                    raise RuntimeError("hybrid reader fell back to text")
                hit = next((h for h in result["hits"] if h["key"] == expected), None)
                if hit is None:
                    raise RuntimeError(f"missing fixture {expected}")
                citation = {name: hit[name] for name in ("event_id", "revision")}
                page = post("/api/thread", {**citation, "history": archived})
                if not any(
                    all(row[name] == value for name, value in citation.items())
                    and row["text"] == hit["text"]
                    and ("provenance" in row) == archived
                    for row in page["messages"]
                ):
                    raise RuntimeError("transcript does not match the citation")
            health = post("/api/monitor", {})
            if health["status"] != "warning" or any(
                row["issues"] != ["import_only"] for row in health["sources"]
            ):
                raise RuntimeError("unexpected fixture health")
        finally:
            server.shutdown()
            worker.join()
    print("Verified HTTP authentication, current and archive threads, and import-only health.")


def main():
    here = Path(__file__).parent
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "current.db"
        archive = Path(directory) / "archive.db"
        with Store(db) as store, (here / "sky.jsonl").open("rb") as stream:
            store.ingest(read_batch(stream))
        history.import_file(
            archive, here / "history.jsonl", project="sky", source="planner", format_name="records"
        )
        exercise(db, archive)


if __name__ == "__main__":
    main()
