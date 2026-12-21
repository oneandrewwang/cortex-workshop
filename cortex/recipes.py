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


def recipe(database, project, source, adapter, brain_root=None, workspace=None):
    root = Path(__file__).resolve().parents[1]
    # Use an absolute trusted launcher because the client's cwd may be any repo.
    scope = []
    if brain_root is not None or workspace is not None:
        if adapter != "antigravity" or brain_root is None or workspace is None:
            raise ValueError("both paths require the antigravity adapter")
        from .antigravity import locations

        scope = list(map(str, locations(brain_root, workspace)))
    command = shlex.join(
        [
            str(root / "examples/hook.sh"),
            str(database),
            slug(project),
            slug(source),
            adapter,
            *scope,
        ]
    )
    if adapter == "cursor":
        return {"version": 1, "hooks": {name: [{"command": command}] for name in EVENTS[adapter]}}
    run = {"type": "command", "command": command}
    if adapter == "antigravity":
        events = ("PreInvocation", "Stop") if scope else EVENTS[adapter]
        return {"cortex-workshop": {event: [run] for event in events}}
    return {"hooks": {name: [{"hooks": [run]}] for name in EVENTS[adapter]}}
