"""Send ONE real synthetic turn to an explicitly selected T3 Code provider.

Use an empty registered lab project without native capture hooks. This creates
a new T3 thread and can incur provider charges. Only the two expected visible
messages enter the temporary workshop database. No session history is read.
"""

import argparse
import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cortex import capture
from cortex.store import Store

PROMPT = (
    "Synthetic observatory test skycanary. Do not use any tools, files, or other agents. "
    'Join "lunar" and "meadow" without spaces. Reply with only the resulting lowercase word.'
)
EXPECTED = "lunarmeadow"
HOOK = Path(__file__).resolve().with_name("hook.sh")


def record(db, role, text):
    # One disposable thread and one turn in this example. In a real runner
    # assign unique stable IDs at dispatch and reuse the whole event on retry.
    event = dict(
        thread="demo",
        key="turn-1-" + role,
        role=role,
        text=text,
        at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    subprocess.run(
        [str(HOOK), str(db), "sky", "runner", "generic"],
        input=json.dumps(event).encode(),
        timeout=15,
        check=True,
        capture_output=True,
    )


def exercise(db, project, provider, model):
    with Store(db) as store:
        capture.enroll(store, "sky", "runner", "generic")
    record(db, "user", PROMPT)
    # Read this command's completion only. Never import the CLI's JSON,
    # diagnostics, thread identifiers, or previous conversations.
    result = subprocess.run(
        [
            "t3",
            "thread",
            "start",
            "--wait",
            "--json",
            "--title",
            "Workshop canary",
            "--provider",
            provider,
            "--model",
            model,
            str(project),
            "-",
        ],
        input=PROMPT.encode(),
        timeout=120,
        check=True,
        capture_output=True,
    )
    completed = json.loads(result.stdout)
    if (
        not isinstance(completed, dict)
        or completed.get("status") != "completed"
        or completed.get("error")
        or completed.get("reply") != EXPECTED
    ):
        raise ValueError("unexpected completion")
    record(db, "assistant", completed["reply"])
    with Store(db, readonly=True) as reader:
        for role, query, text in [("user", "skycanary", PROMPT), ("assistant", EXPECTED, EXPECTED)]:
            hits = reader.search("sky", ["runner"], query)["hits"]
            if len(hits) != 1:
                raise ValueError("missing or duplicated canary")
            hit = hits[0]
            exact = reader.evidence("sky", ["runner"], hit["event_id"], hit["revision"])
            if not exact["current"] or exact["role"] != role or exact["text"] != text:
                raise ValueError("unexpected evidence")
    print("Verified live T3 prompt, completed reply and exact citations.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    try:
        project = args.project_dir.resolve(strict=True)
        if not project.is_dir() or any(project.iterdir()):
            parser.error("Choose an empty, registered T3 lab directory.")
        with tempfile.TemporaryDirectory() as folder:
            exercise(Path(folder).resolve() / "demo.db", project, args.provider, args.model)
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        parser.exit(
            1,
            "Check T3, project registration, exact reply and capture. Check the thread before retrying.\n",
        )


if __name__ == "__main__":
    main()
