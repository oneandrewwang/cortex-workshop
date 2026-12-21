# Add reviewed facts as an optional layer

Search returns evidence. A claim records a small fact that I reviewed against
one exact piece of that evidence. This lesson adds a separate `claims` table to
the same SQLite file. It does not change capture, search, or MCP.

The triple uses plain lowercase slugs.

```text
observatory  uses  sensor
```

Every assertion also names `project`, `source`, `event_id`, and `revision`. The
command refuses a missing, stale, withdrawn, or cross-scope citation. A claim
ID is a stable hash of the project, source, and initial triple. It stays stable across replacements. The backing citation
remains the authority for the text.

## Assert a fact

First import the fictional fixture and copy one exact citation from a search or
context response.

```sh
DB="$(mktemp -d)/sky.db"
python -m cortex --db "$DB" ingest examples/sky.jsonl
python -m cortex --db "$DB" search 'dome rain sensor' \
  --project sky --source planner --limit 5
```

Use the `event_id` and `revision` from a hit. The command prints the new
`claim_id`.

```sh
python -m cortex.claims --db "$DB" assert \
  --project sky --source planner \
  --event-id EVENT_ID --revision REVISION \
  observatory uses sensor
```

This is a manual review action. A future agent cannot promote a quote into a
fact through the read-only MCP adapter.

## Read a scoped graph

Listing is read-only SQL. It joins each claim to the current Cortex head, so a
claim vanishes when its cited revision is corrected or withdrawn. Filters are
optional.

```sh
python -m cortex.claims --db "$DB" list \
  --project sky --source planner --predicate uses
python -m cortex.claims --db "$DB" neighbors \
  --project sky --source planner sensor
```

`neighbors` returns one hop where the slug is the subject or object. Give every
reader an explicit project and source list. A claim in another project or
source is outside the query even if its text uses the same words.

## Replace or withdraw safely

Replacement is compare-and-swap. Supply the current revision that you read,
then cite a new current Cortex event and revision.

```sh
python -m cortex.claims --db "$DB" replace CLAIM_ID \
  --project sky --source planner --expected-revision OLD_REVISION \
  --event-id NEW_EVENT_ID --revision NEW_REVISION \
  observatory uses wet-sensor
```

If another review changed the claim first, the old expected revision is stale
and the command fails. Read the claim again before trying. Withdrawal keeps the
review row for audit but removes it from current graph reads.

```sh
python -m cortex.claims --db "$DB" withdraw CLAIM_ID \
  --project sky --source planner --expected-revision CURRENT_REVISION
```

This optional layer is intentionally small. It does not infer facts, resolve
conflicts, authorize actions, or make old evidence current again. Keep claim
changes under operator review and back up the SQLite file together with the
Cortex evidence it cites.
