# Monitoring a local Cortex

From the checkout, activate the workshop environment with `. .venv/bin/activate`.
Run the monitor against one explicitly scoped database and one or more enrolled
sources.

```sh
python -m cortex.monitor --db /absolute/path/cortex-data/sky.db \
  --project sky --source planner --source builder
```

The one-shot command writes compact machine JSON to stdout. Exit status `0`
means `ok`, `1` means `warning`, and `2` means `critical`. The report never
prints message text or event identifiers.

Use foreground polling when a process supervisor should keep the check alive:

```sh
python -m cortex.monitor --db /absolute/path/cortex-data/sky.db \
  --project sky --source planner --watch --interval 30 --change-only
```

`--prometheus` emits text metrics instead of JSON. `--poll-stale-after`,
`--quiet-after` and `--retry-window` are seconds. An optional backup can be checked with
`--backup /absolute/path/cortex-data/sky-backup.sqlite3` and
`--backup-max-age 86400`. The monitor does not create or repair a backup.
Pass `--model-dir /absolute/path/model` when checking local vector coverage.
`--qdrant http://127.0.0.1:6333` is optional and requires `--model-dir`. The
Qdrant check compares receipts with a filtered point count from that loopback service.

## Report contract

The Python API is read-only:

```python
from cortex.store import Store
from cortex.monitor import report

with Store(database, readonly=True) as store:
    health = report(store, "sky", ["planner", "builder"])
```

The returned object has `status` (`ok`, `warning`, or `critical`) and a
`sources` list. Each source has `source`, `current`, `status`, `issues`, and
`details`. Details contain counters and timestamps, plus local vector counts
when the `cortex_vectors` table exists. They exclude message bodies and event
identifiers.

The monitor distinguishes these conditions:

| Issue | Meaning |
| --- | --- |
| `missing_source` | No enrollment and no current records exist for this project/source. |
| `import_only` | Records exist without an enrolled collector. This is expected in the lab. |
| `empty_source` | The source is enrolled but has no active current records. |
| `quiet` | Records exist, but the newest observed event is older than `quiet_after`. |
| `stale_poll` | An export watcher has no recent `last_check`, or has never been checked. |
| `retries` | A retry was recorded within `--retry-window` (default 3600). The cumulative counter alone never warns. |
| `hook_paused` | The installed hook needs [operator recovery](hooks.md#recover-a-paused-hook). |
| `qdrant_surplus` | Extra points may be awaiting reconciliation after an edit or interrupted upload. |
| `failed` | The latest hook or export scan failed and has not recovered. |
| `held` / `pending` | Privacy holds or queued deliveries exist for this scope. |
| `vector_backlog` | Active current rows exceed locally projected vectors. |
| `search_canary` | A scoped local FTS search could not find its own sample row. |
| `evidence_canary` | Exact scoped evidence readback failed for the sample row. |
| `qdrant_backlog` | The optional Qdrant coverage adapter reports indexed rows behind current rows. |
| `qdrant_unavailable` | A configured optional Qdrant coverage adapter failed. |
| `qdrant_loss` | Local receipts exceed the remote point count or remote loss was detected. |

`search_canary` and `evidence_canary` are critical because they test the local
read path end to end. Missing enrollment, a paused hook, an active failure and detected Qdrant point loss are also critical.
The other conditions are warnings unless the optional backup check is missing
or fails. A quiet source is healthy capture history with no recent event. A
stale poll means the collector itself has not reported a recent check.

## Failures and retries

A failed `hook` callback or `watch` scan records its outcome in the additive
`feed_state` table. Only enrolled sources get a row. An older database gains the table on its
next write. The monitor reads it, when present, as `details.failure`:

| Field | Meaning |
| --- | --- |
| `active` | The latest attempt failed. A later successful hook or a clean scan clears it. |
| `stage` | `hook` or `export`. |
| `reason` | A fixed code: `unreadable`, `oversize`, `malformed`, `unsupported`, `changed`, `rejected` or `error`. |
| `since` | When the current failure streak began, or `null` once recovered. |
| `last_failure` / `last_success` | UTC times of the latest outcomes. They stay after recovery. |
| `failures` | Cumulative failed attempts. It is history, not an alert. |

The state never holds exception text, payload content, file names or event
identifiers. The diagnostic `hook` CLI exits nonzero. The installed [host launcher](hooks.md#recover-a-paused-hook) pauses capture separately. A clean scan of an empty
inbox counts as recovery, since the scan reached every file.

A failed hook cannot weaken a privacy hold. When the callback parsed, the
collector reapplies only a stricter mode for its thread. It ignores a failed
`/cortex resume`, so send the command again. If the callback would have been
suppressed, its fingerprint is kept so a later retry cannot import the text. A payload that is
too large or malformed names no thread. Nothing can be held for it, so the
`failed` state is the signal. The containment write is best effort. It can fail
too when the database is locked.

`retries` counts replays the collector recognized and stored nothing for. The
`last_retry` time drives the `retries` warning. A database without
`feed_state` shows the counters but never a retry warning.

The [standalone Antigravity opt-in](native.md#standalone-antigravity-and-neon) adds `pending_replies` and `missed_replies` in health and the monitor details once a turn starts. The first counts open pins. The second counts unsupported replies, special completions and abandoned pins. Alert on increases. Missing callbacks, excluded workspaces, privacy filters and cancellations can also leave gaps. Neither count proves complete coverage.

Callbacks without message IDs (older Claude builds, Gemini and the default Antigravity recipe) need care.

- A callback is a replay only if it matches the latest callback in its thread,
  with the same role and text, within 120 seconds. The window uses the event time when the
  client sends one, and the receipt time otherwise. Otherwise it is a new message, so
  a repeated `yes` after a reply is kept.
- A delayed replay of a message that was accepted, arriving after another callback or
  after the window, is stored again. Duplicates are the cost of not losing real repeats.
- Text that was ever suppressed in a thread (held, `once`, sensitive or before
  the cutoff) stays suppressed for that role and thread. That includes a later genuine
  repeat. Ambiguity resolves toward privacy.
- A replayed `/cortex` command that is still the latest callback within the window is collapsed.
  Any other command callback counts as a new command. A late replay of
  `/cortex once` or a hold just suppresses more. A late `/cortex resume` can still lift a
  newer hold, so the host must deliver commands in order.
- Operational tables keep opaque per-thread fingerprints and sequence numbers,
  never message bodies. A short message such as `yes` can still be guessed from its
  fingerprint by anyone who can read the database.
- In a v0.3 database, an old content-keyed receipt still counts. A skipped one keeps that text
  suppressed. The first matching callback in a thread after the upgrade is treated as a replay of an
  accepted one.

Native message IDs stay idempotent at any delay.

## Coverage and limits

The monitor checks only the supplied project and sources. It runs SQL joins on
current, non-withdrawn heads, probes the most recently inserted current row through FTS5, and
reads one exact citation for each source with a current row. It does not inspect
transcripts, scan directories, call a provider, send a delivery, or install a
service. A canary proves that one local row is readable. It does not prove that
all upstream turns arrived, that a hook is still registered, or that a quiet
source is complete.

Local vector counts are based on current rows joined to `cortex_vectors`. If a
store exposes a configured `qdrant` value, the monitor calls the optional
`cortex.qdrant.coverage(store, project, sources)` adapter and reports its
`current`, `indexed`, `remaining`, and remote health counters. Remote states
`unavailable` and `unknown` produce `qdrant_unavailable`, while `loss-detected`
produces `qdrant_loss`. Without that configured value, no Qdrant request is
made.

Monitoring is deliberately read-only. Use a separate, reviewed backup job and
an explicitly enrolled source-specific hook command to change data.

## Publish a local metrics snapshot

I check a one-shot JSON report first. For a private [Prometheus Node Exporter textfile collector](https://github.com/prometheus/node_exporter#textfile-collector), point `METRICS` at its protected directory. Make sure only the intended collector account can read the file. An atomic rename keeps a scraper from seeing partial output.

```sh
umask 077
tmp="$(mktemp "$METRICS/cortex.XXXXXX")" || exit 1
rc=0
.venv/bin/python -m cortex.monitor --db "$DB" --project sky --source planner --source builder \
  --model-dir "$MODEL" --qdrant "$Q" --prometheus >"$tmp" || rc=$?
if grep -q '^cortex_monitor_status{' "$tmp"; then
  mv "$tmp" "$METRICS/cortex.prom"
fi
printf 'monitor exit %s\n' "$rc"
```

Run from a timer if desired. Watch the file age too. An old success can outlive a stopped monitor. A reasonable first alert is a persistent critical state (`cortex_monitor_status == 2`), an active `cortex_source_failing`, or a file older than two checks. Investigate a growing `cortex_qdrant_remaining` separately. A service outage and a backlog can coexist. A callback source that has gone quiet needs a harmless end-to-end test. A watcher with a stale heartbeat needs a process check.
