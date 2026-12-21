"""Synthetic, offline checks for the terminal reader."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex.browse import evidence, main, safe
from cortex.store import Store


def record(source: str, key: str, text: str, at: str) -> dict:
    return {
        "project": "sky",
        "source": source,
        "thread": "dome",
        "key": key,
        "role": "assistant",
        "at": at,
        "text": text,
    }


class BrowseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "lesson.db"
        with Store(self.db) as store:
            store.ingest(
                [
                    record(
                        "planner",
                        "decision",
                        "Use rain sensor.\x1b[31m\u202e",
                        "2025-01-01T00:00:00Z",
                    ),
                    record("builder", "check", "Restart check is open.", "2025-01-01T00:01:00Z"),
                    {
                        **record(
                            "planner",
                            "other",
                            "Rain sensor in another project.",
                            "2025-01-01T00:02:00Z",
                        ),
                        "project": "garden",
                    },
                ]
            )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def args(self, *extra: str) -> list[str]:
        return [
            "--db",
            str(self.db),
            "--project",
            "sky",
            "--source",
            "planner",
            "--source",
            "builder",
            *extra,
        ]

    def test_one_shot_scope_timeline_and_escaped_text(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(self.args("--query", "rain sensor")), 0)
        page = output.getvalue()
        self.assertIn("observed records only", page)
        self.assertIn("historical evidence only", page)
        self.assertIn("planner/dome", page)
        self.assertNotIn("garden/", page)
        self.assertNotIn("\x1b", page)
        self.assertNotIn("\u202e", page)
        self.assertIn("\\u001B", page)
        self.assertIn("\\u202E", page)

    def test_interactive_selection_reads_full_evidence(self) -> None:
        output = io.StringIO()
        with (
            patch("builtins.input", side_effect=["rain sensor", "1", "q"]),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(main(self.args()), 0)
        page = output.getvalue()
        self.assertIn("EVIDENCE  |  CURRENT", page)
        self.assertIn("Full text (controls escaped):", page)
        self.assertIn("Use rain sensor.\\u001B[31m\\u202E", page)
        self.assertIn("event_id ", page)
        self.assertIn("revision ", page)

    def test_superseded_citation_is_flagged(self) -> None:
        with Store(self.db, readonly=True) as store:
            old = store.search("sky", ["planner"], "rain sensor")["hits"][0]
        with Store(self.db) as store:
            store.revise(
                old["event_id"],
                old["revision"],
                record(
                    "planner",
                    "decision",
                    "Use the revised rain sensor rule.",
                    "2025-01-01T00:03:00Z",
                ),
            )
        output = io.StringIO()
        with Store(self.db, readonly=True) as store, contextlib.redirect_stdout(output):
            evidence(store, "sky", ["planner"], old)
        self.assertIn("SUPERSEDED", output.getvalue())

    def test_scope_cannot_be_changed_at_prompt(self) -> None:
        output = io.StringIO()
        with (
            patch("builtins.input", side_effect=["rain sensor", "", "q"]),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(
                main(["--db", str(self.db), "--project", "sky", "--source", "builder"]), 0
            )
        self.assertNotIn("planner/dome", output.getvalue())

    def test_safe_escapes_controls_and_bidi(self) -> None:
        self.assertEqual(safe("a\n\x1b\u2066b\u2029"), "a\\u000A\\u001B\\u2066b\\u2029")


if __name__ == "__main__":
    unittest.main()
