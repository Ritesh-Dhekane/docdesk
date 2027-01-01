"""The MCP server, driven by a real client over stdio in a separate process."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from docdesk.store import Store

mcp = pytest.importorskip("mcp")
from mcp.client.stdio import StdioServerParameters  # noqa: E402

EVAL = Path(__file__).resolve().parent.parent / "eval" / "samples"


def session(data_dir: Path, work: Any) -> Any:
    params = StdioServerParameters(command=sys.executable, args=["-m", "docdesk", "--data-dir", str(data_dir), "mcp"])

    async def run() -> Any:
        async with mcp.Client(params) as client:
            return await work(client)

    return asyncio.run(asyncio.wait_for(run(), timeout=60))


def payload(result: Any) -> Any:
    data = result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)
    return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    store = Store(tmp_path / "data")
    for name in ("tuning/04-invoice-quillon.pdf", "tuning/05-letter-westmouth.pdf"):
        doc, _ = store.add(name.split("/")[1], (EVAL / name).read_bytes())
        store.approve(doc.id)
    return tmp_path / "data"


def test_a_real_client_session(data_dir: Path) -> None:
    async def work(client: Any) -> Any:
        tools = (await client.list_tools()).tools
        listed = payload(await client.call_tool("list_documents", {}))
        fields = payload(await client.call_tool("get_fields", {"id": listed[0]["id"]}))
        missing = await client.call_tool("get_fields", {"id": 999})
        found = payload(await client.call_tool("search_documents", {"question": "Letterheads business cards"}))
        none = payload(await client.call_tool("search_documents", {"question": "boiling point of nitrogen"}))
        money = payload(await client.call_tool("get_totals", {"supplier": "Quillon Print Works Ltd"}))
        bad = await client.call_tool("get_totals", {"first_day": "yesterday"})
        alive = payload(await client.call_tool("list_documents", {}))
        return tools, listed, fields, missing.is_error, found, none, money, bad.is_error, alive

    tools, listed, fields, missing, found, none, money, bad, alive = session(data_dir, work)
    assert {t.name for t in tools} == {"list_documents", "get_fields", "search_documents", "get_totals"}  # read-only
    assert {d["file"] for d in listed} == {"04-invoice-quillon.pdf", "05-letter-westmouth.pdf"}
    invoice = next(d for d in listed if d["type"] == "invoice")
    detail = payload(session(data_dir, lambda c: c.call_tool("get_fields", {"id": invoice["id"]})))
    assert detail["fields"]["total"]["page"] == 1 and detail["fields"]["total"]["line"] >= 1
    assert detail["line_items"] and fields["note"].startswith("Text from the user's documents")
    assert missing is True and bad is True
    assert found["found"] is True and found["results"][0]["page"] == 1
    assert none["found"] is False
    assert money["sums"] == {"GBP": detail["fields"]["total"]["value"]} and len(money["documents"]) == 1
    assert len(alive) == 2  # the server survived the bad calls
