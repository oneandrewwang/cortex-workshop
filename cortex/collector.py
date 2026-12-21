"""Run a single enrolled hook or poll one dedicated, private export inbox."""

import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path

from .capture import capture, contain, enroll, failed, health, private_path, succeeded
from .records import _unique, encode
from .store import Store

# Room for a 4 MiB message after JSON escaping (up to 6 bytes per character).
MAX_HOOK = 26 * 1024 * 1024


def hook(store, project, source, adapter, stream, *, scope=None):
    from .adapters import parse

    step, event = "unreadable", None
    try:
        raw = stream.read(MAX_HOOK + 1)
        if len(raw) > MAX_HOOK:
            step = "oversize"
            raise ValueError("hook too large")
        step = "malformed"
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(payload, dict):
            raise ValueError("invalid hook")
        step = "unsupported"
        if scope:
            from .antigravity import receive

            if adapter != "antigravity":
                raise ValueError("unexpected transcript scope")
            # Keep a parsed prompt for contain() even when the scoped
            # receiver fails before its transaction (e.g. a changed file).
            if payload.get("hookEventName") == "PreInvocation":
                event = parse(adapter, payload)
            step = "rejected"
            receive(store, project, source, payload, *scope)
            succeeded(store, project, source)
            return {}
        event = parse(adapter, payload)
        if (
            adapter in ("claude", "codex")
            and event
            and event["role"] == "assistant"
            and payload.get("stop_hook_active") is True
        ):
            event["continued"] = True
        if event is None and adapter == "generic":
            raise ValueError("invalid generic event")
        step = "rejected"
        items = [event] if event else []
        capture(store, project, source, adapter, items, ignored=int(event is None))
    except Exception as error:
        # The rollback undid this callback's privacy change. Reapply only a
        # stricter state, then record a fixed reason code for the monitor.
        if event is not None:
            contain(store, project, source, adapter, event)
        if step == "rejected" and not isinstance(error, ValueError):
            step = "error"
        failed(store, project, source, "hook", step)
        raise
    succeeded(store, project, source)
    # This response goes to the host, never include the prompt or a receipt.
    return {"continue": True} if adapter == "cursor" else {}


def read_file(path):
    """Read only a completed regular file with no other hard links."""
    from .exports import MAX_INPUT_BYTES

    private_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("unsupported input type")
        if before.st_uid != os.getuid() or before.st_mode & 0o077:
            raise ValueError("export is not private")
        data = stream.read(MAX_INPUT_BYTES + 1)
        after = os.fstat(fd)
    if len(data) != before.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise ValueError("incomplete export")
    return data


def scan(store, project, source, kind, inbox):
    from .exports import parse_export

    try:
        directory = private_path(inbox, directory=True)
    except Exception:
        failed(store, project, source, "export", "unreadable")
        raise
    suffixes = (".jsonl",) if kind == "jsonl" else (".json", ".zip")
    adapter = "export-" + kind
    counts = capture(store, project, source, adapter, [])
    counts.update(files=0, errors=0)
    step = None
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.suffix.lower() not in suffixes:
            continue
        step = "unreadable"
        try:
            data = read_file(path)
            token = hashlib.sha256(data).hexdigest()
            name_hash = hashlib.sha256(path.name.encode()).hexdigest()
            old = store.db.execute(
                "SELECT digest FROM files WHERE project=? AND source=? AND name_hash=?",
                (project, source, name_hash),
            ).fetchone()
            if old:
                if old[0] != token:
                    step = "changed"
                    raise ValueError("previously imported file changed")
                continue
            step = "malformed"
            items = parse_export(kind, data)
            step = "rejected"
            result = capture(store, project, source, adapter, items, token, name_hash)
        except Exception as error:
            # No receipt for this file. Fix it before the next scan. Processing
            # later files out of order could skip a privacy control.
            if step == "rejected" and not isinstance(error, ValueError):
                step = "error"
            counts["errors"] += 1
            break
        counts["files"] += 1
        for key, value in result.items():
            counts[key] += value
    # Only a fixed reason code is kept, never a file name or exception text.
    if counts["errors"]:
        failed(store, project, source, "export", step)
    else:
        succeeded(store, project, source)
    return counts


def add_commands(commands, reader):
    from .adapters import ADAPTERS
    from .exports import FORMATS

    def one(name, description):
        parser = commands.add_parser(name, help=description)
        parser.add_argument("--project", required=True)
        parser.add_argument("--source", required=True)
        return parser

    from .recipes import EVENTS

    config = one("recipe", "print local hook configuration without installing it")
    config.add_argument("--brain-root", type=Path, help="opt in one Antigravity brain directory")
    config.add_argument("--workspace", type=Path, help="one approved Antigravity workspace")
    config.add_argument("--adapter", choices=tuple(EVENTS), required=True)
    register = one("enroll", "opt in one source to future hook events")
    register.add_argument("--adapter", choices=(*ADAPTERS, "receiver"), required=True)
    receive_hook = one("hook", "accept one callback on stdin")
    receive_hook.add_argument("--adapter", choices=ADAPTERS, required=True)
    watch = one("watch", "poll a private directory of explicitly supplied exports")
    watch.add_argument("directory", type=Path)
    watch.add_argument("--format", choices=FORMATS, required=True)
    watch.add_argument("--once", action="store_true")
    watch.add_argument("--interval", type=int, default=30)
    for cmd in (watch, register):
        cmd.add_argument("--since", help="explicit UTC cutoff, defaults to first enrollment")
        cmd.add_argument("--forward-to", help="opt in to queued delivery to one SSH alias")
    reader("health", "inspect collector counters and pending deliveries")
    reader("project", "index a bounded vector batch").add_argument("--batch", type=int, default=128)
    one("receive", "accept one pinned SSH delivery on stdin")
    deliver = one("deliver", "send a bounded pending batch to the enrolled SSH alias")
    action = deliver.add_mutually_exclusive_group()
    action.add_argument("--limit", type=int, default=50)
    action.add_argument(
        "--inspect", action="store_true", help="show only the oldest pending citation"
    )
    action.add_argument(
        "--cancel-head",
        nargs=2,
        metavar=("EVENT_ID", "REVISION"),
        help="cancel one matching pending delivery without sending it",
    )


def run(args):
    command = args.command
    project, source = args.project, args.source
    path = private_path(args.db, new=command in {"enroll", "watch"})
    inspect = command == "deliver" and args.inspect
    with Store(path, readonly=command in {"health", "recipe"} or inspect) as store:
        if command == "recipe":
            from .capture import feed
            from .recipes import recipe

            feed(store.db, project, source, args.adapter)
            return recipe(path, project, source, args.adapter, args.brain_root, args.workspace)
        if command == "health":
            return health(store, project, source)
        if command == "enroll":
            if args.adapter == "receiver" and args.forward_to:
                raise ValueError("a receiver cannot forward")
            return enroll(store, project, source, args.adapter, args.since, args.forward_to)
        if command == "hook":
            return hook(store, project, source, args.adapter, sys.stdin.buffer)
        if command in {"deliver", "receive"}:
            from .relay import deliver, head, receive

            if command == "receive":
                return receive(store, project, source, sys.stdin.buffer)
            if inspect:
                return {"pending_head": head(store, project, source)}
            return deliver(store, project, source, args.limit, cancel_head=args.cancel_head)
        if command != "watch" or not 1 <= args.interval <= 86400:
            raise ValueError("invalid interval")
        inbox = private_path(args.directory, directory=True)
        enroll(store, project, source, "export-" + args.format, args.since, args.forward_to)
        while True:
            report = scan(store, project, source, args.format, inbox)
            if args.once:
                if report["errors"]:
                    raise ValueError("export rejected")
                return report
            print(encode(report).decode(), flush=True)
            time.sleep(args.interval)
