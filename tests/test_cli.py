"""Subprocess contracts for the public ``python -m cortex`` commands."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def message(text: str = "The dome uses a legacy rain sensor.") -> dict[str, str]:
    return {
        "project": "sky",
        "source": "planner",
        "thread": "dome-plan",
        "key": "sensor-rule",
        "role": "assistant",
        "at": "2025-01-01T00:00:00Z",
        "text": text,
    }


class CliContracts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-cli-")
        self.root = Path(self.tmp.name)
        self.db = self.root / "memory.sqlite3"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(
        self, *args: str, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "cortex", "--db", str(self.db), *args],
            cwd=ROOT,
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def ingest(self, item: dict[str, str] | list[dict[str, str]]) -> dict:
        items = item if isinstance(item, list) else [item]
        result = self.run_cli(
            "ingest",
            "-",
            input_text="".join(json.dumps(value, ensure_ascii=False) + "\n" for value in items),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def status(self, *sources: str) -> dict:
        result = self.run_cli(
            "status",
            "--project",
            "sky",
            *[part for source in sources for part in ("--source", source)],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def citation(self) -> tuple[str, str]:
        result = self.run_cli(
            "search",
            "dome",
            "--project",
            "sky",
            "--source",
            "planner",
            "--limit",
            "5",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        hit = json.loads(result.stdout)["hits"][0]
        return hit["event_id"], hit["revision"]

    def test_ingest_revise_historical_evidence_withdraw_and_tombstone_replay(self) -> None:
        original = message()
        self.ingest(original)
        event_id, revision = self.citation()
        corrected = message("The dome uses a tested rain sensor rule.")
        revised = self.run_cli(
            "revise",
            event_id,
            revision,
            "-",
            input_text=json.dumps(corrected) + "\n",
        )
        self.assertEqual(revised.returncode, 0, revised.stderr)
        revised_revision = json.loads(revised.stdout)["revision"]

        old = self.run_cli(
            "evidence",
            event_id,
            revision,
            "--project",
            "sky",
            "--source",
            "planner",
        )
        self.assertEqual(old.returncode, 0, old.stderr)
        old_evidence = json.loads(old.stdout)
        self.assertFalse(old_evidence["current"])
        self.assertEqual(old_evidence["text"], original["text"])

        withdrawn = self.run_cli(
            "withdraw",
            event_id,
            revised_revision,
        )
        self.assertEqual(withdrawn.returncode, 0, withdrawn.stderr)
        replay = self.run_cli("ingest", "-", input_text=json.dumps(original) + "\n")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(json.loads(replay.stdout)["duplicates"], 1)
        self.assertEqual(self.status("planner")["sources"][0]["current"], 0)

        hidden = self.run_cli(
            "search",
            "dome",
            "--project",
            "sky",
            "--source",
            "planner",
        )
        self.assertEqual(hidden.returncode, 0, hidden.stderr)
        self.assertEqual(json.loads(hidden.stdout)["hits"], [])

    def assert_rejected_without_db(self, payload: str) -> None:
        secret = "fictional-body-that-must-not-echo"
        result = self.run_cli("ingest", "-", input_text=payload.replace("BODY", secret))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.db.exists())
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(secret, result.stderr)

    def test_malformed_extra_field_and_conflicting_duplicate_batch_are_safe(self) -> None:
        self.assert_rejected_without_db('{"project":"sky","text":"BODY"}\n')
        self.assert_rejected_without_db('{"text":"BODY","text":"duplicate"}')
        self.assert_rejected_without_db('{"text":"BODY"')
        extra = {**message("BODY"), "unexpected": "value"}
        self.assert_rejected_without_db(json.dumps(extra) + "\n")
        conflict = [message("BODY"), message("a different BODY")]
        self.assert_rejected_without_db(
            "".join(json.dumps(item) + "\n" for item in conflict),
        )

    def test_old_python_and_missing_fts5_show_the_recovery_command(self):
        from unittest.mock import patch

        from examples.check_handoff import check_runtime

        with patch("sys.version_info", (3, 9)), self.assertRaisesRegex(SystemExit, "3.11.*uv sync"):
            check_runtime()
        with (
            patch("sqlite3.connect", side_effect=sqlite3.OperationalError()),
            self.assertRaisesRegex(SystemExit, "FTS5.*uv sync"),
        ):
            check_runtime()

    def test_headless_reader_exercise_never_displays_a_key(self):
        result = subprocess.run(
            [sys.executable, "-S", "-m", "examples.reader_lab"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(
            result.stdout,
            "Verified HTTP authentication, current and archive threads, and import-only health.\n",
        )
        self.assertEqual(result.stderr, "")

    def test_invalid_scope_query_missing_database_and_empty_source_status(self) -> None:
        self.ingest(message())
        empty = self.status("builder")
        self.assertEqual(empty["sources"], [{"source": "builder", "current": 0, "latest": None}])

        invalid_scope = self.run_cli(
            "status",
            "--project",
            "Sky",
            "--source",
            "planner",
        )
        self.assertNotEqual(invalid_scope.returncode, 0)
        self.assertIn("lowercase identifier", invalid_scope.stderr)
        invalid_query = self.run_cli(
            "search",
            "",
            "--project",
            "sky",
            "--source",
            "planner",
        )
        self.assertNotEqual(invalid_query.returncode, 0)
        self.assertIn("search terms", invalid_query.stderr)

        missing = self.root / "missing.sqlite3"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "cortex",
                "--db",
                str(missing),
                "status",
                "--project",
                "sky",
                "--source",
                "planner",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())

    def test_wrong_sqlite_schema_is_rejected(self) -> None:
        wrong = sqlite3.connect(self.db)
        wrong.execute("CREATE TABLE unrelated(value TEXT)")
        wrong.commit()
        wrong.close()
        result = self.run_cli(
            "status",
            "--project",
            "sky",
            "--source",
            "planner",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected a Cortex Workshop v1 database", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
