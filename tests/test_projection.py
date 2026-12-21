"""Synthetic tests for the optional persistent vector projection."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex import projection
from cortex.store import Store

MODEL = (
    Path(os.environ["CORTEX_TEST_MODEL"]) if "CORTEX_TEST_MODEL" in os.environ else Path("unused")
)


def item(number: int, text: str | None = None) -> dict[str, str]:
    return {
        "project": "sky",
        "source": "planner" if number == 0 or number % 2 else "builder",
        "thread": "dome-plan",
        "key": f"note-{number}",
        "role": "assistant",
        "at": f"2025-01-01T00:{number // 60:02d}:{number % 60:02d}Z",
        "text": text or f"The observatory note number {number} records a dome decision.",
    }


class ProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        if "CORTEX_TEST_MODEL" not in os.environ:
            try:
                import numpy as np
            except ImportError:
                self.skipTest("install the vectors extra for projection tests")
            # Deterministic, deliberately simple vectors make the persistence
            # tests independent of model downloads and changing rank scores.
            mock = patch("cortex.hybrid.encoder")
            encoder = mock.start().return_value
            self.addCleanup(mock.stop)
            encoder.encode.side_effect = lambda texts: np.array([[1.0, 0.0] for text in texts])
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-projection-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def seed(self, count: int = 6) -> None:
        with Store(self.db) as store:
            store.ingest([item(number) for number in range(count)])

    def test_large_scope_uses_projection_and_reports_lag_on_new_data(self):
        self.seed(501)
        with Store(self.db, model_dir=MODEL) as store:
            sources = ["planner", "builder"]
            projection.build(store, MODEL, "sky", sources, batch=512)
            result = store.search("sky", sources, "dome decision")
            self.assertEqual(result["ranking"], "fts5+projected-rrf")
            self.assertEqual(result["omitted"], 496)
            self.assertEqual(len(result["hits"]), 5)
            store.ingest([item(501)])
            result = store.search("sky", sources, "dome")
            self.assertEqual(result["ranking"], "fts5+projected-rrf")
            self.assertEqual(result["projection"]["pending_backlog"], 1)

    def test_build_is_bounded_and_reports_remaining_work(self) -> None:
        self.seed(6)
        with Store(self.db) as store:
            first = projection.build(store, MODEL, "sky", ["planner", "builder"], batch=2)
            self.assertEqual(first, {"indexed": 2, "current": 6, "missing": 4, "remaining": 4})
            second = projection.build(store, MODEL, "sky", ["planner", "builder"], batch=128)
            self.assertEqual(second["indexed"], 4)
            self.assertEqual(second["current"], 6)
            self.assertEqual(second["missing"], 0)
            self.assertEqual(second["remaining"], 0)
            self.assertEqual(
                store.db.execute("SELECT count(*) FROM cortex_vectors").fetchone()[0], 6
            )

    def test_rank_requires_a_complete_projection_and_returns_cited_rows(self) -> None:
        self.seed(4)
        with Store(self.db, readonly=True) as store:
            self.assertIsNone(
                projection.rank(store, MODEL, "sky", ["planner", "builder"], "dome decision")
            )
        with Store(self.db) as store:
            projection.build(store, MODEL, "sky", ["planner", "builder"], batch=128)
        with Store(self.db, readonly=True) as store:
            hits = projection.rank(store, MODEL, "sky", ["planner"], "dome decision", limit=3)
            self.assertIsNotNone(hits)
            self.assertLessEqual(len(hits), 3)
            self.assertTrue(hits)
            self.assertTrue(
                all(
                    set(hit)
                    == {
                        "event_id",
                        "revision",
                        "project",
                        "source",
                        "thread",
                        "key",
                        "role",
                        "at",
                        "text",
                    }
                    for hit in hits
                )
            )
            self.assertTrue(all(hit["source"] == "planner" for hit in hits))

    def test_corrections_and_withdrawals_cannot_leave_stale_dense_hits(self) -> None:
        self.seed(1)
        with Store(self.db) as store:
            projection.build(store, MODEL, "sky", ["planner"], batch=128)
            row = store.db.execute("SELECT event_id, revision FROM revisions").fetchone()
            corrected = item(0, "A completely different telescope calibration.")
            store.revise(row["event_id"], row["revision"], corrected)
        with Store(self.db, readonly=True) as store:
            self.assertIsNone(projection.rank(store, MODEL, "sky", ["planner"], "dome decision"))
        with Store(self.db) as store:
            current = store.db.execute(
                "SELECT event_id, revision FROM revisions ORDER BY id DESC LIMIT 1"
            ).fetchone()
            projection.build(store, MODEL, "sky", ["planner"], batch=128)
            store.withdraw(current["event_id"], current["revision"])
        with Store(self.db, readonly=True) as store:
            self.assertEqual(
                projection.rank(store, MODEL, "sky", ["planner"], "telescope calibration"), []
            )

    def test_candidate_changed_before_projection_write_is_skipped(self) -> None:
        self.seed(1)
        with Store(self.db, readonly=True) as store:
            original = store.db.execute("SELECT event_id, revision FROM revisions").fetchone()
        original_matrix = projection._matrix
        calls = 0

        def encode_and_change(model_dir: Path, texts: list[str]):
            nonlocal calls
            calls += 1
            values = original_matrix(model_dir, texts)
            if calls == 1:
                with Store(self.db) as writer:
                    writer.revise(
                        original["event_id"],
                        original["revision"],
                        item(0, "The writer changed this note before projection commit."),
                    )
            return values

        with patch.object(projection, "_matrix", side_effect=encode_and_change):
            with Store(self.db) as store:
                result = projection.build(store, MODEL, "sky", ["planner"], batch=1)
                self.assertEqual(result["indexed"], 0)
                self.assertEqual(result["missing"], 1)
        with Store(self.db, readonly=True) as store:
            count = store.db.execute("SELECT count(*) FROM cortex_vectors").fetchone()[0]
            self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
