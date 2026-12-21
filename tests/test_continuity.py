from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cortex.continuity import handoff
from cortex.records import encode
from cortex.store import Store


class ContinuityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-continuity-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        with Store(self.db) as store:
            store.ingest(
                [
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "alpha",
                        "key": "a1",
                        "role": "user",
                        "at": "2025-01-01T00:00:00Z",
                        "text": "Rain sensor closes the dome.",
                    },
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "alpha",
                        "key": "a2",
                        "role": "assistant",
                        "at": "2025-01-01T00:01:00Z",
                        "text": "Decision updated after the wet restart test.",
                    },
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "other",
                        "key": "a3",
                        "role": "user",
                        "at": "2025-01-01T00:02:00Z",
                        "text": "Rain sensor is only a simulation.",
                    },
                    {
                        "project": "sky",
                        "source": "builder",
                        "thread": "beta",
                        "key": "b1",
                        "role": "assistant",
                        "at": "2025-01-01T00:03:00Z",
                        "text": "Builder update is pending.",
                    },
                ]
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_handoff_keeps_citations_and_focuses_immediate_thread_neighbors(self) -> None:
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "sky", ["planner", "builder"], "rain sensor dome", 4000)
        self.assertEqual(
            set(result), {"hits", "omitted", "ranking", "trust", "coverage", "support"}
        )
        self.assertIn("focused-thread-v2", result["ranking"])
        self.assertEqual({hit["thread"] for hit in result["hits"]}, {"alpha"})
        self.assertTrue(
            all(
                {"event_id", "revision", "project", "source", "thread", "key", "role", "at", "text"}
                <= set(hit)
                for hit in result["hits"]
            )
        )
        self.assertEqual(result["coverage"]["project"], "sky")

    def test_update_signals_and_personal_attribution_caution_are_explicit(self) -> None:
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "sky", ["planner"], "who decided the rain sensor update", 4000)
        self.assertGreaterEqual(result["support"]["update_signal_count"], 1)
        self.assertEqual(result["support"]["attribution"], "caution")

    def test_budget_is_a_hard_utf8_bound_and_omits_whole_hits(self) -> None:
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "sky", ["planner"], "rain", 256)
        self.assertLessEqual(len(encode(result)) + 1, 256)
        self.assertGreaterEqual(result["omitted"], 0)

    def test_tight_budget_with_many_sources_still_fits(self) -> None:
        sources = ["planner", *[f"s{index}" for index in range(1, 32)]]
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "sky", sources, "rain", 256)
        self.assertLessEqual(len(encode(result)) + 1, 256)

    def test_empty_query_results_still_report_coverage_and_support(self) -> None:
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "sky", ["planner"], "unmatched-term", 1000)
        self.assertEqual(result["hits"], [])
        self.assertEqual(result["support"]["focused_thread"], False)
        self.assertEqual(result["coverage"]["sources"][0]["current"], 3)

    def test_unicode_terms_are_searchable_and_out_of_focus_matches_are_omitted(self) -> None:
        with Store(self.db) as store:
            store.ingest(
                [
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "unicode",
                        "key": "u1",
                        "role": "user",
                        "at": "2025-01-01T00:04:00Z",
                        "text": "雨传感器 closes the dome.",
                    },
                ]
            )
            result = handoff(store, "sky", ["planner"], "雨传感器", 1800)
        self.assertTrue(result["hits"])
        self.assertEqual({hit["thread"] for hit in result["hits"]}, {"unicode"})
        self.assertGreaterEqual(result["omitted"], 0)

    def test_scope_and_budget_validation(self) -> None:
        with Store(self.db, readonly=True) as store:
            with self.assertRaises(ValueError):
                handoff(store, "sky", [], "rain")
            with self.assertRaises(ValueError):
                handoff(store, "sky", ["planner"], "rain", 255)


if __name__ == "__main__":
    unittest.main()
