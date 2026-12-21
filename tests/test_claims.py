"""Synthetic tests for the optional reviewed claims lesson."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cortex.claims import assert_claim, list_claims, neighbors, replace_claim, withdraw_claim
from cortex.records import identify
from cortex.store import Store


def record(key: str, text: str, source: str = "planner") -> dict[str, str]:
    return {
        "project": "sky",
        "source": source,
        "thread": "dome",
        "key": key,
        "role": "assistant",
        "at": "2025-01-01T00:00:00Z",
        "text": text,
    }


class ClaimsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-claims-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        self.first = record("decision", "The observatory uses the rain sensor.")
        self.second = record("update", "The observatory uses the wet sensor.")
        with Store(self.db) as store:
            store.ingest([self.first, self.second])
        self.first_id, self.first_rev = identify(self.first)
        self.second_id, self.second_rev = identify(self.second)

    def tearDown(self) -> None:
        self.tmp.cleanup()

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


if __name__ == "__main__":
    unittest.main()
