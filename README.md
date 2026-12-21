# Cortex Workshop

**Build one local memory for all your agents.** I’ll take you from eight fictional messages to automatic capture, multilingual search with Qdrant, a separate historical archive, monitoring and a web reader. Each agent can quote the exact evidence behind a decision.

**[Start with Codex →](docs/codex.md)** I recommend Codex for everyday work. If you have older ChatGPT conversations, export them once and keep the ones you need in a separate, searchable archive. New Codex prompts and replies flow into Cortex through project hooks.

**[Build the full system →](docs/full-stack.md)** · [Try the search UI](docs/search.md) · [Connect a new agent](docs/automatic.md)

I recommend hosting locally. You can also [run it on a DigitalOcean Droplet](docs/hosting.md#optional-droplet) with SSH access.

> **Try this question**
>
> Why did we choose a rain sensor over a camera, and what still needs testing?

The planner rejected the camera because dark clouds alone don't establish rain. The builder still needs to restart the simulator while the sensor is wet. Those details live in **different conversations**. I'll show you how to get both back without feeding either agent the entire transcript.

[Automatic capture](docs/automatic.md) · [Run the lab](docs/lab.md) · [Build it from scratch](docs/build.md) · [Connect agents](docs/agents.md) · [Local or Droplet](docs/hosting.md) · [Try semantic search](docs/hybrid.md)

**[What the workshop reproduces](docs/review.md)** · [Capture both sides in T3](docs/t3.md) · [Capture outside T3](docs/native.md) · [Integration checks](docs/review.md#integration-checks) · [Give each client its own permissions](docs/readers.md#issue-limited-web-keys) · [Recover a paused hook](docs/hooks.md#recover-a-paused-hook)

## Your first handoff

Clone the repository using GitHub’s **Code** menu. I use a Mac or Linux machine and start a terminal in the folder containing `pyproject.toml`. Keep that terminal open for the rest of this guide.

**Starting fresh?** [Install uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands. They prepare a project-local Python environment with the reader, MCP and both vector backends. Model weights and the Qdrant server are separate, optional downloads.

```sh
uv sync --locked --all-extras --python 3.12
. .venv/bin/activate
python examples/check_handoff.py
```

Already have Python 3.11+ with SQLite FTS5? You can try the first lesson with just `python3 examples/check_handoff.py`. Use your working interpreter wherever this guide says `python`. For the rest of the workshop, run the setup above. In a new terminal, return to the checkout and run `. .venv/bin/activate` again.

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

## Search the conversations yourself

Use an interactive terminal for the temporary key. In a script or a remote shell without a terminal, run `python -m examples.reader_lab` instead. It checks authenticated search and transcript readback on a disposable port without printing a key.

```sh
python -m cortex --db "$DB" web --project sky --source planner --source builder
```

Open [the local reader](http://127.0.0.1:8765/) and enter the temporary key from your terminal. Search for `camera` and open a result to see the thread. Stop with Ctrl+C. If the port is busy, add `--port 0` after `web` and use the address it prints. The [full walkthrough](docs/full-stack.md) adds meaning search, an explicit History switch and a health check you can repeat.

## Let the agents write their own handoffs

Once you trust the local lab, try the entire capture path with simulated callbacks. You don't need real chat history, API keys, agent accounts or a server.

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m examples.automatic
.venv/bin/python -m examples.native
.venv/bin/python -m examples.codex_migration
```

Two fictional providers deliver prompts and replies. A private exchange stays out of the index. Replayed callbacks are deduplicated. A third client verifies both agents’ evidence over MCP. The second lab checks five generated hook recipes, including duplicate replies. The third starts with a fictional ChatGPT ZIP, imports one selected conversation twice, captures a new Codex exchange and verifies that only an explicit history request can retrieve the old answer.

| Connect | How |
| --- | --- |
| Codex (recommended) | [Set up automatic capture and read back earlier decisions](docs/codex.md) |
| T3 Code, including Neon and Opus | [Capture both sides automatically](docs/t3.md) in ordinary chats with a project completion hook |
| Claude Code, Gemini CLI, Cursor | [Capture prompts and replies in ordinary chats](docs/native.md) with the client’s own hooks |
| Standalone Antigravity, including Neon | [Opt in to automatic replies](docs/native.md#standalone-antigravity-and-neon) with a scoped transcript hook. Experimental, tested with synthetic files. Default collects prompts only. |
| OpenClaw | [Allowlist one direct conversation](docs/openclaw.md) |
| Custom agents | [Send one visible message on stdin](docs/automatic.md#5-connect-a-custom-agent) |
| Muse, JSONL | [Watch a private inbox](docs/exports.md) for supplied exports |

**[Start the automatic capture guide →](docs/automatic.md)** Each source is opt-in. A hook needs a host that emits events. A watched directory needs an exporter. Nothing scans your home directory or installs itself.

## What you're building

```mermaid
flowchart LR
  P[Planner] --> R[Enrolled capture or reviewed import]
  B[Builder] --> R
  R -->|Visible messages| S[(SQLite revisions)]
  S --> C[Current messages in scope]
  C --> F[FTS5]
  C -. optional .-> V[E5 and Qdrant or local vectors]
  F --> H[Rank and fit citations]
  V --> H
  H --> M[Read-only MCP, CLI and web]
  A[(Separate archive)] -->|Explicit history request| M
  S --> N[Health checks]
  V --> N
  S -->|Check an exact revision| M
```

| Lesson | What to try | Where to read the code |
| --- | --- | --- |
| 1 · Capture | Give the same message to the importer twice | [records.py](cortex/records.py) |
| 2 · Correct | Change a decision and check the old citation | [store.py](cortex/store.py) |
| 3 · Retrieve | Put an upper bound on prompt size | [retrieval.py](cortex/retrieval.py) |
| 4 · Connect | Give two agents different views of one database | [mcp_server.py](cortex/mcp_server.py) |
| 5 · Compare | Find “restart” with “reboot” and measure a false positive | [hybrid.py](cortex/hybrid.py) |
| 6 · Index | [Build and recover a local Qdrant index](docs/qdrant.md) | [qdrant.py](cortex/qdrant.py) |
| 7 · Archive | [Trace an old quote to the input file](docs/history.md) | [history.py](cortex/history.py) |
| 8 · Monitor | [Check capture, retrieval and backup health](docs/monitoring.md) | [monitor.py](cortex/monitor.py) |
| 9 · Read | [Follow citations through a paged transcript](docs/search.md) | [search_server.py](cortex/search_server.py) |
| 10 · Continue | [Build a focused handoff](docs/continuity.md) | [continuity.py](cortex/continuity.py) |

## Connect two clients

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) for the optional Model Context Protocol (MCP) adapter. These clients speak real MCP over standard input and output. They're small scripts, so you can inspect each request without paying for model calls.

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m examples.two_agents
.venv/bin/python -m unittest discover -s tests -v
```

The [agent guide](docs/agents.md) covers Codex, Claude Code, generic stdio clients and a Python integration for agents without MCP. Use the same database for trusted agents that should share knowledge. Give each process only the sources it needs.

## Run beyond the demo

- [Inspect a cited timeline](docs/browse.md) in your terminal and [record reviewed facts](docs/claims.md) with exact supporting evidence.
- [Index larger collections](docs/projection.md) with persistent vectors and bounded background work.
- [Operate the system](docs/operations.md) with privacy holds, coverage checks, login jobs, an optional SSH delivery queue and a recovery drill.

## Where to run it

**I recommend local hosting.** Keep the file on your own computer, outside the repository and cloud sync. A client starts its own reader when needed. For multiple computers, a [DigitalOcean Droplet over SSH](docs/hosting.md#optional-droplet) can hold the same file. No public Cortex port is necessary.

## Before you import your own messages

Read the [privacy and trust boundaries](SECURITY.md). Automatic capture saves future visible text from enrolled clients. Turn off capture before discussing private material. Review exports before supplying them. A connected cloud agent can still send retrieved text to its provider. A stored message never authorizes an action.

This teaching implementation assumes one trusted operator. SQLite contains plaintext, vectors are sensitive and archival raw-byte retention is opt-in. Start with fictional data. The [reader guide](docs/readers.md) explains which of the ten read tools you can enable. The workshop includes no personal agent configuration or production data.

[MIT license](LICENSE) · [Test and contribute](CONTRIBUTING.md)
