"""Local web server: loopback only, and closed to requests from other websites."""

import json
import re
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from docdesk.ask import ask
from docdesk.export import export_documents, export_items
from docdesk.reader import MAX_BYTES, DocumentError
from docdesk.store import CorrectionError, Doc, Store

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
CSP = "default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"


def summary(d: Doc) -> dict[str, Any]:
    ex = d.extraction
    return {
        "id": d.id, "name": d.name, "status": d.status, "type": ex.doc_type.value,
        "supplier": ex.value("supplier"), "issue_date": ex.value("issue_date"),
        "currency": ex.value("currency"), "total": ex.value("total"), "problems": len(ex.problems),
    }


def detail(d: Doc) -> dict[str, Any]:
    return {**summary(d), "pages": d.pages, "extraction": asdict(d.extraction)}


def answer_json(docs: list[Doc], question: str) -> dict[str, Any]:
    answer = ask(docs, question)
    out: dict[str, Any] = {"kind": answer.kind, "text": answer.text}
    if answer.totals:
        t = answer.totals
        out["totals"] = {
            "sums": {cur: str(v) for cur, v in t.sums.items()},
            "documents": [{"id": c.doc_id, "name": c.name, "issued": c.issued, "type": c.doc_type, "currency": c.currency,
                           "total": str(c.total)} for c in t.counted],
            "in_review": t.in_review,
        }
    out["hits"] = [
        {"doc_id": h.passage.doc_id, "name": h.passage.name, "page": h.passage.page,
         "sentences": [{"text": s, "hit": i in h.highlight} for i, s in enumerate(h.passage.sentences)]}
        for h in answer.hits
    ]
    return out


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, store: Store, port: int) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.store = store


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        pass  # questions and file names stay out of the terminal

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            **(headers or {}),
        }.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: object, status: int = 200) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _error(self, status: int, message: str) -> None:
        self.close_connection = True
        self._json({"error": message}, status)

    def _allowed(self, writing: bool) -> bool:
        """Host must be this server (stops DNS rebinding). Writes must also come from this page (Origin),
        and the browser must not say the request is cross-site."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        ok = (
            host in hosts
            and (origin == f"http://{host}" if writing or origin is not None else True)
            and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")
        )
        if not ok:
            self._discard_body()
            self._error(HTTPStatus.FORBIDDEN, "Request refused: it did not come from the docdesk page.")
        return ok

    def _discard_body(self) -> None:
        """Read a small unwanted body so the refusal reaches the sender instead of a reset connection."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < length <= 1_000_000:
            self.rfile.read(length)

    def _body(self, limit: int) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self._error(HTTPStatus.LENGTH_REQUIRED, "Missing length.")
        elif length > limit:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Too large.")
        else:
            return self.rfile.read(length)
        return None

    def _object(self, limit: int = 20_000) -> dict[str, Any] | None:
        data = self._body(limit)
        if data is None:
            return None
        try:
            parsed = json.loads(data)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            self._error(HTTPStatus.BAD_REQUEST, "Send a JSON object.")
            return None
        return parsed

    def do_GET(self) -> None:
        if not self._allowed(writing=False):
            return
        url = urlsplit(self.path)
        store = self.server.store
        if url.path in STATIC:
            name, content_type = STATIC[url.path]
            body = resources.files("docdesk").joinpath("static", name).read_bytes()
            self._send(200, body, content_type, {"Content-Security-Policy": CSP})
        elif url.path == "/api/documents":
            self._json([summary(d) for d in store.documents()])
        elif (m := re.fullmatch(r"/api/documents/(\d{1,12})", url.path)) and (doc := store.get(int(m[1]))):
            self._json(detail(doc))
        elif url.path == "/export.csv":
            items = parse_qs(url.query).get("items") == ["1"]
            text = export_items(store.documents()) if items else export_documents(store.documents())
            name = "docdesk-items.csv" if items else "docdesk-documents.csv"
            self._send(200, text.encode("utf-8-sig"), "text/csv; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="{name}"'})
        else:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_POST(self) -> None:
        if not self._allowed(writing=True):
            return
        path = urlsplit(self.path).path
        store = self.server.store
        if path == "/api/documents":
            data = self._body(MAX_BYTES)
            if data is None:
                return
            try:
                doc, state = store.add(unquote(self.headers.get("X-Filename", "")), data)
            except DocumentError as error:
                self._json({"error": str(error)}, HTTPStatus.UNPROCESSABLE_ENTITY)
                return
            self._json({"state": state, **summary(doc)})
        elif path == "/api/ask":
            body = self._object(10_000)
            if body is None:
                return
            question = body.get("question")
            if not isinstance(question, str) or not question.strip():
                self._error(HTTPStatus.BAD_REQUEST, "Send a question.")
                return
            self._json(answer_json(store.documents(), question))
        elif (m := re.fullmatch(r"/api/documents/(\d{1,12})/approve", path)) and (approved := store.approve(int(m[1]))):
            self._json(summary(approved))
        else:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_PUT(self) -> None:
        if not self._allowed(writing=True):
            return
        m = re.fullmatch(r"/api/documents/(\d{1,12})", urlsplit(self.path).path)
        if not m:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return
        body = self._object()
        if body is None:
            return
        changes = body.get("changes")
        if not isinstance(changes, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in changes.items()):
            self._error(HTTPStatus.BAD_REQUEST, "Send changes as field: text.")
            return
        try:
            doc = self.server.store.correct(int(m[1]), changes)
        except CorrectionError as error:
            self._json({"error": str(error)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if doc is None:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
        else:
            self._json(detail(doc))

    def do_DELETE(self) -> None:
        if not self._allowed(writing=True):
            return
        m = re.fullmatch(r"/api/documents/(\d{1,12})", urlsplit(self.path).path)
        if not m or self.server.store.get(int(m[1])) is None:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return
        self.server.store.remove(int(m[1]))
        self._json({})


def make_server(store: Store, port: int) -> Server:
    return Server(store, port)
