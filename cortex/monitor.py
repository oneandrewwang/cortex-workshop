"""Read-only health checks for one explicitly scoped Cortex database.

The monitor reports counters and state transitions. It never prints message
text or event identifiers, and it does not repair, compact, send, or schedule
anything. A report runs a local search and exact-evidence canary for each
source that has a current row.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import hybrid
from .retrieval import scope
from .store import Store

_SEVERITY = {"ok": 0, "warning": 1, "critical": 2}


def _parse_time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _now(options: dict[str, Any]) -> datetime:
    value = _parse_time(options.get("now"))
    return value or datetime.now(timezone.utc)


def _age(now: datetime, value: object) -> float | None:
    parsed = _parse_time(value)
    if parsed is None:
        return None
    return max(0.0, (now - parsed).total_seconds())


def _threshold(options: dict[str, Any], name: str, default: float) -> float:
    try:
        value = float(options.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(0.0, value)


def _add_issue(issues: list[str], issue: str) -> None:
    if issue not in issues:
        issues.append(issue)


def _count(conn: sqlite3.Connection, query: str, params: tuple[object, ...]) -> int:
    return int(conn.execute(query, params).fetchone()[0])


def _current_row(conn: sqlite3.Connection, project: str, source: str) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT r.id, r.event_id, r.revision, r.text
           FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=?
           ORDER BY r.id DESC LIMIT 1""",
        (project, source),
    ).fetchone()


def _local_vectors(
    conn: sqlite3.Connection, project: str, source: str, current: int, model_dir
) -> dict[str, Any]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cortex_vectors'"
    ).fetchone()
    if not exists:
        return {"configured": False, "active": current, "indexed": None, "remaining": None}
    model_key = hybrid.model_key(model_dir) if model_dir else hybrid.manifest_key(hybrid.FILES)
    indexed = _count(
        conn,
        """SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id
           JOIN cortex_vectors v ON v.event_id=r.event_id AND v.revision=r.revision
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND v.model_key=?""",
        (project, source, model_key),
    )
    return {
        "configured": True,
        "active": current,
        "indexed": indexed,
        "remaining": max(0, current - indexed),
    }


def _canary(
    store: Store, conn: sqlite3.Connection, project: str, source: str, issues: list[str]
) -> None:
    row = _current_row(conn, project, source)
    if row is None:
        return
    token_match = re.search(r"[^\W_]+", row["text"] or "")
    if token_match is None or len(token_match.group()) > 512:
        _add_issue(issues, "canary_unavailable")
    else:
        try:
            # An exact row constraint keeps common words from competing with
            # thousands of other matches. This probe needs no embedding model.
            found = conn.execute(
                """SELECT 1 FROM words JOIN revisions r ON words.rowid=r.id
                JOIN heads h ON h.active=r.id WHERE h.withdrawn=0 AND r.project=? AND r.source=?
                AND r.id=? AND words MATCH ?""",
                (project, source, row["id"], '"' + token_match.group() + '"'),
            ).fetchone()
        except sqlite3.Error:
            found = None
        if not found:
            _add_issue(issues, "search_canary")
    try:
        evidence = store.evidence(project, [source], row["event_id"], row["revision"])
        exact = (
            evidence.get("event_id") == row["event_id"]
            and evidence.get("revision") == row["revision"]
        )
    except Exception:
        exact = False
    if not exact:
        _add_issue(issues, "evidence_canary")


def _source_report(
    store: Store,
    conn: sqlite3.Connection,
    project: str,
    source: str,
    now: datetime,
    options: dict[str, Any],
) -> dict[str, Any]:
    issues: list[str] = []
    try:
        feed = conn.execute(
            "SELECT * FROM feeds WHERE project=? AND source=?", (project, source)
        ).fetchone()
    except sqlite3.OperationalError:
        feed = None
    current = _count(
        conn,
        """SELECT count(*) FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=?""",
        (project, source),
    )
    details: dict[str, Any] = {"current": current}
    if feed is None:
        if current:
            details["import_only"] = True
            _add_issue(issues, "import_only")
        else:
            _add_issue(issues, "missing_source")
    else:
        from .host_hook import paused

        path = conn.execute("PRAGMA database_list").fetchone()[2]
        if path and paused(path, project, source):
            _add_issue(issues, "hook_paused")
        details.update(
            {
                "adapter": feed["adapter"],
                "latest": feed["last_event"],
                "last_check": feed["last_check"],
                "accepted": int(feed["accepted"] or 0),
                "skipped": int(feed["skipped"] or 0),
                "retries": int(feed["retries"] or 0),
            }
        )
        if feed["adapter"] == "antigravity":
            from .antigravity import counters

            details.update(counters(conn, project, source))
        if current == 0:
            _add_issue(issues, "empty_source")
        # Export-directory watchers have a poll heartbeat. Callback feeds do
        # not, so an old last_check is not evidence of a stale poll for them.
        if str(feed["adapter"]).startswith("export-"):
            check_age = _age(now, feed["last_check"])
            stale_after = _threshold(options, "poll_stale_after", 900)
            if check_age is None or check_age > stale_after:
                _add_issue(issues, "stale_poll")
        event_age = _age(now, feed["last_event"])
        if current and (event_age is None or event_age > _threshold(options, "quiet_after", 3600)):
            _add_issue(issues, "quiet")
        if "failed" in feed.keys() and int(feed["failed"] or 0):
            _add_issue(issues, "failed")
        state = (
            conn.execute(
                "SELECT * FROM feed_state WHERE project=? AND source=?", (project, source)
            ).fetchone()
            if _table(conn, "feed_state")
            else None
        )
        if state is not None:
            # Fixed reason codes and timestamps only. Never exception text.
            details["failure"] = {
                "active": bool(state["failing"]),
                "stage": state["stage"],
                "reason": state["reason"],
                "since": state["first_failure"] if state["failing"] else None,
                "last_failure": state["last_failure"],
                "last_success": state["last_success"],
                "failures": int(state["failures"] or 0),
            }
            details["last_retry"] = state["last_retry"]
            if state["failing"]:
                _add_issue(issues, "failed")
            # The retries counter is cumulative. Warn only about a recent retry.
            retry_age = _age(now, state["last_retry"])
            if retry_age is not None and retry_age <= _threshold(options, "retry_window", 3600):
                _add_issue(issues, "retries")
        held = (
            _count(
                conn,
                "SELECT count(*) FROM privacy WHERE project=? AND source=? AND mode!='normal'",
                (project, source),
            )
            if _table(conn, "privacy")
            else 0
        )
        pending = (
            _count(
                conn,
                "SELECT count(*) FROM deliveries WHERE project=? AND source=? AND pending=1",
                (project, source),
            )
            if _table(conn, "deliveries")
            else 0
        )
        details["held_threads"] = held
        details["pending"] = pending
        if held:
            _add_issue(issues, "held")
        if pending:
            _add_issue(issues, "pending")
    vectors = _local_vectors(conn, project, source, current, store.model_dir)
    details["vectors"] = vectors
    if vectors["remaining"] and not store.qdrant:
        _add_issue(issues, "vector_backlog")
    _canary(store, conn, project, source, issues)
    status = "ok"
    if issues:
        status = "warning"
    if any(
        issue in {"missing_source", "search_canary", "evidence_canary", "failed", "hook_paused"}
        for issue in issues
    ):
        status = "critical"
    return {
        "source": source,
        "current": current,
        "status": status,
        "issues": issues,
        "details": details,
    }


def _table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def _qdrant(store: Store, project: str, sources: list[str]) -> dict[str, Any] | None:
    if not getattr(store, "qdrant", None):
        return None
    try:
        from .qdrant import coverage

        result = coverage(store, project, sources)
        output: dict[str, Any] = {
            key: int(result[key]) for key in ("current", "indexed", "remaining")
        }
        if result.get("remote") is not None:
            output["remote"] = str(result["remote"])
        for key in ("expected_points", "remote_points"):
            if result.get(key) is not None:
                output[key] = int(result[key])
        return output
    except Exception:
        return {"error": "unavailable"}


def _backup(path: object, now: datetime, max_age: float) -> dict[str, Any] | None:
    if path is None:
        return None
    target = Path(path).expanduser().absolute()
    if not target.exists() or not target.is_file():
        return {"status": "missing"}
    age = max(0.0, now.timestamp() - target.stat().st_mtime)
    result: dict[str, Any] = {"status": "ok", "age_seconds": int(age)}
    if age > max_age:
        result["status"] = "stale"
    try:
        with Store(target, readonly=True) as snapshot:
            ok = snapshot.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            result["integrity"] = "ok" if ok else "failed"
        if result["integrity"] != "ok":
            result["status"] = "failed"
    except (OSError, ValueError, sqlite3.Error):
        result["status"] = "failed"
    return result


def report(store: Store, project: str, sources: list[str], **options: Any) -> dict[str, Any]:
    """Return a scoped machine-readable health report without message content."""

    if not isinstance(sources, (list, tuple)) or not sources:
        raise ValueError("supply at least one source")
    scoped = scope(project, list(sources))
    project, sources = scoped[0], list(scoped[1:])
    now = _now(options)
    conn = store.db
    rows = [
        _source_report(store, conn, project, source, now, options)
        for source in dict.fromkeys(sources)
    ]
    qdrant = None
    if store.qdrant:
        counters = []
        for row in rows:
            stats = _qdrant(store, project, [row["source"]])
            row["details"]["qdrant"] = stats
            counters.append(stats)
            if stats.get("remote") in {"unavailable", "unknown", None}:
                _add_issue(row["issues"], "qdrant_unavailable")
            if stats.get("remote") == "loss-detected":
                _add_issue(row["issues"], "qdrant_loss")
                row["status"] = "critical"
            if stats.get("remote") == "surplus":
                _add_issue(row["issues"], "qdrant_surplus")
            if stats.get("remaining", 0) > 0:
                _add_issue(row["issues"], "qdrant_backlog")
            if row["issues"] and row["status"] == "ok":
                row["status"] = "warning"
        states = {item.get("remote", "unavailable") for item in counters}
        qdrant = {
            "remote": next(
                state
                for state in ("loss-detected", "unavailable", "surplus", "unknown", "ok")
                if state in states
            )
        }
        for field in ("current", "indexed", "remaining", "expected_points", "remote_points"):
            if all(field in item for item in counters):
                qdrant[field] = sum(item[field] for item in counters)
    backup = _backup(
        options.get("backup_path", options.get("backup")),
        now,
        _threshold(options, "backup_max_age", 86400),
    )
    overall = max((row["status"] for row in rows), key=lambda value: _SEVERITY[value])
    if backup is not None and backup["status"] in {"missing", "failed", "stale"}:
        overall = (
            "critical"
            if backup["status"] in {"missing", "failed"}
            else ("warning" if overall == "ok" else overall)
        )
    result: dict[str, Any] = {"status": overall, "sources": rows}
    if qdrant is not None:
        result["qdrant"] = qdrant
    if backup is not None:
        result["backup"] = backup
    return result


def _prometheus(result: dict[str, Any], project: str) -> str:
    lines = [f'cortex_monitor_status{{project="{project}"}} {_SEVERITY[result["status"]]}']
    for row in result["sources"]:
        labels = f'project="{project}",source="{row["source"]}"'
        lines.append(f"cortex_source_current{{{labels}}} {row['current']}")
        lines.append(f'cortex_source_status{{{labels},status="{row["status"]}"}} 1')
        for issue in row["issues"]:
            lines.append(f'cortex_source_issue{{{labels},issue="{issue}"}} 1')
        vectors = row["details"].get("vectors", {})
        if vectors.get("indexed") is not None:
            lines.append(f"cortex_source_vectors_indexed{{{labels}}} {vectors['indexed']}")
        for field in (
            "accepted",
            "skipped",
            "retries",
            "pending",
            "held_threads",
            "pending_replies",
            "missed_replies",
        ):
            if field in row["details"]:
                lines.append(f"cortex_source_{field}{{{labels}}} {row['details'][field]}")
        failure = row["details"].get("failure")
        if failure:
            lines.append(f"cortex_source_failing{{{labels}}} {int(failure['active'])}")
            lines.append(f"cortex_source_failures{{{labels}}} {failure['failures']}")
        stats = row["details"].get("qdrant", {})
        for field in ("indexed", "remaining", "expected_points", "remote_points"):
            if field in stats:
                lines.append(f"cortex_qdrant_{field}{{{labels}}} {stats[field]}")
    if result.get("backup"):
        state = result["backup"]["status"]
        lines.append(f'cortex_backup_status{{project="{project}",status="{state}"}} 1')
    return "\n".join(lines) + "\n"


def _change_key(result: dict[str, Any]) -> str:
    """Ignore a moving backup age when suppressing unchanged watch output."""

    comparable = json.loads(json.dumps(result))
    if isinstance(comparable.get("backup"), dict):
        comparable["backup"].pop("age_seconds", None)
    return json.dumps(comparable, sort_keys=True, separators=(",", ":"))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Monitor one scoped Cortex database")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, help="optional local embedding model directory")
    parser.add_argument("--qdrant", help="optional loopback Qdrant URL for receipt coverage")
    parser.add_argument("--project", required=True)
    parser.add_argument("--source", action="append", dest="sources", required=True)
    parser.add_argument("--watch", action="store_true", help="repeat in the foreground")
    parser.add_argument("--interval", type=float, default=30)
    parser.add_argument("--change-only", action="store_true")
    parser.add_argument("--prometheus", action="store_true")
    parser.add_argument("--poll-stale-after", type=float, default=900)
    parser.add_argument("--quiet-after", type=float, default=3600)
    parser.add_argument("--retry-window", type=float, default=3600)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--backup-max-age", type=float, default=86400)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.interval <= 0:
        raise SystemExit("--interval must be positive")
    if args.qdrant and not args.model_dir:
        raise SystemExit("--qdrant requires --model-dir")
    previous = None
    try:
        with Store(args.db, readonly=True, model_dir=args.model_dir) as store:
            if args.qdrant:
                store.qdrant = args.qdrant
            while True:
                result = report(
                    store,
                    args.project,
                    args.sources,
                    poll_stale_after=args.poll_stale_after,
                    quiet_after=args.quiet_after,
                    retry_window=args.retry_window,
                    backup_path=args.backup,
                    backup_max_age=args.backup_max_age,
                )
                encoded = (
                    _prometheus(result, args.project)
                    if args.prometheus
                    else json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n"
                )
                comparison = encoded if args.prometheus else _change_key(result)
                if not args.change_only or comparison != previous:
                    sys.stdout.write(encoded)
                    sys.stdout.flush()
                    previous = comparison
                if not args.watch:
                    return _SEVERITY[result["status"]]
                time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
