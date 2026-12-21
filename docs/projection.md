# Persistent local vectors

The basic search path uses SQLite FTS5. That is a good first step because the
database is inspectable and the lexical index is built as messages arrive. A
larger project can add the optional projection in `cortex/projection.py`.
It stores normalized vectors in the same SQLite file, using the pinned local
Potion model already described in `docs/hybrid.md`. This path runs without a vector service or network download. For a service-backed index see [Qdrant](qdrant.md).

First [prepare the model](hybrid.md) and set `DB` to your existing database. Then build a bounded batch from the repository root.

```sh
.venv/bin/python -m cortex --db "$DB" --model-dir "$MODEL" \
  project --project sky --source planner --source builder --batch 128
```

Run that command until `remaining` reaches zero. Each call reports `indexed`,
`current`, `missing`, and `remaining`. `batch` limits the work in one call, so
a scheduled job can keep memory and write latency predictable. The projection
has no fixed 500-event scan ceiling. The SQLite file still grows with the
number of indexed messages, and dense ranking streams every scoped vector per query. Only the best 50 candidates need their text loaded. Above 500 current rows, look for `fts5+projected-rrf`. Scopes above 4 MiB of text also use the projection. Smaller scopes use the on-demand model. A build processes at most 4 MiB of input text per batch. [Run a worker](operations.md#index-as-records-arrive) for ongoing capture. For very large collections, shard projects or move to
a dedicated vector service after measuring this local design.

The projection is an optimization. Every dense read joins `heads` and
`revisions` and uses only indexed, current heads in scope. While a backlog
exists, the unindexed messages can still match by keyword. Check
`projection.lagging` and `projection.pending_backlog`. A correction changes the revision, and a withdrawal marks
the head hidden. Either event makes the old vector unusable immediately. A
projection writer encodes outside its write transaction, then inserts only if
the candidate is still the current non-withdrawn head. A concurrent correction
or withdrawal is skipped and appears in `missing` on the next call.

The model manifest is hashed into the projection key. Vectors from another
model cannot silently mix with this one. Encoded rows must be finite, nonzero,
and unit length. A malformed vector makes dense ranking unavailable so the
caller can use lexical fallback.

The canonical SQLite revisions and content remain the source of truth. Back up
the database before a long projection run. If the vector table needs to be
rebuilt, remove only the projection table from a disposable copy and run the
bounded command again. Keep the canonical rows and their citations intact.
