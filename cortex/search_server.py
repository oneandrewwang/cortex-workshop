"""A loopback reader. The operator chooses the databases and scope at startup."""

import json
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock

from . import access, history, monitor
from .records import _unique, encode
from .retrieval import page, scope
from .store import COLUMNS, Store

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
}
PAGE = 24


def transcript(store, project, sources, event_id, revision, offset=None, passage=None):
    """Resolve the exact anchor first. Its source and thread select the page."""
    if not isinstance(event_id, str) or not isinstance(revision, str):
        raise ValueError("expected a citation")
    db = store.db
    prefix = "archive_" if isinstance(store, history.Archive) else ""
    visible = f"""FROM {prefix}revisions r JOIN {prefix}heads h ON h.active=r.id
                  WHERE h.withdrawn=0 AND r.project=?"""
    with db:
        db.execute("BEGIN")
        anchor = db.execute(
            f"""SELECT r.id,r.source,r.thread,r.at {visible}
                AND r.source IN ({",".join("?" for _ in sources)})
                AND r.event_id=? AND r.revision=?""",
            (project, *sources, event_id, revision),
        ).fetchone()
        if anchor is None:
            raise LookupError("citation unavailable")
        thread = visible + " AND r.source=? AND r.thread=?"
        args = project, anchor["source"], anchor["thread"]
        total, position = db.execute(
            f"SELECT count(*),sum((r.at,r.id)<(?,?)) {thread}",
            (anchor["at"], anchor["id"], *args),
        ).fetchone()
        if offset is None:
            offset = position // PAGE * PAGE
        if type(offset) is not int or not 0 <= offset < total:
            raise ValueError("invalid page")
        if passage is not None and (
            not isinstance(passage, dict) or set(passage) != {"event_id", "revision", "offset"}
        ):
            raise ValueError("invalid passage")
        rows = db.execute(
            f"SELECT r.id {thread} ORDER BY r.at,r.id LIMIT ? OFFSET ?",
            (*args, PAGE, offset),
        ).fetchall()
        messages = []
        resolved = False
        for (row_id,) in rows:
            item = dict(
                db.execute(
                    f"SELECT {COLUMNS} FROM {prefix}revisions r WHERE r.id=?", (row_id,)
                ).fetchone()
            )
            position = None
            if (
                passage
                and item["event_id"] == passage["event_id"]
                and item["revision"] == passage["revision"]
            ):
                position = passage["offset"]
                resolved = True
            messages.append(page(item, position))
        if passage and not resolved:
            raise LookupError("passage unavailable")
        if prefix:
            for message in messages:
                pointer = db.execute(
                    """SELECT i.input_id,i.source_location,i.sha256,i.format,r.line_no AS line
                    FROM archive_revisions r JOIN archive_inputs i ON i.input_id=r.input_id
                    WHERE r.event_id=? AND r.revision=?""",
                    (message["event_id"], message["revision"]),
                ).fetchone()
                message["provenance"] = dict(pointer)
    return {
        "messages": messages,
        "offset": offset,
        "total": total,
        "previous": max(0, offset - PAGE) if offset else None,
        "next": offset + PAGE if offset + PAGE < total else None,
        "anchor": event_id,
    }


class ReaderServer(ThreadingHTTPServer):
    """Limit outstanding requests, including idle connections."""

    def __init__(self, *args):
        self.slots = BoundedSemaphore(16)
        super().__init__(*args)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # A broken connection must not log a client or its request.


def make_server(
    db: Path,
    project: str,
    sources: list[str],
    *,
    key: str,
    port=0,
    model_dir=None,
    qdrant=None,
    archive=None,
    grants=(),
):
    project, *sources = scope(project, sources)
    if not key or not key.isascii() or not 0 <= port <= 65535:
        raise ValueError("invalid web configuration")
    issued = access.issue(project, sources, grants, archive=bool(archive))
    clients = {**issued, key: access.Grant("owner", "owner", tuple(sources))}
    # Serialize inference so repeated requests can't load multiple large models.
    gate = Lock()

    def respond(grant, route, request):
        if not isinstance(request, dict):
            raise ValueError("expected a JSON object")
        allowed = access.authorize(grant, route, request)
        use_history = request.get("history", False)
        if type(use_history) is not bool or (use_history and not archive):
            raise ValueError("archive unavailable")
        if route == "/v1/history":
            options = {k: v for k, v in request.items() if k not in {"source", "history", "query"}}
            return history.search(
                archive,
                project,
                allowed,
                request["query"],
                model_dir=model_dir,
                qdrant=qdrant,
                **options,
            )
        if route in ("/v1/evidence", "/v1/history/evidence"):
            citation = request["event_id"], request["revision"]
            if not all(isinstance(value, str) for value in citation):
                raise ValueError("invalid citation")
            if use_history:
                return page(
                    history.evidence(archive, project, allowed, *citation),
                    request.get("offset"),
                    request.get("limit"),
                )
            with Store(db, readonly=True) as reader:
                return page(
                    reader.evidence(project, allowed, *citation),
                    request.get("offset"),
                    request.get("limit"),
                )
        mode = request.get("mode", "hybrid")
        if mode not in ("hybrid", "text"):
            raise ValueError("invalid mode")
        model = model_dir if mode == "hybrid" else None
        if route == "/api/thread":
            with (
                history.Archive(archive, readonly=True) if use_history else Store(db, readonly=True)
            ) as reader:
                return transcript(
                    reader,
                    project,
                    allowed,
                    request["event_id"],
                    request["revision"],
                    request.get("offset"),
                    request.get("passage"),
                )
        if route == "/v1/context":
            with Store(
                db, readonly=True, model_dir=model, qdrant=qdrant if model else None
            ) as reader:
                args = (project, allowed, request["query"], request.get("budget", 2400))
                version = request.get("version", 1)
                if type(version) is not int or version not in (1, 2):
                    raise ValueError("invalid handoff version")
                if version == 2:
                    from .continuity import handoff

                    return handoff(reader, *args)
                return reader.context(*args)
        if route in ("/api/search", "/v1/search"):
            start = time.monotonic()
            if use_history:
                result = history.search(
                    archive,
                    project,
                    allowed,
                    request["query"],
                    mode="deep" if model else "keyword",
                    budget=32000,
                    limit=20,
                    model_dir=model,
                    qdrant=qdrant if model else None,
                )
            else:
                with Store(
                    db, readonly=True, model_dir=model, qdrant=qdrant if model else None
                ) as reader:
                    result = reader.search(
                        project, allowed, request["query"], request.get("limit", 20)
                    )
            return dict(result, elapsed_ms=round((time.monotonic() - start) * 1000))
        if request:
            raise ValueError("unexpected arguments")
        with Store(db, readonly=True, model_dir=model_dir, qdrant=qdrant) as reader:
            if route in ("/api/status", "/v1/status"):
                return dict(
                    reader.status(project, allowed),
                    history=bool(archive) and grant.operation == "owner",
                    semantic=bool(model_dir),
                    monitor=grant.operation == "owner",
                )
            if route in ("/api/monitor", "/v1/monitor"):
                return monitor.report(reader, project, allowed)
        raise LookupError("unknown route")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *args):
            pass  # Never log URLs, request bodies or headers.

        def reply(self, status, data, content_type="application/json"):
            body = data if isinstance(data, bytes) else encode(data)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            return (
                len(self.headers.get_all("Host", [])) == 1
                and len(self.headers.get_all("Origin", [])) <= 1
                and host in {f"127.0.0.1:{port}", f"localhost:{port}"}
                and self.headers.get("Origin") in (None, f"http://{host}")
                and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")
            )

        def do_GET(self):
            if not self.local() or self.path not in ASSETS:
                return self.reply(404, {"error": "Unavailable"})
            name, mime = ASSETS[self.path]
            self.reply(200, (Path(__file__).parent / "web" / name).read_bytes(), mime)

        def do_POST(self):
            grant = access.authenticate(self.headers, clients)
            if not self.local() or grant is None:
                return self.reply(401, {"error": "Check the access key and local address."})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    len(self.headers.get_all("Content-Length", [])) != 1
                    or not 1 <= size <= 16384
                    or self.headers.get_content_type() != "application/json"
                    or "Transfer-Encoding" in self.headers
                ):
                    raise ValueError("invalid input")
                request = json.loads(
                    self.rfile.read(size).decode("utf-8"), object_pairs_hook=_unique
                )
                needs_model = (
                    model_dir
                    and self.path in {"/api/search", "/v1/search", "/v1/context", "/v1/history"}
                    and isinstance(request, dict)
                    and request.get("mode") not in ("text", "keyword")
                )
                if needs_model:
                    with gate:
                        result = respond(grant, self.path, request)
                else:
                    result = respond(grant, self.path, request)
            except PermissionError:
                return self.reply(403, {"error": "Operation unavailable for this key."})
            except KeyError:
                return self.reply(400, {"error": "Missing fields."})
            except LookupError:
                return self.reply(404, {"error": "Unavailable in this scope. Search again."})
            except (ValueError, TypeError, RecursionError):
                return self.reply(
                    400, {"error": "Check the source, search terms and history selection."}
                )
            except Exception:
                return self.reply(503, {"error": "Reader unavailable. Check the local service."})
            self.reply(200, result)

    server = ReaderServer(("127.0.0.1", port), Handler)
    server.issued = issued
    return server


def run_web(db, project, sources, model_dir, qdrant, archive, port, grants=()):
    if not sys.stderr.isatty():
        raise ValueError("start web in an interactive terminal to protect the temporary key")
    key = secrets.token_urlsafe(32)
    with make_server(
        db,
        project,
        sources,
        port=port,
        key=key,
        model_dir=model_dir,
        qdrant=qdrant,
        archive=archive,
        grants=grants,
    ) as server:
        print(f"Open http://127.0.0.1:{server.server_port}/  •  Ctrl+C to stop", file=sys.stderr)
        print(f"Temporary access key  {key}", file=sys.stderr)
        for token, client in server.issued.items():
            print(f"{client.name} ({client.operation})  {token}", file=sys.stderr)
        server.serve_forever()
