#!/usr/bin/env python3
"""Run the fictional sky handoff lesson against the local Cortex CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKY = ROOT / "examples" / "sky.jsonl"


def cli(db: Path, *args: str) -> object:
    command = [sys.executable, "-m", "cortex", "--db", str(db), *args]
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        # Use the CLI's concise diagnostic. Keep subprocess paths and tracebacks out of the lab report.
        reason = result.stderr.strip()
        if not reason.startswith("cortex:") or "\n" in reason:
            reason = "Check your interpreter and run from the checkout root."
        raise SystemExit(f"Lesson step {args[0]} failed. {reason}")
    return json.loads(result.stdout)


def hits_from(value: object) -> list[dict]:
    assert isinstance(value, dict) and isinstance(value.get("hits"), list), value
    hits = value["hits"]
    assert all(isinstance(hit, dict) for hit in hits), hits
    return hits


def check_runtime() -> None:
    """Fail before creating a database and give beginners a usable next command."""
    setup = (
        "From the checkout, run `uv sync --locked --all-extras --python 3.12` "
        "then `.venv/bin/python examples/check_handoff.py`."
    )
    if sys.version_info < (3, 11):
        raise SystemExit(f"Cortex needs Python 3.11 or newer. {setup}")
    try:
        import sqlite3
    except ImportError:
        raise SystemExit(f"Python has no SQLite support. {setup}") from None
    try:
        probe = sqlite3.connect(":memory:")
        try:
            probe.execute("CREATE VIRTUAL TABLE sample USING fts5(text)")
        finally:
            probe.close()
    except sqlite3.Error:
        raise SystemExit(f"SQLite FTS5 is unavailable. {setup}") from None


def main() -> None:
    check_runtime()
    if not __debug__:
        raise RuntimeError("Run the self-check without Python optimization")
    messages = [json.loads(line) for line in SKY.read_text().splitlines()]
    by_key = {message["key"]: message for message in messages}
    assert len(by_key) == len(messages)

    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        db = temp / "lesson.db"
        decoy = temp / "decoy.jsonl"
        decoy.write_text(
            json.dumps(
                {
                    "project": "garden",
                    "source": "planner",
                    "thread": "garden-plan",
                    "key": "garden-sensor",
                    "role": "assistant",
                    "at": "2025-04-03T10:05:00Z",
                    "text": "A dome rain sensor is mentioned in this unrelated garden project.",
                }
            )
            + "\n"
        )

        cli(db, "ingest", "examples/sky.jsonl")
        cli(db, "ingest", str(decoy))
        scope = ("--project", "sky", "--source", "planner", "--source", "builder")
        hits = hits_from(cli(db, "context", "dome rain sensor", *scope, "--budget", "2400"))
        assert hits, "The sky context should have hits"
        assert all(hit["source"] in {"planner", "builder"} for hit in hits)
        assert all(hit["project"] == "sky" for hit in hits)
        # Expand beyond the compact brief before checking the required facts.
        hits = hits_from(cli(db, "search", "dome rain sensor", *scope, "--limit", "50"))
        assert all(hit["project"] == "sky" for hit in hits)
        assert any(hit["key"] == "sensor-decision" and hit["source"] == "planner" for hit in hits)
        assert any(hit["key"] == "next-check" and hit["source"] == "builder" for hit in hits)

        planner_hits = hits_from(
            cli(
                db,
                "context",
                "dome rain sensor",
                "--project",
                "sky",
                "--source",
                "planner",
                "--budget",
                "2400",
            )
        )
        assert planner_hits and all(hit["source"] == "planner" for hit in planner_hits)
        assert any(hit["key"] == "sensor-decision" for hit in planner_hits)

        for key in ("sensor-decision", "next-check"):
            hit = next(hit for hit in hits if hit["key"] == key)
            assert isinstance(hit["event_id"], str) and hit["event_id"]
            assert isinstance(hit["revision"], str) and hit["revision"]
            assert isinstance(hit["text"], str)
            full = cli(db, "evidence", hit["event_id"], hit["revision"], *scope)
            assert isinstance(full, dict)
            assert full["event_id"] == hit["event_id"]
            assert full["revision"] == hit["revision"]
            assert full["key"] == key
            assert full["source"] == by_key[key]["source"]
            assert full["text"] == by_key[key]["text"]
            if key == "sensor-decision":
                assert "use the dome rain sensor" in full["text"]
                assert "Reject the cloud camera proposal" in full["text"]
            else:
                assert "test a restart while the sensor is wet" in full["text"]

    print(
        json.dumps(
            {
                "result": "verified",
                "project": "sky",
                "checked": [
                    "planner decision",
                    "builder open check",
                    "source scope",
                    "exact evidence",
                ],
            }
        )
    )


if __name__ == "__main__":
    main()
