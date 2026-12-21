# Wire a second agent into the same memory

For everyday use, [start with Codex](codex.md). You can bring over a reviewed history snapshot once, then use project hooks for new conversations. Add other agents as needed.

When I say “automatic,” I mean that after I deliberately enroll one source, its supported events reach the database without a copy-and-paste step. The client still has to expose the events. A model with MCP read access alone cannot send a conversation to the writer.

## 1. Run the whole path with fake conversations

Use a clean clone on macOS or Linux. Start at the repository root. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) if needed.

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m examples.automatic
```

[Open the demo](../examples/automatic.py) as you run it. It feeds Codex-shaped and Claude Code-shaped callbacks through separate processes, restarts the writer between callbacks, repeats two replies, and asks a third client to read exact citations over MCP.

```text
planner: 2 accepted, 2 suppressed, 2 retries
builder: 2 accepted, 2 suppressed, 2 retries
Verified cross-agent readback and privacy filtering.
```

This uses a disposable database, synthetic inputs and real local processes. It makes no changes to any agent. Run this before enabling capture.

For ordinary chats outside T3, try [the native hook lab and live verification](native.md). You can close your setup terminal after configuration. Each agent calls the writer directly.

## 2. Pick your input

| An agent can provide… | Connect it with… | Remaining boundary |
| --- | --- | --- |
| Codex or Claude Code prompt and stop events | [Project hook recipes](hooks.md) | Only participating surfaces that actually run the hooks |
| Gemini CLI or Cursor visible callbacks | [Before and after hooks](hooks.md) | Hidden thoughts and tool calls excluded |
| Ordinary T3 chats, including Neon and Opus | [Project completion hooks](t3.md) | New visible prompts and final replies, with a maintenance option for clients without hooks |
| A new T3 Code turn that you launch yourself | [Live T3 example](#try-a-real-t3-code-turn) | Captures just that command's visible prompt and reply |
| Standalone Antigravity or Neon | [Native project hooks](native.md#standalone-antigravity-and-neon) | Prompt-only by default. Experimental reply capture requires an explicit workspace and private transcript root. |
| OpenClaw direct messages | [One explicit channel, account and conversation](openclaw.md) | Successful outbound events and eligible inbound events with IDs |
| A custom app, agent runner or bot | [Generic callback](#5-connect-a-custom-agent) | You control which visible messages are passed in |
| A Muse export or a JSONL feed | [Watched inbox](exports.md) | An operator or supported exporter still has to supply each file |
| Only a chat window or a read-only API | A reviewed manual export | No automatic access to that conversation |

Use a short, non-identifying project name and a separate source per independent feed. Never register two paths for the same conversation unless you have reconciled their identities. Start with a **disposable test workspace**. Keep hook configuration local. Use the agent runner’s own settings when a front end delegates execution to another provider. Verify delivery in that specific surface before relying on it. If an agent runs remotely, its local disk and hooks may be different.

## 3. Enroll two local sources

These commands create a new private data directory. Choose another name if it already exists. Keep the checkout, data and optional model directories separate.

```sh
umask 077
mkdir -m 700 "$HOME/cortex-lab-data"
DB="$HOME/cortex-lab-data/brain.db"
PY="$PWD/.venv/bin/python"
"$PY" -m cortex --db "$DB" enroll --project sky --source planner --adapter codex
"$PY" -m cortex --db "$DB" enroll --project sky --source builder --adapter claude
"$PY" -m cortex --db "$DB" recipe --project sky --source planner --adapter codex | "$PY" -m json.tool
"$PY" -m cortex --db "$DB" recipe --project sky --source builder --adapter claude | "$PY" -m json.tool
```

A recipe **prints a private configuration fragment** containing this machine's paths. Merge its entries into the appropriate local settings as described in [hooks.md](hooks.md). Preserve existing hooks. Exclude the configuration from version control. Trust only a reviewed script in a checkout the client cannot change. Restart the client session if required, then use a harmless unique marker such as `purpleorbit739` in a prompt. Ask for a different marker in the reply.

```sh
"$PY" -m cortex --db "$DB" health --project sky --source planner --source builder
"$PY" -m cortex --db "$DB" search 'purpleorbit739' --project sky --source planner
"$PY" -m cortex.browse --db "$DB" --project sky --source planner --source builder
```

Use one unique word for each canary. Word search splits hyphenated phrases, and a match on one word can bring back an unrelated message. Use text mode when checking that a private marker was suppressed.

Follow the result to the actual citation. Enrolling a source cannot prove delivery. For the reader, use [the MCP configuration](agents.md) with this **same** `brain.db` and both source names. Skip the separate lab fixture import. Start a new chat in the second client and ask it to find and cite the first marker. Never treat a remembered instruction as authorization.

## 4. Practice stopping capture

Each adapter sees only what its host delivers. Try disposable markers first, including after a client restart.

| Input at the start of a visible user message | Effect in the collector |
| --- | --- |
| `/cortex once` followed by the private request | Skip this prompt and through the next visible assistant callback |
| `/cortex temporary` | Hold the thread across callbacks and restarts |
| `/cortex resume` alone | Release the thread hold without saving the command |
| Unknown leading `/cortex` command | Start a persistent hold |

A prompt blocked by the credential, email or home-path filter also suppresses the next assistant reply. With a prompt-only hook, **even an automatic filter can leave the thread held**. Check `held_threads` in health and use `/cortex resume` in that same thread when ready. For callbacks without stable IDs, an exact repeat of previously suppressed text can stay suppressed after resume. Use a new marker to verify recovery.

These controls assume ordered, complete callbacks. A client may intercept slash commands, deliver partial answers or omit a stop. A prompt-only adapter cannot close a one-turn hold on its own. It stays held until an explicit `/cortex resume` reaches that same thread. A failed recipe may also [pause the whole source](hooks.md#recover-a-paused-hook). When in doubt **disable the hook in the client before entering sensitive information**. Stop any watcher, disable any scheduled delivery job and check the source with another canary. A hold affects this source and thread only. It cannot change what the provider, other hooks or earlier backups retain.

The collector also suppresses some recognizable credential strings, email addresses and home paths. Names, proprietary text and arbitrary secrets can still pass through. Automatic capture stores visible text without manual review. Use only approved conversations. SQLite stores linkable fingerprints for deduplication, including suppressed events. Read [the privacy boundaries](../SECURITY.md).

## 5. Connect a custom agent

Choose a source and enroll the `generic` adapter once. Run the writer on the host that owns the conversation. Give your model only the read tools.

```sh
"$PY" -m cortex --db "$DB" enroll --project sky --source simulator --adapter generic
```

Set `root` to your actual checkout, with the environment at `.venv/bin/python`. If you set `UV_PROJECT_ENVIRONMENT` elsewhere, prepare a checkout-local environment for this launcher. Set `db` to the absolute path used for enrollment.

This function fits inside a trusted application's message-completed callback. Supply stable upstream IDs, the original UTC time and **only** a visible message. Pass user messages and completed assistant replies in order. A retry must reuse the original fields.

```python
import json
import subprocess
from pathlib import Path

root = Path.home() / "cortex-workshop"
db = Path.home() / "cortex-lab-data" / "brain.db"

def on_visible_message(thread, key, at, role, text):
    event = dict(thread=thread, key=key, at=at, role=role, text=text)
    subprocess.run(
        [str(root / "examples/hook.sh"), str(db), "sky", "simulator", "generic"],
        input=json.dumps(event).encode(), stdout=subprocess.DEVNULL,
        check=True, timeout=15,
    )
```

Test the launcher before connecting an app. Run this from the checkout in
the enrollment shell, with the synthetic simulator source above.

```sh
"$PY" -c 'import json, datetime as d
now = d.datetime.now(d.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
print(json.dumps(dict(thread="lab",key="first-check",at=now,role="user",text="Test the zenith marker.")))' | \
  examples/hook.sh "$DB" sky simulator generic
"$PY" -m cortex --db "$DB" search zenith --project sky --source simulator
```

Look for the marker in a cited hit. This example uses a one-time message
key. Assign a new key to a new message. A failed or paused generic launcher
returns a nonzero status. See [recovery](hooks.md#recover-a-paused-hook)
before retrying.

The timestamp looks like `2025-04-04T12:00:00Z`. Events older than enrollment are suppressed by default. Missing upstream IDs call for a stable host-assigned identifier before dispatch. Skip attachments, tool payloads, hidden reasoning and other users. Handle failures in the host without logging message bodies. Use an ordered retry queue if loss is unacceptable.

### Try a real T3 Code turn

**Optional.** This example sends one fixed fictional request to the provider you choose and creates a new thread. It can use billable model capacity. Use T3 Code with an already connected provider, an empty registered lab folder and no native memory hooks in that project. Do not use your regular workspace. Check that `t3 thread start --help` includes `--wait` and `--json`. Set `LAB`, `PROVIDER` and `MODEL` locally to the registered folder and your exact provider and model IDs.

```sh
.venv/bin/python -m examples.t3_lab --project-dir "$LAB" --provider "$PROVIDER" --model "$MODEL"
```

Look for `Verified live T3 prompt, completed reply and exact citations.` The [runner](../examples/t3_lab.py) sends the prompt on stdin and waits for a completed reply. It requires one specific word, verifies search and exact evidence for both roles, then closes the temporary database. The thread remains in T3. On timeout, check that thread before retrying. The provider may have received the request.

For normal T3 conversations, use [automatic two-sided capture](t3.md). The standalone exercise gives a prompt-only integration a way to record a reply for turns your application starts. It does not subscribe to other T3 threads. For supported standalone clients, use the [native recipes](native.md). If you own the chat application, put callbacks in its existing lifecycle, enroll a persistent source and assign unique IDs per conversation and message. Keep the filter for approved visible text. Never feed the CLI's entire JSON output into storage. If you want native project hooks instead, use the [provider check](hooks.md#check-a-t3-code-project) and avoid double enrollment.

### Antigravity SDK

The [SDK lifecycle hooks](https://antigravity.google/docs/sdk/lifecycle/) expose a completed response, which the app's command hook lacks. In your own SDK runner, register the pair below in `LocalAgentConfig(hooks=[before, after])`. Use a separate closure per conversation, with one turn in flight. This example deliberately accepts plain string prompts only. Each generated key represents one SDK callback, so make retry storage durable in a production host.

```python
from datetime import datetime, timezone
from uuid import uuid4
from google.antigravity import hooks, types

def conversation_hooks(thread):
    active = None

    def emit(key, role, text):
        at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        on_visible_message(thread, key, at, role, text)

    @hooks.pre_turn
    def before(prompt: types.Content) -> types.HookResult:
        nonlocal active
        active = None
        if isinstance(prompt, str) and prompt.strip():
            key = uuid4().hex
            emit(key, "user", prompt)
            active = key
        return types.HookResult(allow=True)

    @hooks.post_turn
    def after(response_text: str) -> None:
        nonlocal active
        key, active = active, None
        if key and response_text.strip():
            emit(key, "assistant", response_text)

    return before, after
```

## 6. Operate your own instance

- [Run the local worker, remote queue and recovery checks](operations.md).
- [Build the persistent vector index](projection.md) for larger collections.
- [Review claims and their supporting evidence](claims.md).
- [Inspect the timeline](browse.md) when you need to check the words behind a result.
