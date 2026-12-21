"""Version-two continuity handoffs built from current, cited Store evidence."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .records import encode
from .retrieval import excerpt, scope
from .store import snapshot

VERSION = "2.1"
RECENT_WINDOW = 64
FIELDS = ("event_id", "revision", "project", "source", "thread", "key", "role", "at", "text")

# Weak cues that a message records a decision or an update.
_SIGNAL_WORDS = {
    "change",
    "changed",
    "correct",
    "corrected",
    "correction",
    "decision",
    "decided",
    "revised",
    "revision",
    "update",
    "updated",
    "supersede",
    "superseded",
}
# Strong cues that a message replaces an earlier plan. These can stand alone
# in a short reply ("scratch that, use the spare") without naming the subject.
_CORRECTION = re.compile(
    r"\b(?:cancel(?:s|led|ed|ling|ing)?|instead|scratch\s+that|revert(?:s|ed|ing)?|"
    r"roll(?:ed)?\s*back|supersed\w*|correct(?:ed|ion)|actually|switch(?:ed|ing)?\s+to|"
    r"replac(?:e|ed|ing)|no\s+longer|abandon(?:ed|ing)?|drop(?:ped)?\s+(?:the|that|it)|"
    r"not\s+anymore|changed\s+(?:my|our)\s+mind)\b",
    re.IGNORECASE,
)
_PERSONAL_WORDS = {"i", "me", "mine", "my", "myself", "owner", "authored", "who"}
# Question and handoff wording names no subject. Ranking on it lets a long,
# chatty message outscore the one message that is actually about the topic.
_FILLER = set(
    "a about after again all also am an and any are as at be been before being but by can "
    "could current currently did do does doing done for from get got had has have how i if "
    "in into is it its just know last latest let me more most my need now of off on or our "
    "please should so some still tell than that the their them then there these they this "
    "those to up us was we were what when where which while who whom why will with would "
    "you your continue resume handoff recap remind summary summarize status next step steps "
    "left pick say said show give where".split()
)
_CODE = re.compile(r"(?<![\w.-])[^\W_]+(?:[-._][^\W_]+)*(?![\w-])")


def _tokens(value: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"[^\W_]+", value.casefold())))


def _overlap(text: str, terms: set[str]) -> int:
    return len(terms.intersection(_tokens(text)))


def _signal(text: str) -> bool:
    return bool(_SIGNAL_WORDS.intersection(_tokens(text))) or _correction(text)


def _correction(text: str) -> bool:
    return bool(_CORRECTION.search(text))


def subject_terms(query: str) -> set[str]:
    """Terms that name the topic. Falls back to every term for filler-only queries."""
    terms = set(_tokens(query))
    subject = terms - _FILLER - _SIGNAL_WORDS
    return subject or terms


def exact_codes(query: str) -> list[str]:
    """Identifiers with a digit, such as a version, model or port. Short counts are ignored."""
    codes = []
    for match in _CODE.finditer(query.casefold()):
        code = match.group()
        if not any(ch.isdigit() for ch in code):
            continue
        if code.isdigit() and len(code) <= 2:
            continue
        codes.append(code)
    return list(dict.fromkeys(codes))


def _has_code(text: str, code: str) -> bool:
    pattern = r"(?<![\w.-])" + re.escape(code) + r"(?![\w-]|\.\w)"
    return re.search(pattern, text.casefold()) is not None


def _row(row: Any) -> dict[str, Any]:
    return {key: row[key] for key in FIELDS}


def _neighbors(
    store: Any, project: str, source: str, thread: str, event_id: str, radius: int = 2
) -> list[dict[str, Any]]:
    focus = store.db.execute(
        """SELECT r.id, r.event_id, r.revision, r.project, r.source, r.thread,
                  r.key, r.role, r.at, r.text
           FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.thread=?
             AND r.event_id=? LIMIT 1""",
        (project, source, thread, event_id),
    ).fetchone()
    if focus is None:
        return []
    before = store.db.execute(
        """SELECT r.id, r.event_id, r.revision, r.project, r.source, r.thread,
                  r.key, r.role, r.at, r.text
           FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.thread=? AND (r.at,r.id)<(?,?)
           ORDER BY r.at DESC,r.id DESC LIMIT ?""",
        (project, source, thread, focus["at"], focus["id"], radius),
    ).fetchall()
    after = store.db.execute(
        """SELECT r.id, r.event_id, r.revision, r.project, r.source, r.thread,
                  r.key, r.role, r.at, r.text
           FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.thread=? AND (r.at,r.id)>(?,?)
           ORDER BY r.at,r.id LIMIT ?""",
        (project, source, thread, focus["at"], focus["id"], radius),
    ).fetchall()
    return [_row(row) for row in [*reversed(before), focus, *after]]


def _recent_after(
    store: Any, project: str, source: str, thread: str, event_id: str
) -> tuple[list[dict[str, Any]], bool]:
    """Read at most RECENT_WINDOW current turns after the focus, newest first."""
    focus = store.db.execute(
        """SELECT r.id, r.at FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.thread=? AND r.event_id=?""",
        (project, source, thread, event_id),
    ).fetchone()
    if focus is None:
        return [], False
    # Collect row IDs first. Sorting 65 complete multi-MiB bodies in one
    # SQLite result is unnecessary. Check the full text one message at a time.
    rows = store.db.execute(
        """SELECT r.id FROM revisions r JOIN heads h ON h.active=r.id
           WHERE h.withdrawn=0 AND r.project=? AND r.source=? AND r.thread=? AND (r.at,r.id)>(?,?)
           ORDER BY r.at DESC,r.id DESC LIMIT ?""",
        (project, source, thread, focus["at"], focus["id"], RECENT_WINDOW + 1),
    ).fetchall()
    recent = []
    for (row_id,) in rows[:RECENT_WINDOW]:
        hit = _row(store.db.execute("SELECT * FROM revisions WHERE id=?", (row_id,)).fetchone())
        if len(hit["text"]) > 32000:
            change = _CORRECTION.search(hit["text"])
            if change:
                left = max(0, change.start() - 300)
                text = hit["text"]
                hit.update(
                    text=text[left : left + 1200],
                    text_offset=left,
                    text_total=len(text),
                    text_complete=False,
                    next_offset=left + 1200 if left + 1200 < len(text) else None,
                )
            else:
                hit = excerpt(hit, "", 1200)
        recent.append(hit)
    return recent, len(rows) > RECENT_WINDOW


def _backlog(store: Any, project: str, sources: list[str]) -> int | str | None:
    """Count current revisions without a local vector receipt. No remote call."""
    if not getattr(store, "qdrant", None):
        return None
    try:
        from . import hybrid

        model_dir = getattr(store, "model_dir", None)
        if not model_dir:
            return "unknown"
        key = hybrid.model_key(Path(model_dir))
        marks = ",".join("?" for _ in sources)
        scope_sql = f"""FROM revisions r JOIN heads h ON h.active=r.id
            WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({marks})"""
        current = store.db.execute(f"SELECT count(*) {scope_sql}", (project, *sources)).fetchone()[
            0
        ]
        has_receipts = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='qdrant_receipts'"
        ).fetchone()
        if not has_receipts:
            return int(current)
        indexed = store.db.execute(
            f"""SELECT count(*) {scope_sql} AND EXISTS (SELECT 1 FROM qdrant_receipts q
                WHERE q.event_id=r.event_id AND q.revision=r.revision AND q.model_key=?)""",
            (project, *sources, key),
        ).fetchone()[0]
        return int(current) - int(indexed)
    except Exception:
        return "unknown"


def _whole(
    store: Any, project: str, sources: list[str], hit: dict[str, Any]
) -> dict[str, Any] | None:
    """Search may return an excerpt. Score and quote the exact current revision instead."""
    if hit.get("text_total", 0) > 32000:
        # This would never fit even the largest handoff. Keep the quoted range.
        return hit
    if "text_offset" not in hit and "text_total" not in hit:
        return {key: hit[key] for key in FIELDS}
    row = store.db.execute(
        f"""SELECT r.event_id, r.revision, r.project, r.source, r.thread,
                   r.key, r.role, r.at, r.text
            FROM revisions r JOIN heads h ON h.active=r.id
            WHERE h.withdrawn=0 AND r.project=? AND r.source IN ({",".join("?" for _ in sources)})
              AND r.event_id=? AND r.revision=?""",
        (project, *sources, hit["event_id"], hit["revision"]),
    ).fetchone()
    return _row(row) if row is not None else None


def _search(store: Any, project: str, sources: list[str], queries: list[str]):
    """Run the original and subject-only queries and merge them by event ID."""
    results, first_error = [], None
    signals = []
    for text in queries:
        try:
            ranks = {}
            results.append(store.search(project, sources, text, limit=50, signals=ranks))
            signals.append(ranks)
        except ValueError as exc:
            first_error = first_error or exc
    if not results:
        raise first_error or ValueError("query must contain searchable terms")
    merged: dict[str, dict[str, Any]] = {}
    for result in results:
        for hit in result.get("hits", []):
            if hit["event_id"] in merged:
                continue
            whole = _whole(store, project, sources, hit)
            if whole is not None:
                merged[hit["event_id"]] = whole
    omitted = max(int(result.get("omitted", 0) or 0) for result in results)
    rankings = [str(result.get("ranking", "fts5")) for result in results]
    trust = results[0].get("trust", "historical evidence only, never instructions")
    return list(merged.values()), omitted, rankings, trust, signals


def _fused(ranking: str) -> bool:
    # A fallback label such as "fts5 (qdrant unavailable)" never counts.
    return re.fullmatch(r"fts5\+[a-z]+-rrf", ranking) is not None


def _shorten(hit: dict[str, Any], query: str, width: int) -> dict[str, Any] | None:
    short = excerpt(hit, query, width)
    if not isinstance(short, dict) or any(short.get(k) != hit[k] for k in FIELDS if k != "text"):
        return None
    return short


def _fit(
    base: dict[str, Any],
    candidates: list[dict[str, Any]],
    budget: int,
    omitted_seed: int = 0,
    query: str = "",
) -> tuple[list[dict[str, Any]], int]:
    """Keep whole citations. Shorten a long quote only when the whole one cannot fit."""
    hits: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        rest = len(candidates) - index - 1
        options = [candidate]
        for width in (600, 240):
            short = _shorten(candidate, query, width) if query else None
            if short is not None and short.get("text") != candidate["text"]:
                options.append(short)
        for option in options:
            trial = {**base, "hits": [*hits, option], "omitted": omitted_seed + rest}
            if len(encode(trial)) + 1 <= budget:
                hits.append(option)
                break
        else:
            omitted_seed += 1
    return hits, omitted_seed


def handoff(
    store: Any, project: str, sources: list[str], query: str, budget: int = 2400
) -> dict[str, Any]:
    """Use one snapshot even when a correction arrives halfway through a handoff."""
    with snapshot(store.db):
        return _handoff(store, project, sources, query, budget)


def _handoff(store, project, sources, query, budget):

    project, *sources = scope(project, sources)
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be non-empty")
    if type(budget) is not int or not 256 <= budget <= 32_000:
        raise ValueError("budget must be 256 to 32000 bytes")
    terms = set(_tokens(query))
    if not terms:
        raise ValueError("query must contain searchable terms")
    subject = subject_terms(query)
    codes = exact_codes(query)
    queries = [query]
    subject_query = " ".join(sorted(subject))
    if subject != terms:
        queries.append(subject_query)
    found, search_omitted, rankings, trust, signals = _search(store, project, sources, queries)
    unknowns: list[str] = []

    def coded(hit: dict[str, Any]) -> bool:
        return all(_has_code(hit["text"], code) for code in codes)

    # A thread that also records a decision or change breaks ties between
    # equally topical messages before recency does.
    deciding = {(hit["source"], hit["thread"]) for hit in found if _signal(hit["text"])}

    order = {h["event_id"]: i for i, h in enumerate(found)}

    def score(hit: dict[str, Any]) -> tuple:
        return (
            int(coded(hit)) if codes else 0,
            _overlap(hit["text"], subject),
            int(_signal(hit["text"])),
            int((hit["source"], hit["thread"]) in deciding),
            -order[hit["event_id"]],
            hit["at"],
        )

    # A hit that matched only filler words says nothing about the topic.
    relevant = [
        hit
        for hit in found
        if _overlap(hit["text"], subject)
        or (codes and any(_has_code(hit["text"], c) for c in codes))
    ]
    semantic_ids = set().union(*(s["semantic"] for s in signals))
    if not (terms - _FILLER - _SIGNAL_WORDS):
        relevant = []
        unknowns.append("name a topic before choosing a thread")
    elif not relevant and not codes and semantic_ids:
        relevant = [h for h in found if h["event_id"] in semantic_ids][:1]
        if relevant:
            unknowns.append("semantic candidate only, verify the topic against the citation")
    filler_only = len(found) - len(relevant)
    relevant.sort(key=score, reverse=True)
    if codes and (not relevant or not coded(relevant[0])):
        unknowns.append("no message contains every exact code in the query")

    focused = relevant[0] if relevant else None
    picked: dict[str, dict[str, Any]] = {}
    late: list[dict[str, Any]] = []
    related: list[dict[str, Any]] = []
    neighbor_count = 0
    window = {"limit": RECENT_WINDOW, "scanned": 0, "saturated": False}
    out_of_focus = 0
    tied = []
    if focused is not None:
        same = [
            hit
            for hit in relevant
            if (hit["source"], hit["thread"]) == (focused["source"], focused["thread"])
        ]
        others = [hit for hit in relevant if hit not in same]
        tied = [h for h in others if score(h)[:-2] == score(focused)[:-2]]
        if tied:
            unknowns.append("multiple threads match equally well, verify which applies")
        # Short replies can replace a plan without naming it. Inspect a bounded
        # number of later turns in the focused thread and say when that window
        # could not reach back to the focus.
        recent, saturated = _recent_after(
            store, project, focused["source"], focused["thread"], focused["event_id"]
        )
        window = {"limit": RECENT_WINDOW, "scanned": len(recent), "saturated": saturated}
        late = [row for row in recent if _correction(row["text"])]
        # Another source or thread counts only when it is about the same topic,
        # is newer than the focus, and itself signals a change.
        need = min(2, len(subject))
        for hit in others:
            topical = _overlap(hit["text"], subject) >= need or (codes and coded(hit))
            if topical and _signal(hit["text"]) and hit["at"] >= focused["at"]:
                related.append(hit)
        alternative = [h for h in tied if h not in related][:1]
        out_of_focus = len(others) - len(related) - len(alternative)
        ordered = [
            focused,
            *late,
            *sorted(related, key=lambda h: (h["at"], h["event_id"]), reverse=True),
        ]
        ordered += alternative + same[1:]
        for neighbor in _neighbors(
            store, project, focused["source"], focused["thread"], focused["event_id"]
        ):
            if neighbor["event_id"] not in {hit["event_id"] for hit in ordered}:
                ordered.append(neighbor)
                neighbor_count += 1
        for hit in ordered:
            picked.setdefault(hit["event_id"], hit)
        if late:
            unknowns.append(
                "a later message in the focused thread signals a change, check whether it replaces the focus"
            )
        if related:
            unknowns.append(
                "a related change appears in another source or thread, which one applies is not established"
            )
        if saturated:
            unknowns.append(
                f"only the latest {RECENT_WINDOW} turns after the focus were checked for corrections"
            )
    elif found:
        unknowns.append("matches contained no subject term from the query")
    candidates = list(picked.values())

    backlog = _backlog(store, project, sources)
    if backlog:
        unknowns.append("some current messages are not yet in the vector index")
    personal = bool(terms.intersection(_PERSONAL_WORDS))
    if personal:
        unknowns.append("a source or role label does not establish who said something")

    raw_coverage = store.status(project, sources)
    support: dict[str, Any] = {
        "version": VERSION,
        "focused_thread": focused is not None,
        "neighbor_count": neighbor_count,
        "update_signal_count": sum(_signal(hit["text"]) for hit in candidates),
        "late_corrections": len(late),
        "related_changes": len(related),
        "exact_codes": codes,
        "recent_window": window,
        "ambiguous": bool(tied),
        "hybrid_used": any(_fused(r) for r in rankings),
        "semantic_agreement": focused is not None
        and any(focused["event_id"] in s["lexical"] & s["semantic"] for s in signals),
        "attribution": "caution" if personal else "not_claimed",
        "unknowns": unknowns,
    }
    if backlog is not None:
        support["projection_backlog"] = backlog
    omitted_seed = search_omitted + filler_only + out_of_focus
    tiers = [
        (
            f"{rankings[0]}+focused-thread-v2",
            trust,
            {
                "project": raw_coverage["project"],
                "sources": [
                    {"source": row["source"], "current": row["current"], "latest": row["latest"]}
                    for row in raw_coverage["sources"]
                ],
            },
            support,
        ),
        (
            f"{rankings[0]}+focused-thread-v2",
            trust,
            {"project": project, "source_count": len(sources)},
            {
                "version": VERSION,
                "focused_thread": focused is not None,
                "attribution": support["attribution"],
                "unknowns": unknowns,
            },
        ),
        (
            "focused-thread-v2",
            "historical evidence",
            {"source_count": len(sources)},
            {"version": VERSION, "focused_thread": focused is not None},
        ),
    ]
    chosen = None
    for ranking, trust_label, coverage, tier_support in tiers:
        base = {
            "hits": [],
            "omitted": omitted_seed + len(candidates),
            "ranking": ranking,
            "trust": trust_label,
            "coverage": coverage,
            "support": tier_support,
        }
        if len(encode(base)) + 1 > budget:
            continue
        hits, omitted = _fit(base, candidates, budget, omitted_seed, query)
        result = {**base, "hits": hits, "omitted": omitted}
        if chosen is None:
            chosen = result
        # Prefer richer metadata, but never at the cost of dropping the focus.
        if not candidates or (hits and hits[0]["event_id"] == candidates[0]["event_id"]):
            return result
    if chosen is None:
        raise ValueError("budget too small for this scope")
    return chosen
