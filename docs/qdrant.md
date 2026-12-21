# Add a local Qdrant index

I treat a vector match as a lead. SQLite decides which revision a reader can see. [Build the whole stack](full-stack.md) to try this with multilingual E5, a separate archive and two sources.

## Start the service

Use a **dedicated** service on a trusted single-user machine. Check the port is free first. The adapter accepts a bare loopback HTTP endpoint. Any local process that can reach this service can read or modify the index. Keep port 6333 and all other Qdrant ports off your public network. Review [Qdrant's security guide](https://qdrant.tech/documentation/security/) before handling real data.

**Compose option.** I use the [included Compose file](../deploy/compose.yaml) with Docker Engine 28 or newer and the Compose plugin. Older Docker releases have [a localhost publishing caveat](https://docs.docker.com/engine/network/port-publishing/). The file publishes only IPv4 loopback HTTP, disables CORS and telemetry and stores data in dedicated named volumes. Avoid shared Docker networks or untrusted containers on this machine.

Before starting, check `lsof -nP -iTCP:6333 -sTCP:LISTEN` on macOS or `ss -ltn 'sport = :6333'` on Linux, substituting your chosen port. If occupied, pick another.

```sh
# In a new shell, optionally set a different free host port first.
# export CORTEX_QDRANT_PORT=16333
Q="http://127.0.0.1:${CORTEX_QDRANT_PORT:-6333}"
docker compose -f deploy/compose.yaml config
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps
curl -qfsS --retry 15 --retry-delay 2 --retry-all-errors --max-time 3 "$Q/readyz"
```

Review the resolved Compose ports. Verify that only the chosen IPv4 loopback address is published and wait for a successful readiness response before indexing. Keep the same environment variable in subsequent shells. Pass `--qdrant "$Q"` to each client.

The workshop leaves restart under your control. Stop with `docker compose -f deploy/compose.yaml stop`. Resume with `docker compose -f deploy/compose.yaml start` and repeat the readiness check. If you used `down`, recreate with `up -d` under the same project name. **Avoid `down -v`**. It deletes both named volumes, including snapshots. Keep SQLite backups separately. Changing the published port requires `up -d` to apply the change.

## Native binary

Run from the checkout after the [full lab setup](full-stack.md) has set
`DATA`, `PY` and `MODEL`. This option needs `curl` and no Docker daemon.
The [fetch example](../examples/fetch.py) selects a [Qdrant v1.20.1
release asset](https://github.com/qdrant/qdrant/releases/tag/v1.20.1) for
Apple Silicon, Intel Mac, Linux x86-64 or Linux ARM64. Both Linux targets
use the musl build. The GNU x86-64 archive requires GLIBC_2.43 and failed
to start on Ubuntu 24.04 in the integration lab. If you see this error,
fetch the musl build into a new folder and update `BINARY`. Keep your
existing SQLite files and vector storage separate from that folder.
It checks the published SHA-256 digest before extracting the single executable
into a new folder. It installs nothing globally and never runs the binary.

```sh
"$PY" -m examples.fetch qdrant "$DATA/bin"
BINARY="$DATA/bin/qdrant"
"$PY" -m examples.vector_lab --binary "$BINARY" --model-dir "$MODEL"
```

Check the printed digest against the matching archive in the release’s
**Assets** section. If you downloaded the archive by hand, verify it before
extracting. On macOS, put the digest without the `sha256:` prefix in
`EXPECTED` and the path to the downloaded archive in `ARCHIVE_FILE`. Run
`printf '%s  %s\n' "$EXPECTED" "$ARCHIVE_FILE" | shasum -a 256 -c -`.
On Linux use `sha256sum -c -` in place of `shasum -a 256 -c -`.
Proceed only on `OK`. Set `BINARY` to the extracted executable’s absolute path.

The vector lab starts and stops its own temporary server. For a persistent
lab, open a **second terminal**. Set `DATA` to the same absolute folder as
in the first terminal. Choose two different free ports. Only the HTTP port goes into
the Cortex URL. Keep both ports on loopback.

```sh
umask 077
DATA="$HOME/cortex-lab"
BINARY="$DATA/bin/qdrant"
HTTP_PORT=6333
GRPC_PORT=6334
mkdir -m 700 "$DATA/vector-data" && cd "$DATA/vector-data" && \
  QDRANT__SERVICE__HOST=127.0.0.1 QDRANT__SERVICE__ENABLE_CORS=false \
  QDRANT__SERVICE__HTTP_PORT="$HTTP_PORT" QDRANT__SERVICE__GRPC_PORT="$GRPC_PORT" \
  QDRANT__TELEMETRY_DISABLED=true "$BINARY"
```

If either port is busy, choose a new pair such as 16333 and 16334. In the
**first terminal** set `Q=http://127.0.0.1:16333` if you used that pair,
otherwise keep `Q=http://127.0.0.1:6333` for the defaults. Confirm your
process started and run `curl -qfsS "$Q/readyz"` before indexing.
Do not use a server already listening on that port. Stop your own process
with Ctrl+C. To restart, reuse the same variables and private directory.
Run `cd "$DATA/vector-data"` and repeat the command beginning with
`QDRANT__SERVICE__HOST`. Review the
[configuration](https://qdrant.tech/documentation/guides/configuration/)
before changing service settings.

## Trace one point

With `DB` and `MODEL` from the [full walkthrough](full-stack.md), run a small batch.

```sh
.venv/bin/python -m cortex --db "$DB" --model-dir "$MODEL" \
  --qdrant "$Q" project \
  --project sky --source planner --source builder --batch 2
```

1. [The worker](../cortex/qdrant.py) selects current messages without a receipt for this model. It splits each on UTF-8 boundaries at up to 384 bytes. A persistent random store ID and the model key name the collection. A fresh database at a reused path gets a new identity.
2. Each point ID derives from the event, revision and chunk number. Upserts are repeatable. The payload contains scope, model, hashes, chunk ordinal and byte offsets. The workshop keeps raw text in SQLite. Vector similarity and metadata can still reveal information.
3. The worker marks an attempt and submits up to 64 chunks per [upsert](https://api.qdrant.tech/master/api-reference/points/upsert-points). Only a completed revision gets a receipt. Rerunning the worker retries interrupted uploads and prunes stale attempts and receipts in scope.
4. A [query](https://api.qdrant.tech/master/api-reference/search/query-points) uses project, source and model filters. It asks for up to 512 candidates, checks each citation, receipt and chunk range in SQLite and keeps up to 50 events. [Rank fusion](hybrid.md) combines them with fresh keyword matches. A new capture changes `pending_backlog` without switching off usable vectors. Try [filtered archive search](history.md) separately.
5. Missing usable receipts, service failure or fewer remote points than expected can trigger labeled keyword fallback. An excess count is a warning. Counts alone cannot detect a substitution. Repeat the worker until the backlog is zero and check the monitor. After suspected corruption, preserve the old data and rebuild from verified SQLite files in a fresh dedicated service.

**Upgrades and restores.** Back up both stores first. The first projection after v0.3 creates a new collection and rebuilds receipts. Old collections may still contain sensitive vectors. A snapshot copies the store identity. Stop the old writer before restoring and use a separate Qdrant service when testing a copy. Never run two independently changing copies against the same collection.

## Prove the integration without touching your service

```sh
.venv/bin/python -m examples.vector_lab --binary "$BINARY" --model-dir "$MODEL"
```

[The lab](../examples/vector_lab.py) starts its own server with temporary storage and loopback ports. It exercises current and archive indexing, authenticated HTTP search, transcript readback, MCP, stale revisions, withdrawal, coverage and fallback. It stops only its own process. The Linux CI job uses a smaller pinned model to keep downloads modest.
