"""Lesson 3. Find matches and fit whole citations into a small prompt."""

import re

from .records import encode, slug


def scope(project: str, sources: list[str]) -> tuple:
    """Generate only placeholders for SQL. Bind every value separately."""
    if not isinstance(sources, (list, tuple)) or not 1 <= len(sources) <= 32:
        raise ValueError("supply 1 to 32 sources")
    return (slug(project), *dict.fromkeys(slug(s) for s in sources))


def expression(query: str) -> str:
    """FTS5 has a query language. Our callers supply plain words."""
    if not isinstance(query, str) or len(query) > 512:
        raise ValueError("query must be at most 512 characters")
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", query.lower())))
    if not 1 <= len(words) <= 96:
        raise ValueError("supply 1 to 96 distinct search terms")
    return " OR ".join(f'"{word}"' for word in words)


def excerpt(hit: dict, query: str, width: int = 600) -> dict:
    """Quote a continuous range. Offsets are Unicode character positions."""
    text = hit["text"]
    if len(text) <= width:
        return hit
    # Prefer a long subject term over a short question word. Match on the
    # original string because case folding can change its character count.
    terms = sorted(set(re.findall(r"[^\W_]+", query)), key=lambda term: (-len(term), term))
    match = next((m for word in terms[:12] if (m := re.search(re.escape(word), text, re.I))), None)
    start = min(max(0, match.start() - width // 3), len(text) - width) if match else 0
    total = hit.get("text_total", len(text))
    offset = hit.get("text_offset", 0) + start
    return {
        **hit,
        "text": text[start : start + width],
        "text_offset": offset,
        "text_total": total,
        "next_offset": offset + width if offset + width < total else None,
        "text_complete": False,
    }


def page(hit, offset=None, limit=None):
    """Resolve an exact revision, then page that immutable text."""
    text = hit["text"]
    if offset is None and limit is None and len(text) <= 8192:
        return hit
    offset = 0 if offset is None else offset
    limit = 8192 if limit is None else limit
    if (
        type(offset) is not int
        or type(limit) is not int
        or not 0 <= offset <= len(text)
        or not 1 <= limit <= 32000
    ):
        raise ValueError("invalid evidence page")
    end = min(len(text), offset + limit)
    return dict(
        hit,
        text=text[offset:end],
        text_offset=offset,
        text_total=len(text),
        text_complete=offset == 0 and end == len(text),
        next_offset=end if end < len(text) else None,
        previous_offset=max(0, offset - limit) if offset else None,
    )


def pack(result: dict, budget: int, query: str | None = None) -> dict:
    """Try the next hit even if a large first hit did not fit."""
    if type(budget) is not int or not 256 <= budget <= 32_000:
        raise ValueError("budget must be 256 to 32000 bytes")
    brief = {**result, "hits": [], "omitted": len(result["hits"]) + result["omitted"]}
    if len(encode(brief)) + 1 > budget:
        brief = {k: v for k, v in brief.items() if k in ("hits", "omitted", "trust", "ranking")}
    # Measure with the metadata and the final newline. Never truncate a quote
    # halfway through a codepoint or detach a passage from its citation.
    for hit in result["hits"]:
        widths = (len(hit["text"]), 600, 200, 64) if query else (len(hit["text"]),)
        for width in widths:
            quote = excerpt(hit, query or "", width)
            candidate = {**brief, "hits": [*brief["hits"], quote], "omitted": brief["omitted"] - 1}
            if len(encode(candidate)) + 1 <= budget:
                brief = candidate
                break
    return brief
