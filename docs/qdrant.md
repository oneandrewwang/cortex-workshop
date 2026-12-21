# Add a local Qdrant index

I treat a vector match as a lead. SQLite decides which revision a reader can see. [Build the whole stack](full-stack.md) to try this with multilingual E5, a separate archive and two sources.

## Start the service

Use a **dedicated** service on a trusted single-user machine. Check the port is free first. The adapter accepts a bare loopback HTTP endpoint. Any local process that can reach this service can read or modify the index. Keep port 6333 and all other Qdrant ports off your public network. Review [Qdrant's security guide](https://qdrant.tech/documentation/security/) before handling real data.

**Compose option.** I use the [included Compose file](../deploy/compose.yaml) with Docker Engine 28 or newer and the Compose plugin. Older Docker releases have [a localhost publishing caveat](https://docs.docker.com/engine/network/port-publishing/). The file publishes only IPv4 loopback HTTP, disables CORS and telemetry and stores data in dedicated named volumes. Avoid shared Docker networks or untrusted containers on this machine.

```sh
docker compose -f deploy/compose.yaml config
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps
```

Check for `127.0.0.1:6333`. Stop with `docker compose -f deploy/compose.yaml stop`. Preserve the volumes for restart.

**Native option.** Download the appropriate native binary from [Qdrant v1.20.1](https://github.com/qdrant/qdrant/releases/tag/v1.20.1). Verify the archive digest against the release before extracting it. Set `BINARY` to the verified executable's absolute path. Start it from a new, private directory in a separate terminal.

```sh
umask 077
mkdir -m 700 "$HOME/cortex-vector-data" && cd "$HOME/cortex-vector-data" && \
  QDRANT__SERVICE__HOST=127.0.0.1 QDRANT__SERVICE__ENABLE_CORS=false \
  QDRANT__TELEMETRY_DISABLED=true "$BINARY"
```

For later starts, change to that same directory and run the same command beginning with `QDRANT__SERVICE__HOST`. Stop with Ctrl+C. Review the [configuration](https://qdrant.tech/documentation/guides/configuration/) before changing service settings.

## Trace one point

With `DB` and `MODEL` from the [full walkthrough](full-stack.md), run a small batch.

```sh
.venv/bin/python -m cortex --db "$DB" --model-dir "$MODEL" \
  --qdrant http://127.0.0.1:6333 project \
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

[The lab](../examples/vector_lab.py) starts its own server with temporary storage and loopback ports. It exercises current and archive indexing, MCP, stale revisions, withdrawal, coverage and fallback. It stops only its own process. The Linux CI job uses a smaller pinned model to keep downloads modest.
