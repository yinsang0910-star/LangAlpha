"""The adapter's MCP server: `mcp_servers.futu_opend` tools at `/mcp`."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.responses import JSONResponse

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

#: Shared secret beside the backend's relay (the finance pack's
#: ``futu_adapter`` credential kind reads the same variable). When set, every
#: request to the loopback server must carry it as a bearer token, so a local
#: process cannot call the order tools around the approval flow.
TOKEN_ENV = "FUTU_OPEND_ADAPTER_TOKEN"


def _adapter_token() -> str | None:
    raw = os.environ.get(TOKEN_ENV, "").strip()
    return raw or None


def _order_tools_enabled() -> bool:
    """Order tools are off unless both the opt-in and a bearer token are set:
    this loopback server has no caller identity, so a local process could
    otherwise call the writes directly around the approval flow."""
    raw = os.environ.get("FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS", "")
    if raw.strip().lower() not in ("1", "true", "yes"):
        return False
    if _adapter_token() is None:
        logger.warning(
            "[futu-opend-adapter] FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS needs %s; "
            "order tools stay off",
            TOKEN_ENV,
        )
        return False
    return True


class _RequireBearer:
    """ASGI middleware: refuse any request without the adapter's bearer token."""

    def __init__(self, app, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = ""
        for name, value in scope.get("headers") or ():
            if name.lower() == b"authorization":
                supplied = value.decode("latin-1").strip()
                break
        scheme, _, presented = supplied.partition(" ")
        if scheme.lower() == "bearer" and hmac.compare_digest(
            presented.strip(), self.token
        ):
            await self.app(scope, receive, send)
            return
        await JSONResponse({"error": "unauthorized"}, status_code=401)(
            scope, receive, send
        )


def _simulation_only(tool):
    from functools import wraps
    from inspect import signature

    from mcp_servers.futu_opend.adapter import FutuAdapterError, require_write_env

    @wraps(tool)
    def checked(*args, **kwargs):
        data = signature(tool).bind(*args, **kwargs).arguments
        try:
            require_write_env(data["account_id"], data["trd_env"])
        except FutuAdapterError as exc:
            return {"ok": False, "error": exc.as_dict()}
        return tool(*args, **kwargs)

    return checked


def _server(*, order_tools: bool) -> MCPServer:
    # Imported here so the tool module's lazy SDK load stays lazy: a missing
    # ``futu-api`` still serves discovery and answers tools with sdk_missing.
    from mcp_servers._inputs import READ_ONLY
    from mcp_servers.futu_opend import server as futu

    names = READ_TOOLS + (ORDER_TOOLS if order_tools else ())
    server = MCPServer("futu_opend")
    for name in names:
        server.add_tool(
            _simulation_only(getattr(futu, name))
            if name in ORDER_TOOLS
            else getattr(futu, name),
            annotations=READ_ONLY if name in READ_TOOLS else None,
        )
    return server


def build_app(
    host: str = "127.0.0.1", *, order_tools: bool | None = None
) -> Starlette:
    token = _adapter_token()
    if order_tools is None:
        enabled = _order_tools_enabled()
    else:
        if order_tools and token is None:
            raise ValueError(f"order tools need {TOKEN_ENV}")
        enabled = order_tools
    app = _server(order_tools=enabled).streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host=host,
    )

    async def status(request):
        if enabled:
            detail = "模拟交易工具已开启，仅允许 SIMULATE 写入。"
        elif not token:
            detail = "只读。模拟交易需配置 FUTU_OPEND_ADAPTER_TOKEN 和 FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1。"
        else:
            detail = "只读。设置 FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1 后重启适配器。"
        return JSONResponse({"order_tools": enabled, "detail": detail})

    app.add_route("/status", status, methods=["GET"])
    if token is not None:
        app.add_middleware(_RequireBearer, token=token)
    return app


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
