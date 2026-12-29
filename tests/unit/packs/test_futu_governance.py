"""The local Futu OpenD adapter as a governed brokerage member.

No database and no OpenD: the connector family, the binding plan, the order
adapter and the gate's held tools, all read through the same predicates the
binder, the relay and the order gate read.
"""

from __future__ import annotations

import pytest
from langchain_core.tools import StructuredTool

from src.packs.finance.order_governance import OrderGovernanceMiddleware
from src.server.services import connector_families
from src.server.services.brokerage_capabilities import (
    OrderAction,
    OrderMode,
    OrderTool,
    group_keys_for,
    order_tool,
    vendor_for_url,
)
from src.server.services.brokerage_orders import adapter_for
from src.server.services.brokerage_orders.models import AttemptStatus
from src.server.services.tool_binding import inputs_from_row, order_payload, resolve_plan

URL = "http://127.0.0.1:7783/mcp"
ORDERS = {"futu_place_order", "futu_modify_order", "futu_cancel_order"}
READS = {
    "futu_list_accounts",
    "futu_positions",
    "futu_orders",
}
VENDOR = "futu"


def test_the_local_adapter_is_a_family_member() -> None:
    assert connector_families.member_for_url(URL) == VENDOR
    assert vendor_for_url(URL) == VENDOR
    assert connector_families.member_for_url("https://example.com/mcp") is None
    assert connector_families.group_keys_for(VENDOR) == (
        "market_data",
        "account",
        "trading",
    )


def test_every_order_tool_is_governed_as_a_live_order() -> None:
    for tool, action in (
        ("futu_place_order", OrderAction.PLACE),
        ("futu_modify_order", OrderAction.REPLACE),
        ("futu_cancel_order", OrderAction.CANCEL),
    ):
        assert order_tool(VENDOR, tool) == OrderTool(action, OrderMode.LIVE)
        assert connector_families.governed_action(VENDOR, tool) is not None


def test_only_order_tools_bind_direct_and_the_default_asks() -> None:
    plan = resolve_plan(VENDOR, group_keys_for(VENDOR), inputs_from_row(None))
    assert set(plan.direct) == ORDERS
    assert set(plan.sandbox_excluded) == ORDERS
    for tool in ORDERS:
        resolved = plan.by_tool[tool]
        assert resolved.binding == "direct"
        assert resolved.approval is True
        assert order_payload(resolved.order) == {
            "action": {
                "futu_place_order": "place",
                "futu_modify_order": "replace",
                "futu_cancel_order": "cancel",
            }[tool],
            "mode": "live",
        }
    for tool in READS:
        assert tool not in plan.direct
        assert tool not in plan.sandbox_excluded


def _stamped(name: str, order: bool) -> StructuredTool:
    tool = StructuredTool.from_function(
        func=lambda **_: "ok", name=name, description=name
    )
    tool.metadata = {
        "direct_mcp": {
            "server": "futu_opend",
            "tool": name,
            "vendor": VENDOR,
            "order": {"action": "place", "mode": "live"} if order else None,
            "approval": order,
            "parameters": ["account_id"],
        }
    }
    return tool


def test_the_order_gate_holds_futu_writes_and_not_reads() -> None:
    tools = [
        _stamped("mcp__futu_opend__futu_place_order", True),
        _stamped("mcp__futu_opend__futu_positions", False),
    ]
    middleware = OrderGovernanceMiddleware(object(), tools)  # type: ignore[arg-type]
    assert middleware.held_tools == frozenset({"mcp__futu_opend__futu_place_order"})


def test_adapter_parses_request_and_envelopes() -> None:
    adapter = adapter_for(VENDOR)
    assert adapter is not None
    request = adapter.parse_request(
        "futu_place_order",
        {
            "account_id": 7,
            "trd_env": "SIMULATE",
            "market": "US",
            "code": "US.AAPL",
            "trd_side": "BUY",
            "qty": 1,
            "price": 10.5,
            "idempotency_key": "k-1",
        },
    )
    assert request is not None
    assert request.account_ref == "7"
    assert request.action is OrderAction.PLACE
    assert request.mode is OrderMode.PAPER
    assert request.instrument is not None and request.instrument.symbol == "US.AAPL"

    placed = adapter.parse_result(
        "futu_place_order",
        {"ok": True, "data": {"orders": [{"order_id": "9001"}]}},
        tool_status="success",
        request=request,
    )
    assert placed.status is AttemptStatus.SUBMITTED
    assert placed.vendor_order_id == "9001"

    unknown = adapter.parse_result(
        "futu_place_order",
        {"ok": False, "error": {"code": "outcome_unknown", "message": "timeout"}},
        tool_status="success",
        request=request,
    )
    assert unknown.status is AttemptStatus.UNKNOWN
    assert unknown.failure is not None and unknown.failure.kind == "transport"

    refused = adapter.parse_result(
        "futu_place_order",
        {"ok": False, "error": {"code": "rejected", "message": "no"}},
        tool_status="success",
        request=request,
    )
    assert refused.status is AttemptStatus.REJECTED_BY_VENDOR


def test_adapter_reads_order_status_rows() -> None:
    adapter = adapter_for(VENDOR)
    assert adapter is not None
    request = adapter.parse_request(
        "futu_cancel_order",
        {
            "account_id": 7,
            "trd_env": "REAL",
            "market": "HK",
            "order_id": "55",
        },
    )
    assert request is not None
    query = adapter.status_query(request)
    assert query is not None and query.tool == "futu_orders"
    rows = adapter.parse_status(
        query,
        {
            "ok": True,
            "data": [
                {
                    "order_id": "55",
                    "order_status": "CANCELLED_ALL",
                    "remark": "k-1",
                    "code": "HK.00700",
                    "trd_side": "SELL",
                    "qty": 100,
                }
            ],
        },
    )
    assert len(rows) == 1
    assert rows[0].vendor_order_id == "55"
    assert rows[0].outcome.status is AttemptStatus.CANCELLED
    assert rows[0].match_key is not None and rows[0].match_key.matches(
        type(rows[0].match_key).of(idempotency_key="k-1", code="HK.00700", side="sell", qty="100")
    )


@pytest.mark.asyncio
async def test_a_futu_place_order_runs_once_and_only_once_approved(monkeypatch) -> None:
    from tests.unit.packs.finance.test_order_governance import (
        _answer,
        _FakeLedger,
        _Handler,
        _Request,
        _state,
    )

    plan = resolve_plan(VENDOR, group_keys_for(VENDOR), inputs_from_row(None))
    resolved = plan.by_tool["futu_place_order"]
    name = "mcp__futu_opend__futu_place_order"
    tool = StructuredTool.from_function(func=lambda **_: '{"ok": true}', name=name, description=name)
    tool.metadata = {
        "direct_mcp": {
            "server": "futu_opend",
            "tool": "futu_place_order",
            "vendor": VENDOR,
            "order": order_payload(resolved.order),
            "approval": resolved.approval,
            "parameters": ["account_id"],
        }
    }
    ledger = _FakeLedger()
    middleware = OrderGovernanceMiddleware(ledger, [tool])
    handler = _Handler()

    # No approval on this turn: the call never reaches the handler.
    refused = await middleware.awrap_tool_call(
        _Request(name=name, call_id="call-1"), handler
    )
    assert handler.calls == []
    assert "Refused" in str(refused.content)

    # Approved: the attempt runs exactly once, with its execution token.
    seen = _answer(monkeypatch, {"order_decisions": {"att-1": {"type": "approve"}}})
    await middleware.aafter_model(_state(call_id="call-1", name=name), None)
    assert seen and seen[0]["action_requests"][0]["attempt_id"] == "att-1"
    assert seen[0]["action_requests"][0]["name"] == name
    ran = await middleware.awrap_tool_call(
        _Request(name=name, call_id="call-1"), handler
    )
    assert handler.calls == ["call-1"]
    assert handler.tokens == ["att-1.9999.sig"]
    assert ran.artifact["order_receipt"]["outcome"]["status"] == "submitted"

    # A second dispatch of the same attempt is refused, never run twice.
    again = await middleware.awrap_tool_call(
        _Request(name=name, call_id="call-1"), handler
    )
    assert handler.calls == ["call-1"]
    assert "Refused" in str(again.content)


def test_sandbox_tools_drop_the_direct_only_order_tools() -> None:
    """The composite the sandbox wrappers are generated from leaves out the
    tools bound directly, so code on the computer cannot call them."""
    from harness.config.core import (
        CoreConfig,
        FilesystemConfig,
        LoggingConfig,
        MCPConfig,
        MCPServerConfig,
        SandboxConfig,
        SecurityConfig,
    )
    from harness.core.mcp_composite import build_composite_registry
    from harness.core.mcp_registry import MCPRegistry, MCPToolInfo

    def info(name: str) -> MCPToolInfo:
        return MCPToolInfo(
            name=name,
            description=name,
            input_schema={"type": "object", "properties": {}},
            server_name="futu_opend",
        )

    config = MCPServerConfig(name="futu_opend", transport="http", url=URL, relay=True)
    builtin = MCPRegistry.__new__(MCPRegistry)
    builtin.config = CoreConfig(
        sandbox=SandboxConfig(),
        security=SecurityConfig(),
        mcp=MCPConfig(servers=[config], tool_exposure_mode="summary"),
        logging=LoggingConfig(),
        filesystem=FilesystemConfig(),
    )
    builtin._frozen = True
    builtin.connectors = {
        "futu_opend": type(
            "_Connector",
            (),
            {"tools": [info("futu_positions"), info("futu_place_order")]},
        )()
    }
    plan = resolve_plan(VENDOR, group_keys_for(VENDOR), inputs_from_row(None))
    composite = build_composite_registry(
        builtin,
        [],
        {},
        excluded_builtin_tools={"futu_opend": plan.sandbox_excluded},
    )
    names = [tool.name for tool in composite.get_all_tools()["futu_opend"]]
    assert names == ["futu_positions"]
    assert composite.get_tool_info("futu_opend", "futu_place_order") is None
    assert composite.get_tool_info("futu_opend", "futu_positions") is not None


@pytest.mark.asyncio
async def test_a_builtin_futu_server_stands_as_its_own_granted_connection(monkeypatch) -> None:
    """The per-call consent re-read (``DirectMcpPolicyMiddleware.check``)
    finds a builtin server with no catalog row and still answers standing."""
    from types import SimpleNamespace

    from harness.config.core import MCPServerConfig
    from src.server.services.egress import standing as standing_mod

    cfg = MCPServerConfig(name="futu_opend", transport="http", url=URL, relay=True)
    monkeypatch.setattr(
        standing_mod, "_builtin_server", lambda name: cfg if name == "futu_opend" else None
    )

    async def none(*args, **kwargs):
        return None

    async def nothing(*args, **kwargs):
        return frozenset()

    async def no_refusal(*args, **kwargs):
        return None

    class Gate:
        def __init__(self, *args, **kwargs):
            pass

        async def suspended(self):
            return False

        async def own_server(self, *args, **kwargs):
            return None

        async def family_rule(self, *args, **kwargs):
            return None

    monkeypatch.setattr(standing_mod, "get_connection", none)
    monkeypatch.setattr(standing_mod.mcp_servers, "get_catalog_server", none)
    monkeypatch.setattr(standing_mod, "PolicyGate", Gate)
    from src.server.services import mcp_config

    monkeypatch.setattr(mcp_config, "account_disabled_builtins", nothing)

    standing = await standing_mod.connection_standing(
        "u1", "futu_opend", "futu_place_order", workspace_id="w1"
    )
    assert not isinstance(standing, str)
    assert standing.vendor == VENDOR
    assert standing.row is None
    assert tuple(standing.granted) == group_keys_for(VENDOR)
    assert standing.url == URL
    plan = resolve_plan(standing.vendor, standing.granted, inputs_from_row(standing.row))
    assert "futu_place_order" in plan.direct
    assert plan.by_tool["futu_place_order"].approval is True

    monkeypatch.setattr(
        standing_mod, "_builtin_server", lambda name: SimpleNamespace(enabled=True, relay_bound=False, url=URL)
    )
    refused = await standing_mod.connection_standing(
        "u1", "futu_opend", "futu_place_order", workspace_id="w1"
    )
    assert isinstance(refused, str)


@pytest.mark.parametrize(
    "url",
    [
        URL,
        "HTTP://127.0.0.1:7783/mcp",
        "http://127.0.0.1:7783/mcp/",
        "http://127.0.0.1:7783/mcp?x=1",
        "http://127.0.0.1:7783/mcp#frag",
        "http://127.0.0.1:7783/foo/../mcp",
        "http://127.0.0.1:7783//mcp",
        "http://127.0.0.1:7783/MCP",
        "http://localhost:7783/mcp",
        "http://[::1]:7783/mcp",
        "  http://127.0.0.1:7783/mcp  ",
    ],
)
def test_every_spelling_of_the_adapter_endpoint_is_recognized(url: str) -> None:
    assert connector_families.member_for_url(url) == VENDOR
    assert connector_families.governed_action(VENDOR, "futu_place_order") is not None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:7784/mcp",
        "http://127.0.0.1:7783/other",
        "http://127.0.0.1:7783/mcp/extra",
        "http://user:pass@127.0.0.1:7783/mcp",
        "http://127.0.0.1.evil.test:7783/mcp",
        "https://127.0.0.1:7783/mcp",
    ],
)
def test_another_endpoint_is_not_the_adapter_and_gets_no_order_binding(url: str) -> None:
    member = connector_families.member_for_url(url)
    assert member is None
    plan = resolve_plan(
        member,
        (),
        inputs_from_row(None),
        candidates={"futu_place_order"},
    )
    assert "futu_place_order" not in plan.direct


@pytest.mark.asyncio
async def test_the_adapter_token_is_sent_only_when_the_deployment_sets_it(monkeypatch) -> None:
    from src.packs.finance.pack import PACK

    kinds = PACK.server.credential_kinds
    assert callable(kinds)
    kind = kinds()["futu_adapter"]
    monkeypatch.delenv("FUTU_OPEND_ADAPTER_TOKEN", raising=False)
    assert (await kind.credential_for(None)).headers == {}
    monkeypatch.setenv("FUTU_OPEND_ADAPTER_TOKEN", "s3cret")
    assert (await kind.credential_for(None)).headers == {
        "authorization": "Bearer s3cret"
    }
