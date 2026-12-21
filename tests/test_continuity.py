from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cortex import hybrid, retrieval
from cortex.continuity import RECENT_WINDOW, exact_codes, handoff, subject_terms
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


def _record(source, thread, key, minute, text, role="user"):
    hours, minutes = divmod(minute, 60)
    return {
        "project": "orbit",
        "source": source,
        "thread": thread,
        "key": key,
        "role": role,
        "at": f"2030-03-01T{hours:02d}:{minutes:02d}:00Z",
        "text": text,
    }


def _fake_excerpt(hit, query, width=600):
    text = hit["text"]
    if len(text) <= width:
        return hit
    return {
        **hit,
        "text": text[:width],
        "text_offset": 0,
        "text_total": len(text),
        "next_offset": width,
    }


class _Lagging:
    """A Store view that reports a chosen ranking label and a vector endpoint."""

    def __init__(self, store, model_dir, ranking):
        self.store, self.db, self.ranking = store, store.db, ranking
        self.qdrant, self.model_dir = "http://127.0.0.1:9", model_dir

    def search(self, *args, **kwargs):
        return dict(self.store.search(*args, **kwargs), ranking=self.ranking)

    def status(self, *args):
        return self.store.status(*args)


class FocusedHandoffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-handoff-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def ingest(self, records):
        with Store(self.db) as store:
            store.ingest(records)

    def run_handoff(self, sources, query, budget=4000):
        with Store(self.db, readonly=True) as store:
            return handoff(store, "orbit", sources, query, budget)

    def test_query_helpers_separate_subject_terms_and_exact_codes(self) -> None:
        self.assertEqual(subject_terms("what is the current plan for the mount"), {"plan", "mount"})
        self.assertEqual(subject_terms("what is the"), {"what", "is", "the"})
        self.assertEqual(
            exact_codes("is firmware rc-7 on port 8443 in the top 10"), ["rc-7", "8443"]
        )

    def test_filler_words_do_not_outrank_the_topical_message(self) -> None:
        chatty = " ".join(["what is the current status of this and that for the team"] * 6)
        self.ingest(
            [
                _record("deck", "chat", "c1", 1, chatty),
                _record("deck", "mount", "m1", 2, "The telescope mount uses the alt-az plan."),
            ]
        )
        result = self.run_handoff(["deck"], "what is the current plan for the telescope mount")
        self.assertEqual(result["hits"][0]["key"], "m1")
        self.assertNotIn("chat", {hit["thread"] for hit in result["hits"]})

    def test_exact_code_decides_focus_and_absence_is_disclosed(self) -> None:
        self.ingest(
            [
                _record("deck", "fw", "f1", 1, "Firmware rc-6 passed the soak test."),
                _record("deck", "fw2", "f2", 2, "Firmware rc-7 failed the soak test."),
                _record("deck", "fw3", "f3", 3, "Firmware rc-6 is installed on the spare."),
            ]
        )
        result = self.run_handoff(["deck"], "firmware rc-7 soak")
        self.assertEqual(result["hits"][0]["key"], "f2")
        self.assertEqual(result["support"]["exact_codes"], ["rc-7"])
        missing = self.run_handoff(["deck"], "firmware rc-9 soak")
        self.assertTrue(any("exact code" in note for note in missing["support"]["unknowns"]))

    def test_late_short_correction_in_the_same_thread_is_included(self) -> None:
        records = [_record("deck", "relay", "r0", 0, "Use the copper antenna for the relay.")]
        records += [
            _record("deck", "relay", f"n{i}", i, f"Logged weather sample {i}.") for i in range(1, 6)
        ]
        records.append(_record("deck", "relay", "r9", 9, "Scratch that, go with the spare."))
        self.ingest(records)
        result = self.run_handoff(["deck"], "relay antenna")
        keys = [hit["key"] for hit in result["hits"]]
        self.assertEqual(keys[0], "r0")
        self.assertIn("r9", keys)
        self.assertEqual(result["support"]["late_corrections"], 1)
        self.assertFalse(result["support"]["recent_window"]["saturated"])
        self.assertTrue(any("later message" in note for note in result["support"]["unknowns"]))

    def test_related_change_from_another_source_is_cited_without_resolution(self) -> None:
        self.ingest(
            [
                _record("deck", "relay", "r0", 2, "Use the copper antenna for the relay."),
                _record("bench", "parts", "b1", 5, "Relay antenna changed to the fiberglass mast."),
                _record("bench", "notes", "b2", 6, "Relay antenna cable is coiled in the drawer."),
                _record("bench", "older", "b0", 0, "Relay antenna decision is still open."),
            ]
        )
        with Store(self.db, readonly=True) as store:
            result = handoff(store, "orbit", ["deck", "bench"], "copper antenna relay", 4000)
            for hit in result["hits"]:
                exact = store.evidence("orbit", [hit["source"]], hit["event_id"], hit["revision"])
                self.assertEqual(exact["text"], hit["text"])
        keys = [hit["key"] for hit in result["hits"]]
        self.assertEqual(keys[0], "r0")
        self.assertIn("b1", keys)
        self.assertNotIn("b2", keys)
        self.assertNotIn("b0", keys)
        self.assertEqual(result["support"]["related_changes"], 1)
        self.assertTrue(any("not established" in note for note in result["support"]["unknowns"]))
        self.assertEqual(
            set(result), {"hits", "omitted", "ranking", "trust", "coverage", "support"}
        )

    def test_recent_window_is_bounded_and_saturation_is_disclosed(self) -> None:
        records = [_record("deck", "long", "f0", 0, "Dome heater runs at dusk.")]
        records.append(_record("deck", "long", "x1", 1, "Cancel that, it runs at midnight."))
        records += [
            _record("deck", "long", f"t{i}", i, f"Routine log line {i}.")
            for i in range(2, RECENT_WINDOW + 4)
        ]
        self.ingest(records)
        result = self.run_handoff(["deck"], "dome heater")
        window = result["support"]["recent_window"]
        self.assertEqual(
            window, {"limit": RECENT_WINDOW, "scanned": RECENT_WINDOW, "saturated": True}
        )
        self.assertTrue(any("latest" in note for note in result["support"]["unknowns"]))

    def test_coverage_reports_latest_per_source_and_version(self) -> None:
        self.ingest(
            [
                _record("deck", "a", "d1", 1, "Mirror cover is closed."),
                _record("bench", "b", "b1", 7, "Mirror cover hinge was oiled."),
            ]
        )
        result = self.run_handoff(["deck", "bench", "empty"], "mirror cover")
        latest = {row["source"]: row["latest"] for row in result["coverage"]["sources"]}
        self.assertEqual(
            latest,
            {"deck": "2030-03-01T00:01:00Z", "bench": "2030-03-01T00:07:00Z", "empty": None},
        )
        self.assertEqual(result["support"]["version"], "2.1")
        tight = self.run_handoff(["deck", "bench"], "mirror cover", 256)
        self.assertLessEqual(len(encode(tight)) + 1, 256)
        self.assertEqual(tight["support"]["version"], "2.1")

    def test_local_vector_backlog_and_honest_semantic_label(self) -> None:
        self.ingest(
            [
                _record("deck", "a", "d1", 1, "Guide camera gain is 120."),
                _record("deck", "a", "d2", 2, "Guide camera cooler is off."),
            ]
        )
        model_dir = Path(self.tmp.name)
        with Store(self.db) as store:
            row = store.db.execute("SELECT event_id, revision FROM revisions LIMIT 1").fetchone()
            store.db.execute(
                "CREATE TABLE qdrant_receipts (event_id TEXT, revision TEXT, model_key TEXT, chunks INTEGER)"
            )
            store.db.execute(
                "INSERT INTO qdrant_receipts VALUES (?,?,?,1)",
                (row["event_id"], row["revision"], hybrid.model_key(model_dir)),
            )
            store.db.commit()
            fallback = handoff(
                _Lagging(store, model_dir, "fts5 (qdrant unavailable or incomplete)"),
                "orbit",
                ["deck"],
                "guide camera",
            )
            fused = handoff(
                _Lagging(store, model_dir, "fts5+qdrant-rrf"), "orbit", ["deck"], "guide camera"
            )
            plain = handoff(store, "orbit", ["deck"], "guide camera")
        self.assertEqual(fallback["support"]["projection_backlog"], 1)
        self.assertFalse(fallback["support"]["semantic_agreement"])
        self.assertIn(
            "fts5 (qdrant unavailable or incomplete)+focused-thread-v2", fallback["ranking"]
        )
        self.assertTrue(fused["support"]["hybrid_used"])
        self.assertFalse(fused["support"]["semantic_agreement"])
        self.assertNotIn("projection_backlog", plain["support"])
        self.assertFalse(plain["support"]["semantic_agreement"])

    def test_empty_subject_does_not_choose_a_thread(self):
        self.ingest([_record("deck", "mount", "a", 1, "What is the current setup?")])
        result = self.run_handoff(["deck"], "what is the")
        self.assertFalse(result["hits"])
        self.assertTrue(any("topic" in word for word in result["support"]["unknowns"]))

    def test_correction_deep_in_long_follow_up(self):
        long = "Observations. " * 4000 + "Scratch that, use a spare."
        self.ingest(
            [
                _record("deck", "mount", "a", 1, "Use the copper antenna"),
                _record("deck", "mount", "b", 2, long),
            ]
        )
        result = self.run_handoff(["deck"], "copper antenna")
        self.assertEqual(result["support"]["late_corrections"], 1)
        self.assertIn("Scratch that", result["hits"][1]["text"])

    def test_ambiguous_threads_are_both_cited(self):
        self.ingest(
            [
                _record("deck", "east", "a", 1, "Lantern red"),
                _record("deck", "west", "b", 2, "Lantern green"),
            ]
        )
        result = self.run_handoff(["deck"], "lantern")
        self.assertTrue(result["support"]["ambiguous"])
        self.assertEqual({h["thread"] for h in result["hits"]}, {"east", "west"})

    def test_semantic_candidate_needs_verification_and_cannot_replace_a_code(self):
        self.ingest([_record("deck", "alpha", "a", 1, "Close the dome for rain")])
        with Store(self.db, readonly=True, model_dir=Path(self.tmp.name)) as store:
            event = store.db.execute("SELECT event_id FROM revisions").fetchone()[0]
            with mock.patch("cortex.hybrid.nearest", return_value=[event]):
                self.assertEqual(handoff(store, "orbit", ["deck"], "rc-93")["hits"], [])
                topical = handoff(store, "orbit", ["deck"], "precipitation")
                self.assertEqual(topical["hits"][0]["key"], "a")
                self.assertTrue(
                    any("semantic candidate" in s for s in topical["support"]["unknowns"])
                )
                self.assertFalse(topical["support"]["semantic_agreement"])
                self.assertTrue(
                    handoff(store, "orbit", ["deck"], "rain")["support"]["semantic_agreement"]
                )

    def test_long_quote_is_excerpted_only_when_the_whole_message_cannot_fit(self) -> None:
        long_text = "Spectrograph slit alignment notes. " + "Calibration frame detail. " * 240
        self.ingest([_record("deck", "spec", "s1", 1, long_text)])
        with mock.patch.object(retrieval, "excerpt", _fake_excerpt, create=True):
            small = self.run_handoff(["deck"], "spectrograph slit", 2400)
            large = self.run_handoff(["deck"], "spectrograph slit", 16000)
        hit = small["hits"][0]
        self.assertLessEqual(len(encode(small)) + 1, 2400)
        self.assertEqual(hit["text_total"], len(long_text))
        self.assertEqual(hit["next_offset"], len(hit["text"]))
        self.assertTrue(long_text.startswith(hit["text"]))
        self.assertEqual(large["hits"][0]["text"], long_text)
        self.assertNotIn("text_offset", large["hits"][0])

    @unittest.skipUnless(hasattr(retrieval, "excerpt"), "retrieval.excerpt is not available")
    def test_long_quote_with_the_store_excerpt_helper_stays_in_budget(self) -> None:
        long_text = "Spectrograph slit alignment notes. " + "Calibration frame detail. " * 240
        self.ingest([_record("deck", "spec", "s1", 1, long_text)])
        result = self.run_handoff(["deck"], "spectrograph slit", 2400)
        self.assertLessEqual(len(encode(result)) + 1, 2400)
        self.assertTrue(result["hits"])
        self.assertIn("text_offset", result["hits"][0])


if __name__ == "__main__":
    unittest.main()
