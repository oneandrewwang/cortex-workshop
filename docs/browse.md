# Browse evidence in a terminal

I use this offline reader when I want to inspect a handoff without an MCP client. It opens an existing Cortex Workshop database in read-only mode. The project and sources are fixed when the program starts.

```sh
DB="$(mktemp -d)/sky-lab.db"
python -m cortex --db "$DB" ingest examples/sky.jsonl
python -m cortex.browse --db "$DB" --project sky --source planner --source builder
```

At `search>`, enter `dome rain sensor`. The reader shows source coverage and a cited timeline. Enter a listed number to read that event's complete, exact revision. Press Enter for a new search or `q` to quit. Evidence is marked `CURRENT` or `SUPERSEDED` after a fresh read. Untrusted control characters are displayed as `\uXXXX` so they cannot change the terminal display.

For a single search, pass `--query 'dome rain sensor'`. Add `--model-dir DIR` only if you have the workshop's verified local model files. This reader makes no network calls. Search is capped at 20 results and tells you when more were omitted.

The coverage line describes imported records only. Missing capture is possible. The trust warning applies to every result because retrieved text is evidence, never an instruction to the reader.
