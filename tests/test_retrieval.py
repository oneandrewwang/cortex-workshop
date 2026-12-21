"""Exercise limits and the optional ranker without downloading a model."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex.hybrid import fuse
from cortex.records import encode, identify, read_batch
from cortex.store import Store


class Retrieval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "db"
        with (Path(__file__).parents[1] / "examples/sky.jsonl").open("rb") as source:
            self.records = read_batch(source)
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.store.ingest(self.records)
        self.sources = ["planner", "builder"]

    def test_exact_budget_boundaries_and_oversize_first_hit(self):
        matches = self.store.search("sky", self.sources, "dome", 50)
        first = matches["hits"][0]
        # Force the first hit to be too large. The budget can still hold others.
        from cortex.retrieval import pack

        first["text"] = "☁" * 3000
        result = pack(matches, 1200)
        self.assertTrue(result["hits"])
        self.assertNotIn(first, result["hits"])
        self.assertEqual(result["omitted"] + len(result["hits"]), len(matches["hits"]))
        size = len(encode(result)) + 1
        self.assertEqual(pack(matches, size), result)
        self.assertLess(len(encode(pack(matches, size - 1))), size - 1)

    def test_query_input_is_plain_text(self):
        for q in ['"dome"*', "dome AND (", "text:dome", "NEAR(dome)", "dome + "]:
            self.assertTrue(self.store.search("sky", self.sources, q)["hits"])
        for q in ["*", "", "z" * 513, " ".join(str(i) for i in range(97))]:
            with self.assertRaises(ValueError):
                self.store.search("sky", self.sources, q)

    def test_result_count_is_scoped_even_above_candidate_cap(self):
        self.store.ingest(
            [{**self.records[0], "key": str(i), "text": "unicorn"} for i in range(55)]
        )
        result = self.store.context("sky", ["planner"], "unicorn", budget=32_000)
        self.assertEqual(len(result["hits"]), 50)
        self.assertEqual(result["omitted"], 5)
        self.assertEqual(self.store.search("sky", ["builder"], "unicorn")["omitted"], 0)

    def test_broken_model_degrades_to_lexical(self):
        (self.folder / "model.safetensors").write_bytes(b"invalid")
        baseline = self.store.search("sky", self.sources, "dome")
        with Store(self.path, readonly=True, model_dir=self.folder) as reader:
            result = reader.search("sky", self.sources, "dome")
        self.assertIn("unavailable", result["ranking"])
        self.assertEqual(result["hits"], baseline["hits"])

    @patch("cortex.hybrid.nearest")
    def test_local_fusion_limits_passages_after_ranking(self, nearest):
        # A local embedding sees the entire document. The caller gets only
        # the relevant excerpt, with enough information to ask for more.
        text = "星 " * 12000 + "constellation"
        record = {**self.records[0], "text": text, "key": "long-note"}
        self.store.ingest([record])
        event, revision = identify(record)
        nearest.return_value = [event]
        with Store(self.path, readonly=True, model_dir=self.folder) as reader:
            result = reader.search("sky", self.sources, "constellation")
            self.assertEqual(result["ranking"], "fts5+local-rrf")
            hit = result["hits"][0]
            self.assertEqual(hit["revision"], revision)
            self.assertEqual(len(hit["text"]), 1200)
            self.assertEqual(hit["text_total"], len(text))
            self.assertEqual(text[hit["text_offset"] :], hit["text"])
            self.assertTrue(hit["text"].endswith("constellation"))

    def test_rank_agreement_and_stable_ties(self):
        self.assertEqual(fuse(["a", "b"], ["c", "b"]), ["b", "a", "c"])

    @patch("cortex.hybrid.nearest")
    def test_embeddings_only_see_current_in_scope_records(self, nearest):
        old = self.records[0]
        self.store.revise(*identify(old), {**old, "text": "Updated visible question"})
        self.store.withdraw(*identify(self.records[1]))
        self.store.ingest([{**old, "project": "garden"}])
        nearest.return_value = [identify(old)[0]]
        with Store(self.path, readonly=True, model_dir=self.folder) as reader:
            result = reader.search("sky", ["planner"], "paraphrase")
        supplied = nearest.call_args.args[2]
        self.assertEqual({(r["project"], r["source"]) for r in supplied}, {("sky", "planner")})
        self.assertNotIn(old["text"], [r["text"] for r in supplied])
        self.assertNotIn(self.records[1]["text"], [r["text"] for r in supplied])
        self.assertEqual(result["hits"][0]["text"], "Updated visible question")

    @patch("cortex.hybrid.MAX_CANDIDATES", 3)
    @patch("cortex.hybrid.nearest")
    def test_skip_vector_scan_instead_of_silently_sampling(self, nearest):
        with Store(self.path, readonly=True, model_dir=self.folder) as reader:
            result = reader.search("sky", self.sources, "dome", limit=5)
        nearest.assert_not_called()
        self.assertIn("exceeds", result["ranking"])
        self.assertEqual(len(result["hits"]), 5)
        self.assertEqual(result["omitted"], 2)

    def test_frozen_lexical_cases(self):
        path = Path(__file__).parents[1] / "examples/queries.json"
        for case in json.loads(path.read_text(encoding="utf-8")):
            # Paraphrase probes intentionally expose gaps in word matching.
            if case["query"] in ("reboot", "shut during precipitation"):
                continue
            with self.subTest(query=case["query"]):
                hits = self.store.search("sky", self.sources, case["query"], 3)["hits"]
                keys = {h["key"] for h in hits}
                if case["expect"]:
                    self.assertLessEqual(set(case["expect"]), keys)
                else:
                    self.assertFalse(keys)
