# Capture both sides outside T3 Code

For a first installation, I recommend [the Codex walkthrough](codex.md). It includes an optional one-time import of earlier conversations.

You can keep opening your agent the usual way. Install its two project hooks once. The client starts a short local command when the prompt arrives and another when the answer finishes. Each writes to the same private SQLite database. You can close the setup terminal. There is no separate chat program, file watcher or listening server for these hooks.

Use [T3 completion hooks](t3.md) for chats inside T3. Keep the two routes in separate workspaces so each conversation has just one writer. I prefer [local hosting](hosting.md). With a [Droplet](hosting.md#optional-droplet), the hooks still run beside the agent. Forwarding the local queue is a separate opt-in step.

## 1. Try it without any accounts

From a clean checkout on macOS or Linux, run

```sh
uv sync --locked --all-extras --python 3.12
PY="$PWD/.venv/bin/python"
"$PY" -m examples.native
```

Look for five passes. [The lab](../examples/native.py) calls each generated launcher from a different working directory. It supplies fictional events, repeats the answer and verifies two unique citations in the same thread. All files are temporary. This checks the writer and recipes. Step 3 tests whether your particular client actually delivers the events.

## 2. Connect one project

Start with a trusted, disposable project outside this checkout and a private data directory. Review the commands. These settings let the host save future visible text. Names and confidential details can pass the filters. Keep the settings out of Git. Disable capture before sensitive work.

```sh
umask 077
mkdir -m 700 "$HOME/cortex-native-lab"
DB="$HOME/cortex-native-lab/brain.db"
ADAPTER=codex
SOURCE=teacher
"$PY" -m cortex --db "$DB" enroll --project sky --source "$SOURCE" --adapter "$ADAPTER"
"$PY" -m cortex --db "$DB" recipe --project sky --source "$SOURCE" --adapter "$ADAPTER" | "$PY" -m json.tool
```

Use a new directory on the first run. For the next client keep `DB`, set another `SOURCE` and change `ADAPTER`. Repeat only the last two commands. A source is an opt-in boundary. Never reuse one across unrelated projects or clients.

| Adapter | Merge into this local project file | What to enable |
| --- | --- | --- |
| [codex](https://developers.openai.com/codex/hooks) | `.codex/hooks.json` | `UserPromptSubmit` and `Stop`. Review and trust the exact commands in `/hooks` for a trusted project. |
| [claude](https://code.claude.com/docs/en/hooks) | `.claude/settings.local.json` | `UserPromptSubmit` and `Stop`. Named top-level sessions work. Child events stay excluded. |
| [gemini](https://geminicli.com/docs/hooks/reference/) | `.gemini/settings.json` | `BeforeAgent` and `AfterAgent` |
| [cursor](https://cursor.com/docs/agent/hooks) | `.cursor/hooks.json` | `beforeSubmitPrompt` and `afterAgentResponse` |
| [antigravity](https://antigravity.google/docs/hooks/) | `.agents/hooks.json` | Use the [extra scope options](#standalone-antigravity-and-neon) below for replies. |

Merge the printed arrays with any existing settings. Preserve unrelated hooks. The paths in the output belong to your machine. Keep a copy of the previous settings privately and exclude the local file from version control before editing it. Confirm the host loaded both commands. Start a fresh session in that project. The [adapter reference](hooks.md) explains the individual fields, replay limits and missing replies.

For [OpenClaw](openclaw.md), install the message handler for one approved direct conversation. Use the [generic writer](automatic.md#5-connect-a-custom-agent) in other applications with message callbacks. An MCP connection alone provides reads. For a client without a completion event or approved data interface, use [reviewed exports](exports.md). The workshop cannot watch arbitrary chat windows.

## 3. Verify your client

```sh
"$PY" -m examples.native --challenge
```

Keep the ten-character code. Paste only the second line as a new prompt in the client. The expected answer combines two fragments so a search cannot pass by finding the question twice. Wait for the complete reply. Replace `CODE` with the printed code.

```sh
"$PY" -m examples.native --check CODE --db "$DB" --project sky --source "$SOURCE"
"$PY" -m cortex --db "$DB" health --project sky --source "$SOURCE"
```

The check reads only the selected source and prints no stored text. It requires one exact prompt, one exact answer and the same thread. A different answer, duplicate, missing hook or a paused writer fails the check. Inspect the host settings, then use a **fresh** challenge. Repeat after updates and on each client surface. One successful test establishes just that exchange.

Also practice [privacy holds](automatic.md#4-practice-stopping-capture) with made-up words. Some clients intercept slash commands, omit replies or retry a stop after another hook blocks it. Run at most one turn at a time per thread. Disable the hooks if delivery is uncertain.

## Standalone Antigravity and Neon

**Experimental.** The [documented hooks](https://antigravity.google/docs/hooks/) provide the prompt and transcript location. Stop omits final text. This example depends on an observed JSONL layout that can change. Compare a [public description of the fields](https://github.com/baum-ai/agentsessions/blob/main/antigravitytranscript/jsonl.go) with [the workshop checks](../tests/test_antigravity.py). The tests use fabricated files. Compatibility with your live installation requires the challenge above.

Without these two extra options the Antigravity recipe captures prompts only and opens no transcript. For replies, explicitly choose **one** approved workspace and its host's private `brain` directory. Use the CLI example below only if these are your actual locations. For the app or IDE use its own documented root. Never use a shared, untrusted or multi-root workspace.

```sh
SOURCE=orbit
WORKSPACE="$HOME/observatory-lab"
BRAIN="$HOME/.gemini/antigravity-cli/brain"
"$PY" -m cortex --db "$DB" enroll --project sky --source "$SOURCE" --adapter antigravity
"$PY" -m cortex --db "$DB" recipe --project sky --source "$SOURCE" --adapter antigravity \
  --brain-root "$BRAIN" --workspace "$WORKSPACE" | "$PY" -m json.tool
```

Both directories must already exist at their real absolute paths. Keep the brain root owner-only, outside the workshop and the agent workspace. Use a separate private lab profile if the existing directory is shared. Merge the single `cortex-workshop` group with both `PreInvocation` and `Stop` entries into the approved project's `.agents/hooks.json`. Remove a previous prompt-only recipe for that source. No second launcher is needed. Run step 3 with `SOURCE=orbit`.

### How the handoff works

1. `PreInvocation` checks the sole workspace, canonical conversation UUID and matching top-level `rootConversationId`. It compares the reported path against the fixed location `<brain>/<uuid>/.system_generated/logs/transcript.jsonl`. No scanning, full-log sibling, or path taken from an event is used to select a file.
2. On the first invocation Cortex saves the prompt and records the file identity, byte count and prefix digest. It hashes earlier bytes to detect edits. Only the new append is parsed. A missing file is allowed for a fresh conversation only if it later starts with that exact prompt and provides a new reply. The root must be private. Links, other owners and writable shared components are rejected.
3. An idle `NO_TOOL_CALL` Stop with no continuation reads the append. The last step must be an intact `MODEL` / `PLANNER_RESPONSE` / `DONE` with increasing index, UTC time and plain text. Only `content` supplies the answer. Intermediate steps, tool calls, separate thinking fields and metadata cannot supply text. The program waits up to half a second for a delayed flush. Limits are 64 MiB per file and 26 MiB per append.
4. Holds, filtered prompts and control messages skip transcript access for that turn. A successful idle Stop can clear `/cortex once`. Cancellation leaves it held. A later eligible turn can hash earlier file bytes, including private turns, to check integrity. No existing messages are imported. New conversation text stays in the provider's own files regardless of these settings.

Watch `pending_replies` and cumulative `missed_replies` in `health`. Unknown final fields or truncated content can leave a prompt without an answer. Never substitute the preceding tool step. Ambiguous turns, changed files, overlapping events and incomplete writes can [pause the source](hooks.md#recover-a-paused-hook). Rearming after review abandons unresolved pins for that source, records the gaps and preserves privacy holds. A rewind can reuse step numbers. Start a fresh conversation after a rewind. Past records stay in Cortex.

To disconnect, remove only the settings you added, restart the relevant session and confirm that a fresh challenge creates no rows. Disabling a writer leaves existing data and backups in place.
