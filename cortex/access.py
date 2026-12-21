"""Issue independent in-memory keys. The request can narrow an existing scope."""

import hmac
import secrets
from dataclasses import dataclass

from .records import slug
from .retrieval import scope


@dataclass(frozen=True)
class Grant:
    name: str
    operation: str
    sources: tuple[str, ...]


def issue(project, sources, grants, *, archive=False):
    """Parse --grant name:operation:source,source. Never accept keys on the CLI."""
    result = {}
    names = set()
    for spec in grants:
        parts = spec.split(":")
        if len(parts) != 3:
            raise ValueError("expected name:operation:source,source")
        name, operation, requested = parts
        slug(name)
        if name in names or name == "owner":
            raise ValueError("duplicate or reserved client name")
        names.add(name)
        if operation not in {"read", "browse", "history", "monitor"}:
            raise ValueError("unknown client operation")
        if operation == "history" and not archive:
            raise ValueError("a history client needs --archive")
        _, *allowed = scope(project, requested.split(","))
        if not set(allowed) <= set(sources):
            raise ValueError("grant exceeds the server scope")
        result[secrets.token_urlsafe(32)] = Grant(name, operation, tuple(allowed))
    return result


def authenticate(headers, grants):
    values = headers.get_all("Authorization", [])
    if len(values) != 1 or not values[0].isascii():
        return None
    for key, grant in grants.items():
        if hmac.compare_digest(values[0], "Bearer " + key):
            return grant
    return None


# Separate browse and retrieval clients. A history key cannot query the live
# store, even if a source with the very same name exists in both files.
ROUTES = {
    "/v1/status": ("read", set()),
    "/v1/search": ("read", {"source", "query", "limit", "mode"}),
    "/v1/context": ("read", {"source", "query", "budget", "version", "mode"}),
    "/v1/evidence": ("read", {"source", "event_id", "revision", "offset", "limit"}),
    "/v1/history": (
        "history",
        {
            "source",
            "history",
            "query",
            "limit",
            "mode",
            "budget",
            "thread",
            "role",
            "after",
            "before",
        },
    ),
    "/v1/history/evidence": (
        "history",
        {"source", "history", "event_id", "revision", "offset", "limit"},
    ),
    "/v1/monitor": ("monitor", set()),
    "/api/status": ("browse", set()),
    "/api/search": ("browse", {"source", "query", "mode", "history"}),
    "/api/thread": ("browse", {"source", "event_id", "revision", "offset", "history", "passage"}),
    "/api/monitor": ("owner", set()),
}


def authorize(grant, route, request):
    if route not in ROUTES:
        raise LookupError("unknown route")
    operation, fields = ROUTES[route]
    if grant.operation not in ("owner", operation):
        raise PermissionError("operation denied")
    if set(request) - fields:
        raise ValueError("unexpected fields")
    if operation == "history" and request.get("history") is not True:
        raise PermissionError("history must be explicit")
    if request.get("history") and grant.operation not in ("history", "owner"):
        raise PermissionError("archive unavailable")
    source = request.get("source")
    if source is not None and source not in grant.sources:
        if grant.operation == "owner":
            raise ValueError("source outside client scope")
        raise PermissionError("source outside client scope")
    return [source] if source is not None else list(grant.sources)
