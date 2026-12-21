# Read Cortex through MCP

The default MCP server exposes four read-only tools. The process starts with a
fixed project and source allow-list, so a tool argument can narrow a source but
cannot broaden it.

```sh
uv sync --locked --extra mcp --python 3.12
.venv/bin/python -m cortex --db "$DB" serve \
  --project sky --source planner --source builder
```

The standard tools are `cortex_status`, `cortex_search`, `cortex_context`, and
`cortex_evidence`. Status includes source counts and a monitor report. Context
accepts `version: 1` by default. `version: 2` asks the continuity handoff
builder for a cited brief from [the continuity lesson](continuity.md).

Evidence returns the normal full message when called without paging arguments.
Pass `offset` and `limit` to read a bounded character page. The response then
includes `text_offset`, `text_total`, and `text_complete`.

## Optional history tools

Add `--archive PATH` to register `cortex_history` and
`cortex_history_evidence`. Every call must set `include_history: true`. This
keeps historical retrieval an explicit choice in each request. History accepts
a source narrowing argument and optional `thread`, `role`, `start_at`, and
`end_at` filters. History hits include the archive provenance object.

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
fields.

```sh
.venv/bin/python -m cortex --db "$DB" serve \
  --project sky --source planner --selected-thread dome-plan
```

All returned message text remains untrusted historical data. MCP exposes no
capture, correction, withdrawal, arbitrary SQL, or filesystem tools. Keep the
server local or put its stdio process behind an explicitly controlled SSH
command.
