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

```sh
"$PY" -m cortex --db "$DB" --archive "$ARCHIVE" web \
  --project sky --source planner --source builder
```

Visit [the local reader](http://127.0.0.1:8765/) and enter the temporary key printed in the terminal. Search for `rain`, choose a conversation and copy a citation. Turn **History** on and repeat. Switching scope clears the first result. Turn it off and inspect **System health**. Manually imported sources have no capture heartbeat. Stop the server with Ctrl+C.

The [reader walkthrough](search.md) explains access, transcript paging and how to test a correction.

## 3. Add multilingual search

I use [multilingual E5 Small](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3) for 384-dimensional vectors. This is an explicit download of about 487 MB from a pinned public revision. The workshop contains no weights. Use a fresh directory for each model. Leave room for the runtime and index too.

```sh
mkdir -m 700 "$MODEL"
BASE=https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3/onnx
for file in model.onnx tokenizer.json; do
  curl -qfsSL --proto '=https' --retry 3 --max-filesize 480000000 "$BASE/$file" -o "$MODEL/$file" || break
done
"$PY" -c 'import sys; from pathlib import Path; from cortex.hybrid import encode_query; print(encode_query(Path(sys.argv[1]), "rain").shape)' "$MODEL"
```

Look for `(384,)`. The [offline encoder](../cortex/e5.py) checks both file hashes before decoding. It adds the [task prefixes](https://huggingface.co/intfloat/multilingual-e5-small#usage), averages non-padding states and normalizes the vector. Every long tail gets a window. A different model or pooling rule needs its own index. For a lightweight exercise you can use [Potion](hybrid.md) with the same commands below.

## 4. Start a dedicated Qdrant service

Use **one** of the two options in [the service guide](qdrant.md#start-the-service). With Docker Engine 28+ and Compose installed, check that port 6333 is free and start the included local service.

```sh
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps
```

Wait for the server to start. I keep question text and transcripts in the Python process and SQLite. Qdrant receives vectors and limited metadata. Treat this index as sensitive. The workshop assumes a trusted machine whose other local processes can access the loopback service.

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

```sh
"$PY" -m cortex --db "$DB" --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" \
  web --project sky --source planner --source builder
```

Switch between **Text only** and **Meaning + text**. Check the actual ranking after each query. Stop the reader when done. For an MCP client use the same command with `serve` in place of `web`. Expand paths to absolute values in the client configuration and start the process in the checkout. [See the tool contracts](readers.md) and [client setup](agents.md). An agent needs an explicit history request to read the separate archive.

## 7. Add live capture, indexing and monitoring

Try `"$PY" -m examples.automatic` first. Then follow [automatic capture](automatic.md) to connect one consented source at a time. Use a new project and separate database for real data. Every worker and reader needs the right project and sources. On a fresh machine verify a harmless new message from each agent all the way through search and exact evidence.

```sh
"$PY" -m cortex --db "$DB" --model-dir "$MODEL" --qdrant "$Q" \
  maintain --once --project sky --source planner --source builder
"$PY" -m cortex --db "$DB" backup "$DATA/first-snapshot.db"
"$PY" -m cortex.monitor --db "$DB" --model-dir "$MODEL" --qdrant "$Q" \
  --project sky --source planner --source builder --backup "$DATA/first-snapshot.db"
```

For ongoing use run `maintain` without `--once` under a supervisor. Run the monitor separately with `--watch --change-only`. See [monitoring](monitoring.md) for exit codes, canaries and Prometheus. After a reviewed archive import, run its own projection again. The worker never enrolls a new source or opens the archive on its own.

**Recovery exercise.** Stop only your lab Qdrant. Search the current file for `rain` with the same vector flags. Check the fallback label and monitor warning. Restart Qdrant, repeat the projection until caught up, then check the ranking and read a citation again. Preserve both SQLite files and your originals. Practice [recovery on copies](hosting.md#backup-and-restore-drill). A reader can answer from a file that has fallen behind.

## Optional Droplet access

Follow [the Droplet setup](hosting.md#optional-droplet) first. Use a dedicated host with enough memory for the model, Qdrant and each concurrent reader. Repeat this lab on that host. Start the UI in an interactive SSH terminal, then forward the same port from a second terminal on your computer.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 skybox
```

Visit the same local reader URL. Keep Qdrant and the database on the server. Use [one-way delivery](operations.md#optional-one-way-delivery-to-a-droplet) for approved events from another device. Stop the tunnel with Ctrl+C. A client with general shell access to the server can bypass application access checks.

## What you just reproduced

You can build the capture, indexing, history, agent handoff, health and search paths on a machine you own. This is a clean teaching implementation for one operator. Its rankings and thresholds are reproducible examples. They have no guarantee of identical ordering to another installation. The setup uses a local ONNX runtime per reader, a loopback UI and explicit source registration. It leaves account-specific export jobs, private network gateways, provider credentials and production alert routing to the operator. No client can capture a turn the host never supplies.
