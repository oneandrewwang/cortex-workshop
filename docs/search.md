# Follow a result back to a conversation

Start with the [quick start](../README.md#your-first-handoff) database. Run this in an interactive terminal. The web reader works without extra packages.

```sh
python -m cortex --db "$DB" web --project sky --source planner --source builder
```

1. Visit [127.0.0.1 on port 8765](http://127.0.0.1:8765/). Enter the temporary key. Use `--port 8766` after `web` if the port is taken. Keep the terminal private.
2. Press Cmd+K or Ctrl+K. Search for `camera`. Narrow to the planner. Which result is a proposal and which one rejects it?
3. Open the decision to see surrounding messages. Earlier and Later move through 24-message pages. Copy the citation if you need the event and exact revision elsewhere. The clipboard now contains identifiers.
4. Check **System health**. A record count says how much is in this scope. Check a fresh message from the actual agent before trusting ongoing capture.
5. Lock to clear the tab. Stop the server with Ctrl+C to invalidate the key for every tab. Anyone with the key and local access can read the whole configured scope until then.

Add `--archive "$ARCHIVE"` before `web` to offer an explicit archive switch. With History on, a new search uses only that archive. Add `--model-dir "$MODEL" --qdrant "$Q"` for hybrid ranking. [Build all three together](full-stack.md).

## Trace a click in the code

[The browser client](../cortex/web/app.js) posts JSON to [the reader](../cortex/search_server.py). Inputs and quotes are data. All transcript text enters the page as text nodes. The server permits five static paths, authenticates every data request and responds with no-store headers. The temporary key stays in page memory. Protect terminal scrollback and avoid saving the key in a browser password manager.

A click sends the citation. SQLite checks the active revision, project and allowed sources in the same snapshot as the page read. The row supplies the thread and source. The client cannot choose an arbitrary thread by name. If a record has changed or been withdrawn the reader asks for a fresh search. An exact superseded revision remains available through the scoped evidence tool until withdrawal.

Try the [correction exercise](build.md) with a result open. Select it again and inspect what happens. For a reproducible test, run `python -m unittest discover -s tests -p test_search_server.py`. The tests make real local HTTP requests with fictional data.
