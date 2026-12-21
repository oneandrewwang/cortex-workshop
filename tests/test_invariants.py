"""Small, synthetic invariants for the local Cortex teaching store.

These tests describe the safety promises that make a memory layer useful to
multiple agents.  Every fixture is invented, and each test gets a fresh
temporary database.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cortex.store import Store


def record(
    text: str,
    *,
    project: str = "sky",
    source: str = "planner",
    thread: str = "dome-plan",
    key: str = "sensor-rule",
    at: str = "2025-01-01T00:00:00Z",
    role: str = "assistant",
) -> dict[str, str]:
    return {
        "project": project,
        "source": source,
        "thread": thread,
        "key": key,
        "role": role,
        "at": at,
        "text": text,
    }


class StoreInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-invariants-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        self.base = record("The dome uses a legacy rain sensor.")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _insert(self, *items: dict[str, str]) -> None:
        with Store(self.db) as store:
            store.ingest(list(items))

    def _citation(self, query: str = "dome") -> tuple[str, str]:
        with Store(self.db, readonly=True) as store:
            hit = store.search("sky", ["planner"], query, limit=5)["hits"][0]
        self.assertIsInstance(hit["event_id"], str)
        self.assertIsInstance(hit["revision"], str)
        return hit["event_id"], hit["revision"]

    def test_conflicting_new_text_rolls_back_the_whole_ingest(self) -> None:
        self._insert(self.base)
        conflicting = record("A conflicting rule must not replace the sensor.")
        with self.assertRaises(ValueError):
            self._insert(record("Should roll back", key="earlier"), conflicting)
        with Store(self.db, readonly=True) as store:
            status = store.status("sky", ["planner"])
            self.assertEqual(status["sources"][0]["current"], 1)
            hits = store.search("sky", ["planner"], "rain sensor", limit=5)["hits"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["text"], self.base["text"])

    def test_replaying_the_same_record_is_idempotent(self) -> None:
        self._insert(self.base)
        self._insert(self.base)
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.status("sky", ["planner"])["sources"][0]["current"], 1)
            self.assertEqual(len(store.search("sky", ["planner"], "rain", limit=5)["hits"]), 1)

    def test_reingest_cannot_undo_a_correction(self) -> None:
        self._insert(self.base)
        event_id, revision = self._citation()
        corrected = record("The dome uses a tested rain sensor rule.")
        with Store(self.db) as store:
            store.revise(event_id, revision, corrected)
            store.ingest([self.base])
        with Store(self.db, readonly=True) as store:
            hits = store.search("sky", ["planner"], "tested rain sensor", limit=5)["hits"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["text"], corrected["text"])
            self.assertEqual(store.search("sky", ["planner"], "legacy", limit=5)["hits"], [])

    def test_withdrawal_removes_all_revisions_from_current_reads(self) -> None:
        self._insert(self.base)
        event_id, revision = self._citation()
        corrected = record("The dome uses a tested rain sensor rule.")
        with Store(self.db) as store:
            new_revision = store.revise(event_id, revision, corrected)["revision"]
            self.assertFalse(store.evidence("sky", ["planner"], event_id, revision)["current"])
            store.withdraw(event_id, new_revision)
            store.ingest([self.base, corrected])
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.search("sky", ["planner"], "rain sensor", limit=5)["hits"], [])
            self.assertEqual(
                store.context("sky", ["planner"], "rain sensor", budget=2400)["hits"], []
            )
            for hidden in (revision, new_revision):
                with self.assertRaises(LookupError):
                    store.evidence("sky", ["planner"], event_id, hidden)

    def test_stale_correction_is_rejected(self) -> None:
        self._insert(self.base)
        event_id, revision = self._citation()
        corrected = record("The dome uses a tested rain sensor rule.")
        with Store(self.db) as store:
            store.revise(event_id, revision, corrected)
            with self.assertRaises(ValueError):
                store.revise(event_id, revision, record("A stale correction."))

    def test_evidence_cannot_cross_source_or_project_boundaries(self) -> None:
        self._insert(self.base)
        event_id, revision = self._citation()
        with Store(self.db, readonly=True) as store:
            with self.assertRaises(LookupError):
                store.evidence("sky", ["builder"], event_id, revision)
            with self.assertRaises(LookupError):
                store.evidence("other", ["planner"], event_id, revision)

    def test_context_respects_utf8_budget_and_reports_no_match(self) -> None:
        self._insert(record("probe 温度センサーの説明です。" * 10, key="utf8-note"))
        with Store(self.db, readonly=True) as store:
            result = store.context("sky", ["planner"], "probe", budget=256)
            self.assertLessEqual(
                len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                + 1,
                256,
            )
            self.assertEqual(result["omitted"], 1)
            self.assertTrue(store.context("sky", ["planner"], "probe", budget=1024)["hits"])
            empty = store.context("sky", ["planner"], "no-such-memory", budget=256)
            self.assertEqual(empty["hits"], [])
            self.assertEqual(empty["omitted"], 0)

    def test_backup_is_readable_and_does_not_overwrite(self) -> None:
        self._insert(self.base)
        backup = Path(self.tmp.name) / "backup.sqlite3"
        with Store(self.db) as store:
            store.backup(backup)
            with self.assertRaises(FileExistsError):
                store.backup(backup)
        with Store(backup, readonly=True) as restored:
            hits = restored.search("sky", ["planner"], "rain sensor", limit=5)["hits"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["text"], self.base["text"])


if __name__ == "__main__":
    unittest.main()
