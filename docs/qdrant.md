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

1. [The worker](../cortex/qdrant.py) selects current messages without a receipt for this model. It splits each on UTF-8 boundaries at up to 384 bytes. A fingerprint of the database path and model key names the collection. Moving a file means reindexing.
2. Each point ID derives from the event, revision and chunk number. Upserts are repeatable. The payload contains scope, model, hashes, chunk ordinal and byte offsets. No text goes to Qdrant. Vector similarity and metadata still reveal information.
3. The worker waits for the [upsert](https://api.qdrant.tech/master/api-reference/points/upsert-points), then records the exact revision sent. Only current receipts count. Repeating the command removes stale points from previously recorded revisions in scope. An interrupted write can leave orphaned points. Treat the service as a private copy.
4. Once `remaining` is zero, [query](https://api.qdrant.tech/master/api-reference/search/query-points) uses project, source and model filters. We fetch up to 512 candidates, validate the IDs, current revisions and offsets locally and keep up to 50 events. [Rank fusion](hybrid.md) combines them with keyword matches. Archive narrowing by date, role and thread also applies locally, so a narrow archive search can miss semantic matches beyond the shortlist.
5. If the service is down, the scope is behind or the remote point count falls below the expected count, use labeled keyword fallback. Retry the worker until caught up. Counts cannot detect every possible substitution. After suspected corruption, preserve the old data and rebuild from verified SQLite files in a fresh dedicated service.

## Prove the integration without touching your service

```sh
.venv/bin/python -m examples.vector_lab --binary "$BINARY" --model-dir "$MODEL"
```

[The lab](../examples/vector_lab.py) starts its own server with temporary storage and loopback ports. It exercises current and archive indexing, MCP, stale revisions, withdrawal, coverage and fallback. It stops only its own process. The Linux CI job uses a smaller pinned model to keep downloads modest.
