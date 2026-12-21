# Continuity handoff version 2

`cortex.continuity.handoff` creates a compact continuation packet from the
current, scoped Cortex evidence.

```python
from cortex.store import Store
from cortex.continuity import handoff

with Store(database, readonly=True) as store:
    packet = handoff(store, "sky", ["planner", "builder"], "rain sensor dome", 2400)
```

The packet contains exactly six keys: `hits`, `omitted`, `ranking`, `trust`,
`coverage`, and `support`. Every hit keeps the canonical citation fields from
Store search, so `event_id` and `revision` always resolve to the same text
through a separate evidence read. `ranking` keeps the Store ranking label and
appends `+focused-thread-v2`. `support.version` names the packet revision.

## Subject terms and exact codes

Question and handoff words such as "what", "the", "current" or "continue"
name no topic. The handoff searches with the original query and, when they
differ, with the remaining subject terms. It then ranks only messages that
contain at least one subject term. A long, chatty message that matches only
filler words cannot become the focus. A query containing only filler words or decision cues asks the reader to name a topic. If only a semantic match exists and no exact code
was requested, the best semantic candidate is labeled for verification.

Identifiers containing a digit, such as `rc-7`, `v2.1` or `8443`, are exact
codes. A message that contains every code outranks one that does not. Short
counts like "top 10" are ignored. When no message contains every code,
`support.unknowns` says so. The packet never substitutes a near match silently.
`support.exact_codes` lists the codes that were applied.

Ties between equally topical messages prefer a thread that also records a
decision or change, then use the store ranking. When distinct threads tie
on topic and decision cues, `support.ambiguous` flags the tie and the packet
tries to cite an alternative. Check these before relying on the focus.

## Focused thread, late corrections and the recent window

The top-ranked message selects one source and thread. The packet adds the
other topical messages and the immediate current neighbors from that thread.

A short reply can replace a plan without repeating its subject, for example
"Scratch that, go with the spare." The handoff therefore reads up to the
latest 64 current turns after the focus in the same thread. It keeps turns that
contain a strong correction cue (cancel, instead, scratch that, revert,
replace, no longer, switch to, and similar). These appear right after the focus.
`support.late_corrections` counts them.

`support.recent_window` reports `limit`, `scanned` and `saturated`. When more
than 64 turns follow the focus, the window cannot reach it, so `saturated` is
true and `unknowns` says only the latest turns were checked. A correction older
than the window can still be missed.

## Changes in another source or thread

Apart from a tied alternative, another thread is included as a related change when all three conditions hold.

- it shares at least two subject terms with the query, or one if there is only one, or it contains every exact code;
- it is not older than the focus;
- it contains a decision, update or correction cue.

`support.related_changes` counts these messages and `unknowns` states that
which one applies is not established. The handoff does not choose a winner,
merge statements, or mark anything as resolved. Other topical messages from
other threads are left out and counted in `omitted`.

## Coverage, freshness and semantic labels

`coverage.sources` lists every requested source with its `current` count and
its `latest` observed message time, including sources with no records. It
remains an observed-records view with unknown completeness.

When the Store has a Qdrant endpoint, `support.projection_backlog` counts
current revisions in scope that have no local vector receipt for the active
model. It is computed from local SQLite rows only, with no remote call.
`"unknown"` means it could not be counted. A non-zero backlog adds an unknown.

`support.hybrid_used` records whether a search fused keyword and vector
rankings. `support.semantic_agreement` requires that the focused event appeared
in both rankings for the same query. The positions can differ.

`support.attribution` is `"caution"` for personal queries, because a session,
source or role identity does not establish authorship.

## Byte budget and long quotes

The byte budget, from 256 to 32,000, is a hard bound on the complete UTF-8 JSON
packet plus a final newline. Hits are added in priority order: focus, late
corrections, related changes, other topical messages, then neighbors. A hit
that does not fit is skipped and counted in `omitted`, and later hits are still
tried.

The entire handoff reads one SQLite snapshot. For hits over 32,000 characters,
it scores the exact search excerpt. For shorter hits it resolves the current
revision before scoring and includes the whole message when it fits. Otherwise it uses `cortex.retrieval.excerpt` to quote a
continuous range of the same revision, which adds `text_offset`, `text_total`
and `next_offset`. Use those with the exact citation to read the rest.

When the full metadata does not fit, the packet first drops detailed coverage
and support fields. If needed it falls back to a minimal form that keeps
`support.version`. It prefers keeping the focus over keeping metadata.

## Limits

The handoff reads current non-withdrawn heads through Store search and exact
SQLite reads. It does not read transcripts, paths, hidden reasoning, or tool
output. Correction and decision cues are English keyword heuristics and only
affect ranking. They do not prove that a decision was correct, final or made
by a particular person. The handoff cannot prove that an upstream client
delivered every turn, that a source is complete, or that a decision remains
valid outside the cited messages.
