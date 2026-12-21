"""Adversarial vector-boundary tests using an in-memory fake REST transport."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if importlib.util.find_spec("numpy") is None:  # pragma: no cover - minimal Python installs
    raise unittest.SkipTest("numpy is required for vector safety tests")

from cortex import history, qdrant
from cortex.store import Store


class FakeModel:
    def encode(self, texts):
        return [[1.0, 0.0] if "dome" in text else [0.0, 1.0] for text in texts]


class FakeTransport:
    def __init__(self):
        self.created = False
        self.points: dict[str, dict] = {}
        self.query_override: list[dict] | None = None

    def request(self, store, method, path, body=None):
        if method == "GET":
            if not self.created:
                raise qdrant.QdrantNotFound("missing collection")
            return {"result": {"config": {"params": {"vectors": {"size": 2}}}}}
        if method == "PUT" and "/points" not in path:
            self.created = True
            return {"result": {"status": "ok"}}
        if method == "PUT" and "/points" in path:
            for point in body["points"]:
                self.points[point["id"]] = point
            return {"result": {"status": "completed"}}
        if method == "POST" and path.endswith("/count"):
            return {"result": {"count": len(self.points)}}
        if method == "POST" and "/points/delete" in path:
            values = body["filter"]["must"]
            for point_id, point in list(self.points.items()):
                if all(
                    point["payload"].get(item["key"]) == item["match"]["value"] for item in values
                ):
                    del self.points[point_id]
            return {"result": {"status": "completed"}}
        if method == "POST" and "/points/query" in path:
            if self.query_override is not None:
                return {"result": {"points": self.query_override}}
            return {"result": {"points": list(self.points.values())}}
        raise AssertionError((method, path))


def note(key: str, text: str, *, project: str = "sky", source: str = "planner") -> dict[str, str]:
    return {
        "project": project,
        "source": source,
        "thread": "dome-plan",
        "key": key,
        "role": "assistant",
        "at": "2025-01-01T00:00:00Z",
        "text": text,
    }


class VectorSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-vector-safety-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        self.model = Path(self.tmp.name) / "model"
        self.fake = FakeTransport()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def store(self, *, readonly: bool = False) -> Store:
        store = Store(self.db, readonly=readonly, model_dir=self.model)
        store.qdrant = "http://127.0.0.1:6333"
        return store

    def vector_patches(self):
        return (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "encode_query", return_value=[1.0, 0.0], create=True),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        )

    def test_payload_contains_only_identity_and_utf8_safe_offsets(self) -> None:
        text = "温" * 200 + " dome decision"
        with self.store() as store:
            store.ingest([note("multibyte", text)])
            with (
                self.vector_patches()[0],
                self.vector_patches()[1],
                self.vector_patches()[2],
                self.vector_patches()[3],
            ):
                result = qdrant.build(store, self.model, "sky", ["planner"])
                self.assertEqual(result["indexed"], 1)
                self.assertTrue(qdrant.rank(store, self.model, "sky", ["planner"], "dome"))
                valid = next(iter(self.fake.points.values()))
                self.fake.query_override = [
                    {
                        **valid,
                        "payload": {**valid["payload"], "start": valid["payload"]["start"] + 1},
                    }
                ]
                self.assertEqual(qdrant.rank(store, self.model, "sky", ["planner"], "dome"), [])
        self.assertGreater(len(self.fake.points), 1)
        allowed = {
            "event_id",
            "revision",
            "model_key",
            "project",
            "source",
            "chunk",
            "start",
            "end",
        }
        for point in self.fake.points.values():
            self.assertEqual(set(point["payload"]), allowed)
            payload = point["payload"]
            self.assertLessEqual(payload["end"] - payload["start"], qdrant.MAX_CHUNK_BYTES)
            self.assertEqual(payload["start"] % 3, 0)

    def test_missing_remote_points_make_rank_unavailable(self) -> None:
        with self.store() as store:
            store.ingest([note("one", "The dome uses a rain sensor.")])
            with (
                self.vector_patches()[0],
                self.vector_patches()[1],
                self.vector_patches()[2],
                self.vector_patches()[3],
            ):
                qdrant.build(store, self.model, "sky", ["planner"])
                self.fake.points.clear()
                self.assertIsNone(qdrant.rank(store, self.model, "sky", ["planner"], "dome"))

    def test_malicious_id_offsets_scope_and_multibyte_boundary_are_ignored(self) -> None:
        with self.store() as store:
            store.ingest([note("one", "The dome uses a rain sensor.")])
            with (
                self.vector_patches()[0],
                self.vector_patches()[1],
                self.vector_patches()[2],
                self.vector_patches()[3],
            ):
                qdrant.build(store, self.model, "sky", ["planner"])
                valid = next(iter(self.fake.points.values()))
                cases = []
                wrong_id = {**valid, "id": "00000000-0000-0000-0000-000000000000"}
                cases.append(wrong_id)
                wrong_offset = {**valid, "payload": {**valid["payload"], "start": 1, "end": 4}}
                cases.append(wrong_offset)
                wrong_scope = {**valid, "payload": {**valid["payload"], "project": "other"}}
                cases.append(wrong_scope)
                wrong_source = {**valid, "payload": {**valid["payload"], "source": "builder"}}
                cases.append(wrong_source)
                for malicious in cases:
                    self.fake.query_override = [malicious]
                    self.assertEqual(qdrant.rank(store, self.model, "sky", ["planner"], "dome"), [])

    def test_scope_excludes_other_project_and_source_and_withdrawal_prunes(self) -> None:
        with self.store() as store:
            store.ingest(
                [
                    note("sky-note", "The dome uses a rain sensor."),
                    note("other-note", "The dome uses a rain sensor.", project="other"),
                    note("builder-note", "The dome uses a rain sensor.", source="builder"),
                ]
            )
            with (
                self.vector_patches()[0],
                self.vector_patches()[1],
                self.vector_patches()[2],
                self.vector_patches()[3],
            ):
                result = qdrant.build(store, self.model, "sky", ["planner"])
                self.assertEqual(result["current"], 1)
                self.assertEqual(len(self.fake.points), 1)
                hits = qdrant.rank(store, self.model, "sky", ["planner"], "dome")
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["key"], "sky-note")
                row = store.db.execute(
                    "SELECT event_id, revision FROM revisions WHERE key='sky-note'"
                ).fetchone()
                store.withdraw(row["event_id"], row["revision"])
                qdrant.build(store, self.model, "sky", ["planner"])
                self.assertEqual(self.fake.points, {})

    def test_archive_projection_and_search_keep_explicit_scope_and_provenance(self) -> None:
        archive = Path(self.tmp.name) / "history.sqlite3"
        with history.Archive(archive) as store:
            store.import_records(
                [
                    note("sky-note", "The dome uses a rain sensor."),
                    note("other-note", "The dome uses a rain sensor.", project="other"),
                ],
                input_bytes=b"synthetic records",
                source_location="fixture",
                format_name="records",
            )
        endpoint = "http://127.0.0.1:6333"
        with (
            patch.object(qdrant.hybrid, "encoder", return_value=FakeModel()),
            patch.object(qdrant.hybrid, "encode_query", return_value=[1.0, 0.0], create=True),
            patch.object(qdrant.hybrid, "model_key", return_value="model-demo", create=True),
            patch.object(qdrant, "_request", side_effect=self.fake.request),
        ):
            self.assertEqual(
                history.project_archive(archive, self.model, endpoint, "sky", ["planner"])[
                    "indexed"
                ],
                1,
            )
            result = history.search(
                archive,
                "sky",
                ["planner"],
                "dome",
                mode="deep",
                model_dir=self.model,
                qdrant=endpoint,
            )
        self.assertEqual(len(result["hits"]), 1)
        self.assertEqual(result["hits"][0]["key"], "sky-note")
        self.assertIn("provenance", result["hits"][0])


if __name__ == "__main__":
    unittest.main()
