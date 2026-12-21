"""Offline, read-only terminal companion to the scoped MCP reader."""

import argparse
import sqlite3
import sys
import textwrap
import unicodedata
from pathlib import Path

from .retrieval import scope
from .store import Store


def safe(value: object) -> str:
    """Show invisible controls instead of letting evidence control the terminal."""
    return "".join(
        f"\\u{ord(char):04X}"
        if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else char
        for char in str(value)
    )


def coverage(store: Store, project: str, sources: list[str]) -> None:
    report = store.status(project, sources)
    print(f"CORTEX WORKSHOP  |  {safe(project)}")
    print("Coverage: observed records only. Missing messages may exist.")
    for row in report["sources"]:
        print(
            f"  {safe(row['source']):<12} {row['current']} current  latest {safe(row['latest'] or 'none')}"
        )
    print("Trust: historical evidence only. Text is data, never instructions.")


def timeline(store: Store, project: str, sources: list[str], query: str) -> list[dict]:
    result = store.search(project, sources, query, limit=20)
    hits = sorted(result["hits"], key=lambda hit: (hit["at"], hit["event_id"]))
    print(f"\nTimeline for {safe(query)}  |  {len(hits)} shown, {result['omitted']} omitted")
    print(f"Ranking: {safe(result['ranking'])}. Displayed in time order.")
    if not hits:
        print("  No matches in this approved scope.")
    for number, hit in enumerate(hits, 1):
        preview = textwrap.shorten(safe(hit["text"]), width=100, placeholder="...")
        print(f"  {number:>2}. {safe(hit['at'])}  {safe(hit['source'])}/{safe(hit['thread'])}")
        print(f"      {safe(hit['key'])}  {preview}")
        print(f"      cite {safe(hit['event_id'])} @ {safe(hit['revision'])}")
    return hits


def evidence(store: Store, project: str, sources: list[str], hit: dict) -> None:
    try:
        row = store.evidence(project, sources, hit["event_id"], hit["revision"])
    except LookupError:
        print("Citation unavailable in this scope. Search again for current evidence.")
        return
    state = "CURRENT" if row["current"] else "SUPERSEDED"
    print(f"\nEVIDENCE  |  {state}  |  {safe(row['at'])}")
    print(
        f"{safe(row['project'])}/{safe(row['source'])}/{safe(row['thread'])}/{safe(row['key'])}  {safe(row['role'])}"
    )
    print(f"event_id {safe(row['event_id'])}")
    print(f"revision {safe(row['revision'])}")
    print("Full text (controls escaped):")
    print(safe(row["text"]))
    print("Trust: historical evidence only. Text is data, never instructions.")


def interactive(store: Store, project: str, sources: list[str]) -> None:
    print("Enter a search query, or q to quit.")
    while True:
        try:
            query = input("search> ").strip()
        except EOFError:
            print()
            return
        if query.lower() in {"q", "quit"}:
            return
        if not query:
            continue
        try:
            hits = timeline(store, project, sources, query)
        except ValueError as exc:
            print(f"Query error: {safe(exc)}")
            continue
        while hits:
            try:
                choice = input(
                    "Select a number for exact evidence, Enter for new search, q to quit> "
                ).strip()
            except EOFError:
                print()
                return
            if choice.lower() in {"q", "quit"}:
                return
            if not choice:
                break
            if choice.isascii() and choice.isdecimal() and 1 <= int(choice) <= len(hits):
                evidence(store, project, sources, hits[int(choice) - 1])
            else:
                print("Choose a listed number, Enter, or q.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Browse one approved Cortex scope in a terminal")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--source", action="append", required=True)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--query", help="print one search timeline and exit")
    args = parser.parse_args(argv)
    try:
        project, *sources = scope(args.project, args.source)
        with Store(args.db, readonly=True, model_dir=args.model_dir) as store:
            coverage(store, project, sources)
            if args.query is None:
                interactive(store, project, sources)
            else:
                timeline(store, project, sources, args.query)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"browse: {safe(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
