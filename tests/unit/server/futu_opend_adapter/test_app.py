"""The Futu OpenD adapter on loopback HTTP, in process, and its bundle."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig
from src.server.futu_opend_adapter.server import (
    DEFAULT_LISTEN,
    MCP_PATH,
    _listen,
    build_app,
)
from tests.unit.mcp_servers.test_futu_opend import FakeDF, make_fake_futu

pytestmark = pytest.mark.asyncio

_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_BUNDLE = Path(__file__).resolve().parents[4] / "src/packs/finance/plugins/futu_opend"
_ORDER_TOOLS = {"futu_place_order", "futu_modify_order", "futu_cancel_order"}


@pytest.fixture(autouse=True)
def _clean_adapter_env(monkeypatch):
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", raising=False)
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_TOKEN", raising=False)


async def _post(
    client: httpx.AsyncClient, frame: dict, *, headers: dict | None = None
) -> httpx.Response:
    return await client.post(
        "/mcp", content=json.dumps(frame), headers=headers or _HEADERS
    )


def _bearer(token: str) -> dict:
    return {**_HEADERS, "Authorization": f"Bearer {token}"}


def _text(response: httpx.Response) -> dict:
    return json.loads(response.json()["result"]["content"][0]["text"])


async def _listed_tool_names(*, token: str | None = None, **kwargs) -> set[str]:
    app = build_app(**kwargs)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7783"
        ) as client:
            listed = await _post(
                client,
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers=_bearer(token) if token else None,
            )
    assert listed.status_code == 200, listed.text
    return {tool["name"] for tool in listed.json()["result"]["tools"]}


_READ_TOOLS = {
    "futu_list_accounts",
    "futu_account_info",
    "futu_positions",
    "futu_orders",
    "futu_order_history",
    "futu_deals",
    "futu_deal_history",
    "futu_market_snapshot",
    "futu_history_kl_quota",
    "futu_history_kline",
    "futu_cur_kline",
    "futu_option_expiration_date",
    "futu_option_chain",
    "futu_option_quote",
    "futu_market_state",
    "futu_stock_filter",
}


async def test_tools_list_over_loopback_http_hides_order_tools_by_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", raising=False)
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_TOKEN", raising=False)
    assert await _listed_tool_names() == _READ_TOOLS


async def test_order_tools_need_the_explicit_opt_in_and_a_token(monkeypatch) -> None:
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", "1")
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_TOKEN", raising=False)
    # The opt-in alone leaves the writes unregistered.
    assert await _listed_tool_names() == _READ_TOOLS
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_TOKEN", "s3cret")
    assert await _listed_tool_names(token="s3cret") == _READ_TOOLS | _ORDER_TOOLS


async def test_a_token_refuses_requests_without_it(monkeypatch) -> None:
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", raising=False)
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_TOKEN", "s3cret")
    app = build_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7783"
        ) as client:
            frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            assert (await _post(client, frame)).status_code == 401
            wrong = _bearer("wrong")
            assert (await _post(client, frame, headers=wrong)).status_code == 401
            assert (await _post(client, frame, headers=_bearer("s3cret"))).status_code == 200
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_TOKEN", raising=False)
    with pytest.raises(ValueError, match="FUTU_OPEND_ADAPTER_TOKEN"):
        build_app(order_tools=True)


async def test_listen_refuses_a_non_loopback_bind(monkeypatch) -> None:
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_LISTEN", "0.0.0.0:7783")
    with pytest.raises(ValueError, match="loopback"):
        _listen()
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_LISTEN", "127.0.0.1:7783")
    assert _listen() == ("127.0.0.1", 7783)


async def test_finance_agent_ships_the_bundle() -> None:
    from src.packs.finance.agent import _bundles

    manifest = json.loads((_BUNDLE / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "futu-opend"
    assert "futu-opend" in _bundles()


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
    assert server["auth"] == "futu_adapter"
    assert server["readiness"] == "optional"

    registered = {tool.name for tool in await mcp.list_tools()}
    offered = set(server["tools"])
    assert offered == registered == _READ_TOOLS | _ORDER_TOOLS


async def test_status_explains_read_only_and_respects_auth(monkeypatch):
    for token in (None, "test"):
        if token:
            monkeypatch.setenv("FUTU_OPEND_ADAPTER_TOKEN", token)
            monkeypatch.setenv("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", "1")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=build_app()), base_url="http://localhost"
        ) as client:
            response = await client.get("/status")
            if token:
                assert response.status_code == 401
                response = await client.get("/status", headers=_bearer(token))
            assert response.json()["order_tools"] is bool(token)
            assert ("SIMULATE" if token else "ENABLE_ORDER_TOOLS") in response.json()[
                "detail"
            ]
