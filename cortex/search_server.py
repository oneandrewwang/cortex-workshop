"""A loopback reader. The operator chooses the databases and scope at startup."""

import hmac
import json
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from . import history, monitor
from .records import encode
from .retrieval import scope
from .store import COLUMNS, Store

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
}
PAGE = 24


def transcript(store, project, sources, event_id, revision, offset=None):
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
        rows = db.execute(
            f"SELECT {COLUMNS} {thread} ORDER BY r.at,r.id LIMIT ? OFFSET ?",
            (*args, PAGE, offset),
        ).fetchall()
        messages = [dict(row) for row in rows]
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
):
    project, *sources = scope(project, sources)
    if not key or not key.isascii() or not 0 <= port <= 65535:
        raise ValueError("invalid web configuration")
    # Serialize inference so repeated requests can't load multiple large models.
    gate = Lock()

    def respond(route, request):
        if not isinstance(request, dict):
            raise ValueError("expected a JSON object")
        use_history = request.get("history", False)
        if type(use_history) is not bool or (use_history and not archive):
            raise ValueError("archive unavailable")
        source = request.get("source")
        if source is not None and source not in sources:
            raise ValueError("invalid source")
        allowed = sources if source is None else [source]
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
                )
        if route == "/api/search":
            start = time.monotonic()
            if use_history:
                result = history.search(
                    archive,
                    project,
                    allowed,
                    request["query"],
                    mode="auto" if model else "keyword",
                    budget=32000,
                    limit=20,
                    model_dir=model,
                    qdrant=qdrant if model else None,
                )
            else:
                with Store(
                    db, readonly=True, model_dir=model, qdrant=qdrant if model else None
                ) as reader:
                    result = reader.search(project, allowed, request["query"], 20)
            return dict(result, elapsed_ms=round((time.monotonic() - start) * 1000))
        if request:
            raise ValueError("unexpected arguments")
        with Store(db, readonly=True, model_dir=model_dir, qdrant=qdrant) as reader:
            if route == "/api/status":
                return dict(
                    reader.status(project, sources), history=bool(archive), semantic=bool(model_dir)
                )
            if route == "/api/monitor":
                return monitor.report(reader, project, sources)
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
                host in {f"127.0.0.1:{port}", f"localhost:{port}"}
                and self.headers.get("Origin") in (None, f"http://{host}")
                and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")
            )

        def do_GET(self):
            if not self.local() or self.path not in ASSETS:
                return self.reply(404, {"error": "Unavailable"})
            name, mime = ASSETS[self.path]
            self.reply(200, (Path(__file__).parent / "web" / name).read_bytes(), mime)

        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            if (
                not self.local()
                or not auth.isascii()
                or not hmac.compare_digest(auth, "Bearer " + key)
            ):
                return self.reply(401, {"error": "Check the access key and local address."})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    not 1 <= size <= 16384
                    or self.headers.get_content_type() != "application/json"
                    or "Transfer-Encoding" in self.headers
                ):
                    raise ValueError("invalid input")
                request = json.loads(self.rfile.read(size).decode("utf-8"))
                with gate:
                    result = respond(self.path, request)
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

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def run_web(db, project, sources, model_dir, qdrant, archive, port):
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
    ) as server:
        print(f"Open http://127.0.0.1:{server.server_port}/  •  Ctrl+C to stop", file=sys.stderr)
        print(f"Temporary access key  {key}", file=sys.stderr)
        server.serve_forever()
