# Use Codex for everyday conversations

I recommend starting new work in Codex. If an older ChatGPT conversation still matters, export your history once and keep the useful parts in a separate Cortex archive. You can ask Codex to look back when you need the original reasoning. Everyday searches stay focused on your new work.

**Starting fresh?** Skip step 1. You can also set up Codex while you wait for the download.

## 1. Export once if you want earlier conversations

In ChatGPT on the web, open your profile and follow **Settings → Data controls → Export data → Export → Confirm export**. Download the ZIP from the notification while signed in to the same account. It can take up to seven days to arrive. The settings download link expires after 24 hours. Check [OpenAI’s export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data) for account eligibility and managed workspaces.

Keep the ZIP private. It can include unrelated account data. Open it locally and find `conversations.json` or the [numbered conversation files](https://help.openai.com/en/articles/9106926-transfer-exported-conversations-between-chatgpt-accounts) in larger exports. Only use records you have permission to keep.

## 2. Set up your local workspace

From the workshop checkout on macOS or Linux, run these commands in one terminal. Choose a fresh data directory outside the checkout. If it already exists, choose another name. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) if needed.

```sh
umask 077
uv sync --locked --all-extras --python 3.12
PY="$PWD/.venv/bin/python"
DATA="$HOME/cortex-work"
mkdir -m 700 "$DATA"
DB="$DATA/current.db"
ARCHIVE="$DATA/history.db"
```

### Optional one-time import

Make a private working copy of the conversations you want in `$DATA/reviewed.json`. Keep a JSON array of whole conversation objects. Remove unrelated conversations and redact sensitive details locally. Preserve the IDs, timestamps, `mapping` and `current_node` links. The [parser](exports.md) follows the active branch and selects visible text. It cannot recognize every personal detail.

```sh
"$PY" -m cortex.history --archive "$ARCHIVE" import "$DATA/reviewed.json" \
  --format chatgpt --project sky --source workbench --location chatgpt-export
```

Check `added`. If the export has several parts, repeat just the import for each reviewed file from that download. Keep each input within 16 MiB and 10,000 visible turns. Split large arrays between complete conversations. [Other limits and formats](exports.md#safety-and-limits) apply. Repeating an unchanged import counts duplicates.

Test with a harmless word from one of the imported conversations. Replace `observatory` in this example. Search results can display private text.

```sh
"$PY" -m cortex.history --archive "$ARCHIVE" search observatory \
  --project sky --source workbench --mode keyword
```

Check that the result has the expected text and `chatgpt-export` provenance. You’re done with the export. Cortex has a historical snapshot. No scheduled export, account connection or inbox watcher is needed. Later chats in the original app stay outside this snapshot.

## 3. Capture new Codex turns

```sh
"$PY" -m cortex --db "$DB" enroll --project sky --source workbench --adapter codex
"$PY" -m cortex --db "$DB" recipe --project sky --source workbench --adapter codex | "$PY" -m json.tool
```

In **the project you work on in Codex**, merge the two printed hook entries into a private `.codex/hooks.json`. Preserve existing entries and keep the generated paths out of Git. Start with a trusted test project. In the Codex CLI, use `/hooks` to review and trust the exact commands. [Codex hook documentation](https://developers.openai.com/codex/hooks) covers project trust and client support.

`UserPromptSubmit` records the visible prompt. `Stop` records the final reply when Codex supplies it. Your usual Codex session calls both commands automatically. You can close the terminal after setup. Disable the hooks before sensitive conversations.

Test one turn before relying on capture.

```sh
"$PY" -m examples.native --challenge
```

Keep the code. Send only the second line in a new Codex chat. When it answers, replace `CODE` below with the code you kept.

```sh
"$PY" -m examples.native --check CODE --db "$DB" --project sky --source workbench
```

Expect two exact messages in the same thread. If verification fails, check [delivery and recovery](hooks.md). Repeat the check for each Codex surface you use.

## 4. Let Codex look things up

The hooks write messages. The [MCP reader](readers.md) lets Codex search them. Add this table to the trusted project's private `.codex/config.toml`, replacing the paths with real absolute paths. See [Codex MCP setup](https://developers.openai.com/codex/mcp). Grant access only to material you are comfortable returning to the model.

```toml
[mcp_servers.cortex]
command = "/absolute/path/cortex-workshop/.venv/bin/python"
cwd = "/absolute/path/cortex-workshop"
args = [
  "-m", "cortex", "--db", "/absolute/path/cortex-work/current.db",
  "serve", "--project", "sky", "--source", "workbench"
]
```

If you imported history and want Codex to read it, insert the following line just **before** the `"serve"` line inside `args`.

```toml
  "--archive", "/absolute/path/cortex-work/history.db",
```

Start a fresh Codex session. Try these questions using words from your own test.

- **Current work** — “Use `cortex_search` to find my new test marker and verify the reply with `cortex_evidence`.”
- **Earlier work** — “Use `cortex_history` with `include_history=true` to find the old observatory discussion. Quote the decision using `cortex_history_evidence` with the same opt-in.”

Both stores use the same project and source labels, so the reader can reach the same work across time. Separate files keep old messages out of ordinary search. Codex can cite the imported text through Cortex. It does not recreate those chats in the Codex thread list.

Once this works, [add another agent](native.md) or [set up the search UI, Qdrant and monitoring](full-stack.md). Keep the workshop’s fictional data in its own files.
