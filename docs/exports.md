# Import reviewed exports

Moving to Codex? [Export once, import the history you need and enable Codex hooks](codex.md). No ongoing ChatGPT connection is needed.

Keep the original private. Review the visible text and give the parser a copy. The parser returns visible user and assistant turns. It never logs raw
payloads, extracts files, writes an archive, or calls a model.

## Supported formats

`FORMATS` is deliberately small.

* `chatgpt` accepts a sanitized `conversations.json` or a ZIP containing one.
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
python -m unittest tests.test_exports -v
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

The parser accepts at most 16 MiB of input and 10,000 turns. Each archive member is limited to 8 MiB and total uncompressed size to 16 MiB. For larger downloads, prepare small reviewed JSONL batches outside the checkout. A provider's full ZIP may exceed these limits. ZIP member paths cannot escape
their archive, and a ZIP must contain exactly one matching conversations file
or manifest. Text is limited to 4 MiB of UTF-8 per turn, matching the store.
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

The parser is standard-library-only. It is a clean-room format boundary for the
teaching repository, not a compatibility promise for every future export
revision. Add a new fixture and a regression test before extending a format.
