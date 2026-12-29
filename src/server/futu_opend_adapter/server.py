"""The adapter's MCP server: `mcp_servers.futu_opend` tools at `/mcp`."""

from __future__ import annotations

import asyncio
import logging
import os
import sys

import uvicorn
from starlette.applications import Starlette

from src.config.logging_config import configure_logging

logger = logging.getLogger(__name__)

#: The relay dials the adapter here; the bundle names the same address.
DEFAULT_LISTEN = "127.0.0.1:7783"
MCP_PATH = "/mcp"


def build_app(host: str = "127.0.0.1") -> Starlette:
    # Imported here so the tool module's lazy SDK load stays lazy: a missing
    # ``futu-api`` still serves discovery and answers tools with sdk_missing.
    from mcp_servers.futu_opend.server import mcp

    return mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host=host,
    )


def _listen() -> tuple[str, int]:
    raw = os.environ.get("FUTU_OPEND_ADAPTER_LISTEN") or DEFAULT_LISTEN
    host, _, port = raw.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"FUTU_OPEND_ADAPTER_LISTEN must be host:port, not {raw!r}")
    return host.strip("[]"), int(port)


def _loopback(host: str | None) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


async def _serve(host: str, port: int) -> None:
    if not _loopback(host):
        raise ValueError(f"FUTU_OPEND_ADAPTER_LISTEN must bind loopback, not {host!r}")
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
