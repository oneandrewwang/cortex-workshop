"""Small attended or scheduled operator jobs. No installation or discovery."""

import time

from .records import FIELDS, encode, identify
from .retrieval import scope
from .store import Store


def audit(store):
    """Check the whole operator-owned file, including retained revisions."""
    db = store.db
    with db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("SQLite consistency check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("foreign key check failed")
        revisions = visible = 0
        for row in db.execute(
            """SELECT r.*, h.active, h.withdrawn FROM revisions r
               LEFT JOIN heads h ON h.event_id=r.event_id"""
        ):
            if row["active"] is None or identify({k: row[k] for k in FIELDS}) != (
                row["event_id"],
                row["revision"],
            ):
                raise ValueError("revision mismatch")
            revisions += 1
            if row["active"] == row["id"] and not row["withdrawn"]:
                visible += 1
                hit = db.execute("SELECT text FROM words WHERE rowid=?", (row["id"],)).fetchone()
                if not hit or hit[0] != row["text"]:
                    raise ValueError("search content mismatch")
        if db.execute("SELECT count(*) FROM words").fetchone()[0] != visible:
            raise ValueError("unexpected search entries")
    return {"integrity": "ok", "revisions": revisions, "current": visible}


def maintain(args):
    from .capture import private_path

    if args.qdrant:
        from .qdrant import build
    else:
        from .projection import build
    from .relay import deliver

    project, *sources = scope(args.project, args.source)
    targets = getattr(args, "t3", [])
    if not args.model_dir and not args.deliver and not targets:
        raise ValueError("choose --model-dir, --deliver or --t3")
    if targets:
        from . import t3

        selected = {name for name, _ in targets}
        if len(selected) != len(targets) or not selected.issubset(sources):
            raise ValueError("choose each T3 source once, within the requested sources")
    if not 1 <= args.interval <= 86400:
        raise ValueError("invalid polling interval")
    path = private_path(args.db)
    while True:
        report = {"errors": 0}
        if targets:
            report["t3"] = {}
            for name, target in targets:
                try:
                    result = t3.sync(path, project, name, target, t3.executable())
                    report["t3"][name] = result
                    report["errors"] += result["errors"]
                except Exception:
                    report["errors"] += 1
                    report["t3"][name] = {"failed": True}
        with Store(path, model_dir=args.model_dir, qdrant=args.qdrant) as store:
            if args.deliver:
                report["delivery"] = {}
                for source in sources:
                    try:
                        report["delivery"][source] = deliver(store, project, source)
                    except Exception:
                        report["errors"] += 1
                        report["delivery"][source] = {"failed": True}
            if args.model_dir:
                try:
                    report["vectors"] = build(store, args.model_dir, project, sources, args.batch)
                except Exception:
                    report["errors"] += 1
        if args.once:
            if report["errors"]:
                raise ValueError("maintenance incomplete, inspect health and retry")
            return report
        print(encode(report).decode(), flush=True)
        time.sleep(args.interval)
