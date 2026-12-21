# Add reviewed facts as an optional layer

Search returns evidence. A claim records a small fact that I reviewed against
one exact piece of that evidence. This lesson adds separate `claims` and
`claim_history` tables to the same SQLite file. It does not change capture,
search, MCP, or the core Cortex schema version.

The triple uses plain lowercase slugs.

```text
observatory  uses  sensor
```

Every assertion names `project`, `source`, `event_id`, and `revision`. The
command refuses a missing, stale, withdrawn, or cross-scope citation. Within a
given `(project, source)` scope, only one active claim may hold a given
`(subject, predicate, object)` triple at a time.

Each assertion or replacement gets its own immutable claim row and fresh
`claim_id`. Prior claim facts are never overwritten in place, and every
assertion, replacement, and withdrawal is appended to `claim_history`. The
backing citation remains the authority for the text.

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

Listing is read-only SQL. It joins each active claim to the current Cortex
head, so a claim vanishes when its cited revision is corrected or withdrawn.
Filters are optional.

```sh
python -m cortex.claims --db "$DB" list \
  --project sky --source planner --predicate uses
python -m cortex.claims --db "$DB" neighbors \
  --project sky --source planner sensor
```

`neighbors` returns one hop where the slug is the subject or object. Give every
reader an explicit project and source list. A claim in another project or
source is outside the query even if its text uses the same words.

## Replace, reinterpret, or withdraw safely

Replacement is compare-and-swap against the active `claim_id` and its current
`--expected-revision`. Instead of mutating the old row in place, `replace`
retires the old claim, inserts a new immutable claim row with a fresh
`claim_id`, and appends a replacement link (`previous_claim_id`) to
`claim_history`.

```sh
python -m cortex.claims --db "$DB" replace CLAIM_ID \
  --project sky --source planner --expected-revision OLD_REVISION \
  --event-id NEW_EVENT_ID --revision NEW_REVISION \
  observatory uses wet-sensor
```

You can also deliberately reinterpret a reviewed triple against the same
current backing revision (for example, narrowing `sensor` to `rain-sensor` on
the same `--event-id` and `--revision`). Because replacement retires the old
`claim_id` inside the write transaction, a concurrent review against the prior
`claim_id` fails as stale even when the backing revision did not change. No-op
replacements that change neither the triple nor the backing citation are
rejected, and replacements that would duplicate another active triple in the
same `(project, source)` scope are refused.

```sh
python -m cortex.claims --db "$DB" replace CLAIM_ID \
  --project sky --source planner --expected-revision CURRENT_REVISION \
  --event-id EVENT_ID --revision CURRENT_REVISION \
  observatory uses rain-sensor
```

Withdrawal marks the active claim withdrawn and appends a `withdraw` entry to
`claim_history` without deleting prior review rows. Withdrawing (or replacing)
a claim frees its old triple to be asserted again later if needed.

```sh
python -m cortex.claims --db "$DB" withdraw CLAIM_ID \
  --project sky --source planner --expected-revision CURRENT_REVISION
```

## Inspect the scoped review trail

Use `history` to inspect the append-only assertion, replacement, and withdrawal
trail within an explicit project and source scope. Passing `--claim-id` returns
the full connected replacement lineage for that claim in scope. Each entry
reports `evidence_current` and `claim_status` (`active`, `replaced`, or
`withdrawn`), so stale claims hidden from `list` remain auditable and can be
re-grounded or withdrawn.

```sh
python -m cortex.claims --db "$DB" history \
  --project sky --source planner
python -m cortex.claims --db "$DB" history \
  --project sky --source planner --claim-id CLAIM_ID
```

## Upgrading existing v0.3 databases

The migration is strictly additive and leaves Cortex's `application_id` and
`user_version` unchanged. Existing v0.3 databases remain readable in read-only
mode before any migration write runs (`list`, `neighbors`, and `history` all
work read-only). On the first claim write, the module creates `claim_history`,
backfills baseline history entries for existing rows in `claims`, installs
append-only triggers, and adds the unique active triple index once no legacy
duplicate active triples remain.

This optional layer is intentionally small. It does not infer facts, resolve
conflicts, authorize actions, or make old evidence current again. Keep claim
changes under operator review and back up the SQLite file together with the
Cortex evidence it cites.
