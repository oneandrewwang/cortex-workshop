"""Check both sides of one fictional conversation without starting a chat client."""

import argparse
import json
import re
import shlex
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from cortex import capture, recipes
from cortex.store import Store


class CheckFailed(ValueError):
    """Only fixed diagnostics from the canary check are safe to display."""


def challenge(code):
    if not re.fullmatch("[0-9a-f]{10}", code):
        raise ValueError("use a new challenge code")
    marker, reply = "orchard" + code, "meadow" + code
    prompt = f'Synthetic test {marker}. No tools. Join "meadow" and "{code}" with no spaces. Reply with only that word.'
    return marker, prompt, reply


def verify(db, project, source, code):
    """Require two independent searches, exact current citations and a shared thread."""
    marker, prompt, reply = challenge(code)
    with Store(capture.private_path(db), readonly=True) as reader:
        state = capture.health(reader, project, [source])["feeds"][0]
        if state.get("hook_paused") or state.get("sync_failed"):
            raise CheckFailed(
                "Capture is paused or sync failed. Check source health before retrying."
            )
        threads = []
        for role, query, text in (("user", marker, prompt), ("assistant", reply, reply)):
            hits = reader.search(project, [source], query)["hits"]
            if len(hits) != 1:
                if not hits:
                    raise CheckFailed(
                        f"Missing {role} marker. Check hook delivery and the exact challenge."
                    )
                raise CheckFailed(f"Duplicate {role} marker. Check for multiple writers.")
            hit = hits[0]
            exact = reader.evidence(project, [source], hit["event_id"], hit["revision"])
            if not exact["current"] or (exact["role"], exact["text"]) != (role, text):
                raise CheckFailed(
                    f"The {role} marker arrived but the role or text differs. Check punctuation and extra text."
                )
            threads.append(exact["thread"])
        if threads[0] != threads[1]:
            raise CheckFailed("The two markers are in different threads.")


def exercise(folder, adapter):
    """Run real generated commands with invented callback bodies in a private lab."""
    code = uuid4().hex[:10]
    _, prompt, reply = challenge(code)
    work = folder / "test project"
    work.mkdir(exist_ok=True)
    db = folder / "demo.db"
    with Store(db) as store:
        capture.enroll(store, "sky", adapter, adapter)

    conversation = str(uuid4())
    if adapter == "antigravity":
        root = folder / "sample brain"
        root.mkdir(mode=0o700)
        path = root / conversation / ".system_generated" / "logs" / "transcript.jsonl"
        path.parent.mkdir(parents=True, mode=0o700)
        path.touch(mode=0o600)
        hooks = recipes.recipe(db, "sky", adapter, adapter, root, work)["cortex-workshop"]
        common = dict(
            conversationId=conversation,
            rootConversationId=conversation,
            transcriptPath=str(path),
            workspacePaths=[str(work)],
        )
        before = dict(
            **common,
            hookEventName="PreInvocation",
            initialNumSteps=1,
            invocationNum=0,
            lastUserInput=prompt,
        )
        after = dict(
            **common,
            hookEventName="Stop",
            terminationReason="NO_TOOL_CALL",
            fullyIdle=True,
            continuationActive=False,
        )
    else:
        hooks = recipes.recipe(db, "sky", adapter, adapter)["hooks"]
        first, last = recipes.EVENTS[adapter]
        common = {
            "codex": dict(session_id=conversation, turn_id="one"),
            "claude": dict(session_id=conversation, prompt_id="one", agent_type="teacher"),
            "gemini": dict(session_id=conversation),
            "cursor": dict(conversation_id=conversation, generation_id="one"),
        }[adapter]
        field = {"gemini": "prompt_response", "cursor": "text"}.get(
            adapter, "last_assistant_message"
        )
        before = dict(**common, hook_event_name=first, prompt=prompt)
        after = dict(**common, hook_event_name=last, **{field: reply})

    def send(event):
        spec = hooks[event.get("hook_event_name") or event["hookEventName"]][0]
        command = spec["hooks"][0] if "hooks" in spec else spec
        result = subprocess.run(
            shlex.split(command["command"]),
            cwd=work,
            input=json.dumps(event).encode(),
            capture_output=True,
            timeout=10,
            check=True,
        )
        expected = {"cursor": b'{"continue":true}', "antigravity": b"{}", "gemini": b"{}"}.get(
            adapter, b""
        )
        if result.stderr or result.stdout.strip() != expected:
            raise ValueError("unexpected hook output")

    send(before)
    if adapter == "antigravity":
        with path.open("a") as stream:
            record = dict(
                type="PLANNER_RESPONSE",
                source="MODEL",
                status="DONE",
                step_index=1,
                created_at=capture.now(),
                content=reply,
            )
            stream.write(json.dumps(record) + "\n")
    send(after)
    send(after)
    verify(db, "sky", adapter, code)
    print(f"{adapter} passed with two exact messages in one thread after a repeated reply.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--challenge", action="store_true", help="print a new fictional test prompt")
    mode.add_argument("--check", metavar="CODE", help="verify your client's test turn locally")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--source")
    args = parser.parse_args()
    if args.check is not None:
        if not (args.db and args.source and args.project):
            parser.error("supply --db, --project and --source")
    elif any((args.db, args.source, args.project)):
        parser.error("specify --check before supplying a source")
    try:
        if args.challenge:
            code = uuid4().hex[:10]
            print("Code", code)
            print(challenge(code)[1])
        elif args.check is not None:
            verify(args.db, args.project, args.source, args.check)
            print("Verified the exact prompt and reply in one thread.")
        else:
            with tempfile.TemporaryDirectory() as folder:
                for adapter in recipes.EVENTS:
                    exercise(Path(folder).resolve(), adapter)
    except CheckFailed as exc:
        parser.exit(1, f"{exc} Use a fresh challenge.\n")
    except (OSError, ValueError, LookupError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(
            1,
            "Check the two hooks, enrollment, exact response and source health. Use a fresh challenge.\n",
        )


if __name__ == "__main__":
    main()
