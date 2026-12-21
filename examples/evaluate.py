"""Run with python -m examples.evaluate and optionally --model-dir PATH."""

import argparse
import json
import tempfile
from pathlib import Path

from cortex.records import read_batch
from cortex.store import Store

HERE = Path(__file__).parent
SOURCES = ["planner", "builder"]


def evaluate(store: Store, cases: list[dict]) -> dict:
    """A case passes when all required citations appear in the first three.

    For a negative case we require an empty list. In both cases we also read
    every citation back, even if the result was irrelevant.
    """
    passed = citations = 0
    for case in cases:
        result = store.search("sky", SOURCES, case["query"], limit=3)
        if store.model_dir and result["ranking"] != "fts5+local-rrf":
            raise RuntimeError(result["ranking"])
        hits = result["hits"]
        for hit in hits:
            evidence = store.evidence("sky", SOURCES, hit["event_id"], hit["revision"])
            if evidence != {**hit, "current": True}:
                raise ValueError("citation mismatch")
            citations += 1
        found = [hit["key"] for hit in hits]
        required = set(case["expect"])
        ok = required.issubset(found) if required else not found
        print(f"{'pass' if ok else 'miss'}  {case['query']:<26} {', '.join(found) or '∅'}")
        passed += ok
    return {"passed": passed, "cases": len(cases), "citations_verified": citations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args()
    cases = json.loads((HERE / "queries.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "eval.db"
        with Store(path) as store, (HERE / "sky.jsonl").open("rb") as stream:
            store.ingest(read_batch(stream))
        for model in [None] + ([args.model_dir] if args.model_dir else []):
            print("Hybrid" if model else "Lexical")
            with Store(path, readonly=True, model_dir=model) as store:
                print(evaluate(store, cases))


if __name__ == "__main__":
    main()
