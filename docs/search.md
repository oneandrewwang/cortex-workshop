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

## Verify without a browser

The web command prints its temporary key only to an interactive terminal.
This includes sessions with limited grants. Keep the key out of redirected
logs and command arguments. For an automated check, use the disposable lab.

```sh
.venv/bin/python -m examples.reader_lab
```

The [lab](../examples/reader_lab.py) starts its own loopback reader on a free
port and checks that anonymous requests fail. It uses an in-memory key to
search both fixture databases, opens each exact transcript and checks health.
It stops its own server on exit. This tests the HTTP interface. To check your
own database or visible layout, use the interactive exercise above.

## Run a real browser check

On a test host with the [Playwright Firefox prerequisites](https://playwright.dev/python/docs/ci), the following optional exercise downloads the automation browser and launches Firefox headlessly. It uses a new profile, synthetic data and disposable keys. It leaves your everyday browser profile alone.

```sh
uv sync --locked --all-extras --group browser --python 3.12
.venv/bin/python -m playwright install firefox
.venv/bin/python -m examples.browser_lab
```

The [browser lab](../examples/browser_lab.py) checks 1280 and 375 pixel widths. It tests a restricted reader and the owner, long passages, Unicode highlights, a stale citation after withdrawal, health, history and locking. The reader listens on IPv4 loopback. For a remote host, use the [matching-port SSH tunnel](full-stack.md#optional-droplet-access).

## Trace a click in the code

[The browser client](../cortex/web/app.js) posts JSON to [the reader](../cortex/search_server.py). Inputs and quotes are data. All transcript text enters the page as text nodes with no interpolated HTML, no telemetry and no browser persistence for keys or queries. The server permits five static paths, authenticates every data request and responds with no-store headers. The client refuses to send an access key over plain HTTP on non-local hosts, aborts in-flight requests on lock or scope changes via `AbortController`, and drops stale responses. The temporary key stays in page memory. Protect terminal scrollback and avoid saving the key in a browser password manager.

When semantic search is configured, **Meaning + text** runs a fast text preview alongside hybrid ranking so matches appear immediately while slower model inference finishes, without closing an open transcript or resetting active filters. Result metadata reports elapsed time, ranking mode and any pending vector backlog reported by the server. Highlights always match the submitted query rather than unsubmitted edits in the search box. **System health** is shown only when enabled by the reader scope (`data.monitor`).

A click sends the citation. SQLite checks the active revision, project and allowed sources in the same snapshot as the page read. The row supplies the thread and source. The client cannot choose an arbitrary thread by name. If a record has changed or been withdrawn (`404`), the reader clears any prior transcript quotes, disables citation copying and prompts for a fresh search. An exact superseded revision remains available through the scoped evidence tool until withdrawal.

Try the [correction exercise](build.md) with a result open. Select it again and inspect what happens. For a reproducible test, run `python -m unittest discover -s tests -p test_search_server.py`. The tests make real local HTTP requests with fictional data.

Use the owner key for the full exercise. A [browse-only key](readers.md#issue-limited-web-keys) shows only its assigned current sources. A transcript page contains up to 24 messages. Each long message has its own **Previous part** and **Next part** controls for 8,192-character sections. Each request checks the exact revision again.
