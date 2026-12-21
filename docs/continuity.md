# Continuity handoff version 2

`cortex.continuity.handoff` creates a compact continuation packet from the
current, scoped Cortex evidence.

```python
from cortex.store import Store
from cortex.continuity import handoff

with Store(database, readonly=True) as store:
    packet = handoff(store, "sky", ["planner", "builder"], "rain sensor dome", 2400)
```

The packet contains `hits`, `omitted`, `ranking`, `trust`, `coverage`, and
`support`. Every hit keeps the canonical citation fields from Store search.
The byte budget is measured on the complete UTF-8 JSON packet, so a large quote
is omitted as a whole instead of being truncated.

The first focused hit determines a source and thread. The handoff then adds
only immediate current neighbors from that same source and thread. It never
mixes an adjacent message from another source or thread. Stable token overlap,
the existing lexical or semantic ranking label, update and correction signals,
and ISO dates make the ordering reproducible. A signal is only a ranking cue.
It does not prove that a decision was correct or that a person authored it.

`support` reports whether a focused thread was found, how many immediate
neighbors were added, how many candidate messages contained update or correction
terms, and whether a personal-attribution query requires caution. Personal
queries receive `attribution: "caution"` because a session or source identity
does not establish authorship. `coverage` comes from the scoped Store status
and remains an observed-records view with unknown completeness.

The handoff reads current non-withdrawn heads through Store search and exact
SQLite neighbors. It does not read transcripts, paths, hidden reasoning, or
tool output. It cannot prove that an upstream client delivered every turn,
that a source is complete, or that a decision remains valid outside the cited
messages. Use exact `event_id` and `revision` values from a returned hit for a
separate evidence read when the full text is required.
