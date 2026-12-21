"""Print a local configuration fragment. The operator chooses where it belongs."""

import shlex
from pathlib import Path

from .records import slug

EVENTS = {
    "codex": ("UserPromptSubmit", "Stop"),
    "claude": ("UserPromptSubmit", "Stop"),
    "gemini": ("BeforeAgent", "AfterAgent"),
    "cursor": ("beforeSubmitPrompt", "afterAgentResponse"),
    "antigravity": ("PreInvocation",),
}


def recipe(database, project, source, adapter):
    root = Path(__file__).resolve().parents[1]
    # Use an absolute trusted launcher because the client's cwd may be any repo.
    command = shlex.join(
        [str(root / "examples/hook.sh"), str(database), slug(project), slug(source), adapter]
    )
    if adapter == "cursor":
        return {"version": 1, "hooks": {name: [{"command": command}] for name in EVENTS[adapter]}}
    run = {"type": "command", "command": command}
    if adapter == "antigravity":
        return {"cortex-workshop": {"PreInvocation": [run]}}
    return {"hooks": {name: [{"hooks": [run]}] for name in EVENTS[adapter]}}
