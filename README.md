# Cortex Workshop

**Build one local memory for all your agents.** Start with eight fictional messages and a SQLite file. Finish with two independent agent clients that can find a decision, quote the exact message behind it and tell you what still needs checking.

> **Try this question**
>
> Why did we choose a rain sensor over a camera, and what still needs testing?

The planner rejected the camera because dark clouds alone don't establish rain. The builder still needs to restart the simulator while the sensor is wet. Those details live in **different conversations**. I'll show you how to get both back without feeding either agent the entire transcript.

[Run the lab](docs/lab.md) · [Build it from scratch](docs/build.md) · [Connect agents](docs/agents.md) · [Local or Droplet](docs/hosting.md) · [Try semantic search](docs/hybrid.md)

## Your first handoff

Use GitHub’s **Code** menu to clone or download this repository. Start a terminal at the repository root with Python 3.11+ and SQLite FTS5. The first exercise needs only the standard library. Use `python3` if that's how you start Python.

```sh
python examples/check_handoff.py
```

If your system Python is older or lacks FTS5, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and try `uv run --locked --python 3.12 python examples/check_handoff.py`.

Look for `"result": "verified"`. That one command creates a temporary database, imports the fictional conversations, checks that a garden project stays out of the results, then follows the two citations back to their original text. No accounts, model or web server required.

To inspect the data yourself, run these commands in the same shell on macOS or Linux.

```sh
umask 077
mkdir -p "$HOME/cortex-data"
DB="$HOME/cortex-data/sky.db"
python -m cortex --db "$DB" ingest examples/sky.jsonl
python -m cortex --db "$DB" context 'dome rain sensor' \
  --project sky --source planner --source builder --budget 2400 | python -m json.tool
```

With a fresh database you'll see five whole messages and `"omitted": 2`. The poster discussion didn't match. Two other messages matched but didn't fit. Try a budget of 256 and watch what happens to the count.

## What you're building

```mermaid
flowchart LR
  P[Planner] --> R[Review visible messages]
  B[Builder] --> R
  R -->|JSONL| S[(SQLite revisions)]
  S --> C[Current messages in scope]
  C --> F[FTS5]
  C -. optional .-> V[Local vectors]
  F --> H[Rank and fit citations]
  V --> H
  H --> M[Read-only MCP or CLI]
  S -->|Check an exact revision| M
```

| Lesson | What to try | Where to read the code |
| --- | --- | --- |
| 1 · Capture | Give the same message to the importer twice | [records.py](cortex/records.py) |
| 2 · Correct | Change a decision and check the old citation | [store.py](cortex/store.py) |
| 3 · Retrieve | Put an upper bound on prompt size | [retrieval.py](cortex/retrieval.py) |
| 4 · Connect | Give two agents different views of one database | [mcp_server.py](cortex/mcp_server.py) |
| 5 · Compare | Find “restart” with “reboot” and measure a false positive | [hybrid.py](cortex/hybrid.py) |

## Connect two clients

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) for the optional Model Context Protocol (MCP) adapter. These clients speak real MCP over standard input and output. They're small scripts, so you can inspect each request without paying for model calls.

```sh
uv sync --locked --extra mcp --python 3.12
.venv/bin/python -m examples.two_agents
.venv/bin/python -m unittest discover -s tests -v
```

The [agent guide](docs/agents.md) covers Codex, Claude Code, generic stdio clients and a Python integration for agents without MCP. Use the same database for trusted agents that should share knowledge. Give each process only the sources it needs.

## Where to run it

**I recommend local hosting.** Keep the file on your own computer, outside the repository and cloud sync. A client starts its own reader when needed. For multiple computers, a [DigitalOcean Droplet over SSH](docs/hosting.md#optional-droplet) can hold the same file. No public Cortex port is necessary.

## Before you import your own messages

Read the [privacy and trust boundaries](SECURITY.md). The workshop accepts only explicit imports. It never scans agent directories. Review text before capture. A connected cloud agent can still send retrieved text to its provider. A stored message never authorizes an action.

This is a teaching implementation for one trusted operator. It uses plaintext SQLite, explicit corrections and a small optional vector scan. Automatic collection, account isolation, durable raw archives, and a production vector service are outside this example.

[MIT license](LICENSE) · [Test and contribute](CONTRIBUTING.md)
