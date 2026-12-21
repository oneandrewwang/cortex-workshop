"""Run an isolated Qdrant process and exercise two synthetic databases.

Pass an already verified server executable and a pinned model directory.
The child uses only loopback ports and temporary storage. No existing service
is contacted or stopped.
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from cortex import history, monitor, qdrant
from cortex.records import identify, read_batch
from cortex.store import Store
from examples import reader_lab


@contextmanager
def temporary_server(binary: Path, root: Path):
    with socket.socket() as http, socket.socket() as grpc:
        for sock in (http, grpc):
            sock.bind(("127.0.0.1", 0))
        port, other = http.getsockname()[1], grpc.getsockname()[1]
    env = {
        "PATH": os.defpath,
        "HOME": str(root),
        "QDRANT__SERVICE__HOST": "127.0.0.1",
        "QDRANT__SERVICE__HTTP_PORT": str(port),
        "QDRANT__SERVICE__GRPC_PORT": str(other),
        "QDRANT__TELEMETRY_DISABLED": "true",
        "QDRANT__SERVICE__ENABLE_CORS": "false",
        "QDRANT__LOG_LEVEL": "WARN",
    }
    child = subprocess.Popen(
        [str(binary.resolve(strict=True))],
        cwd=root,
        env=env,
        stdout=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    try:
        for _ in range(150):
            if child.poll() is not None:
                raise RuntimeError("test server stopped during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("test server did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        child.terminate()
        child.wait(timeout=15)


async def agent_check(db, archive, model, endpoint):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    args = [
        "-m",
        "cortex",
        "--db",
        str(db),
        "--model-dir",
        str(model),
        "--qdrant",
        endpoint,
        "--archive",
        str(archive),
        "serve",
        "--project",
        "sky",
        "--source",
        "planner",
        "--source",
        "builder",
    ]
    params = StdioServerParameters(command=sys.executable, args=args)
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        current = (
            await session.call_tool("cortex_context", {"query": "rain sensor", "version": 2})
        ).structuredContent
        assert current["hits"] and "qdrant" in current["ranking"]
        result = (
            await session.call_tool(
                "cortex_history", {"include_history": True, "query": "brass", "mode": "deep"}
            )
        ).structuredContent
        assert result["ranking"] == "fts5+qdrant-rrf"
        hit = result["hits"][0]
        citation = {k: hit[k] for k in ("event_id", "revision")}
        exact = (
            await session.call_tool("cortex_history_evidence", dict(citation, include_history=True))
        ).structuredContent
        assert exact["text"] == hit["text"] and exact["provenance"] == hit["provenance"]
        print("Verified current and historical MCP tools over stdio")


def exercise(root: Path, endpoint: str, model: Path):
    here = Path(__file__).parent
    db, archive = root / "sky.db", root / "past.db"
    sources = ["planner", "builder"]
    with (here / "sky.jsonl").open("rb") as stream:
        messages = read_batch(stream)
    messages.append({**messages[0], "key": "long", "text": "雨水 " * 140 + "The dome is closed."})
    with Store(db, model_dir=model, qdrant=endpoint) as writer:
        writer.ingest(messages)
        first = qdrant.build(writer, model, "sky", sources, batch=2)
        assert first["remaining"] == len(messages) - 2
        partial = writer.search("sky", sources, "rain")
        assert partial["ranking"] == "fts5+qdrant-rrf"
        assert partial["projection"]["pending_backlog"] == first["remaining"]
        assert not qdrant.build(writer, model, "sky", sources)["remaining"]
        with Store(db, readonly=True, model_dir=model, qdrant=endpoint) as reader:
            result = reader.search("sky", ["builder"], "wet restart")
            assert result["ranking"] == "fts5+qdrant-rrf", result["ranking"]
            assert all(hit["source"] == "builder" for hit in result["hits"])
            assert not reader.search("sky", sources, "pizza toppings")["hits"]
            hits = reader.search("sky", sources, "precipitation")["hits"]
            assert hits and all(
                reader.evidence("sky", sources, h["event_id"], h["revision"])["current"]
                for h in hits
            )
            report = monitor.report(reader, "sky", sources)
            assert report["qdrant"]["indexed"] == len(messages), report
            print("Verified hybrid search, coverage and exact revisions")
        event, rev = identify(messages[0])
        writer.revise(
            event, rev, {**messages[0], "text": "The updated question is about condensation."}
        )
        writer.withdraw(*identify(messages[-1]))
        assert writer.search("sky", sources, "dome")["projection"]["lagging"]
        assert qdrant.build(writer, model, "sky", sources)["indexed"] == 1
        dense = qdrant.rank(writer, model, "sky", sources, "雨水")
        assert dense and not any(
            hit["revision"] in (rev, identify(messages[-1])[1]) for hit in dense
        )
        print("Verified correction, withdrawal and rebuild")
    history.import_file(
        archive, here / "history.jsonl", project="sky", source="planner", format_name="records"
    )
    assert not history.project_archive(archive, model, endpoint, "sky", ["planner"])["remaining"]
    found = history.search(
        archive,
        "sky",
        ["planner"],
        "precipitation",
        thread="early-design",
        role="assistant",
        mode="deep",
        model_dir=model,
        qdrant=endpoint,
    )
    assert found["ranking"] == "fts5+qdrant-rrf" and found["hits"], found["ranking"]
    assert all(
        "provenance" in hit and hit["role"] == "assistant" and hit["thread"] == "early-design"
        for hit in found["hits"]
    )
    print("Verified independently indexed archive and provenance")
    reader_lab.exercise(db, archive, model, endpoint)
    asyncio.run(agent_check(db, archive, model, endpoint))


def main():
    if not __debug__:
        raise RuntimeError("run the lab with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with temporary_server(args.binary, root) as endpoint:
            exercise(root, endpoint, args.model_dir)
        with Store(
            root / "sky.db", readonly=True, model_dir=args.model_dir, qdrant=endpoint
        ) as reader:
            fallback = reader.search("sky", ["planner"], "dome")
            assert fallback["hits"] and "unavailable" in fallback["ranking"]
            assert (
                "qdrant_unavailable"
                in monitor.report(reader, "sky", ["planner"])["sources"][0]["issues"]
            )
        print(json.dumps({"result": "verified", "offline_fallback": True}))


if __name__ == "__main__":
    main()
