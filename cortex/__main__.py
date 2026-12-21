"""Run from the repository root with python -m cortex --help."""

import argparse
import sqlite3
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit(
        "Cortex needs Python 3.11 or newer. Run uv sync --locked --all-extras --python 3.12 and use .venv/bin/python -m cortex."
    )

from .records import encode, read_batch
from .retrieval import scope
from .store import Store


def parse_args():
    parser = argparse.ArgumentParser(description="Share cited history across agents.")
    parser.add_argument("--db", type=Path, required=True, help="private SQLite file")
    parser.add_argument("--model-dir", type=Path, help="optional verified local embedding files")
    parser.add_argument("--qdrant", help="use a dedicated http://127.0.0.1:PORT vector service")
    parser.add_argument("--archive", type=Path, help="separate history database for web or serve")
    commands = parser.add_subparsers(dest="command", required=True)

    def reader(name, help_text):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--project", required=True)
        cmd.add_argument("--source", action="append", required=True, help="repeat to include more")
        return cmd

    from . import collector

    collector.add_commands(commands, reader)
    from .t3 import HOSTS

    t3 = commands.add_parser("t3", help="capture visible turns from one enrolled T3 project")
    actions = t3.add_subparsers(dest="action", required=True)
    for action in ("enroll", "recipe", "sync", "repin"):
        t = actions.add_parser(action)
        t.add_argument("--project", required=True)
        t.add_argument("--source", required=True)
        t.add_argument("--t3-project", required=True, help="exact T3 project UUID")
        if action == "enroll":
            t.add_argument(
                "--include-existing",
                action="store_true",
                help="also follow future turns in already visible, settled threads",
            )
        if action == "repin":
            t.add_argument("--thread", required=True, help="exact T3 thread to skip up to now")
        if action == "recipe":
            t.add_argument("--host", choices=tuple(HOSTS), required=True)
    commands.add_parser("audit", help="verify the operator database and active search content")
    worker = reader("maintain", "periodically index vectors or deliver queued events")
    worker.add_argument(
        "--t3",
        action="append",
        nargs=2,
        default=[],
        metavar=("SOURCE", "PROJECT_UUID"),
        help="check an enrolled T3 source before indexing; repeat per source",
    )
    worker.add_argument("--deliver", action="store_true")
    worker.add_argument("--interval", type=int, default=300)
    worker.add_argument("--batch", type=int, default=128)
    worker.add_argument("--once", action="store_true")
    reader("status", "count current records per source")
    mcp = reader("serve", "serve scoped read-only MCP tools over stdio")
    mcp.add_argument(
        "--selected-thread", help="enable tools restricted to this thread and one source"
    )
    web = reader("web", "run a read-only search UI on loopback")
    for service in (mcp, web):
        service.add_argument(
            "--archive", type=Path, dest="reader_archive", help="separate history database"
        )
    web.add_argument(
        "--grant",
        action="append",
        default=[],
        help="issue a temporary name:operation:source,source client key",
    )
    web.add_argument("--port", type=int, default=8765)
    search = reader("search", "rank matching events")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5)
    context = reader("context", "pack a cited brief")
    context.add_argument("query")
    context.add_argument("--version", type=int, choices=[1, 2], default=1)
    context.add_argument("--budget", type=int, default=2400, help="UTF-8 bytes")
    evidence = reader("evidence", "read an exact revision")
    evidence.add_argument("--offset", type=int)
    evidence.add_argument("--limit", type=int)
    ingest = commands.add_parser(
        "ingest", help="load reviewed JSONL, creating the database if needed"
    )
    revise = commands.add_parser("revise", help="apply a single corrected record")
    withdraw = commands.add_parser("withdraw", help="hide an event and all its revisions")
    for command in [evidence, revise, withdraw]:
        command.add_argument("event_id")
        command.add_argument("revision")
    for command in [ingest, revise]:
        command.add_argument("file", help="JSONL file or - for stdin")
    backup = commands.add_parser("backup", help="create a new private snapshot")
    backup.add_argument("destination", type=Path)
    args = parser.parse_args()
    if getattr(args, "reader_archive", None):
        if args.archive:
            parser.error("specify --archive once")
        args.archive = args.reader_archive
    return args


def run(args):
    command = args.command
    if args.qdrant is not None:
        import re

        if (
            not args.model_dir
            or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/?", args.qdrant)
            or not 1 <= int(args.qdrant.rstrip("/").split(":")[-1]) <= 65535
        ):
            raise ValueError("--qdrant requires --model-dir and http://127.0.0.1:PORT")
    if command in ("serve", "web") and not args.db.expanduser().is_file():
        raise ValueError(
            "missing current database. Enroll a source or import the workshop example first."
        )
    if args.archive:
        if command not in ("serve", "web"):
            raise ValueError(
                "--archive is for serve and web. Use python -m cortex.history for history queries"
            )
        from .history import Archive

        with Archive(args.archive, readonly=True):
            pass
    if command in ("enroll", "watch", "hook", "receive", "deliver", "health", "recipe"):
        from . import collector

        try:
            return collector.run(args)
        except Exception:
            raise ValueError(
                f"{command} failed. Check enrollment, permissions, format and connectivity."
            ) from None
    if command == "t3":
        from .t3 import command as t3_command

        return t3_command(args)
    if command == "maintain":
        from .operations import maintain

        return maintain(args)
    if command == "project":
        if args.qdrant:
            from .qdrant import build
        else:
            from .projection import build

        if not args.model_dir or not args.db.expanduser().is_file():
            raise ValueError("project requires an existing database and --model-dir")
        with Store(args.db, model_dir=args.model_dir, qdrant=args.qdrant) as store:
            return build(store, args.model_dir, args.project, args.source, args.batch)
    if command in ("ingest", "revise"):
        if args.file == "-":
            batch = read_batch(sys.stdin.buffer)
        else:
            with open(args.file, "rb") as stream:
                batch = read_batch(stream)
        if command == "ingest":
            with Store(args.db) as store:
                return store.ingest(batch)
        if len(batch) != 1:
            raise ValueError("revise needs exactly one record")

    if command in ("revise", "withdraw"):
        if not args.db.expanduser().is_file():
            raise ValueError("expected an existing database")
        with Store(args.db) as store:
            if command == "revise":
                return store.revise(args.event_id, args.revision, batch[0])
            return store.withdraw(args.event_id, args.revision)

    with Store(args.db, readonly=True, model_dir=args.model_dir, qdrant=args.qdrant) as store:
        if command == "audit":
            from .operations import audit

            return audit(store)
        if command == "backup":
            return store.backup(args.destination)
        project, *sources = scope(args.project, args.source)
        if command == "status":
            return store.status(project, sources)
        if command == "search":
            return store.search(project, sources, args.query, args.limit)
        if command == "context":
            if args.version == 2:
                from .continuity import handoff

                return handoff(store, project, sources, args.query, args.budget)
            return store.context(project, sources, args.query, args.budget)
        if command == "evidence":
            from .retrieval import page

            return page(
                store.evidence(project, sources, args.event_id, args.revision),
                args.offset,
                args.limit,
            )

    # Close the startup check before starting the long-lived process.
    if command == "web":
        from .search_server import run_web

        run_web(
            args.db,
            project,
            sources,
            args.model_dir,
            args.qdrant,
            args.archive,
            args.port,
            args.grant,
        )
    else:
        from .mcp_server import serve

        serve(
            args.db,
            project,
            sources,
            args.model_dir,
            qdrant=args.qdrant,
            archive=args.archive,
            selected_thread=args.selected_thread,
        )


def main():
    args = parse_args()
    try:
        result = run(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, LookupError, RuntimeError, sqlite3.Error) as exc:
        print(f"cortex: {exc}", file=sys.stderr)
        return 1
    if result is not None:
        sys.stdout.buffer.write(encode(result) + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
