#!/usr/bin/env bash
# For a fresh hosted runner only. Do not target a developer's Docker service.
set -euo pipefail
umask 077
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
lab=$(mktemp -d)
py="$PWD/.venv/bin/python"
# Reuse one checksum-verified download for both integrations. Concurrent
# anonymous downloads of identical weights can hit shared runner rate limits.
"$py" -m examples.fetch potion "$lab/model"
"$py" -m examples.fetch qdrant "$lab/native"
"$py" -m examples.vector_lab --binary "$lab/native/qdrant" --model-dir "$lab/model"

server=http://127.0.0.1:6333
compose=(docker compose -p "workshop-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" -f deploy/compose.yaml)
ready() {
    curl -qfsS --retry 15 --retry-delay 2 --retry-all-errors --max-time 3 "$server/readyz"
}
"${compose[@]}" config -q
"${compose[@]}" up -d
trap '"${compose[@]}" stop >/dev/null' EXIT
id=$("${compose[@]}" ps -q qdrant)
docker inspect -f '{{json .HostConfig.PortBindings}}' "$id" | "$py" -c '
import json, sys
assert json.load(sys.stdin) == {"6333/tcp": [{"HostIp":"127.0.0.1","HostPort":"6333"}]}'
ready
echo "Verified loopback HTTP only and Qdrant readiness"
"$py" - "$lab" "$server" <<'PY'
import sys
from pathlib import Path
from examples.vector_lab import exercise

root = Path(sys.argv[1])
exercise(root, sys.argv[2], root / "model")
PY

# Check the same DB before, during and after the outage. No projection on restart.
check() {
    "$py" - "$lab" "$server" "$1" <<'PY'
import sys
from pathlib import Path
from cortex import monitor
from cortex.store import Store

root = Path(sys.argv[1])
with Store(root / "sky.db", readonly=True, qdrant=sys.argv[2], model_dir=root / "model") as store:
    result = store.search("sky", ["planner"], "dome")
    report = monitor.report(store, "sky", ["planner", "builder"])
    assert result["hits"]
    if sys.argv[3] == "offline":
        assert "unavailable" in result["ranking"]
        assert "qdrant_unavailable" in report["sources"][0]["issues"]
    else:
        assert result["ranking"] == "fts5+qdrant-rrf"
        state = report["qdrant"]
        assert state["remote_points"] == state["expected_points"] > 0
    print("Verified", sys.argv[3], result["ranking"])
PY
}
check online
"${compose[@]}" stop
check offline
"${compose[@]}" start
ready
check restored

# Change the host port only. Re-creating the container must preserve volumes.
export CORTEX_QDRANT_PORT=16333
server=http://127.0.0.1:$CORTEX_QDRANT_PORT
"${compose[@]}" up -d
[[ $("${compose[@]}" port qdrant 6333) == "127.0.0.1:$CORTEX_QDRANT_PORT" ]]
ready
check remapped
