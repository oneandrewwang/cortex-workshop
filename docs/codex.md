# Use Codex for everyday conversations

I recommend starting new work in Codex. If an older ChatGPT conversation still matters, export your history once and keep the useful parts in a separate Cortex archive. You can ask Codex to look back when you need the original reasoning. Everyday searches stay focused on your new work.

**Try it without an account first.** From the checkout root, [install uv](https://docs.astral.sh/uv/getting-started/installation/) and run

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m examples.codex_migration
```

[The rehearsal](../examples/codex_migration.py) builds a fictional two-part ZIP, selects one conversation, checks the repeat import and runs real hook commands with simulated Codex events. It starts two local MCP readers and verifies exactly which messages each can retrieve. Look for three success lines ending with `access limits and exact evidence.` Everything happens in temporary files.

**Starting fresh?** Skip step 1 and the optional import. You can set up Codex while you wait for a download.

## 1. Export once if you want earlier conversations

In ChatGPT on the web, open your profile and follow **Settings → Data controls → Export data → Export → Confirm export**. Download the ZIP from the notification while signed in to the same account. It can take up to seven days to arrive. The settings download link expires after 24 hours. Check [OpenAI’s export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data) for account eligibility and managed workspaces.

Keep the ZIP private. It can include unrelated account data. You can check the ZIP’s contents locally for `conversations.json` or the [numbered conversation files](https://help.openai.com/en/articles/9106926-transfer-exported-conversations-between-chatgpt-accounts) in larger exports. Only use records you have permission to keep.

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

Set `EXPORT` to the location of your downloaded ZIP. You can also give the command one conversation JSON file. Keep it outside the repository. The preparation command reads the conversation files without extracting attachments. It writes editable local files and stops before touching the archive.

```sh
EXPORT="$HOME/Downloads/export.zip"
"$PY" -m cortex.prepare "$EXPORT" --out "$DATA/review"
```

If a missing timestamp stops the run, [review the omission options](exports.md#prepare-a-private-review). Add `--skip-undated` to both preparation commands only if you accept gaps in the conversation. Check `omissions.tsv` for affected conversations.

Check `warnings` and the counts. If numbering starts at `001`, verify that the download is complete before continuing. Open `$DATA/review/index.tsv` privately to see which conversation occupies which lines of each `review-*.jsonl` file. The index points to possible sensitive text under `flagged_lines`. Review **every** message locally. Names, private details and secrets can pass the checks. The files contain plaintext and original identifiers. Keep them out of cloud editors, chat prompts and Git.

Pick the conversations you want to carry forward by number from `index.tsv`. Run preparation again **on the same unchanged download** with a fresh directory. Replace `1` below with a number from the index.

```sh
"$PY" -m cortex.prepare "$EXPORT" --out "$DATA/selected" --only 1
```

List multiple numbers after `--only` to keep more. Review the selected files too. A second preparation starts from the original download, so make redactions in the **final** files. Edit `text` with a local JSON editor or remove an unwanted line. Preserve the identifiers and timestamps for messages you keep. If an identifier contains private information, leave that conversation out. See [preparation limits and errors](exports.md#prepare-a-private-review) if the tool flags an invalid conversation or the download is large.

Import **one reviewed file at a time**. The example takes the first batch of your selection. Check the path before proceeding. Only use the original `$DATA/review` files if you reviewed and approved every line in those files.

```sh
REVIEWED="$DATA/selected/review-00001.jsonl"
"$PY" -m cortex.history --archive "$ARCHIVE" import "$REVIEWED" \
  --format jsonl --project sky --source workbench --location chatgpt-export
```

Confirm `added`, `duplicates` and `withdrawn`. Repeat for the other approved batches. An unchanged rerun adds zero rows. Keep `--location` a short lowercase label. If the check flags a record, redact or remove it first. [Withdrawal hides text but leaves it on disk](history.md#correcting-a-private-import). Protect the original, review files and backups too.

Test with a harmless word from one of the imported conversations. Replace `observatory` in this example. Search results can display private text.

```sh
"$PY" -m cortex.history --archive "$ARCHIVE" search observatory \
  --project sky --source workbench --mode keyword
```

Check that the result has the expected text and `chatgpt-export` provenance. If a phrase within a longer word or sentence gets no match, try `--mode literal` for a case-sensitive substring search. You’re done with the export. Cortex has a historical snapshot. No scheduled export, account connection or inbox watcher is needed. Later chats in the original app stay outside this snapshot.

## 3. Capture new Codex turns

```sh
"$PY" -m cortex --db "$DB" enroll --project sky --source workbench --adapter codex
"$PY" -m cortex --db "$DB" recipe --project sky --source workbench --adapter codex | "$PY" -m json.tool
```

In **the project you work on in Codex**, check whether `.codex/hooks.json` or `.codex/config.toml` is already tracked with `git ls-files -- .codex/hooks.json .codex/config.toml`. If either is tracked, use a fresh private project for this exercise. For untracked files, add `/.codex/hooks.json` and `/.codex/config.toml` on separate lines to the local exclude file reported by `git rev-parse --git-path info/exclude`. Run `git check-ignore .codex/hooks.json .codex/config.toml` and confirm that it prints **both** paths.

Create the project's `.codex` folder if needed and merge the two printed hook entries into a private `.codex/hooks.json`. Preserve existing entries and keep the generated paths out of Git. Start with a trusted test project. In the Codex CLI, use `/hooks` to review and trust the exact commands. [Codex hook documentation](https://developers.openai.com/codex/hooks) covers project trust and client support.

`UserPromptSubmit` records the visible prompt. `Stop` records the final reply when Codex supplies it. Your usual Codex session calls both commands automatically. You can close the terminal after setup. Disable the hooks before sensitive conversations.

Test one turn before relying on capture.

```sh
"$PY" -m examples.native --challenge
```

Keep the code. Send only the second line in a new Codex chat. When it answers, replace `CODE` below with the code you kept.

```sh
"$PY" -m examples.native --check CODE --db "$DB" --project sky --source workbench
"$PY" -m cortex --db "$DB" health --project sky --source workbench
```

Expect two exact messages in the same thread. Even a trailing period changes the expected answer. If either marker is missing, review both commands in `/hooks`. If `hook_paused` is true, disable the hooks and follow [recovery](hooks.md#recover-a-paused-hook) before running `"$PY" -m cortex.host_hook --rearm "$DB" sky workbench codex`. A paused hook can exit successfully without saving anything. Try a fresh challenge after recovery. Repeat the check for each Codex surface you use.

## 4. Let Codex look things up

Complete the enrollment in step 3 first so `current.db` exists. Keep the workshop checkout and its `.venv` in place. The hooks write messages. The [MCP reader](readers.md) lets Codex search them. Add this table to the trusted project's private `.codex/config.toml`, replacing the paths with real absolute paths. See [Codex MCP setup](https://developers.openai.com/codex/mcp). Grant access only to material you are comfortable returning to the model.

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

Start a fresh Codex session. In the CLI, `/mcp` should show `cortex` connected with four tools for current work or six with the archive. Ask for `cortex_status` and check `history_enabled`. If this fails, verify the absolute paths, working directory, trust settings and that both configured files exist. Try these questions using words from your own test.

- **Current work** — “Use `cortex_search` to find the answer containing the single word formed by joining ‘meadow’ and ‘CODE’. Verify the original reply with `cortex_evidence`.”
- **Earlier work** — “Use `cortex_history` with `include_history=true` to find the old observatory discussion. Quote the decision using `cortex_history_evidence` with the same opt-in.”

Both stores use the same project and source labels, so the reader can reach the same work across time. Ordinary searches only read the current file. Codex can cite the imported text through Cortex. The earlier chats stay out of the Codex thread list.

**A new reply can copy an old quote.** When capture is on, text from the archive that appears in a new prompt or final answer can enter the current database. Disable the capture hooks before looking up sensitive material. Leave the archive disconnected if you want to keep that text away from the model.

## 5. Protect the remaining copies

After verifying a citation in Codex, check the original ZIP, any extracted JSON, `$DATA/review` and `$DATA/selected`. The full review still contains the conversations you left out, and earlier files can contain text you redacted later. Keep only the copies you need in protected storage. Remove unwanted copies individually after checking their paths. Consider backups and synced folders too. Leave `current.db` and any active `history.db` in place.

Once this works, [add another agent](native.md) or [set up the search UI, Qdrant and monitoring](full-stack.md). Keep the workshop’s fictional data in its own files.
