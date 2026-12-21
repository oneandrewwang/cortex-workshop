# Build the memory layer from scratch

I start with the question I want a future agent to answer. “What did we decide?” is only half the job. I also want “Which message says that?” and “Has it changed?” The rest of this build follows from those two checks.

You can follow along in a second empty folder. Create a `cortex` directory with an empty `__init__.py`. Implement one module at a time using the linked source. Run the small Python examples from the repository root, in order. They share one interpreter.

## 1. Give a message a permanent address

Open [records.py](../cortex/records.py). A line in a reviewed export contains exactly seven strings.

| Field | Why it exists | Example |
| --- | --- | --- |
| `project` | Boundary around related work | `sky` |
| `source` | Where this message came from | `planner` |
| `thread` | Conversation within that source | `dome-plan` |
| `key` | Stable message identifier within that thread | `sensor-decision` |
| `role` | Label from the exporter | `user` or `assistant` |
| `at` | Original UTC timestamp, second precision | `2025-04-03T09:02:00Z` |
| `text` | Reviewed visible message | `Use the rain sensor.` |

The first four fields use lowercase letters, digits, underscores and hyphens, start with a letter or digit, and fit in 64 characters. Each message holds at most 4 MiB of UTF-8. Each reviewed record import accepts up to 1,000 lines and 16 MiB. Split larger exports before review. Unknown fields, duplicate JSON keys and conflicting versions within one batch fail validation.

```python
from cortex.records import identify, read_batch

with open("examples/sky.jsonl", "rb") as stream:
    records = read_batch(stream)

original = next(r for r in records if r["key"] == "poster-color")
edit = {**original, "text": "Correction: use an amber border on the star map."}
event, before = identify(original)
same_event, after = identify(edit)
assert same_event == event and before != after
```

I hash the ordered address to get the event ID. I hash all seven fields in canonical JSON to get the revision. A duplicate delivery has the same pair. An edit keeps only the first hash. These fingerprints identify content. Anyone can compute them, so they don't authenticate authors.

## 2. Keep evidence and search results consistent

Find the three tables in [store.py](../cortex/store.py). I give each new version a row in `revisions`. A row in `heads` points at the current version. The searchable `words` table uses that version's integer row ID. Search must join back to a visible head.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from cortex.store import Store

temp = TemporaryDirectory()
db = Path(temp.name) / "lesson.db"
with Store(db) as writer:
    assert writer.ingest(records)["added"] == 8
    assert writer.ingest(records)["duplicates"] == 8
    writer.revise(event, before, edit)
    writer.ingest(records)  # An old export arrives late.
```

A writer starts a transaction before checking the expected revision. It removes the old search entry, appends the correction, moves the pointer and indexes the new text. One failure rolls the transaction back. If another editor already moved the pointer, start again from fresh evidence.

```python
with Store(db, readonly=True) as reader:
    assert not reader.evidence("sky", ["planner"], event, before)["current"]
    assert reader.evidence("sky", ["planner"], event, after)["current"]
    assert not reader.search("sky", ["planner"], "violet")["hits"]
    assert reader.search("sky", ["planner"], "amber")["hits"][0]["revision"] == after
```

Use a **new key** for a new event, such as a test completing tomorrow. Use **revise** to fix a misrecorded message. Two conflicting messages under different keys stay visible. The reader must flag that disagreement.

## 3. Rank first, then spend the prompt budget

Read [retrieval.py](../cortex/retrieval.py) beside `Store.search`. I turn a short question into quoted Unicode words joined with OR. SQL parameters carry the values. [SQLite FTS5](https://www.sqlite.org/fts5.html#sorting_by_auxiliary_function_results) ranks the matches. Lower rank values come first. Newer source time and event ID resolve ties.

The scope check runs before the result limit. A count over the matching rows tells us how much we left out. Context starts with up to 50 candidates, keeps whole short messages and tries shorter exact quotes before skipping a hit. For longer passages, use the citation and Unicode character offsets to page through evidence.

```python
from cortex.records import encode

with Store(db, readonly=True) as reader:
    for budget in [256, 1200, 2400]:
        brief = reader.context("sky", ["planner", "builder"], "dome rain sensor", budget)
        assert len(encode(brief)) + 1 <= budget
        print(budget, [h["key"] for h in brief["hits"]], brief["omitted"])
```

The budget covers compact UTF-8 JSON and the CLI newline. Pretty printing, MCP framing and model tokenization have their own costs. Omitted means matched but excluded by the candidate limit or budget. It cannot count messages that were never imported.

## 4. Practice a withdrawal

```python
with Store(db) as writer:
    writer.withdraw(event, after)
    writer.ingest(records)
    assert writer.search("sky", ["planner"], "amber")["hits"] == []
    assert writer.status("sky", ["planner"])["sources"][0]["current"] == 4

temp.cleanup()
```

A withdrawn head hides all its versions from these readers. The retained row stops a stale replay from restoring it. The database and any backups still contain plaintext. See [operational limits](../SECURITY.md) before using this with real conversations.

## 5. Expose the smallest useful interface

[The CLI](../cortex/__main__.py) owns import, revise, withdraw and backup. [The MCP adapter](../cortex/mcp_server.py) starts with four read operations and offers [optional archive and selected-thread tools](readers.md). Start a new subprocess for each client. Pin its project and sources before the first tool call. Then follow [the agent exercise](agents.md) and compare [two search strategies](hybrid.md).

**Exercise** — Add a thread filter. Pass two conversations with the same source, key and words through a test. Verify that the eligible thread still fills the requested limit even if ten stronger hits belong to the other thread. This catches a common mistake where a program filters after ranking and limiting.
