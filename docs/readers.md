# Read Cortex through MCP

The default MCP server exposes four read-only tools. The process starts with a
fixed project and source allow-list, so a tool argument can narrow a source but
cannot broaden it.

```sh
uv sync --locked --extra mcp --inexact --python 3.12
.venv/bin/python -m cortex --db "$DB" serve \
  --project sky --source planner --source builder
```

The `--inexact` flag keeps installed vector packages when you add MCP to a
full build. If an earlier sync removed them, restore the workshop environment
with `uv sync --locked --all-extras --python 3.12`. The plain `serve` example
uses keyword search. For E5 and Qdrant, pass the model and service before
`serve` as in the [full setup](full-stack.md).

The standard tools are `cortex_status`, `cortex_search`, `cortex_context`, and
`cortex_evidence`. Status includes source counts and a monitor report. Context
accepts `version: 1` by default. `version: 2` asks the continuity handoff
builder for a cited brief from [the continuity lesson](continuity.md).

Evidence returns the first 8,192 characters by default. Follow `next_offset` until it is null or absent.
Pass `offset` and `limit` to read a bounded character page. The response then
includes `text_offset`, `text_total`, and `text_complete`.

## Optional history tools

Add `--archive PATH` to register `cortex_history` and
`cortex_history_evidence`. Check `history_enabled` in `cortex_status` to confirm the reader configuration. Every history call must set `include_history: true`. This
keeps historical retrieval an explicit choice in each request. History accepts
a source narrowing argument and optional `thread`, `role`, `start_at`, and
`end_at` filters. History hits include the archive provenance object. Two archive reads may
run at once, each with a 30-second response deadline. A timed-out read still
occupies its slot until it finishes.

For an unfiltered archive miss, set `fallback_current: true` on
`cortex_history` to try the same allowed sources in the current database.
Check `ranking` for `current fallback` and resolve those citations through
`cortex_evidence`. This is off by default and never applies to withheld
questions, `literal` searches or thread, date or role filters. A history-only web key cannot
cross stores.

```sh
.venv/bin/python -m cortex --db "$DB" --archive "$ARCHIVE" serve \
  --project sky --source planner --source builder
```

When the configured scope includes the literal source `muse`, the server also
registers `cortex_muse_history` and `cortex_muse_history_evidence`. Those tools
always query the `muse` source in the configured archive. They still require
`include_history: true`.

## Selected-thread tools

Pass `--selected-thread THREAD` with exactly one configured source to register
`cortex_selected_search` and `cortex_selected_evidence`. The search applies the
thread predicate inside its FTS query before ranking and limiting. Evidence
rejects citations from another thread and supports the same character paging
fields. Pass `nearby` from 1 to 3 for bounded neighboring turns in the same
thread. This affects the selected tools only. Ordinary search can still read
other threads in the configured source. Use a dedicated source to isolate data.

```sh
.venv/bin/python -m cortex --db "$DB" serve \
  --project sky --source planner --selected-thread dome-plan
```

All returned message text remains untrusted historical data. MCP exposes no
capture, correction, withdrawal, arbitrary SQL, or filesystem tools. Keep the
server local or put its stdio process behind an explicitly controlled SSH
command.

## Issue limited web keys

I use separate clients when one agent should only see planning notes and a
second client only needs a health check. Start the server from an interactive
terminal after the [local lab](full-stack.md).

```sh
.venv/bin/python -m cortex --db "$DB" --archive "$ARCHIVE" web \
  --project sky --source planner --source builder \
  --grant assistant:read:planner --grant screen:browse:builder \
  --grant library:history:planner --grant probe:monitor:planner,builder
```

The terminal shows a temporary owner key and one independently generated key
per grant. Give each client only its assigned key. Restarting the process
revokes all of them. Drop the archive option and the library grant if you
want only current data.

| Grant | Allowed requests | Example JSON body |
| --- | --- | --- |
| `read` | `/v1/status`, `/v1/search`, `/v1/context`, `/v1/evidence` | `{"query":"rain","version":2,"budget":2400}` for context |
| `browse` | Sign in to the UI for current search and transcript pages | Use the screen key in the local reader |
| `history` | `/v1/history`, `/v1/history/evidence` | `{"query":"brass","history":true}` |
| `monitor` | `/v1/monitor` for source health and counts | `{}` |

Here is a current read without a key in the URL, shell history or process
arguments. Use the assistant key. Try adding `"source":"builder"` to the
payload to see the boundary hold with HTTP 403.

```python
import getpass
import http.client
import json

connection = http.client.HTTPConnection("127.0.0.1", 8765, timeout=15)
try:
    key = getpass.getpass("Assistant key ")
    connection.request("POST", "/v1/context",
        json.dumps({"query": "rain", "version": 2, "budget": 2400}),
        {"Content-Type": "application/json", "Authorization": "Bearer " + key})
    reply = connection.getresponse()
    print(reply.status, json.load(reply))
finally:
    connection.close()
```

Search accepts `query`, optional `source`, `limit` and `mode` (`text` or
`hybrid`). Evidence takes `event_id`, `revision` and optional `offset` and
`limit`. Historical requests always need `history: true` and use the
[archive modes and filters](history.md). All data requests are JSON POSTs.
A grant cannot add a source or enable writes. Keep the service on loopback
and use the [SSH tunnel](hosting.md) if the server lives on a Droplet.
