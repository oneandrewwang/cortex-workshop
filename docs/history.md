# Search a separate historical archive

The current Cortex database answers from its current heads. This optional
lesson adds a second SQLite file for reviewed snapshots. I create it explicitly,
import one named file, and keep its source hash and record position with every
turn. Nothing scans a provider directory and nothing searches history unless I
choose the archive path.

## Import a reviewed file

The input can be one of the public export formats from [the export lesson](exports.md)
or native reviewed record JSONL. The project and source are assigned by the
operator for export formats. Native records must already carry the same project
and source.

```sh
ARCHIVE="$(mktemp -d)/sky-history.sqlite3"
python -m cortex.history --archive "$ARCHIVE" import examples/history.jsonl \
  --format records --project sky --source planner --location prototype-notes
```

For a one-time ChatGPT import, follow [the Codex setup](codex.md#optional-one-time-import). Muse uses `--format muse`, and generic visible-turn JSONL uses `--format jsonl`.

The archive stores a SHA-256 of the complete input, an operator-selected
provenance slug, the format, and the ordinal of each visible record. It never
stores a filesystem path as public provenance. The original bytes are not kept
by default. Add `--retain-bytes` only when the private archive is the approved
place for that copy.

Use an owner-only archive directory (`700`) and private files (`600`) outside the workshop checkout. At import, Cortex checks visible message text and identifiers for common secrets, email addresses and local user paths. It stops the batch before writing a flagged record. Review and redact the file first. Use `--allow-sensitive` only after checking **every** record for false positives. The override covers the whole file. No pattern check detects all personal data.

## Search with provenance

```sh
python -m cortex.history --archive "$ARCHIVE" search \
  'brass prototype' --project sky --source planner --mode keyword
```

Each hit keeps the normal event, revision, project, source, thread, role, time,
and text fields. It also contains `provenance` with the input hash, location,
format, and record position. `context` is available through the Python
`history.context` function and applies the same byte budget as normal Cortex
briefs.

The modes are deliberately explicit.

* `keyword` uses the SQLite FTS5 index.
* `literal` scans for an exact case-sensitive substring. Try this when a short phrase such as `雨具` is part of a longer word and keyword search misses it. This can take longer on large archives.
* `deep` uses the optional verified local model when `model_dir` is supplied,
  with an exact scan up to 500 messages or an explicitly configured Qdrant index.
  Check `ranking` for keyword fallback when an index or encoder is unavailable.
* `personal` withholds results. A small English pattern check also withholds
  common identity and first-person questions in other modes. It cannot detect
  every such question. Role labels alone never establish authorship.
* `auto` tries keywords first. If a top-three excerpt contains every term, it
  keeps the lexical result. Otherwise it can use the configured local model.

A local vector scan is capped at 500 rows and 4 MiB. With Qdrant, a filtered deep
query sends at most 4,096 matching event IDs to narrow the vector query, then
checks the returned revisions in SQLite. Broader filtered requests use keyword
search and say to narrow the scope. Unfiltered searches retain project and
source boundaries.

Use `--thread`, `--role`, `--after` and `--before` on the CLI to narrow a search. The API accepts `thread`, `role`, `start_at`, `end_at`, `date_from`,
`date_to`, `after`, and `before`. All dates are UTC strings ending in `Z`.

## Add a persistent archive index

Follow [the full walkthrough](full-stack.md) to set up the model and local service. I index each approved archive scope separately after importing. Repeat the first command until `remaining` is zero.

```sh
.venv/bin/python -m cortex.history --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" \
  project --project sky --source planner
.venv/bin/python -m cortex.history --archive "$ARCHIVE" --model-dir "$MODEL" --qdrant "$Q" \
  search precipitation --mode deep --project sky --source planner
```

The input hash refers to the reviewed file. `line` counts visible records from one in parser order. In a ZIP or JSON tree it is an ordinal, not a byte address. The archive records native identifiers and visible text. A location slug avoids leaking a filesystem path. The archive may still contain personal data. Protect it separately. For an offline copy, stop its writers, copy the closed file into protected storage and verify a citation on the copy.

## Read exact evidence

Copy both hashes from a hit. Long records return 8,192 Unicode characters per page. Pass `--offset` with the returned `next_offset` to continue. Use `--limit` for a different page size up to 32,000.

```sh
python -m cortex.history --archive "$ARCHIVE" evidence EVENT_ID REVISION \
  --project sky --source planner
```

## Correcting a private import

An import that changes an existing record fails until you inspect it and
supply the expected current hash. Put only the one updated record in your
reviewed file and keep its project, source, thread and key unchanged.

```sh
python -m cortex.history --archive "$ARCHIVE" import "$CORRECTION" \
  --format records --project sky --source planner --location revised-note \
  --replace-revision "$EXPECTED_REVISION"
```

The write retires the old search entry. An older revision remains attributable and reports `current: false` while its
event has a newer head. A withdrawn event is hidden from exact reads and
search. A project or source outside the requested scope is unavailable.

To hide a mistaken import, take its event ID and current revision from a verified hit and run

```sh
python -m cortex.history --archive "$ARCHIVE" withdraw EVENT_ID REVISION
```

**Withdrawal leaves the text on disk.** Repeat imports count those events under `withdrawn` and keep them hidden, even if you changed the text. Corrections also retain old revisions. If private material must be excluded from the file you serve, stop readers, build a new archive from reviewed and redacted inputs, verify the clean copy, and reconnect only that copy. Keep any old files, retained bytes, backups and indexes protected. Use a separate clean vector index if needed.

The archive has a distinct SQLite application marker. It refuses to open the
current Cortex database as a history archive, which prevents an accidental
mix of current and historical stores. This is an operator-reviewed teaching
layer. It does not infer facts, establish authorship, or make historical text
an instruction.
