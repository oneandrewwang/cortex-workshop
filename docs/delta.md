# Antigravity response delta

Inside T3 Code you can [capture both sides of Neon conversations](t3.md) directly. For standalone clients, try the [experimental native project hooks](native.md#standalone-antigravity-and-neon) first. The manual method below is for a host that already supplies a normalized file.

The Antigravity `PreInvocation` hook delivers the user's prompt, but the
[public hook schema](hooks.md) has no final assistant text. `cortex.delta` is an
optional, forward-only companion for operators who already have a private
per-conversation JSONL file in the shape below. It adds only the final visible
response, to the same thread the prompt hook uses.

It is off by default. Nothing runs unless your own trusted wrapper calls it.

## What it accepts

The operator names one file and one conversation on the command line. The tool
never reads stdin, takes a path or conversation from a payload, scans a
directory, or stores a path.

```sh
python -m cortex.delta --db ~/cortex-lab-data/brain.db --project sky \
  --source agy --file ~/agy-private/CONVERSATION.jsonl \
  --conversation CONVERSATION_ID pin
```

- `--source` must already be enrolled with `--adapter antigravity`, the same
  source as the prompt hook.
- `--conversation` is the exact `conversationId` the prompt hook sees. Use the
  same spelling and case, or the two sides land in different threads. Dots,
  slashes and whitespace are refused.
- `--file` must be a visible `.jsonl` regular file, mode `600`, owned by you,
  with one hard link, in a `700` directory outside the checkout. Symbolic links
  are refused.

Only one record shape can become an event:

```json
{"type":"PLANNER_RESPONSE","source":"MODEL","status":"DONE","step_index":7,
 "created_at":"2025-01-02T12:00:00Z","content":"Visible final text."}
```

The record must have exactly these six fields. `step_index` is a non-negative
integer, `created_at` is UTC with a `Z` suffix (fractional seconds are dropped),
and `content` is a nonblank string of at most 4 MiB of UTF-8. Other record
types, such as user input or tool calls, are read only to decide whether the
response was final, and their contents are never stored. This shape is a contract
you choose. It is not a documented Antigravity file format.

## Pin and stop

`pin` records the file's device, inode, end offset, and a SHA-256 of everything
before that offset. It stores these under a hashed ID derived from the project,
source and conversation. Anything already in the file stays out of Cortex. It
refuses a file that ends in a partial line, or a file pinned to another
conversation.

`stop` checks the pin and then reads only complete lines appended since the
pin. It emits at most one response, and only when all of these hold:

- the last complete record of the delta is a qualifying `PLANNER_RESPONSE`;
- no `PLANNER_RESPONSE` in the delta has extra fields such as hidden thinking,
  a non-`DONE` status, a non-`MODEL` source, nested content, or a bad time;
- no line is a JSON array or another non-object;
- response step indices in the delta are unique and increasing;
- the step is newer than the last step this pin emitted.

Anything else is skipped and counted, never guessed. A trailing partial line is
held for the next `stop`. An invalid JSON line stops the run without advancing
the pin.

`stop` refuses to read if the file was replaced (new device or inode),
shortened, rewritten before the pin, or hard linked. Stored pin state must have
exactly the expected fields and its own ID. A replaced file cannot be re-pinned
under the same source and conversation. Choose a new source.

The response goes through `capture.capture` with the native key `step:N`, so
the existing privacy controls and enrollment cutoff apply. A `/cortex once` or
hold set by the prompt also covers the response. If `stop` captured but failed
to save the pin, a retry reports the event under `retries` and stores nothing new.
The same step with different text is skipped later.

Output is a JSON object of counts and `held`. It never includes message text or
the file path.

## Operator-controlled invocation

Run one wrapper per conversation, with one turn in flight. Fix the file and
conversation in the wrapper itself:

```sh
#!/bin/sh
set -eu
cd "$HOME/cortex-workshop"
delta() {
  python3 -m cortex.delta --db "$HOME/cortex-lab-data/brain.db" --project sky \
    --source agy --file "$HOME/agy-private/garden.jsonl" \
    --conversation garden-example "$@" >/dev/null
}
delta pin
# Run one Antigravity invocation for this conversation here.
delta stop
```

If your host lets you register a trusted Stop callback that you control, point it
at a fixed copy of this wrapper's `stop` line for that one conversation. Do not
forward any path, conversation ID, or other field from the callback payload, and
discard its stdin. Antigravity documents a Stop event and transcript location. The internal
records have no guaranteed schema. This manual command accepts only the
normalized six-field contract above. Keep these routes on separate sources.

Failures print a short reason without the path. Log only the exit status in
the host.
