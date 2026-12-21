"""Synthetic tests for the optional reviewed claims lesson."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path

from cortex.claims import (
    assert_claim,
    claim_history,
    list_claims,
    main,
    neighbors,
    replace_claim,
    withdraw_claim,
)
from cortex.records import encode, identify
from cortex.store import Store

V03_CLAIMS_SCHEMA = """
CREATE TABLE claims (
    claim_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    withdrawn INTEGER NOT NULL DEFAULT 0 CHECK (withdrawn IN (0, 1)),
    UNIQUE(project, claim_id)
);
"""


def record(key: str, text: str, *, project: str = "sky", source: str = "planner") -> dict[str, str]:
    return {
        "project": project,
        "source": source,
        "thread": "dome",
        "key": key,
        "role": "assistant",
        "at": "2025-01-01T00:00:00Z",
        "text": text,
    }


def legacy_claim_id(project: str, source: str, subject: str, predicate: str, object_: str) -> str:
    return hashlib.sha256(encode([project, source, subject, predicate, object_])).hexdigest()


class ClaimsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-claims-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        self.first = record("decision", "The observatory uses the rain sensor.")
        self.second = record("update", "The observatory uses the wet sensor.")
        self.builder_rec = record(
            "builder-note", "The observatory uses the rain sensor.", source="builder"
        )
        self.other_project_rec = record(
            "ocean-note", "The observatory uses the rain sensor.", project="ocean"
        )
        with Store(self.db) as store:
            store.ingest([self.first, self.second, self.builder_rec, self.other_project_rec])
        self.first_id, self.first_rev = identify(self.first)
        self.second_id, self.second_rev = identify(self.second)
        self.builder_id, self.builder_rev = identify(self.builder_rec)
        self.other_id, self.other_rev = identify(self.other_project_rec)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_cli(self, *argv: str) -> tuple[int, str, str]:
        stdout = io.BytesIO()
        stderr = io.StringIO()
        text_stdout = io.TextIOWrapper(stdout, encoding="utf-8")
        with redirect_stdout(text_stdout), redirect_stderr(stderr):
            code = main(["--db", str(self.db), *argv])
        text_stdout.flush()
        return code, stdout.getvalue().decode("utf-8"), stderr.getvalue()

    def test_assert_lists_and_finds_one_hop_neighbors(self) -> None:
        claim = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        self.assertEqual(
            set(claim),
            {
                "claim_id",
                "project",
                "subject",
                "predicate",
                "object",
                "source",
                "event_id",
                "revision",
            },
        )
        rows = list_claims(self.db, project="sky", sources=["planner"], predicate="uses")
        self.assertEqual(rows[0]["claim_id"], claim["claim_id"])
        self.assertEqual(
            neighbors(self.db, project="sky", sources=["planner"], subject="sensor"), rows
        )

    def test_stale_replace_is_rejected_and_current_replace_succeeds(self) -> None:
        claim = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        with self.assertRaisesRegex(ValueError, "stale"):
            replace_claim(
                self.db,
                claim["claim_id"],
                project="sky",
                source="planner",
                expected_revision="old",
                subject="observatory",
                predicate="uses",
                object_="wet-sensor",
                event_id=self.second_id,
                revision=self.second_rev,
            )
        updated = replace_claim(
            self.db,
            claim["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="wet-sensor",
            event_id=self.second_id,
            revision=self.second_rev,
        )
        self.assertEqual(updated["object"], "wet-sensor")
        self.assertNotEqual(updated["claim_id"], claim["claim_id"])
        self.assertEqual(updated["replaces"], claim["claim_id"])

    def test_uncited_and_withdrawn_facts_are_not_readable(self) -> None:
        with self.assertRaisesRegex(ValueError, "backing evidence"):
            assert_claim(
                self.db,
                project="sky",
                source="planner",
                subject="observatory",
                predicate="uses",
                object_="sensor",
                event_id=self.first_id,
                revision="wrong",
            )
        claim = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        with Store(self.db) as store:
            store.withdraw(self.first_id, self.first_rev)
        self.assertEqual(list_claims(self.db, project="sky", sources=["planner"]), [])
        self.assertTrue(
            withdraw_claim(
                self.db,
                claim["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
            )["withdrawn"]
        )

    def test_scope_is_project_and_source_bound(self) -> None:
        claim = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        self.assertEqual(list_claims(self.db, project="other", sources=["planner"]), [])
        self.assertEqual(list_claims(self.db, project="sky", sources=["builder"]), [])
        self.assertEqual(
            claim_history(
                self.db, project="other", sources=["planner"], claim_id=claim["claim_id"]
            ),
            [],
        )
        self.assertEqual(
            claim_history(self.db, project="sky", sources=["builder"], claim_id=claim["claim_id"]),
            [],
        )
        with self.assertRaises(LookupError):
            replace_claim(
                self.db,
                claim["claim_id"],
                project="sky",
                source="builder",
                expected_revision=self.first_rev,
                subject="observatory",
                predicate="uses",
                object_="sensor",
                event_id=self.first_id,
                revision=self.first_rev,
            )

    def test_replace_and_withdraw_keep_immutable_append_only_trail(self) -> None:
        first = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        second = replace_claim(
            self.db,
            first["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="wet-sensor",
            event_id=self.second_id,
            revision=self.second_rev,
        )
        # Prior row remains intact under its original claim_id and triple.
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.row_factory = sqlite3.Row
            old_row = conn.execute(
                "SELECT subject, predicate, object, event_id, revision, withdrawn "
                "FROM claims WHERE claim_id=?",
                (first["claim_id"],),
            ).fetchone()
            self.assertEqual(
                dict(old_row),
                {
                    "subject": "observatory",
                    "predicate": "uses",
                    "object": "sensor",
                    "event_id": self.first_id,
                    "revision": self.first_rev,
                    "withdrawn": 1,
                },
            )
            # Database triggers enforce append-only immutability.
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE claims SET object='tampered' WHERE claim_id=?",
                    (second["claim_id"],),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM claims WHERE claim_id=?", (first["claim_id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE claim_history SET object='tampered' WHERE seq=1")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM claim_history WHERE seq=1")

        self.assertEqual(
            neighbors(self.db, project="sky", sources=["planner"], subject="sensor"), []
        )
        active = list_claims(self.db, project="sky", sources=["planner"])
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["claim_id"], second["claim_id"])

        withdraw_claim(
            self.db,
            second["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.second_rev,
        )
        self.assertEqual(list_claims(self.db, project="sky", sources=["planner"]), [])

        trail_from_first = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=first["claim_id"]
        )
        trail_from_second = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=second["claim_id"]
        )
        self.assertEqual(trail_from_first, trail_from_second)
        self.assertEqual(
            [item["action"] for item in trail_from_first],
            ["assert", "replace", "withdraw"],
        )
        self.assertEqual(trail_from_first[0]["claim_id"], first["claim_id"])
        self.assertIsNone(trail_from_first[0]["previous_claim_id"])
        self.assertEqual(trail_from_first[0]["claim_status"], "replaced")
        self.assertEqual(trail_from_first[1]["claim_id"], second["claim_id"])
        self.assertEqual(trail_from_first[1]["previous_claim_id"], first["claim_id"])
        self.assertEqual(trail_from_first[1]["claim_status"], "withdrawn")
        self.assertEqual(trail_from_first[2]["claim_id"], second["claim_id"])
        self.assertIsNone(trail_from_first[2]["previous_claim_id"])
        self.assertEqual(trail_from_first[2]["claim_status"], "withdrawn")

    def test_unique_active_triples_enforced_within_project_and_source(self) -> None:
        first = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        replaced = replace_claim(
            self.db,
            first["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="wet-sensor",
            event_id=self.second_id,
            revision=self.second_rev,
        )
        # Asserting the already-active replaced triple is rejected.
        with self.assertRaisesRegex(ValueError, "already exists"):
            assert_claim(
                self.db,
                project="sky",
                source="planner",
                subject="observatory",
                predicate="uses",
                object_="wet-sensor",
                event_id=self.second_id,
                revision=self.second_rev,
            )
        # Re-asserting the superseded old triple succeeds with a fresh claim_id.
        reasserted = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        self.assertNotEqual(reasserted["claim_id"], first["claim_id"])

        # Replacing one active claim onto another active claim's triple fails cleanly.
        with self.assertRaisesRegex(ValueError, "already exists"):
            replace_claim(
                self.db,
                reasserted["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
                subject="observatory",
                predicate="uses",
                object_="wet-sensor",
                event_id=self.second_id,
                revision=self.second_rev,
            )
        # Both active claims remain intact after rollback.
        active_ids = {
            row["claim_id"] for row in list_claims(self.db, project="sky", sources=["planner"])
        }
        self.assertEqual(active_ids, {replaced["claim_id"], reasserted["claim_id"]})

        # Same triple is allowed in another source or another project.
        builder_claim = assert_claim(
            self.db,
            project="sky",
            source="builder",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.builder_id,
            revision=self.builder_rev,
        )
        ocean_claim = assert_claim(
            self.db,
            project="ocean",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.other_id,
            revision=self.other_rev,
        )
        self.assertEqual(
            len(
                list_claims(
                    self.db, project="sky", sources=["planner", "builder"], object_="sensor"
                )
            ),
            2,
        )
        self.assertEqual(
            list_claims(self.db, project="ocean", sources=["planner"])[0]["claim_id"],
            ocean_claim["claim_id"],
        )
        self.assertNotEqual(builder_claim["claim_id"], reasserted["claim_id"])

        # Withdrawing frees the triple for a fresh assertion.
        withdraw_claim(
            self.db,
            reasserted["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
        )
        again = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        self.assertNotEqual(again["claim_id"], reasserted["claim_id"])

    def test_deliberate_reinterpretation_on_same_backing_revision_with_optimistic_check(
        self,
    ) -> None:
        first = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        # No-op replacement (same triple and same citation) is rejected.
        with self.assertRaisesRegex(ValueError, "must change"):
            replace_claim(
                self.db,
                first["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
                subject="observatory",
                predicate="uses",
                object_="sensor",
                event_id=self.first_id,
                revision=self.first_rev,
            )
        # Deliberate reinterpretation on the same backing revision succeeds.
        reinterpreted = replace_claim(
            self.db,
            first["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="rain-sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        self.assertNotEqual(reinterpreted["claim_id"], first["claim_id"])
        self.assertEqual(reinterpreted["replaces"], first["claim_id"])
        self.assertEqual(reinterpreted["object"], "rain-sensor")
        self.assertEqual(reinterpreted["revision"], self.first_rev)

        # A second concurrent writer holding the old claim_id + revision is rejected.
        with self.assertRaisesRegex(ValueError, "stale"):
            replace_claim(
                self.db,
                first["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
                subject="observatory",
                predicate="uses",
                object_="fog-sensor",
                event_id=self.first_id,
                revision=self.first_rev,
            )
        # A stale withdrawal against the superseded claim_id is also rejected.
        with self.assertRaisesRegex(ValueError, "stale"):
            withdraw_claim(
                self.db,
                first["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
            )

        # Chained reinterpretation against the active claim_id succeeds.
        third = replace_claim(
            self.db,
            reinterpreted["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="optical-rain-sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        trail = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=third["claim_id"]
        )
        self.assertEqual(
            [(item["action"], item["object"]) for item in trail],
            [
                ("assert", "sensor"),
                ("replace", "rain-sensor"),
                ("replace", "optical-rain-sensor"),
            ],
        )

    def test_stale_evidence_suppression_and_regrounding_same_triple(self) -> None:
        claim = assert_claim(
            self.db,
            project="sky",
            source="planner",
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=self.first_rev,
        )
        revised_record = record("decision", "The observatory uses the calibrated rain sensor.")
        with Store(self.db) as store:
            revised = store.revise(self.first_id, self.first_rev, revised_record)

        # Stale evidence automatically hides the claim from current reads.
        self.assertEqual(list_claims(self.db, project="sky", sources=["planner"]), [])
        self.assertEqual(
            neighbors(self.db, project="sky", sources=["planner"], subject="sensor"), []
        )
        # Scoped history still exposes the trail while marking evidence_current=False.
        stale_trail = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=claim["claim_id"]
        )
        self.assertEqual(len(stale_trail), 1)
        self.assertFalse(stale_trail[0]["evidence_current"])
        self.assertEqual(stale_trail[0]["claim_status"], "active")

        # Reinterpreting onto the now-stale revision is refused.
        with self.assertRaisesRegex(ValueError, "stale"):
            replace_claim(
                self.db,
                claim["claim_id"],
                project="sky",
                source="planner",
                expected_revision=self.first_rev,
                subject="observatory",
                predicate="uses",
                object_="rain-sensor",
                event_id=self.first_id,
                revision=self.first_rev,
            )

        # Re-grounding the same triple onto the current revision succeeds.
        regrounded = replace_claim(
            self.db,
            claim["claim_id"],
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="sensor",
            event_id=self.first_id,
            revision=revised["revision"],
        )
        current = list_claims(self.db, project="sky", sources=["planner"])
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["claim_id"], regrounded["claim_id"])
        trail = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=regrounded["claim_id"]
        )
        self.assertEqual(
            [(item["action"], item["evidence_current"], item["claim_status"]) for item in trail],
            [("assert", False, "replaced"), ("replace", True, "active")],
        )

    def test_additive_migration_from_v03_database(self) -> None:
        active_old_id = legacy_claim_id("sky", "planner", "observatory", "uses", "sensor")
        withdrawn_old_id = legacy_claim_id("sky", "planner", "observatory", "uses", "heater")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(V03_CLAIMS_SCHEMA)
            conn.execute(
                """INSERT INTO claims
                   (claim_id, project, subject, predicate, object,
                    source, event_id, revision, withdrawn)
                   VALUES (?, 'sky', 'observatory', 'uses', 'sensor', 'planner', ?, ?, 0)""",
                (active_old_id, self.first_id, self.first_rev),
            )
            conn.execute(
                """INSERT INTO claims
                   (claim_id, project, subject, predicate, object,
                    source, event_id, revision, withdrawn)
                   VALUES (?, 'sky', 'observatory', 'uses', 'heater', 'planner', ?, ?, 1)""",
                (withdrawn_old_id, self.second_id, self.second_rev),
            )

        # Read-only readers work before any migration writes occur.
        listed = list_claims(self.db, project="sky", sources=["planner"])
        self.assertEqual([row["claim_id"] for row in listed], [active_old_id])
        pre_history = claim_history(self.db, project="sky", sources=["planner"])
        self.assertEqual(
            [(row["action"], row["claim_id"], row["claim_status"]) for row in pre_history],
            [
                ("assert", active_old_id, "active"),
                ("assert", withdrawn_old_id, "withdrawn"),
                ("withdraw", withdrawn_old_id, "withdrawn"),
            ],
        )
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claim_history'"
                ).fetchone()
            )

        # First write migrates additively without breaking Store pragmas.
        replaced = replace_claim(
            self.db,
            active_old_id,
            project="sky",
            source="planner",
            expected_revision=self.first_rev,
            subject="observatory",
            predicate="uses",
            object_="wet-sensor",
            event_id=self.second_id,
            revision=self.second_rev,
        )
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.db.execute("PRAGMA application_id").fetchone()[0], 1129601107)
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(
                [tuple(row) for row in store.db.execute("PRAGMA integrity_check").fetchall()],
                [("ok",)],
            )
            self.assertEqual(store.db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertIsNotNone(
                store.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='claims_active_triple'"
                ).fetchone()
            )
        post_history = claim_history(
            self.db, project="sky", sources=["planner"], claim_id=active_old_id
        )
        self.assertEqual(
            [(row["action"], row["claim_id"], row["previous_claim_id"]) for row in post_history],
            [
                ("assert", active_old_id, None),
                ("replace", replaced["claim_id"], active_old_id),
            ],
        )

    def test_v03_database_with_legacy_duplicate_active_triples_can_recover(self) -> None:
        dup_a = legacy_claim_id("sky", "planner", "observatory", "uses", "sensor")
        dup_b = legacy_claim_id("sky", "planner", "observatory", "uses", "wet-sensor")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(V03_CLAIMS_SCHEMA)
            # Simulate v0.3 bug where dup_a was mutated to wet-sensor while dup_b also exists.
            conn.execute(
                """INSERT INTO claims
                   (claim_id, project, subject, predicate, object,
                    source, event_id, revision, withdrawn)
                   VALUES (?, 'sky', 'observatory', 'uses', 'wet-sensor', 'planner', ?, ?, 0)""",
                (dup_a, self.second_id, self.second_rev),
            )
            conn.execute(
                """INSERT INTO claims
                   (claim_id, project, subject, predicate, object,
                    source, event_id, revision, withdrawn)
                   VALUES (?, 'sky', 'observatory', 'uses', 'wet-sensor', 'planner', ?, ?, 0)""",
                (dup_b, self.second_id, self.second_rev),
            )

        # Adding yet another duplicate is blocked even before cleanup.
        with self.assertRaisesRegex(ValueError, "already exists"):
            assert_claim(
                self.db,
                project="sky",
                source="planner",
                subject="observatory",
                predicate="uses",
                object_="wet-sensor",
                event_id=self.second_id,
                revision=self.second_rev,
            )

        # Withdrawing one duplicate succeeds and installs the unique active triple index.
        withdraw_claim(
            self.db,
            dup_a,
            project="sky",
            source="planner",
            expected_revision=self.second_rev,
        )
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='claims_active_triple'"
                ).fetchone()
            )
        remaining = list_claims(self.db, project="sky", sources=["planner"])
        self.assertEqual([row["claim_id"] for row in remaining], [dup_b])

    def test_cli_workflow_including_scoped_history(self) -> None:
        code, out, err = self._run_cli(
            "assert",
            "--project",
            "sky",
            "--source",
            "planner",
            "--event-id",
            self.first_id,
            "--revision",
            self.first_rev,
            "observatory",
            "uses",
            "sensor",
        )
        self.assertEqual(code, 0, err)
        asserted = json.loads(out)

        code, out, err = self._run_cli(
            "replace",
            asserted["claim_id"],
            "--project",
            "sky",
            "--source",
            "planner",
            "--expected-revision",
            self.first_rev,
            "--event-id",
            self.first_id,
            "--revision",
            self.first_rev,
            "observatory",
            "uses",
            "rain-sensor",
        )
        self.assertEqual(code, 0, err)
        reinterpreted = json.loads(out)
        self.assertEqual(reinterpreted["replaces"], asserted["claim_id"])

        code, out, err = self._run_cli(
            "history",
            "--project",
            "sky",
            "--source",
            "planner",
            "--claim-id",
            reinterpreted["claim_id"],
        )
        self.assertEqual(code, 0, err)
        history_rows = json.loads(out)
        self.assertEqual(
            [(row["action"], row["object"]) for row in history_rows],
            [("assert", "sensor"), ("replace", "rain-sensor")],
        )

        # Cross-source history returns empty list.
        code, out, err = self._run_cli(
            "history",
            "--project",
            "sky",
            "--source",
            "builder",
            "--claim-id",
            reinterpreted["claim_id"],
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [])

        code, out, err = self._run_cli(
            "withdraw",
            reinterpreted["claim_id"],
            "--project",
            "sky",
            "--source",
            "planner",
            "--expected-revision",
            self.first_rev,
        )
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["withdrawn"])


if __name__ == "__main__":
    unittest.main()
