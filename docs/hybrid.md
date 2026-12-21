# When “reboot” should find “restart”

I start with lexical search because I can see why a word matched. Then I look for a question it misses. In this lab the builder wrote “restart” while the next agent asks about a “reboot”.

## Measure the gap

Run this from the root with plain Python. Inspect [the cases](../examples/queries.json) before looking at the result.

```sh
python -m examples.evaluate
```

A positive query passes when the first three hits include **every** required key. A negative query passes only if there are no hits. The [evaluator](../examples/evaluate.py) reads every citation back and checks each field. Incorrect retrieval and incorrect citation are different problems.

## Add an optional local model

The next commands download two public files from a pinned revision of [Potion Base 2M](https://huggingface.co/minishlab/potion-base-2M/tree/389b9f64be5aa4ae7a6bc6fe95ef20ce485ae5da) into a fresh directory. The workshop doesn't include model weights. The [loader](../cortex/hybrid.py) verifies both SHA-256 hashes before decoding the bytes. Runtime queries stay on this machine until you give results to a client.

```sh
uv sync --locked --all-extras --python 3.12
MODEL="$(mktemp -d)"
BASE="https://huggingface.co/minishlab/potion-base-2M/resolve/389b9f64be5aa4ae7a6bc6fe95ef20ce485ae5da"
for file in model.safetensors tokenizer.json; do
  curl -qfsSL --proto '=https' --max-filesize 8000000 "$BASE/$file" -o "$MODEL/$file" || break
done
.venv/bin/python -m examples.evaluate --model-dir "$MODEL"
```

For a persistent setup, choose a private directory outside Git. Pass its absolute path before `search`, `context` or `serve`. The example below uses the database from the [quick start](../README.md#your-first-handoff).

```sh
.venv/bin/python -m cortex --db "$HOME/cortex-data/sky.db" --model-dir "$MODEL" \
  context reboot --project sky --source planner --source builder
```

Check `ranking`. The combined path reports `fts5+local-rrf`. A missing dependency, hash mismatch or missing file yields labeled lexical results. The evaluator fails if the requested model didn't run.

## Compare the results

With these eight messages, the pinned model and a three-hit cutoff, I measured the following.

| Mode | Cases passed | Citations checked | What went wrong |
| --- | ---: | ---: | --- |
| SQLite FTS5 | 6/8 | 10 | Missed “reboot” and “shut during precipitation” |
| FTS5 and Potion | 7/8 | 16 | Suggested the poster for “rejected visualization” |
| FTS5 and multilingual E5 | 6/8 | 16 | Missed the requested citation for “reboot” and returned unrelated results for “rejected visualization” |

Use the [E5 model directory](full-stack.md) with the same `examples.evaluate --model-dir` command to reproduce the last row. These are on-demand local scans with no Qdrant server. The separate [service lab](qdrant.md) tests chunking, recovery, filtering and a negative query against Qdrant.

A valid citation can support an irrelevant result. Keep a negative case in your own tests. These eight synthetic questions illustrate the trade-off. They cannot predict accuracy on a different corpus.

## Trace one ranking

1. Take one SQLite snapshot. Select only current events for the configured project and sources.
2. Rank word matches with FTS5. Use [Model2Vec](https://github.com/MinishLab/model2vec) to encode the same scope and the query locally. Normalized vectors let us use a dot product for cosine similarity.
3. Apply a cosine floor of 0.25 for Potion or 0.80 for multilingual E5. These are workshop defaults. Calibrate each encoder with both relevant and unrelated questions before relying on it. Rank them by similarity. Add `1 / (60 + position)` for each list an event appears in, starting at position one. A hit near the top of both lists gets two votes.
4. Return the original rows in score order. Pack the brief once. No separate index can return stale text because we recompute from this snapshot.

Without Qdrant, scopes up to 500 current messages and 4 MiB of text are encoded on demand. Larger scopes use the [persistent projection](projection.md). During indexing, word search sees new messages immediately and semantic ranking uses verified current vectors. Check `projection.pending_backlog`. No usable vectors means labeled lexical fallback. The persisted path fuses up to 500 lexical candidates and 50 semantic candidates, then packs the brief. Omission counts include lexical matches and the admitted dense shortlist. They cannot count every possible semantic neighbor.

## What other projects taught me

I built the lexical path first, then checked these projects for ideas. The workshop implements its own small examples.

- [QMD](https://github.com/tobi/qmd#fusion-strategy) suggested a useful experiment with reciprocal rank fusion. I kept the lexical baseline so a learner can see what the second ranking changes.
- [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) separates per-thread state from knowledge shared across threads. The two-client exercise uses separate processes and only shares the reviewed records.
- [Mem0](https://docs.mem0.ai/core-concepts/how-it-works) emphasizes retrieval filters. I added a negative test that attempts to widen a client's source scope.
- [Graphiti](https://github.com/getzep/graphiti) tracks changing facts and provenance. Here, a learner can inspect a superseded citation and see why it no longer belongs in a current result. This exercise leaves conflict resolution to the operator.
