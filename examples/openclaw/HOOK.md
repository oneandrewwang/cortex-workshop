---
name: cortex-generic-memory
description: "Send one explicitly allowlisted direct conversation to a local Cortex host adapter"
metadata:
  openclaw:
    events:
      - "message:received"
      - "message:sent"
    requires:
      bins:
        - "node"
---

# Cortex generic memory hook

This is a small trusted OpenClaw internal hook. OpenClaw loads `handler.js`
from this directory. The handler observes `message:received` and
`message:sent`, then does one thing with an explicitly allowlisted direct
conversation. It never sends a message and it never chooses a destination.

Set all of these values in the Gateway host environment before enabling it.

```text
CORTEX_ALLOW_CHANNEL=<one channel id>
CORTEX_ALLOW_ACCOUNT=<one account id>
CORTEX_ALLOW_CONVERSATION=<one direct conversation id>
CORTEX_DATA_DB=<absolute path to the private SQLite file>
CORTEX_PROJECT=sky
CORTEX_HOOK_PATH=/absolute/path/cortex-workshop/examples/hook.sh
```

The host command receives four arguments in a fixed order.

```text
examples/hook.sh /absolute/path/cortex-data/sky.db sky assistant generic
```

The handler starts that executable with `shell: false` and writes one compact
JSON object to its stdin. The object has only `thread`, `role`, `text`, `key`,
and whole-second UTC `at`. Child stdout and stderr are ignored. The adapter
must validate and ingest that object. It should not print message bodies.

Create the private enrollment directory with mode `0700`, then enroll the
generic adapter with the Cortex CLI before accepting any real events.

```sh
uv sync --locked --all-extras --python 3.12
umask 077
mkdir -p "$HOME/cortex-data"
.venv/bin/python -m cortex --db "$HOME/cortex-data/sky.db" \
  enroll --project sky --source assistant --adapter generic
```

Test with the synthetic cases in `tests/test_openclaw.py`. An OpenClaw hook is
trusted Gateway code, so review it before enabling it. The documentation says
internal hooks are asynchronous message observations and do not provide a
durable queue or exactly-once delivery. Treat the record key as an idempotency
key in the host adapter and keep the side effect bounded.
