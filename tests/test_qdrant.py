"""Synthetic REST contract tests. No Qdrant process or external endpoint is used."""

from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex import qdrant
from cortex.store import Store


class FakeModel:
    def encode(self, texts):
        return [[1.0, 0.0] if "dome" in text else [0.0, 1.0] for text in texts]


class FakeQdrant:
    def __init__(self):
        self.points = {}
        self.created = False

    def request(self, store, method, path, body=None):
        if method == "GET":
            if not self.created:
                raise qdrant.QdrantNotFound("missing")
            return {"result": {"config": {"params": {"vectors": {"size": 2}}}}}
        if method == "PUT" and path.startswith("/collections/") and "/points" not in path:
            self.created = True
            return {"result": {"status": "ok"}}
        if method == "PUT" and "/points" in path:
            for point in body["points"]:
                self.points[point["id"]] = point
            return {"result": {"status": "completed"}}
        if method == "POST" and "/points/delete" in path:
            conditions = body["filter"]["must"]
            for point_id, point in list(self.points.items()):
                if all(
                    point["payload"].get(item["key"]) == item["match"]["value"]
                    for item in conditions
                ):
                    del self.points[point_id]
            return {"result": {"status": "completed"}}
        if method == "POST":
            if path.endswith("/count"):
                return {"result": {"count": len(self.points)}}
            values = []
            query = body["query"]
            for point in self.points.values():
                score = sum(a * b for a, b in zip(query, point["vector"]))
                values.append({"id": point["id"], "score": score, "payload": point["payload"]})
            values.sort(key=lambda item: -item["score"])
            return {"result": {"points": values[: body["limit"]]}}
        raise AssertionError((method, path))


def note(number: int, text: str) -> dict[str, str]:
    return {
        "project": "sky",
        "source": "planner",
        "thread": "plan",
        "key": f"note-{number}",
        "role": "assistant",
        "at": f"2025-01-01T00:00:0{number}Z",
        "text": text,
    }


@unittest.skipUnless(importlib.util.find_spec("numpy"), "install the vectors or e5 extra")
class QdrantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-qdrant-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        self.model_dir = Path(self.tmp.name) / "model"
        self.fake = FakeQdrant()
        with Store(self.db) as store:
            store.qdrant = "http://127.0.0.1:6333"
            store.ingest([note(1, "The dome uses a rain sensor.")])

    def tearDown(self):
        self.tmp.cleanup()

    def open_store(self, readonly=False):
        store = Store(self.db, readonly=readonly)
        store.qdrant = "http://127.0.0.1:6333"
        return store

    def test_build_rank_scope_and_coverage_without_raw_text_payload(self):
        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        ):
            with self.open_store() as store:
                result = qdrant.build(store, self.model_dir, "sky", ["planner"], batch=128)
                self.assertEqual(result["indexed"], 1)
                self.assertEqual(result["remaining"], 0)
                self.assertNotIn("text", next(iter(self.fake.points.values()))["payload"])
                hits = qdrant.rank(store, self.model_dir, "sky", ["planner"], "dome rain", limit=5)
                self.assertEqual(hits[0]["text"], "The dome uses a rain sensor.")
                self.assertEqual(qdrant.coverage(store, "sky", ["builder"])["current"], 0)

    def test_lost_final_batch_has_no_receipt_and_recovers(self):
        sent = []

        def interrupt(store, method, path, body=None):
            if method == "PUT" and "/points" in path:
                sent.append(len(body["points"]))
                if len(sent) == 3:
                    return {"result": {"status": "pending"}}
            return self.fake.request(store, method, path, body)

        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant, "_request", side_effect=interrupt),
            self.open_store() as store,
        ):
            store.ingest([note(2, "dome " * 6000)])
            with self.assertRaises(qdrant.QdrantUnavailable):
                qdrant.build(store, self.model_dir, "sky", ["planner"])
            self.assertEqual(sent[:2], [1, 64])
            self.assertEqual(
                store.db.execute("SELECT count(*) FROM qdrant_receipts").fetchone()[0], 1
            )
            self.assertEqual(
                store.db.execute("SELECT count(*) FROM vector_attempts").fetchone()[0], 1
            )
            self.assertEqual(
                qdrant.build(store, self.model_dir, "sky", ["planner"])["remaining"], 0
            )
            self.assertEqual(qdrant.coverage(store, "sky", ["planner"])["remote"], "ok")
            self.assertTrue(all(n <= 64 for n in sent))

    def test_loopback_validation_and_unavailable_fallback(self):
        with self.open_store() as store:
            store.qdrant = "http://remote.invalid:6333"
            with self.assertRaises(qdrant.QdrantUnavailable):
                qdrant._endpoint(store)
            self.assertIsNone(qdrant.rank(store, self.model_dir, "sky", ["planner"], "dome"))

    def test_withdrawal_is_filtered_by_sqlite_even_when_qdrant_keeps_point(self):
        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        ):
            with self.open_store() as store:
                qdrant.build(store, self.model_dir, "sky", ["planner"])
                row = store.db.execute("SELECT event_id, revision FROM revisions").fetchone()
                store.withdraw(row["event_id"], row["revision"])
                self.assertEqual(qdrant.rank(store, self.model_dir, "sky", ["planner"], "dome"), [])

    def test_build_prunes_a_stale_revision_point(self):
        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        ):
            with self.open_store() as store:
                qdrant.build(store, self.model_dir, "sky", ["planner"])
                row = store.db.execute("SELECT event_id, revision FROM revisions").fetchone()
                store.revise(
                    row["event_id"], row["revision"], note(1, "The new dome rule is recorded.")
                )
                self.assertEqual(len(self.fake.points), 1)
                qdrant.build(store, self.model_dir, "sky", ["planner"])
                self.assertEqual(len(self.fake.points), 1)
                payload = next(iter(self.fake.points.values()))["payload"]
                self.assertNotEqual(payload["revision"], row["revision"])

    def test_dropped_collection_clears_receipts_for_reconciliation(self):
        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        ):
            with self.open_store() as store:
                qdrant.build(store, self.model_dir, "sky", ["planner"])
                self.fake.created = False
                result = qdrant.build(store, self.model_dir, "sky", ["planner"])
                self.assertEqual(result["indexed"], 1)
                self.assertEqual(result["remaining"], 0)

    @unittest.skipUnless(
        os.getenv("CORTEX_TEST_QDRANT") and os.getenv("CORTEX_TEST_MODEL"),
        "set CORTEX_TEST_QDRANT and CORTEX_TEST_MODEL for an isolated live check",
    )
    def test_opt_in_live_loopback_server(self):
        with Store(self.db) as store:
            store.qdrant = os.environ["CORTEX_TEST_QDRANT"]
            store.ingest([note(1, "The dome uses a rain sensor.")])
            result = qdrant.build(
                store, Path(os.environ["CORTEX_TEST_MODEL"]), "sky", ["planner"], batch=128
            )
            self.assertEqual(result["remaining"], 0)
            self.assertTrue(
                qdrant.rank(
                    store,
                    Path(os.environ["CORTEX_TEST_MODEL"]),
                    "sky",
                    ["planner"],
                    "dome rain",
                    limit=5,
                )
            )


if __name__ == "__main__":
    unittest.main()
