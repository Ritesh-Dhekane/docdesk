import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from docdesk.server import make_server
from docdesk.store import Store

EVAL = Path(__file__).resolve().parent.parent / "eval" / "samples"


class Client:
    def __init__(self, port: int) -> None:
        self.port = port

    def call(self, method: str, path: str, body: bytes | None = None, *, host: str | None = None,
             origin: str | None = "same", headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        host = host or f"127.0.0.1:{self.port}"
        sent = {"Host": host, **(headers or {})}
        if origin:
            sent["Origin"] = f"http://{host}" if origin == "same" else origin
        conn.request(method, path, body=body, headers=sent)
        res = conn.getresponse()
        data = res.read()
        out = (res.status, {k.lower(): v for k, v in res.getheaders()}, data)
        conn.close()
        return out

    def json(self, method: str, path: str, payload: Any = None, **kw: Any) -> tuple[int, Any]:
        body = None if payload is None else json.dumps(payload).encode()
        status, _, data = self.call(method, path, body, headers={"Content-Type": "application/json"}, **kw)
        return status, json.loads(data)


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[Client]:
    server = make_server(Store(tmp_path), 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.server_address[0] == "127.0.0.1"  # never all interfaces
    yield Client(server.server_address[1])
    server.shutdown()
    server.server_close()


def upload(c: Client, path: str, name: str = "") -> tuple[int, Any]:
    data = (EVAL / path).read_bytes()
    status, _, body = c.call("POST", "/api/documents", data, headers={"X-Filename": name or path.split("/")[-1]})
    return status, json.loads(body)


def test_page_and_headers(client: Client) -> None:
    status, headers, body = client.call("GET", "/", origin=None)
    assert status == 200 and b"docdesk" in body
    assert "default-src 'self'" in headers["content-security-policy"] and headers["cache-control"] == "no-store"
    assert client.call("GET", "/app.js", origin=None)[0] == 200


def test_other_hosts_and_other_sites_are_refused(client: Client) -> None:
    assert client.call("GET", "/api/documents", host="evil.example", origin=None)[0] == 403  # DNS rebinding
    assert client.call("GET", "/api/documents", host=f"evil.example:{client.port}", origin=None)[0] == 403
    assert client.call("GET", "/api/documents", origin="http://evil.example")[0] == 403
    assert client.call("GET", "/api/documents", origin=None, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert client.call("GET", "/export.csv", origin=None, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert client.call("GET", "/api/documents", origin=None, headers={"Sec-Fetch-Site": "none"})[0] == 200
    assert client.call("GET", "/api/documents", host=f"localhost:{client.port}", origin=None)[0] == 200


@pytest.mark.parametrize("origin", [None, "http://evil.example", "null", "http://127.0.0.1:1"])
def test_writes_need_the_page_as_origin(client: Client, origin: str | None) -> None:
    for method, path in (("POST", "/api/documents"), ("POST", "/api/ask"), ("PUT", "/api/documents/1"),
                         ("DELETE", "/api/documents/1"), ("POST", "/api/documents/1/approve")):
        assert client.call(method, path, b"{}", origin=origin, headers={"X-Filename": "a.txt"})[0] == 403


def test_add_correct_approve_ask_export_remove(client: Client) -> None:
    status, doc = upload(client, "tuning/01-invoice-harbour.pdf")
    assert status == 200 and doc["state"] == "added"
    status, one = client.json("GET", f"/api/documents/{doc['id']}", origin=None)
    assert status == 200 and one["extraction"]["fields"]["total"]["place"]["page"] == 1 and one["pages"][0]
    status, fixed = client.json("PUT", f"/api/documents/{doc['id']}", {"changes": {"supplier": "=HYPERLINK(1)"}})
    assert status == 200 and fixed["extraction"]["fields"]["supplier"]["source"] == "person"
    assert client.json("PUT", f"/api/documents/{doc['id']}", {"changes": {"total": "abc"}})[0] == 422
    assert client.json("PUT", f"/api/documents/{doc['id']}", {"changes": {"total": 5}})[0] == 400
    assert client.json("POST", f"/api/documents/{doc['id']}/approve", {})[1]["status"] == "approved"
    status, answer = client.json("POST", "/api/ask", {"question": "How much did we pay in all the documents?"})
    assert status == 200 and answer["kind"] == "totals" and answer["totals"]["documents"]
    status, answer = client.json("POST", "/api/ask", {"question": "boiling point of nitrogen"})
    assert answer["kind"] == "refusal"
    assert client.json("POST", "/api/ask", {"question": 5})[0] == 400
    status, headers, csv_bytes = client.call("GET", "/export.csv", origin=None)
    assert status == 200 and "attachment" in headers["content-disposition"]
    assert b"'=HYPERLINK(1)" in csv_bytes  # the formula is neutralised in the export
    assert client.json("DELETE", f"/api/documents/{doc['id']}")[0] == 200
    assert client.json("GET", f"/api/documents/{doc['id']}", origin=None)[0] == 404


def test_scanned_image_is_explained(client: Client, tmp_path: Path) -> None:
    status, _, body = client.call("POST", "/api/documents", b"\xff\xd8\xff", headers={"X-Filename": "receipt.jpg"})
    assert status == 422 and "scanned image" in json.loads(body)["error"]


def test_bad_requests(client: Client) -> None:
    assert client.call("POST", "/api/ask", b"not json")[0] == 400
    assert client.call("POST", "/api/documents", b"", headers={"X-Filename": "a.txt"})[0] == 422  # empty file
    assert client.call("GET", "/nope", origin=None)[0] == 404
    assert client.call("GET", "/api/documents/99999999999999", origin=None)[0] == 404
