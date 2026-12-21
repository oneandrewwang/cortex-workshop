from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex.capture import SCHEMA, enroll
from cortex.monitor import main, report
from cortex.projection import MODEL_KEY, VECTOR_SCHEMA
from cortex.store import Store

NOW = "2025-01-01T00:10:00Z"


class MonitorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-monitor-")
        self.db = Path(self.tmp.name) / "sky.sqlite3"
        with Store(self.db) as store:
            store.db.executescript(SCHEMA)
            self._enroll(store, "planner")
            self._enroll(store, "builder")
            store.ingest(
                [
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "thread-a",
                        "key": "message-a",
                        "role": "user",
                        "at": "2025-01-01T00:01:00Z",
                        "text": "Local canary design",
                    },
                    {
                        "project": "sky",
                        "source": "builder",
                        "thread": "thread-b",
                        "key": "message-b",
                        "role": "assistant",
                        "at": "2025-01-01T00:02:00Z",
                        "text": "Local canary build",
                    },
                ]
            )
            store.db.execute(
                "UPDATE feeds SET last_check=?, last_event=?, accepted=1 WHERE project=? AND source=?",
                (NOW, NOW, "sky", "planner"),
            )
            store.db.execute(
                "UPDATE feeds SET last_check=?, last_event=?, accepted=1 WHERE project=? AND source=?",
                (NOW, NOW, "sky", "builder"),
            )
            store.db.commit()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @staticmethod
    def _enroll(store: Store, source: str) -> None:
        enroll(store, "sky", source, "generic", since="2025-01-01T00:00:00Z")

    def test_healthy_report_is_scoped_and_runs_canaries_without_content_or_ids(self) -> None:
        with Store(self.db, readonly=True) as store:
            result = report(
                store,
                "sky",
                ["planner", "builder"],
                now=NOW,
                poll_stale_after=900,
                quiet_after=3600,
            )
        self.assertEqual(result["status"], "ok")
        self.assertEqual([row["current"] for row in result["sources"]], [1, 1])
        self.assertTrue(all(row["status"] == "ok" for row in result["sources"]))
        encoded = json.dumps(result)
        self.assertNotIn("Local canary", encoded)
        self.assertNotIn("message-a", encoded)

    def test_missing_empty_quiet_stale_retries_held_and_pending_are_distinct(self) -> None:
        with Store(self.db) as store:
            self._enroll(store, "empty")
            store.db.execute(
                "UPDATE feeds SET last_check=?, last_event=?, retries=2 WHERE project=? AND source=?",
                ("2025-01-01T00:09:00Z", "2024-12-31T00:00:00Z", "sky", "planner"),
            )
            store.db.execute(
                "INSERT INTO feed_state(project,source,last_retry) VALUES (?,?,?)",
                ("sky", "planner", "2025-01-01T00:05:00Z"),
            )
            store.db.execute(
                "INSERT INTO privacy VALUES (?,?,?,?)", ("sky", "planner", "thread-a", "hold")
            )
            store.db.execute(
                "INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?)",
                ("delivery", "sky", "planner", "fingerprint", "accepted", "revision", NOW, 1),
            )
            store.db.commit()
            result = report(
                store,
                "sky",
                ["planner", "empty", "missing"],
                now=NOW,
                quiet_after=3600,
                poll_stale_after=900,
            )
        by_source = {row["source"]: row for row in result["sources"]}
        self.assertIn("quiet", by_source["planner"]["issues"])
        self.assertIn("retries", by_source["planner"]["issues"])
        self.assertIn("held", by_source["planner"]["issues"])
        self.assertIn("pending", by_source["planner"]["issues"])
        self.assertIn("empty_source", by_source["empty"]["issues"])
        self.assertIn("missing_source", by_source["missing"]["issues"])
        self.assertEqual(by_source["missing"]["status"], "critical")

    def test_imported_rows_without_enrollment_are_reported_as_import_only(self) -> None:
        with Store(self.db) as store:
            store.ingest(
                [
                    {
                        "project": "sky",
                        "source": "imported",
                        "thread": "thread-c",
                        "key": "message-c",
                        "role": "user",
                        "at": NOW,
                        "text": "Imported row",
                    },
                ]
            )
            result = report(store, "sky", ["imported"], now=NOW)
        row = result["sources"][0]
        self.assertIn("import_only", row["issues"])
        self.assertNotIn("missing_source", row["issues"])
        self.assertEqual(row["details"]["import_only"], True)
        self.assertEqual(row["status"], "warning")

    def test_callback_feed_does_not_claim_a_stale_poll(self) -> None:
        with Store(self.db) as store:
            store.db.execute(
                "UPDATE feeds SET last_check=?, last_event=? WHERE project=? AND source=?",
                ("2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z", "sky", "planner"),
            )
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW, quiet_after=3600)
        self.assertNotIn("stale_poll", result["sources"][0]["issues"])
        self.assertIn("quiet", result["sources"][0]["issues"])

    def test_search_canary_failure_is_critical(self) -> None:
        with Store(self.db) as store:
            store.db.execute("DROP TABLE words")
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertIn("search_canary", result["sources"][0]["issues"])
        self.assertEqual(result["status"], "critical")

    def test_local_vector_counts_filter_to_the_active_model(self) -> None:
        with Store(self.db) as store:
            store.db.executescript(VECTOR_SCHEMA)
            key = MODEL_KEY
            row = store.db.execute("SELECT event_id, revision FROM revisions LIMIT 1").fetchone()
            store.db.execute(
                "INSERT INTO cortex_vectors VALUES (?,?,?,?,?)",
                (row["event_id"], row["revision"], key, 1, b"x"),
            )
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertEqual(result["sources"][0]["details"]["vectors"]["indexed"], 1)
        self.assertEqual(result["sources"][0]["details"]["vectors"]["remaining"], 0)

    def test_qdrant_receipt_coverage_is_reported_without_contacting_qdrant(self) -> None:
        with Store(self.db) as store:
            store.qdrant = "http://127.0.0.1:6333"
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertEqual(result["qdrant"]["current"], 1)
        self.assertEqual(result["qdrant"]["indexed"], 0)
        self.assertIn("qdrant_unavailable", result["sources"][0]["issues"])

        self.assertIn("qdrant_backlog", result["sources"][0]["issues"])

    def test_common_word_canary_and_backup(self):
        with Store(self.db) as store:
            base = dict(
                store.db.execute(
                    "SELECT project,source,thread,key,role,at,text FROM revisions WHERE source='planner' LIMIT 1"
                ).fetchone()
            )
            store.ingest([{**base, "key": f"common-{n}", "text": "Local"} for n in range(100)])
            path = self.db.parent / "copy.db"
            store.backup(path)
            result = report(store, "sky", ["planner"], now=NOW, backup_path=path)
            self.assertEqual(result["backup"]["status"], "ok")
            self.assertNotIn("search_canary", result["sources"][0]["issues"])

    def test_latest_message_must_be_searchable(self):
        with Store(self.db) as store:
            store.ingest(
                [
                    dict(
                        project="sky",
                        source="planner",
                        thread="thread-a",
                        key="latest",
                        role="user",
                        at=NOW,
                        text="Fresh signal",
                    )
                ]
            )
            with store.db:
                store.db.execute("DELETE FROM words WHERE rowid=(SELECT max(id) FROM revisions)")
            self.assertEqual(report(store, "sky", ["planner"], now=NOW)["status"], "critical")

    def test_surplus_warns_without_losing_coverage(self):
        stats = dict(
            current=1, indexed=1, remaining=0, remote="surplus", expected_points=1, remote_points=2
        )
        with (
            Store(self.db, readonly=True) as store,
            patch("cortex.qdrant.coverage", return_value=stats),
        ):
            store.qdrant = "http://127.0.0.1:6333"
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["qdrant"]["remote"], "surplus")

    def test_qdrant_loss_is_critical(self) -> None:
        with (
            Store(self.db) as store,
            patch(
                "cortex.qdrant.coverage",
                return_value={
                    "current": 1,
                    "indexed": 1,
                    "remaining": 0,
                    "remote": "loss-detected",
                    "expected_points": 1,
                    "remote_points": 0,
                },
            ),
        ):
            store.qdrant = "http://127.0.0.1:6333"
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertEqual(result["qdrant"]["remote"], "loss-detected")
        self.assertIn("qdrant_loss", result["sources"][0]["issues"])
        self.assertEqual(result["status"], "critical")

    def test_optional_backup_check_reports_missing_without_touching_database(self) -> None:
        missing = Path(self.tmp.name) / "no-backup.sqlite3"
        with Store(self.db, readonly=True) as store:
            result = report(store, "sky", ["planner"], now=NOW, backup_path=missing)
        self.assertEqual(result["backup"]["status"], "missing")
        self.assertEqual(result["status"], "critical")

    def test_cli_json_prometheus_and_nonzero_status(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(
                [
                    "--db",
                    str(self.db),
                    "--project",
                    "sky",
                    "--source",
                    "planner",
                    "--poll-stale-after",
                    "1000000000",
                    "--quiet-after",
                    "1000000000",
                ]
            )
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "ok")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(
                [
                    "--db",
                    str(self.db),
                    "--project",
                    "sky",
                    "--source",
                    "planner",
                    "--prometheus",
                    "--poll-stale-after",
                    "1000000000",
                    "--quiet-after",
                    "1000000000",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("cortex_source_current", output.getvalue())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--db", str(self.db), "--project", "sky", "--source", "missing"])
        self.assertEqual(code, 2)

    def test_cumulative_retry_counter_alone_does_not_warn(self) -> None:
        with Store(self.db) as store:
            store.db.execute("UPDATE feeds SET retries=7 WHERE source='planner'")
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW)
            self.assertNotIn("retries", result["sources"][0]["issues"])
            self.assertEqual(result["sources"][0]["details"]["retries"], 7)
            store.db.execute(
                "INSERT INTO feed_state(project,source,last_retry) VALUES (?,?,?)",
                ("sky", "planner", "2024-12-31T00:00:00Z"),
            )
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW, retry_window=3600)
        self.assertNotIn("retries", result["sources"][0]["issues"])
        self.assertEqual(result["status"], "ok")

    def test_real_hook_failure_is_critical_until_recovery(self) -> None:
        from cortex import collector

        def callback(store: Store, data: bytes) -> None:
            collector.hook(store, "sky", "planner", "generic", io.BytesIO(data))

        with Store(self.db) as store:
            with self.assertRaises(ValueError):
                callback(store, b'{"text":"Private failing words"}')
            result = report(store, "sky", ["planner"], now=NOW)
            row = result["sources"][0]
            self.assertIn("failed", row["issues"])
            self.assertEqual(result["status"], "critical")
            failure = row["details"]["failure"]
            self.assertEqual((failure["active"], failure["stage"]), (True, "hook"))
            self.assertEqual((failure["reason"], failure["failures"]), ("unsupported", 1))
            self.assertNotIn("Private failing", json.dumps(result))
            event = {
                "thread": "thread-a",
                "role": "user",
                "text": "Recovered words",
                "key": "message-r",
                "at": NOW,
            }
            callback(store, json.dumps(event).encode())
            store.db.execute("UPDATE feeds SET last_event=? WHERE source='planner'", (NOW,))
            store.db.commit()
            result = report(store, "sky", ["planner"], now=NOW)
        row = result["sources"][0]
        self.assertNotIn("failed", row["issues"])
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["details"]["failure"]["active"], False)
        self.assertEqual(row["details"]["failure"]["last_failure"] is not None, True)

    def test_export_scan_failure_reaches_the_monitor_and_prometheus(self) -> None:
        from cortex import collector

        inbox = Path(self.tmp.name) / "inbox"
        inbox.mkdir(mode=0o700)
        (inbox / "private-name.jsonl").write_bytes(b"{")
        (inbox / "private-name.jsonl").chmod(0o600)
        with Store(self.db) as store:
            enroll(store, "sky", "exports", "export-jsonl", since="2025-01-01T00:00:00Z")
            self.assertEqual(collector.scan(store, "sky", "exports", "jsonl", inbox)["errors"], 1)
            result = report(store, "sky", ["exports"], now=NOW)
        from cortex.monitor import _prometheus

        row = result["sources"][0]
        self.assertIn("failed", row["issues"])
        self.assertEqual(row["details"]["failure"]["reason"], "malformed")
        self.assertNotIn("private-name", json.dumps(result))
        metrics = _prometheus(result, "sky")
        self.assertIn('cortex_source_failing{project="sky",source="exports"} 1', metrics)

    def test_database_without_failure_state_still_reports(self) -> None:
        with Store(self.db) as store:
            store.db.execute("DROP TABLE feed_state")
            store.db.execute("UPDATE feeds SET retries=3 WHERE source='planner'")
            store.db.commit()
        with Store(self.db, readonly=True) as store:
            result = report(store, "sky", ["planner"], now=NOW)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("failure", result["sources"][0]["details"])


if __name__ == "__main__":
    unittest.main()
