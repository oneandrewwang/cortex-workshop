"""Try two fictional providers, a privacy hold and MCP readback without installing hooks."""

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from examples.two_agents import agent


def run(db, *args, payload=None):
    result = subprocess.run(
        [sys.executable, "-m", "cortex", "--db", str(db), *args],
        input=json.dumps(payload) if payload else None,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    return json.loads(result.stdout)


async def lesson(db):
    # Emulate two hosts. Each callback is a fresh process.
    for source, adapter in [("planner", "codex"), ("builder", "claude")]:
        scope = ["--project", "sky", "--source", source]
        options = [*scope, "--adapter", adapter]
        run(db, "enroll", *options)
        private = ["/cortex once\nSkip this example", "Excluded response"]
        public = (
            ["Choose a sensor", "The dome uses the rain sensor."]
            if source == "planner"
            else ["Record the remaining test", "The wet restart check is still open."]
        )
        for index, (prompt, answer) in enumerate([private, public]):
            turn = {"session_id": "demo"}
            if adapter == "codex":
                turn["turn_id"] = str(index)
            run(
                db,
                "hook",
                *options,
                payload={**turn, "hook_event_name": "UserPromptSubmit", "prompt": prompt},
            )
            event = {**turn, "hook_event_name": "Stop", "last_assistant_message": answer}
            run(db, "hook", *options, payload=event)
            run(db, "hook", *options, payload=event)  # duplicated completion
        health = run(db, "health", *scope)["feeds"][0]
        if (health["accepted"], health["skipped"], health["retries"]) != (2, 2, 2):
            raise RuntimeError("unexpected receipt counts")
        print(f"{source}: 2 accepted, 2 suppressed, 2 retries")

    async with agent(db, ["planner", "builder"]) as session:
        result = await session.call_tool("cortex_context", {"query": "rain sensor wet restart"})
        hits = result.structuredContent["hits"]
        if {h["source"] for h in hits} != {"planner", "builder"}:
            raise RuntimeError("expected both agents")
        for hit in hits:
            citation = {"event_id": hit["event_id"], "revision": hit["revision"]}
            exact = await session.call_tool("cortex_evidence", citation)
            if exact.structuredContent != {**hit, "current": True}:
                raise RuntimeError("citation changed")
        private_check = await session.call_tool("cortex_search", {"query": "excluded"})
        if private_check.structuredContent["hits"]:
            raise RuntimeError("a suppressed turn was indexed")
        print("Verified cross-agent readback and privacy filtering.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(lesson(Path(folder).resolve() / "demo.db"))
