"""Called only from deploy/check-ssh.sh with its isolated SSH client."""

import asyncio
import http.client
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = "cd ~/cortex-workshop && exec .venv/bin/python -m cortex"
SCOPE = "--project sky --source planner --source builder"


async def read():
    params = StdioServerParameters(
        command="ssh",
        args=[
            "-T",
            "-o",
            "BatchMode=yes",
            "skybox",
            f"{ROOT} --db ~/cortex-data/sky.db serve {SCOPE}",
        ],
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert not (await client.call_tool("cortex_status", {})).isError
        brief = await client.call_tool("cortex_context", {"query": "wet restart"})
        hit = next(h for h in brief.structuredContent["hits"] if h["key"] == "next-check")
        ref = {k: hit[k] for k in ("event_id", "revision")}
        exact = await client.call_tool("cortex_evidence", ref)
        assert exact.structuredContent == {**hit, "current": True}
    print("Verified remote MCP status, context and exact evidence")


def forward():
    # Port 8876 is intentionally different from the reader default.
    port = 8876
    command = """cd ~/cortex-workshop && exec .venv/bin/python -c '
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_urlsafe
from cortex.search_server import make_server
key = token_urlsafe(32)
with make_server(Path.home()/"cortex-data/sky.db", "sky", ["planner"], key=key, port=8876) as s:
    s.daemon_threads = False
    print(key, flush=True)
    for _ in range(3):
        s.handle_request()
'"""
    tunnel = f"127.0.0.1:{port}:127.0.0.1:{port}"
    with subprocess.Popen(
        ["ssh", "-T", "-o", "ExitOnForwardFailure=yes", "-L", tunnel, "skybox", command],
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            key = child.stdout.readline().strip()
            assert key
            for host, status in [(8765, 404), (port, 200)]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/", headers={"Host": f"127.0.0.1:{host}"})
                assert conn.getresponse().status == status
                conn.close()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request(
                "POST",
                "/api/search",
                '{"query":"camera"}',
                {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            result = conn.getresponse()
            assert result.status == 200 and json.load(result)["hits"]
            conn.close()
        finally:
            if child.poll() is None:
                child.terminate()
    print("Verified tunnel search and mismatched port rejection")


def deliver(lab):
    opts = ["--project", "sky", "--source", "laptop"]
    base = [sys.executable, "-m", "cortex", "--db", str(lab / "sender.db")]

    def run(*args, data=None):
        return json.loads(subprocess.check_output([*base, *args], input=data))

    run("enroll", *opts, "--adapter", "generic", "--forward-to", "sky-writer")

    event = dict(
        thread="demo",
        key="one",
        text="silverorchid",
        role="user",
        at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    run("hook", *opts, "--adapter", "generic", data=json.dumps(event).encode())
    run("deliver", *opts, "--limit", "1")
    assert run("health", *opts)["feeds"][0]["pending"] == 0
    search = ["search", "silverorchid", *opts]
    local = run(*search)["hits"]
    remote = subprocess.check_output(
        ["ssh", "-T", "skybox", ROOT, "--db", "~/cortex-lab-data/brain.db", *search]
    )
    assert local and json.loads(remote)["hits"] == local
    print("Verified forced-command write, acknowledged queue and matching citations")


if __name__ == "__main__":
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or not __debug__:
        raise SystemExit("Use only on an isolated hosted runner with assertions.")
    asyncio.run(read())
    forward()
    deliver(Path(sys.argv[1]))
