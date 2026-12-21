"""Practice the one-time migration with an invented ZIP, actual hooks and MCP.

Run from the checkout after installing the project-local environment.
No real client, ChatGPT account, export or client settings file is used.
"""

import asyncio
import json
import shlex
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
SCOPE = ["--project", "sky", "--source", "workbench"]


def check(condition, stage):
    if not condition:
        raise RuntimeError(f"Migration check failed at {stage}")


def run(module, *args):
    return subprocess.check_output(
        [sys.executable, "-m", module, *args], cwd=ROOT, text=True
    ).strip()


def conversation(name, question, answer):
    def node(parent, role, text, **metadata):
        return dict(
            parent=parent,
            message=dict(
                author=dict(role=role),
                content=dict(content_type="text", parts=[text]),
                create_time=1735689600,
                metadata=metadata,
            ),
        )

    return dict(
        id=name,
        current_node="answer",
        mapping={
            "instructions": node(None, "user", "privateinstruction", is_user_system_message=True),
            "prompt": node("instructions", "user", question),
            "answer": node("prompt", "assistant", answer),
        },
    )


def archive_example(folder):
    download = folder / "example.zip"
    with zipfile.ZipFile(download, "w") as z:
        for n, chat in enumerate(
            (
                conversation("observatory", "Which dome?", "Use the brassprototype."),
                conversation("unrelated", "Which tree?", "The orchardtree."),
            )
        ):
            z.writestr(f"conversations-{n:03d}.json", json.dumps([chat]))
        z.writestr("account.json", "unrelatedmetadata")

    review = folder / "review"
    counts = json.loads(run("cortex.prepare", download, "--out", review, "--only", "1"))
    check(counts["messages"] == 2 and counts["excluded"] == 1, "selection")
    # A real export needs a human to review each line before import.
    file = review / "review-00001.jsonl"
    messages = [json.loads(line)["text"] for line in file.read_text().splitlines()]
    check(messages == ["Which dome?", "Use the brassprototype."], "visible text")
    archive = folder / "history.db"
    for expected in (2, 0):
        result = json.loads(
            run(
                "cortex.history",
                "--archive",
                archive,
                "import",
                file,
                "--format",
                "jsonl",
                *SCOPE,
                "--location",
                "chatgpt-export",
            )
        )
        check((result["added"], result["duplicates"]) == (expected, 2 - expected), "repeat import")
    print("Selected one of two conversations. Imported two turns and verified a duplicate run.")
    return archive


def codex_example(folder):
    database = folder / "current.db"
    options = [*SCOPE, "--adapter", "codex"]
    run("cortex", "--db", database, "enroll", *options)
    recipe = json.loads(run("cortex", "--db", database, "recipe", *options))
    label, prompt = run("examples.native", "--challenge").splitlines()
    code = label.split()[-1]
    reply = "meadow" + code
    # Simulate only the client. Invoke the real generated launchers from a different cwd.
    for event, body in (
        ("UserPromptSubmit", dict(prompt=prompt)),
        ("Stop", dict(last_assistant_message=reply)),
    ):
        command = recipe["hooks"][event][0]["hooks"][0]["command"]
        payload = dict(hook_event_name=event, session_id="local", turn_id="one", **body)
        output = subprocess.run(
            shlex.split(command),
            cwd=folder,
            input=json.dumps(payload).encode(),
            capture_output=True,
            check=True,
            timeout=15,
        )
        check(not output.stdout and not output.stderr, "quiet hook")
    print(run("examples.native", "--check", code, "--db", database, *SCOPE))
    return database, reply


async def read_back(database, reply, archive=None):
    args = ["-m", "cortex", "--db", str(database)]
    if archive:
        args.extend(["--archive", str(archive)])
    server = StdioServerParameters(
        command=sys.executable, cwd=str(ROOT), args=[*args, "serve", *SCOPE]
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(tool, **values):
            result = await client.call_tool(tool, values)
            check(not result.isError, tool)
            return result.structuredContent

        state = await call("cortex_status")
        check(state["history_enabled"] == bool(archive), "history configuration")
        (hit,) = (await call("cortex_search", query=reply))["hits"]
        check(hit["role"] == "assistant" and hit["text"] == reply, "new answer")
        check(
            not (await call("cortex_search", query="brassprototype"))["hits"], "archive isolation"
        )
        if not archive:
            listing = await client.list_tools()
            check("cortex_history" not in {t.name for t in listing.tools}, "current-only tools")
            return
        denied = await client.call_tool("cortex_history", {"query": "brassprototype"})
        check(denied.isError, "explicit opt-in")
        for term in ("orchardtree", "privateinstruction", "unrelatedmetadata", reply):
            check(
                not (await call("cortex_history", query=term, include_history=True))["hits"],
                "exclusions",
            )
        (old,) = (await call("cortex_history", query="brassprototype", include_history=True))[
            "hits"
        ]
        proof = await call(
            "cortex_history_evidence",
            event_id=old["event_id"],
            revision=old["revision"],
            include_history=True,
        )
        check(
            proof["text"] == "Use the brassprototype."
            and proof["provenance"]["source_location"] == "chatgpt-export",
            "archive citation",
        )
    print(
        "Verified current-only and history-enabled MCP readers, access limits and exact evidence."
    )


async def lesson(folder):
    archive = archive_example(folder)
    db, reply = codex_example(folder)
    await read_back(db, reply)
    await read_back(db, reply, archive)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="migration lab ") as lab:
        asyncio.run(lesson(Path(lab).resolve()))
