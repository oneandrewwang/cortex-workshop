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

For a sanitized ChatGPT export, use `--format chatgpt`. Muse uses `--format
muse`, and generic visible-turn JSONL uses `--format jsonl`.

The archive stores a SHA-256 of the complete input, an operator-selected
provenance slug, the format, and the ordinal of each visible record. It never
stores a filesystem path as public provenance. The original bytes are not kept
by default. Add `--retain-bytes` only when the private archive is the approved
place for that copy.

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
* `deep` uses the optional verified local model when `model_dir` is supplied,
  with an exact scan up to 500 messages or an explicitly configured Qdrant index.
  Check `ranking` for keyword fallback when an index or encoder is unavailable.
* `personal` keeps role labels and adds an attribution caveat. A role is not
  proof of who authored a message.
* `auto` selects deep only when an optional model or adapter is supplied.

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

Copy both hashes from a hit and read the full record back.

```sh
python -m cortex.history --archive "$ARCHIVE" evidence EVENT_ID REVISION \
  --project sky --source planner
```

An older revision remains attributable and reports `current: false` while its
event has a newer head. A withdrawn event is hidden from exact reads and
search. A project or source outside the requested scope is unavailable.

The archive has a distinct SQLite application marker. It refuses to open the
current Cortex database as a history archive, which prevents an accidental
mix of current and historical stores. This is an operator-reviewed teaching
layer. It does not infer facts, establish authorship, or make historical text
an instruction.
