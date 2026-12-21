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
    if not 1 <= len(words) <= 24:
        raise ValueError("supply 1 to 24 distinct search terms")
    return " OR ".join(f'"{word}"' for word in words)


def pack(result: dict, budget: int) -> dict:
    """Try the next hit even if a large first hit did not fit."""
    if type(budget) is not int or not 256 <= budget <= 32_000:
        raise ValueError("budget must be 256 to 32000 bytes")
    brief = {**result, "hits": [], "omitted": len(result["hits"]) + result["omitted"]}
    # Measure with the metadata and the final newline. Never truncate a quote
    # halfway through a codepoint or detach a passage from its citation.
    for hit in result["hits"]:
        candidate = {**brief, "hits": [*brief["hits"], hit], "omitted": brief["omitted"] - 1}
        if len(encode(candidate)) + 1 <= budget:
            brief = candidate
    return brief
