"""The adapter's MCP server: `mcp_servers.futu_opend` tools at `/mcp`."""

from __future__ import annotations

import asyncio
import logging
import os
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette

from src.config.logging_config import configure_logging

logger = logging.getLogger(__name__)

#: The relay dials the adapter here; the bundle names the same address.
DEFAULT_LISTEN = "127.0.0.1:7783"
MCP_PATH = "/mcp"

READ_TOOLS = (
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
)
ORDER_TOOLS = ("futu_place_order", "futu_modify_order", "futu_cancel_order")


def _order_tools_enabled() -> bool:
    """Order tools are off unless the operator opts in: this loopback server
    has no credential of its own, so a local process could call them directly
    around the approval flow."""
    raw = os.environ.get("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", "")
    return raw.strip().lower() in ("1", "true", "yes")


def _server(*, order_tools: bool) -> MCPServer:
    # Imported here so the tool module's lazy SDK load stays lazy: a missing
    # ``futu-api`` still serves discovery and answers tools with sdk_missing.
    from mcp_servers._inputs import READ_ONLY
    from mcp_servers.futu_opend import server as futu

    names = READ_TOOLS + (ORDER_TOOLS if order_tools else ())
    server = MCPServer("futu_opend")
    for name in names:
        server.add_tool(
            getattr(futu, name),
            annotations=READ_ONLY if name in READ_TOOLS else None,
        )
    return server


def build_app(
    host: str = "127.0.0.1", *, order_tools: bool | None = None
) -> Starlette:
    enabled = _order_tools_enabled() if order_tools is None else order_tools
    return _server(order_tools=enabled).streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host=host,
    )


def _loopback(host: str | None) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _listen() -> tuple[str, int]:
    raw = os.environ.get("FUTU_OPEND_ADAPTER_LISTEN") or DEFAULT_LISTEN
    host, _, port = raw.rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit():
        raise ValueError(f"FUTU_OPEND_ADAPTER_LISTEN must be host:port, not {raw!r}")
    if not _loopback(host):
        raise ValueError(f"FUTU_OPEND_ADAPTER_LISTEN must be loopback, not {host!r}")
    return host, int(port)


async def _serve(host: str, port: int) -> None:
    app = build_app(host=host)
    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    logger.info("[futu-opend-adapter] listening on %s:%d%s", host, port, MCP_PATH)
    await uvicorn.Server(config).serve()


def main() -> None:
    configure_logging()
    try:
        host, port = _listen()
    except ValueError as e:
        logger.error("%s", e)
        sys.exit(1)
    asyncio.run(_serve(host, port))
