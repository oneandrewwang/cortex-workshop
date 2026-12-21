# Hook adapters

Start with the [standalone setup and two-sided check](native.md). The standard parsers below only use callback fields. The [experimental Antigravity receiver](native.md#standalone-antigravity-and-neon) adds a separate, opt-in file check.

The adapter module turns visible prompt and final-response hook events into one
small record shape. It is a parser only. It does not open transcript files,
inspect directories, infer a project from a path, or accept `source` and
`project` values from an event. Enrollment supplies those values separately.

```python
from cortex.adapters import parse

payload = {"session_id":"opaque-session-id", "turn_id":"opaque-turn-id",
           "hook_event_name":"UserPromptSubmit", "prompt":"..."}
record = parse("codex", payload)
# {'thread': 'opaque-session-id', 'role': 'user', 'text': '...',
#  'key': 'opaque-turn-id', 'at': None}
```

`ADAPTERS` contains `codex`, `claude`, `gemini`, `cursor`, `antigravity`, and `generic`.
Unsupported events return `None`.

## Supported visible events

| Adapter | User text | Assistant text | Thread | Event key | Limits |
| --- | --- | --- | --- | --- | --- |
| `codex` | `UserPromptSubmit.prompt` | `Stop.last_assistant_message` | `session_id` | `turn_id` | Stop text can be absent. |
| `claude` | `UserPromptSubmit.prompt` | `Stop.last_assistant_message` | `session_id` | `prompt_id` if present | Named top-level agents are included. Child `agent_id` events are excluded. |
| `gemini` | `BeforeAgent.prompt` | `AfterAgent.prompt_response` | `session_id` | `None` | Tool, model, notification, and reasoning events are skipped. |
| `cursor` | `beforeSubmitPrompt.prompt` | `afterAgentResponse.text` | `conversation_id` | `generation_id` | `afterAgentThought` is hidden reasoning and is skipped. |
| `antigravity` | `PreInvocation.lastUserInput` or `PostInvocation.lastUserInput` | None | `conversationId` | `None` | The public hook schema exposes the last user input but no final assistant text. `Stop` and tool events are skipped. |
| `generic` | `text` with `role=user` | `text` with `role=assistant` | `thread` | required `key` | Input must contain exactly `thread`, `role`, `text`, `key`, and `at`. `at` must be UTC. |

Identifiers are opaque values from the hook payload. The writer hashes them and incorporates the role into the event identity. A session or conversation
identifier is used for `thread`, never as the sole `key`. When a public event
has no reliable message identifier, `key` is `None`. Only an identical latest callback for that thread and role within 120 seconds normally counts as a retry. A reply between two identical prompts preserves both prompts. Review the [exceptions for suppressed text and upgrades](monitoring.md). Antigravity may invoke a hook more than once per turn. Where a reliable timestamp is absent the collector records receipt time.

The optional `at` value is retained only when `at` or `timestamp` parses as an
explicit UTC ISO 8601 time. Naive local times and non-UTC offsets become `None`.
The generic adapter requires a valid UTC time.

## Hook sources and limits

These public references define the field names used above.

- [Codex hooks](https://developers.openai.com/codex/hooks) documents command-hook stdin, `UserPromptSubmit.prompt`, `Stop.last_assistant_message`, `session_id`, and `turn_id`. Codex also says the transcript path is not a stable hook interface. This adapter never follows it.
- [Claude Code hooks](https://code.claude.com/docs/en/hooks) documents `UserPromptSubmit.prompt`, `Stop.last_assistant_message`, `session_id`, `prompt_id`, `agent_id` and `agent_type`. Subagent and tool events are intentionally excluded.
- [Gemini CLI hook reference](https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/reference.md) documents `BeforeAgent.prompt`, `AfterAgent.prompt_response`, `session_id`, and `timestamp`. Its hook contract uses JSON on stdin and requires silence except for the final JSON output.
- [Cursor hooks](https://cursor.com/docs/agent/hooks) documents project or user `hooks.json`, `beforeSubmitPrompt.prompt`, `afterAgentResponse.text`, `conversation_id`, and `generation_id`. Cursor's hook page distinguishes visible response hooks from `afterAgentThought`.
- [Antigravity hooks](https://antigravity.google/docs/hooks/) documents `PreInvocation` and `PostInvocation` payloads with `conversationId`, `invocationNum`, and visible `lastUserInput`. It does not document a final assistant message field in these hooks, so this adapter captures user text only.

Hook schemas can change. Re-check the linked documentation before enabling an
adapter after an agent update. This project does not claim that these hooks
cover every client mode, cloud run, subagent, or background task. A stop hook
may be absent on interruption or failure, and a client can expose different
hook behavior in desktop and CLI surfaces.

## Generate a configuration for your client

Start with [the two-source enrollment](automatic.md#3-enroll-two-local-sources). For another source, substitute its own short slug and adapter in **both** the enrollment and recipe commands.

```sh
"$PY" -m cortex --db "$DB" enroll --project sky --source reviewer --adapter gemini
"$PY" -m cortex --db "$DB" recipe --project sky --source reviewer --adapter gemini | "$PY" -m json.tool
```

Merge the printed fragment locally. Preserve existing entries. Use the smallest trusted project scope. Do not commit the fragment, as it contains machine-specific paths.

| Adapter | Project configuration | Event selection |
| --- | --- | --- |
| Codex | `.codex/hooks.json` in a trusted project | Review and trust both command hooks |
| Claude Code | `.claude/settings.local.json` | Merge both event arrays under `hooks` |
| Gemini CLI | `.gemini/settings.json` | Add the two agent events under `hooks` |
| Cursor | `.cursor/hooks.json` | Version 1 event arrays |
| Antigravity | `.agents/hooks.json` | One named `PreInvocation` handler by default. The [scoped recipe](native.md#standalone-antigravity-and-neon) adds `Stop`. |

A recipe points at the executable [hook.sh](../examples/hook.sh). The first four arguments are the absolute database path, project, source and adapter. The standalone Antigravity reply recipe also passes a fixed brain root and workspace. It reads one JSON object on stdin. The [host launcher](../cortex/host_hook.py) is silent for Claude and Codex. It prints an empty JSON object for Gemini and Antigravity, or a continue acknowledgment for Cursor. Keep the local virtual environment at `.venv` in the trusted checkout. These recipes target macOS and Linux. The generic adapter is called by your own code or the [OpenClaw example](openclaw.md). For `generic`, the launcher is silent and exits nonzero on failure or while the source is paused. An exit of zero can still mean a privacy suppression or duplicate. Check `health` and read back a unique canary.

Check the installed client's configuration UI and send a synthetic prompt after enabling hooks. A matching `health` count and two verified messages establish prompt and reply capture for that client mode. If the provider doesn't supply both fields, document the gap. The repository never installs hooks for you.

### Check a T3 Code project

For ordinary T3 conversations I recommend [one project enrollment for both sides](t3.md). It uses the provider completion event to read the final answer from T3. Use the following direct provider hooks only if you want their narrower event streams. Never register both writers for the same conversations.

Install the recipe in a new disposable project on the machine **running the provider**. Start a new thread. For Claude Code check both prompt and completion. The default Antigravity prompt hook requires explicit resume after a hold. In T3 use the [project completion recipe](t3.md) for replies. The adapters strip recognized T3 instruction and runtime wrappers from visible prompts. A tool can submit a prompt, so the stored role cannot establish who typed it. Check a new synthetic turn after each client upgrade. If a recognized envelope is damaged, the adapter treats it as a thread hold so that an ambiguous privacy command cannot expose later messages. Verify the client format before resuming. Earlier imports stay unchanged. If your own data already contains injected instructions, review and correct those records and every exported copy separately.

After any update, send a unique word and request a *different* reply word assembled from two fragments. Search each word and check the result role, original text and citation. Test `/cortex once` with a fictional prompt, verify the absence of the private words and resume the thread before sending a new marker. Use a separate source for each provider.

Interactive recipes can exit successfully on malformed input so the agent can continue. Check for `hook_paused`. Conflicting text for the same Codex turn, Claude prompt ID or Cursor generation and role pauses the source too. For Claude Code and Codex, `stop_hook_active: true` marks a continuation requested by a Stop hook. A distinct follow-up is eligible only when the matching prompt or turn ID has an accepted first reply. A private or unidentified first answer keeps the continuation out. For a host with several visible replies per generation, use the [generic adapter](automatic.md#5-connect-a-custom-agent) with a unique stable message ID per reply. Moving the checkout or its `.venv/bin/python` breaks the generated launcher. Recreate the project-local environment and regenerate the recipe before verifying another canary.

## Recover a paused hook

The installed recipe and the diagnostic CLI serve different jobs. Run the CLI
directly with synthetic stdin to see a failure exit code. The installed recipe
serializes callbacks for one source using a private file lock. Before a write
it marks a one-byte state file next to the database. A successful write clears
the marker. A failed callback may have carried a privacy command, so the host
can continue while the source stops collecting. A broken installation that
cannot establish private state exits with an error. Check the monitor for
`hook_paused` and watch for missing canaries too.

1. Disable the affected recipe. Check database access, disk space and the
   adapter's visible fields. Treat any missing callbacks as a coverage gap.
2. Review which conversations still need privacy holds. End affected sessions
   or leave the recipe disabled until capture is appropriate for every active
   thread. This pause covers the installed recipe for the whole source.
3. After review, substitute the exact enrolled project, source and adapter.

```sh
.venv/bin/python -m cortex.host_hook --rearm "$DB" sky planner claude
```

This clears the recipe marker. For a paused standalone Antigravity source it also abandons unfinished pins and counts missed replies. Existing per-thread holds remain.
Re-enable the recipe and check a new harmless prompt and reply in the
monitor, search and exact evidence. No raw input is queued for replay. A pause drops subsequent callbacks without counting them.
The direct CLI bypasses this marker. All callers of `examples/hook.sh`, including custom writers, share the pause for their source.
Keep the database and its private state files together across moves and
restores. Verify holds after a restore before reconnecting any client.
