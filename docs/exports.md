# Import reviewed exports

Moving to Codex? [Export once, import the history you need and enable Codex hooks](codex.md). No ongoing ChatGPT connection is needed.

## Prepare a private review

Use a private directory outside any checkout. Set `EXPORT` to a local ZIP or a UTF-8 JSON array. From the installed workshop root, try the following.

```sh
umask 077
DATA="$(mktemp -d)"
EXPORT="$HOME/Downloads/export.zip"
.venv/bin/python -m cortex.prepare "$EXPORT" --out "$DATA/review"
```

This step stops before import. It reads only the named download, skips attachments and writes private plaintext under a new directory. Keep free space for the review files. Check the counts before proceeding.

- `warnings` asks you to check for a missing part zero if the ZIP starts at part one. A gap between parts always stops preparation. Compare the series with the original download before importing.
- `parts` counts conversation files. `conversations` counts every entry in order, including empty drafts. `empty` counts selected entries with no visible text.
- `messages` counts lines across `files` review batches. In `index.tsv` each conversation number maps to an inclusive range of lines in a batch. All numbers start at one. The index leaves out titles and message text.
- `flagged` counts lines that match common credential, email or home path patterns. `flagged_lines` gives their line numbers in that file. Read every line privately. The check can miss personal data.
- `--only 1 4` selects entries 1 and 4 from the same unchanged download. `excluded` counts unselected entries. Use a new output directory. Make redactions in the final files because each run starts with the original text.
- A missing timestamp stops preparation by default. To keep the dated messages from the same conversation, use `--skip-undated`. Check `skipped_undated`. This skips only messages with a missing or null time. Cortex never guesses when a message was sent.
- To omit entire invalid conversations, use `--skip-invalid` and check `skipped_invalid`. A broken branch or an invalid date can cost the entire conversation. Malformed JSON or a broken ZIP stops the whole run.
- Check `omissions.tsv` whenever either option omits anything. It lists the affected conversation numbers, what was left out and how many. Repeat your chosen flags when selecting a subset. Review incomplete exchanges carefully before relying on the remaining messages.

Each `review-*.jsonl` holds up to 10,000 turns or 16 MiB. Whole conversations stay together. Edit `text` or remove an entire line before [importing one approved batch at a time](codex.md#optional-one-time-import) with `--format jsonl`. The recorded input hash identifies that reviewed batch. The original ZIP, any previous batches and their backups remain sensitive.

Preparation accepts a regular file up to 4 GiB, up to 1 GiB of uncompressed conversation JSON, and at most 100,000 ZIP entries including attachments. Each conversation must fit in 32 MiB of JSON, 10,000 branch nodes and one output batch. If the ZIP exceeds the limit, choose individual conversation JSON files locally and review each separately. Check that all expected parts are present. The parser cannot detect a missing final part.

## Supported formats

`FORMATS` is deliberately small.

* `chatgpt` accepts a reviewed `conversations.json` or a ZIP with that file or one numbered series such as `conversations-000.json` and `conversations-001.json`.
  Parts must be in one directory and numbered consecutively from zero or one.
  Mixed single and numbered files, duplicate numbers and gaps stop the import.
  ChatGPT's [official export guide](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)
  says the download can include a ZIP and conversations in JSON format. The
  parser follows each conversation's `current_node` through its `parent` chain
  and keeps that branch only. It accepts visible `user` and `assistant` text
  messages. Tool recipients, control metadata, hidden messages, non-text
  content, and sibling branches are skipped.
* `muse` accepts a ZIP containing exactly one `manifest.json`. It expects a
  `turns` array. A turn has `turn_id`, `created_at`,
  `role`, `content`, and `channels`. Only `channels: ["main"]` is eligible.
* `jsonl` accepts one generic visible-turn object per line. The teaching schema
  uses `thread`, `turn_id`, `created_at`, `role`, `content`, and
  `channels: ["main"]`. `thread_id`, `conversation_id`, `key`, `message_id`,
  `id`, `text`, `at`, and `timestamp` are accepted aliases for adapters that
  already use those names.

Every returned dictionary has exactly these keys.

```json
{
  "thread": "thread-sky",
  "role": "assistant",
  "text": "The dome stays closed during rain.",
  "key": "turn-002",
  "at": "2025-01-03T01:02:03Z"
}
```

`thread` and `key` are the native opaque identifiers from the export when the
format provides them. They remain stable across retries. The parser does not
hash or reinterpret them. The import layer later adds the project and source,
then Cortex hashes the address and revision for citations.

## Run the parser tests

The tests use fictional observatory records and never read an export on your
computer.

```sh
.venv/bin/python -m unittest tests.test_exports tests.test_prepare -v
```

## Optional inbox for recurring JSONL or Muse exports

Use this only for a feed that will keep producing reviewed files. A single historical snapshot belongs in [the archive](history.md). For a recurring feed, test one poll in a dedicated owner-only inbox.

```sh
python -m cortex --db PATH watch DIRECTORY \
  --project sky --source planner --format jsonl \
  --since 2025-01-01T00:00:00Z --once
```

The watcher considers only new immutable `.json`, `.zip`, and `.jsonl` files.
After a file is closed and passes the parser, the continuous watcher can import
it immediately. `--once` performs one poll and exits. It requires a format
selected by the operator, rejects a changed file, and preserves the original
outside the Git checkout. A successful parse still needs human review before
you supply the export to the watcher. A missing export is a normal state. This
project does not sign in, poll an account, or silently discover an agent
directory.

## Safety and limits

Direct import accepts at most 16 MiB of input and 10,000 turns. For ChatGPT ZIPs only conversation files count toward the 16 MiB uncompressed limit. For Muse all members count, with a maximum of 8 MiB each and 16 MiB combined. Use [private review](#prepare-a-private-review) for larger ChatGPT downloads. No ZIP entries are extracted. Text is limited to 4 MiB of UTF-8 per turn, matching the store.
Duplicate JSON keys, malformed JSON, missing branch links, cycles, invalid
timestamps, oversize text, and ambiguous archives fail closed. Error messages
do not print message text or identifiers.

ChatGPT exports can include account data and other files. The official guide
warns that downloaded exports may contain sensitive information and recommends
keeping the files secure. Review the conversations before importing a copy into the archive.
An export is a snapshot, so this parser does not prove that it contains every
conversation or that a message is current outside that snapshot.

The accepted branch is a visible text view. Analysis, tool calls, attachments,
resource objects, controls, and channels other than `main` are omitted. An
omitted message is not evidence that it never existed. A malformed visible
branch stops the parse so a partial handoff is not mistaken for a complete one.

The parser uses only the Python standard library. Export formats can change. Add a synthetic fixture and a regression test before extending a format.
