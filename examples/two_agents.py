"""From the repo root run python -m examples.two_agents with the mcp extra."""

import asyncio
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cortex.records import read_batch
from cortex.store import Store

ROOT = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def agent(db: Path, sources: list[str]):
    """Give each client its own process with a fixed view of shared history."""
    process = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "cortex",
            "--db",
            str(db),
            "serve",
            "--project",
            "sky",
            *[part for source in sources for part in ("--source", source)],
        ],
        cwd=str(ROOT),
    )
    async with stdio_client(process) as streams, ClientSession(*streams) as session:
        await session.initialize()
        yield session


async def recall(session: ClientSession, query: str, key: str):
    result = await session.call_tool("cortex_context", {"query": query})
    if result.isError:
        raise RuntimeError("context lookup failed")
    brief = result.structuredContent
    hit = next((item for item in brief["hits"] if item["key"] == key), None)
    if hit is None:
        raise LookupError(f"missing {key}, {brief['omitted']} matches omitted")
    citation = {"event_id": hit["event_id"], "revision": hit["revision"]}
    exact = await session.call_tool("cortex_evidence", citation)
    if exact.isError or exact.structuredContent != {**hit, "current": True}:
        raise RuntimeError("citation changed, retrieve a fresh brief")
    print(f"{hit['source']} / {hit['key']}  {hit['text']}")


async def main(db: Path):
    with (ROOT / "examples/sky.jsonl").open("rb") as stream:
        records = read_batch(stream)

    # Only the host imports reviewed messages. The two agents have read tools.
    with Store(db) as writer:
        writer.ingest([r for r in records if r["source"] == "planner"])
        async with agent(db, ["planner"]) as builder:
            await recall(builder, "dome rain sensor", "sensor-decision")
            denied = await builder.call_tool(
                "cortex_search", {"source": "builder", "query": "dome"}
            )
            if not denied.isError:
                raise RuntimeError("agent widened its own scope")

        # Simulate accepting the builder's visible handoff into the next batch.
        writer.ingest([r for r in records if r["source"] == "builder"])
        async with agent(db, ["planner", "builder"]) as reviewer:
            await recall(reviewer, "wet restart", "next-check")
            await recall(reviewer, "camera", "sensor-decision")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(main(Path(directory) / "workshop.db"))
