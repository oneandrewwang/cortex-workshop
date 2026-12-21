"""Synthetic tests for the isolated history archive."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cortex.history import Archive, evidence, import_file, search
from cortex.records import identify


def record(key: str, text: str, at: str = "2025-01-01T00:00:00Z") -> dict[str, str]:
    return {
        "project": "sky",
        "source": "planner",
        "thread": "dome",
        "key": key,
        "role": "assistant",
        "at": at,
        "text": text,
    }


class HistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-history-")
        self.root = Path(self.tmp.name)
        self.archive = self.root / "history.sqlite3"
        self.first = record("decision", "The observatory uses a rain sensor.")
        self.second = record(
            "check", "Test the wet sensor after a restart.", "2025-01-02T00:00:00Z"
        )
        self.payload = (json.dumps(self.first) + "\n" + json.dumps(self.second) + "\n").encode()
        self.input = self.root / "reviewed.jsonl"
        self.input.write_bytes(self.payload)
        import_file(
            self.archive, self.input, project="sky", source="planner", format_name="records"
        )
        self.event, self.revision = identify(self.first)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_search_has_provenance_and_filters(self) -> None:
        result = search(self.archive, "sky", ["planner"], "rain sensor", budget=12_000)
        self.assertEqual(result["ranking"], "fts5")
        self.assertEqual(result["hits"][0]["key"], "decision")
        provenance = result["hits"][0]["provenance"]
        self.assertEqual(provenance["line"], 1)
        self.assertTrue(provenance["sha256"])
        self.assertEqual(
            search(self.archive, "sky", ["planner"], "rain", thread="other")["hits"], []
        )
        self.assertEqual(
            search(self.archive, "sky", ["planner"], "rain", before="2024-01-01T00:00:00Z")["hits"],
            [],
        )
        limited = search(self.archive, "sky", ["planner"], "sensor", limit=1)
        self.assertEqual(limited["omitted"], 1)

    def test_exact_evidence_and_stale_head_suppression(self) -> None:
        exact = evidence(self.archive, "sky", ["planner"], self.event, self.revision)
        self.assertTrue(exact["current"])
        changed = record("decision", "The observatory uses a wet sensor.")
        with Archive(self.archive) as archive:
            archive.import_records(
                [changed],
                input_bytes=b"changed",
                source_location="changed-jsonl",
                replace_revision=self.revision,
                format_name="records",
            )
        old = evidence(self.archive, "sky", ["planner"], self.event, self.revision)
        self.assertFalse(old["current"])
        current_hits = search(self.archive, "sky", ["planner"], "rain sensor")["hits"]
        self.assertNotIn(self.revision, [hit["revision"] for hit in current_hits])
        current = search(self.archive, "sky", ["planner"], "wet sensor")["hits"]
        self.assertEqual(current[0]["key"], "decision")

    def test_duplicates_and_withdrawal(self) -> None:
        with Archive(self.archive) as archive:
            duplicate = archive.import_records(
                [self.first],
                input_bytes=self.payload,
                source_location="again",
                format_name="records",
            )
            self.assertEqual(duplicate["added"], 0)
            self.assertEqual(duplicate["duplicates"], 1)
            archive.withdraw(self.event, self.revision)
        with self.assertRaises(LookupError):
            evidence(self.archive, "sky", ["planner"], self.event, self.revision)
        self.assertNotIn(
            self.event,
            [
                hit["event_id"]
                for hit in search(self.archive, "sky", ["planner"], "rain sensor")["hits"]
            ],
        )

    def test_literal_uses_existing_scope_and_keeps_withdrawal(self):
        item = record("jp", "ドームには雨センサーを使う")
        self.input.write_bytes(json.dumps(item).encode())

        def load():
            return import_file(
                self.archive, self.input, project="sky", source="planner", format_name="records"
            )

        self.assertEqual(load()["added"], 1)
        for source, expected in (("planner", 1), ("other", 0)):
            result = search(self.archive, "sky", [source], "雨センサー", mode="literal")
            self.assertEqual(len(result["hits"]), expected)
            self.assertEqual(result["ranking"], "literal")
        with Archive(self.archive) as store:
            store.withdraw(*identify(item))
        self.assertFalse(
            search(self.archive, "sky", ["planner"], "雨センサー", mode="literal")["hits"]
        )
        item["text"] = "redacted"
        self.input.write_bytes(json.dumps(item).encode())
        status = load()
        self.assertEqual((status["added"], status["duplicates"], status["withdrawn"]), (0, 0, 1))

    def test_archive_marker_refuses_a_current_store(self) -> None:
        from cortex.store import Store

        current = self.root / "current.sqlite3"
        with Store(current):
            pass
        with self.assertRaisesRegex(ValueError, "current Cortex database"):
            Archive(current)

    def test_personal_queries_are_withheld_before_opening_an_archive(self):
        for mode, query in (
            ("personal", "rain"),
            ("auto", "What did I say about rain?"),
            ("deep", "Who am I?"),
        ):
            result = search(self.root / "missing.db", "sky", ["planner"], query, mode=mode)
            self.assertEqual(result["status"], "withheld")
            self.assertFalse(result["hits"])

    def test_correction_requires_current_hash_and_removes_stale_fts(self):
        changed = record("decision", "Only the updated shutter remains.")
        self.input.write_text(json.dumps(changed))

        def replace(expected):
            return import_file(
                self.archive,
                self.input,
                project="sky",
                source="planner",
                format_name="records",
                replace_revision=expected,
            )

        for expected in (None, "0" * 64):
            with self.assertRaises(ValueError):
                replace(expected)
        self.assertEqual(replace(self.revision)["added"], 1)
        with Archive(self.archive, readonly=True) as a:
            self.assertEqual(
                a.db.execute(
                    "SELECT count(*) FROM archive_words WHERE archive_words MATCH 'rain'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(a.db.execute("SELECT count(*) FROM archive_inputs").fetchone()[0], 2)
        self.assertFalse(
            evidence(self.archive, "sky", ["planner"], self.event, self.revision)["current"]
        )

    def test_long_history_match_keeps_the_quote_offset_and_provenance(self):
        text = "星空 🛰 " * 5000 + "spectrograph endpoint"
        self.input.write_bytes(json.dumps(record("log", text), ensure_ascii=False).encode())
        import_file(
            self.archive, self.input, project="sky", source="planner", format_name="records"
        )
        result = search(self.archive, "sky", ["planner"], "spectrograph", budget=1600)
        hit = result["hits"][0]
        self.assertIn("spectrograph", hit["text"])
        self.assertEqual(text[hit["text_offset"] :], hit["text"])
        self.assertEqual(hit["text_total"], len(text))
        self.assertEqual(hit["provenance"]["line"], 1)

    def test_read_only_archive_never_creates(self) -> None:
        missing = self.root / "missing-history.sqlite3"
        with self.assertRaises(ValueError):
            Archive(missing, readonly=True)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
