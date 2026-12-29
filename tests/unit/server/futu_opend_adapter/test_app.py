"""The Futu OpenD adapter on loopback HTTP, in process, and its bundle."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig
from src.server.futu_opend_adapter.server import DEFAULT_LISTEN, MCP_PATH, build_app
from tests.unit.mcp_servers.test_futu_opend import FakeDF, make_fake_futu

pytestmark = pytest.mark.asyncio

_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_BUNDLE = Path(__file__).resolve().parents[4] / "src/packs/finance/plugins/futu_opend"
_ORDER_TOOLS = {"futu_place_order", "futu_modify_order", "futu_cancel_order"}


async def _post(client: httpx.AsyncClient, frame: dict) -> httpx.Response:
    return await client.post("/mcp", content=json.dumps(frame), headers=_HEADERS)


def _text(response: httpx.Response) -> dict:
    return json.loads(response.json()["result"]["content"][0]["text"])


async def test_tools_list_over_loopback_http() -> None:
    app = build_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7783"
        ) as client:
            listed = await _post(
                client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
    assert listed.status_code == 200, listed.text
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert names == {
        "futu_list_accounts",
        "futu_account_info",
        "futu_positions",
        "futu_orders",
        "futu_order_history",
        "futu_deals",
        "futu_deal_history",
        "futu_market_snapshot",
        *_ORDER_TOOLS,
    }


async def test_read_tool_call_reaches_the_adapter(monkeypatch) -> None:
    fake, _, _ = make_fake_futu(
        {"get_acc_list": (0, FakeDF([{"acc_id": 7, "trd_env": "SIMULATE"}]))}
    )
    monkeypatch.setattr(
        "mcp_servers.futu_opend.server._client",
        lambda: FutuOpenD(OpenDConfig(timeout_seconds=1), futu_module=fake),
    )
    app = build_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7783"
        ) as client:
            called = await _post(
                client,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "futu_list_accounts", "arguments": {}},
                },
            )
    assert called.status_code == 200, called.text
    assert _text(called) == {
        "ok": True,
        "data": [{"acc_id": 7, "trd_env": "SIMULATE"}],
    }


async def test_bundle_exposes_reads_only_and_points_at_the_loopback_adapter() -> None:
    from mcp_servers.futu_opend.server import mcp

    manifest = json.loads((_BUNDLE / "plugin.json").read_text(encoding="utf-8"))
    mcp_json = json.loads((_BUNDLE / "mcp.json").read_text(encoding="utf-8"))

    server = manifest["extensions"]["ai.langalpha"]["servers"]["futu_opend"]
    entry = mcp_json["mcpServers"]["futu_opend"]
    host, _, port = DEFAULT_LISTEN.rpartition(":")
    assert entry == {"type": "streamable-http", "url": f"http://{host}:{port}{MCP_PATH}"}
    assert server["relay"] is True
    assert server["readiness"] == "optional"

    registered = {tool.name for tool in await mcp.list_tools()}
    offered = set(server["tools"])
    assert offered <= registered
    assert _ORDER_TOOLS.isdisjoint(offered)
    assert registered - offered == _ORDER_TOOLS
