# Keep a shared memory running

Start with [two local sources](automatic.md). The writer is an event handler. A callback starts a short-lived process, commits to local SQLite and exits. MCP starts a separate read-only process. Neither needs a network listener. A background loop is useful for watched exports, large embedding indexes or optional remote delivery.

## Check the whole chain

For [T3 chat capture](t3.md), add `--t3 SOURCE PROJECT_UUID` to the existing maintenance job to catch up before indexing. The completion hook also works on its own.

From the workshop root, point these commands at the same file your enrolled agent uses.

```sh
DB="$HOME/cortex-lab-data/brain.db"
PY="$PWD/.venv/bin/python"
"$PY" -m cortex --db "$DB" health --project sky --source planner --source builder
"$PY" -m cortex --db "$DB" status --project sky --source planner --source builder
"$PY" -m cortex --db "$DB" audit
```

| Check | What it establishes | What it cannot establish |
| --- | --- | --- |
| `health` | Enrollment cutoff, latest committed check and accepted receipt, suppressions, retries, holds, completed files, pending delivery | Whether a client emitted every callback |
| `status` | Current records and latest message timestamp for each requested source | Whether a quiet client is disconnected |
| `audit` | Whole-file SQLite quick check, foreign keys, canonical fingerprints, active FTS text and row counts | Semantic quality, all inverted index postings or the contents of an upstream archive |
| A new harmless test phrase found via MCP and exact evidence | One complete round trip for that client and scope | Other clients, prior history or future delivery |

A single missed callback can matter. Check the host logs for nonzero hook exits without printing message content. A failed hook may leave **no** receipt. `skipped` includes filters and privacy controls. An identical callback with an existing identity increments `retries`. For a watcher, check the worker's error count as well as the last poll. Time stamps are UTC.

## Poll a dedicated inbox

Only put reviewed exports here. The following example authorizes a historical cutoff on a **fictional** inbox. For ongoing capture omit `--since` to start at enrollment time. Keep exports and database in distinct locations.

```sh
umask 077
INBOX="$HOME/cortex-lab-data/demo-inbox"
mkdir -m 700 "$INBOX"
printf '%s\n' '{"thread":"sim","key":"turn-1","role":"assistant","text":"The test dome stayed closed.","at":"2025-04-04T12:00:00Z","channels":["main"]}' > "$INBOX/.pending"
mv "$INBOX/.pending" "$INBOX/001.jsonl"
"$PY" -m cortex --db "$DB" watch "$INBOX" --project sky --source demo-export \
  --format jsonl --since 2025-01-01T00:00:00Z --once
"$PY" -m cortex --db "$DB" watch "$INBOX" --project sky --source demo-export \
  --format jsonl --interval 30
```

The second process runs until stopped. Publish closed files with unique, chronologically sortable names using a same-directory rename. Keep them private (0600) and immutable. The collector reads only immediate matching files, refuses links, rechecks digests on later scans and stops the current pass on an error. A completed file, its message receipts and the privacy state commit together. A failed file can be retried. Move processed files to private archival storage as the inbox grows. There is no automatic export from a provider account.

## Index as records arrive

After [installing the model](hybrid.md), run the following on the machine that owns your searchable file. Replace the model directory with your private copy. Search and MCP also need `--model-dir` to use it.

```sh
"$PY" -m cortex --db "$DB" --model-dir "$HOME/cortex-model" maintain \
  --project sky --source planner --source builder --batch 128 --interval 300
```

This worker processes at most one batch per pass. Use `--once` for a single pass. Check `remaining` and the ranking reported by real queries. Increase throughput if the backlog grows. [Projection details](projection.md) cover corrections and stale vectors.

## Start at login

macOS and Linux can supervise the same foreground commands. Choose either a foreground loop supervised by your process manager or an existing scheduler invoking `--once`. Run as the data owner with absolute paths. Do not schedule the hook itself. A hook requires fresh host input on stdin.

For a [Linux user service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) the following is an example unit for a **previously enrolled** JSONL inbox. Store your edited unit privately as `~/.config/systemd/user/cortex-watch.service`.

```ini
[Unit]
Description=Watch reviewed Cortex exports

[Service]
WorkingDirectory=%h/cortex-workshop
ExecStart=%h/cortex-workshop/.venv/bin/python -m cortex --db %h/cortex-lab-data/brain.db watch %h/cortex-lab-data/demo-inbox --project sky --source demo-export --format jsonl --interval 30
UMask=0077
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
```

Review the paths, run the command manually, then use `systemctl --user daemon-reload` and `systemctl --user enable --now cortex-watch.service`. Verify with `systemctl --user status cortex-watch.service` plus a fresh synthetic file. Roll back with `systemctl --user disable --now cortex-watch.service`. User service lifetime depends on the login manager.

For macOS, save this example as a [private user LaunchAgent](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html) after replacing every placeholder with an absolute path. It runs one pass at login and every five minutes. Use a different label for each job.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>org.example.cortex-watch</string>
  <key>WorkingDirectory</key><string>/absolute/path/cortex-workshop</string>
  <key>ProgramArguments</key><array>
    <string>/absolute/path/cortex-workshop/.venv/bin/python</string>
    <string>-m</string><string>cortex</string>
    <string>--db</string><string>/absolute/path/cortex-lab-data/brain.db</string>
    <string>watch</string><string>/absolute/path/cortex-lab-data/demo-inbox</string>
    <string>--project</string><string>sky</string>
    <string>--source</string><string>demo-export</string>
    <string>--format</string><string>jsonl</string><string>--once</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>300</integer>
</dict></plist>
```

Use a fresh label and a new file. Review `plutil -lint "$PLIST"` before `launchctl bootstrap "gui/$(id -u)" "$PLIST"`, with `PLIST` set to your edited file under `~/Library/LaunchAgents`. Verify the job with `launchctl print "gui/$(id -u)/org.example.cortex-watch"` and check the receipt. To roll back, use `launchctl bootout "gui/$(id -u)" "$PLIST"` and move that file out of LaunchAgents. Jobs require an active login and a machine able to run them.

## Optional one-way delivery to a Droplet

**Risk — medium.** This makes a second plaintext copy. Local-only is the default. Use [the Droplet setup](hosting.md#optional-droplet) first. Keep two independent identities for SSH ingestion and interactive administration. Never give an agent a general administrative shell.

1. On the receiver, create a private directory and enroll the incoming source **before** starting the sender. The same source name must be dedicated to that one sender. Keep system clocks synchronized.
2. Choose a separate SSH key for delivery. Configure the receiver with a [restricted forced command](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT). The receiver pins project, source and database. Authenticate the server host key independently on the client. Disable forwarding. Never put a private key in Git.
3. On the sender, configure a dedicated SSH alias such as `sky-writer` for this key and host. Enroll the source with forwarding explicitly enabled. Use a fresh source if the original one is local-only.

Use a dedicated entry in your local SSH configuration. Replace the example address and key path. Verify the host key independently before the first transfer. Check `ssh -G sky-writer` locally. If other matching blocks supply additional identity files, use a separate configuration so only the restricted key is offered.

```sshconfig
Host sky-writer
    HostName DROPLET_IP
    User learner
    IdentityFile ~/.ssh/sky-writer
    IdentitiesOnly yes
    IdentityAgent none
    BatchMode yes
    ForwardAgent no
    StrictHostKeyChecking yes
```

On the receiver, from the checkout, run this as the regular user. Use a fresh directory with mode 0700. If a directory already exists, verify its ownership and permissions or choose another path in **both** the enrollment and forced command. A restrictive umask cannot repair an existing directory.

```sh
umask 077
mkdir -m 700 "$HOME/cortex-lab-data"
.venv/bin/python -m cortex --db "$HOME/cortex-lab-data/brain.db" \
  enroll --project sky --source laptop --adapter receiver
```

Below is the **option prefix** for the dedicated public key entry. Append your own public key on the same line. Adapt the fictional account and directories. The forced command replaces the caller's requested command. It accepts one bounded record over stdin. Reserve that identity for this single scope.

```text
restrict,command="cd /home/learner/cortex-workshop && exec .venv/bin/python -m cortex --db /home/learner/cortex-lab-data/brain.db receive --project sky --source laptop"
```

On the sender, run these commands with the local `PY` and `DB` above.

```sh
"$PY" -m cortex --db "$DB" enroll --project sky --source laptop --adapter codex --forward-to sky-writer
"$PY" -m cortex --db "$DB" recipe --project sky --source laptop --adapter codex
```

Install the resulting local recipe in the intended workspace, then send a harmless canary. Use one delivery first. Verify the same event ID and revision on the receiver before starting the loop.

```sh
"$PY" -m cortex --db "$DB" deliver --project sky --source laptop --limit 1
"$PY" -m cortex --db "$DB" health --project sky --source laptop
"$PY" -m cortex --db "$DB" maintain --project sky --source laptop --deliver --interval 300
```

On macOS and Linux a worker takes an exclusive advisory lock on the database’s `.delivery.lock` sidecar. An overlapping delivery exits with a retryable failure. The operating system releases the lock on exit and the empty file can stay in place. A sender stores only the pending reference alongside the local message. The worker reads the current evidence just before sending. Missing, superseded or withdrawn items are cancelled. A lost acknowledgment leaves the item queued. The receiver recognizes exact replays. Delivery can be retried after an outage. Read [relay.py](../cortex/relay.py) for the protocol.

**Important limit** — This is one-way delivery of new events. A withdrawal can race a send. Later edits, withdrawals and claims do not propagate automatically. Pause the sender before corrections, check both stores and update each copy independently. To roll back, stop the worker, remove the dedicated SSH authorization and disconnect the source's client hook. Review pending rows and retained copies before resuming or restoring.

### Resolve a blocked transfer

The worker stops at the first failure. This preserves order when SSH fails or an acknowledgment gets lost. A permanently rejected item can also keep newer ones waiting. Pause the worker and check the oldest reference without sending data.

```sh
"$PY" -m cortex --db "$DB" deliver --project sky --source laptop --inspect
```

A null `pending_head` means the queue is empty. Otherwise compare the event ID and revision with the receiver. Check host key, forced command, source name, receiver enrollment time, clock skew and both privacy policies. If the problem is temporary, fix it and retry with `--limit 1`. Never relax the receiver policy to force a record through.

If you intentionally want to skip this specific transfer, preserve a backup and use `--cancel-head EVENT_ID REVISION` in place of `--inspect` with the two exact values you reviewed. This only cancels that pending send. It leaves local evidence and any remote copy intact. It fails if the first item changed. Inspect again and test the next delivery before restarting the worker.

## Recover without losing privacy state

Use the [backup drill](hosting.md#backup-and-restore-drill) on each database. Run `audit` on a separate restored copy, check held threads and outstanding deliveries, then verify a citation. Pause writers and remote delivery before cutover. A snapshot from before a privacy hold or withdrawal can expose older events or replay queued records. Reconcile the gap before resuming.
