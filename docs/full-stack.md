# Build the full workshop on one machine

I like to start with an old decision that changed. In this lab we once considered a camera. We later chose a rain sensor. I want my next agent to get the current decision by default, find the original idea when I ask about history and prove each quote came from the right place.

**I recommend a local computer.** Use a trusted single-user Mac or Linux host with a private disk. A [DigitalOcean Droplet](hosting.md#optional-droplet) is an option if you want one always-on host. Run the same steps on it, keep all ports private and use the SSH instructions below. The data, embeddings and backups all belong to whoever controls that host.

## 1. Give the two kinds of memory different files

Start at the checkout root. Use a fresh data directory for the lesson. If that name already exists, choose a new one. Keep this terminal open so the variables carry through. The commands use [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
umask 077
DATA="$HOME/cortex-lab"
mkdir -m 700 "$DATA"
DB="$DATA/current.db"
ARCHIVE="$DATA/history.db"
MODEL="$DATA/e5"
Q=http://127.0.0.1:6333
WEB_PORT=8765
uv sync --locked --all-extras --python 3.12
PY="$PWD/.venv/bin/python"
"$PY" -m cortex --db "$DB" ingest examples/sky.jsonl
"$PY" -m cortex.history --archive "$ARCHIVE" import examples/history.jsonl \
  --project sky --source planner --format records --location prototype-notes
```

Stop on errors. The current database has eight messages across two sources. The archive has two earlier messages. Try looking for the word `brass` in each.

```sh
"$PY" -m cortex --db "$DB" search brass --project sky --source planner
"$PY" -m cortex.history --archive "$ARCHIVE" search brass --project sky --source planner
```

Only the archive should return the prototype. Its citation includes a file fingerprint and a record number. [Trace the import](history.md) before using your own files.

## 2. Try the search UI before adding a model

Use an interactive terminal. If 8765 is busy, set `WEB_PORT=0` for an automatically selected port or choose another free one. Use the printed URL. For scripts or shells without an interactive terminal, run `"$PY" -m examples.reader_lab` to [check the HTTP reader](search.md#verify-without-a-browser) with disposable data, then continue to step 3.

```sh
"$PY" -m cortex --db "$DB" --archive "$ARCHIVE" web --port "$WEB_PORT" \
  --project sky --source planner --source builder
```

Visit [the local reader](http://127.0.0.1:8765/) and enter the temporary key printed in the terminal. Search for `rain`, choose a conversation and copy a citation. Turn **History** on and repeat. Switching scope clears the first result. Turn it off and inspect **System health**. Manually imported sources have no capture heartbeat. Stop the server with Ctrl+C.

The [reader walkthrough](search.md) explains access, transcript paging and how to test a correction.

## 3. Add multilingual search

I use [multilingual E5 Small](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3) for 384-dimensional vectors. This is an explicit download of about 487 MB from a pinned public revision. The workshop contains no weights. Use a fresh directory for each model. Leave room for the runtime and index too.

```sh
"$PY" -m examples.fetch e5 "$MODEL"
"$PY" -c 'import sys; from pathlib import Path; from cortex.hybrid import encode_query; print(encode_query(Path(sys.argv[1]), "rain").shape)' "$MODEL"
```

The [download helper](../examples/fetch.py) needs `curl` and a new destination. It verifies each file before placing it in the model directory. If the download fails, stop and retry the fetch before proceeding. You can compare its output with the [pinned hashes](../cortex/e5.py).

| File | SHA-256 |
| --- | --- |
| `model.onnx` | `ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665` |
| `tokenizer.json` | `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` |

Look for `(384,)`. The [offline encoder](../cortex/e5.py) checks both file hashes before decoding. It adds the [task prefixes](https://huggingface.co/intfloat/multilingual-e5-small#usage), averages non-padding states and normalizes the vector. Every long tail gets a window. A different model or pooling rule needs its own index. For a lightweight exercise you can use [Potion](hybrid.md) with the same commands below.

## 4. Start a dedicated Qdrant service

Choose **one** route. The [native instructions](qdrant.md#native-binary) cover macOS and Linux without Docker, including a checksum check and a temporary end-to-end lab. If you use them, keep the native process running for steps 5–7, set `Q` here to its printed HTTP address and skip the Docker block.

For Docker Engine 28+ and Compose, [check or change the port](qdrant.md#start-the-service) first. Set the same endpoint here and in every projection, worker, monitor and reader command.

```sh
Q="http://127.0.0.1:${CORTEX_QDRANT_PORT:-6333}"
docker compose -f deploy/compose.yaml config
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps
curl -qfsS --retry 15 --retry-delay 2 --retry-all-errors --max-time 3 "$Q/readyz"
```

Stop if the readiness check fails. After a deliberate stop, run `docker compose -f deploy/compose.yaml start` and repeat the check. I keep question text and transcripts in the Python process and SQLite. Qdrant receives vectors and limited metadata. Treat this index as sensitive. The workshop assumes a trusted machine whose other local processes can access the loopback service.

## 5. Index each scope independently

```sh
"$PY" -m cortex --db "$DB" --model-dir "$MODEL" --qdrant "$Q" project \
  --project sky --source planner --source builder
"$PY" -m cortex.history --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" project \
  --project sky --source planner
```

Repeat each command until its `remaining` count is zero. The two files get distinct collections. Now ask with different wording and a second language.

```sh
"$PY" -m cortex --db "$DB" --model-dir "$MODEL" --qdrant "$Q" \
  context 'wet restart' --version 2 --budget 7000 --project sky --source builder
"$PY" -m cortex.history --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" \
  search '下雨时怎么保护天文台' --mode deep --project sky --source planner
```

Look for `fts5+qdrant-rrf` in each ranking. Resolve a citation against its own file. A semantic neighbor can still be a bad answer. I use the [focused brief](continuity.md) to continue one thread and the default brief to compare several.

## 6. Give agents and people the same reader settings

This is the interactive version. The [isolated vector lab](qdrant.md#prove-the-integration-without-touching-your-service) includes a scripted test of the authenticated reader with Qdrant.

```sh
"$PY" -m cortex --db "$DB" --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" \
  web --port "$WEB_PORT" --project sky --source planner --source builder
```

Switch between **Text only** and **Meaning + text**. Check the actual ranking after each query. Stop the reader when done. For an MCP client, replace `web --port "$WEB_PORT"` with `serve`. Expand paths to absolute values in the client configuration and start the process in the checkout. [See the tool contracts](readers.md) and [client setup](agents.md). An agent needs an explicit history request to read the separate archive.

## 7. Add live capture, indexing and monitoring

Stay in the synthetic lab for these steps. First run `"$PY" -m examples.automatic` to test two agents in a separate temporary store. The commands below check the eight messages in the original lab database. If repeating the backup, choose a fresh filename. Existing backups are never overwritten.

```sh
"$PY" -m cortex --db "$DB" --model-dir "$MODEL" --qdrant "$Q" \
  maintain --once --project sky --source planner --source builder
"$PY" -m cortex --db "$DB" backup "$DATA/first-snapshot.db"
"$PY" -m cortex.monitor --db "$DB" --model-dir "$MODEL" --qdrant "$Q" \
  --project sky --source planner --source builder --backup "$DATA/first-snapshot.db"
```

**Expected result for this fixture.** `maintain` reports zero errors, the snapshot passes its integrity check and the monitor returns exit code **1** with `import_only` on both sources. Those messages were imported without hooks. Check for other issues before proceeding. Use the [monitor guide](monitoring.md) to interpret warnings. A script using `set -e` should capture the monitor status explicitly.

For everyday work, open a separate shell for [the Codex setup](codex.md) or [another agent](automatic.md). The enrollment lesson changes `DB`. Keep real data in a separate project and file. For each enrolled source, verify a harmless new message through search and exact evidence.

For ongoing use run `maintain` without `--once` under a supervisor. Run the monitor separately with `--watch --change-only`. See [monitoring](monitoring.md) for exit codes, canaries and Prometheus. After a reviewed archive import, run its own projection again. The worker never enrolls a new source or opens the archive on its own.

**Recovery exercise.** Stop only your lab Qdrant. Search the current file for `rain` with the same vector flags. Look for a keyword fallback label. Run the monitor again and inspect `qdrant.remote` and each source’s `issues`. The exit code can remain 1 during an outage because the lab already has an `import_only` warning. A new `qdrant_unavailable` issue distinguishes the outage. Restart Qdrant, repeat the projection until caught up, then check the ranking and read a citation again. Preserve both SQLite files and your originals. Practice [recovery on copies](hosting.md#backup-and-restore-drill). A reader can answer from a file that has fallen behind.

## Optional Droplet access

Follow [the Droplet setup](hosting.md#optional-droplet) first. Use a dedicated host with enough memory for the model, Qdrant and each concurrent reader. In an interactive SSH terminal, run `cd ~/cortex-workshop` and repeat this lab from step 1, including `uv sync --locked --all-extras --python 3.12`. The initial SSH lesson installs only MCP and uses `~/cortex-data/sky.db`. This lab uses `~/cortex-lab/current.db` plus `history.db`. The relay exercise has its own `~/cortex-lab-data/brain.db`. A reader sees only its configured files.

Start the web reader on the server. Choose a port free on **both** machines. From a second terminal on your computer, forward the exact port the reader printed. Replace **both** instances of 8765 if necessary. The reader checks the browser's Host header against its listening port. Mismatched ports cause a 404 page or a 401 API response.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 skybox
```

Visit `http://127.0.0.1:8765/` using that same port. Keep Qdrant and the database on the server. Use [one-way delivery](operations.md#optional-one-way-delivery-to-a-droplet) for approved events from another device. Stop the tunnel with Ctrl+C. A client with general shell access to the server can bypass application access checks.

## What you just reproduced

You can build the capture, indexing, history, agent handoff, health and search paths on a machine you own. This is a clean teaching implementation for one operator. Its rankings and thresholds are reproducible examples. They have no guarantee of identical ordering to another installation. The setup uses a local ONNX runtime per reader, a loopback UI and explicit source registration. It leaves account-specific export jobs, private network gateways, provider credentials and production alert routing to the operator. No client can capture a turn the host never supplies.
