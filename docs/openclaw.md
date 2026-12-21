# OpenClaw message hook

The example in `examples/openclaw` is a provider-neutral bridge from one
OpenClaw direct conversation to Cortex. It uses an internal hook because that
is the OpenClaw surface for short message observations. OpenClaw describes
`message:received` as an accepted inbound dispatch and `message:sent` as a
delivery outcome where the handler must inspect `context.success`.

The hook is deliberately narrow. Use the exact environment variables in [HOOK.md](../examples/openclaw/HOOK.md), including the absolute trusted launcher path. The channel, account and conversation form one fixed allowlist. The
handler accepts no groups, checks every event against all three routing values,
and accepts outbound messages only when `success` is exactly `true`. Missing
message IDs, conversation IDs, or text are ignored. It does not read a session
store, call a tool, send a reply, or select a target.

After an event passes the allowlist, the handler produces this small generic
record.

```json
{"thread":"conversation-demo","role":"user","text":"...","key":"message-1","at":"2025-04-03T09:01:02Z"}
```

The key is the host message ID, and the timestamp is normalized to whole-second
UTC. The handler invokes the host adapter with `spawn` and `shell: false`.
The host command receives the fixed arguments shown below and only the generic
record on stdin.

```text
examples/hook.sh /absolute/path/cortex-data/sky.db sky assistant generic
```

Enroll the generic adapter in a private directory first. Keep the directory
mode `0700` and keep the SQLite file outside the repository.

```sh
uv sync --locked --all-extras --python 3.12
umask 077
mkdir -p "$HOME/cortex-data"
.venv/bin/python -m cortex --db "$HOME/cortex-data/sky.db" \
  enroll --project sky --source assistant --adapter generic
```

[The host adapter](../examples/hook.sh) passes the message to the generic
writer. The launcher expects the checkout’s `.venv/bin/python`. A failed or [paused source](hooks.md#recover-a-paused-hook) gives the handler a nonzero exit code. Configure the absolute path of that script in the Gateway environment.
Copy the three example files together into a dedicated hook directory named
`cortex-generic-memory` in your chosen trusted OpenClaw workspace's `hooks`
folder. Review the event allowlist and the account's data permissions.
Use `openclaw hooks list` and `openclaw hooks info cortex-generic-memory`
before explicitly enabling the reviewed hook with `openclaw hooks enable cortex-generic-memory`.
Follow the host's reload instructions. Test a fictional exchange and check
`health` and exact evidence. Disable with `openclaw hooks disable cortex-generic-memory`
and verify a second canary is absent.

OpenClaw internal hooks are trusted Gateway code. Review the files before
enabling them, then use OpenClaw's normal hook inspection and enable commands
on the Gateway host. The official documentation also notes that message events
are asynchronous observations without a durable queue or exactly-once
guarantee, so the host adapter must tolerate retries and a process restart.

Run the synthetic contract tests from the repository root.

```sh
.venv/bin/python -m unittest discover -s tests -p test_openclaw.py -v
```

References are the [OpenClaw hooks guide](https://docs.openclaw.ai/automation/hooks),
the [hook-writing reference](https://docs.openclaw.ai/automation/hooks/writing-hooks),
and the [event and context reference](https://docs.openclaw.ai/automation/hooks/event-types).
