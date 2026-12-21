# Pass the dome decision between agents

I use a tiny fictional observatory to show how a second agent can pick up a decision without guessing. The planner chooses a dome rain sensor, rejects a cloud camera trigger, and leaves a restart check open. The builder carries that decision forward and names the unfinished check. A star map poster sits in the same project as a decoy topic.

Start at the repository root with Python 3.11 or newer. The database below is a disposable local file. I use the visible invented messages in `examples/sky.jsonl`.

```sh
DB="$(mktemp -d)/sky-lab.db"
python -m cortex --db "$DB" ingest examples/sky.jsonl
python -m cortex --db "$DB" context 'dome rain sensor' --project sky --source planner --source builder --budget 2400
```

Each command prints JSON. In the context result, I look in `hits` for `sensor-decision` from `planner` and `next-check` from `builder`. The first says the dome rain sensor closes the dome and rejects the cloud camera proposal. The second says a wet-sensor restart still needs a test. The poster message may be in the database, but it does not answer the dome question.

I copy an `event_id` and `revision` string from one context hit and read its complete message back.

```sh
python -m cortex --db "$DB" evidence EVENT_ID REVISION --project sky --source planner --source builder
```

Replace `EVENT_ID` and `REVISION` with the exact values in your JSON. For `sensor-decision`, the evidence `text` should match that line in the JSONL file exactly. Repeat with `next-check` to verify the open work.

I narrow the view to see what the planner alone knew.

```sh
python -m cortex --db "$DB" context 'dome rain sensor' --project sky --source planner --budget 2400
```

Every returned hit should have `source` set to `planner`. This view cannot establish that the builder completed a test. Remove `--project sky` once. The CLI must reject the request because project scope is mandatory. Restore it and try the query `violet` with only `--source builder`. Expect zero hits because the planner owns the poster conversation. A search result needs its project, source, and full evidence before I use it as a handoff.

Run the self-check from the repository root. It builds a temporary database, adds an invented garden decoy, checks both sources, checks a planner-only view, and reads exact evidence back.

```sh
python examples/check_handoff.py
```

## Finish one open task

Leave the fixture untouched. Import this fictional result into your temporary database. Use a fresh key because a new observation deserves its own citation.

```sh
python -m cortex --db "$DB" ingest - <<'JSONL'
{"project":"sky","source":"builder","thread":"dome-build","key":"restart-result","role":"assistant","at":"2025-04-04T09:00:00Z","text":"Simulation result: the dome stayed closed on a wet restart."}
JSONL
python -m cortex --db "$DB" search 'simulation result' --project sky --source builder
```

Check the timestamp and the exact evidence. The earlier message was accurate when it reported the open task. The new message adds a result for the simulation. It cannot establish that a physical observatory was tested.

Next, [build the store](build.md) or [connect two clients](agents.md).
