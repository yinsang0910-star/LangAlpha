#!/usr/bin/env python3
"""Futu OpenD stdio MCP server.

Exposes the local Futu OpenAPI (OpenD) through one small tool surface: accounts
and funds, positions, orders and deals (current and historical), market
snapshots, history K-lines (cached on disk) and quota, option chains and
quotes, market state and stock filtering, and order placement / modification /
cancellation. Business rules
(whether a real order is allowed, limits, approvals) are deliberately not here:
every call passes ``trd_env`` and account selection through verbatim.

Every tool answers ``{"ok": true, "data": ...}`` or
``{"ok": false, "error": {code, message, retryable, retry_after_seconds,
ret_code}}``; raw SDK exceptions are never raised across the MCP boundary.
Order writes never auto-retry: a timeout/connection failure answers
``outcome_unknown`` (retryable false) and echoes ``idempotency_key`` so the
caller verifies the order before trying again.

Tools: futu_list_accounts, futu_account_info, futu_positions, futu_orders,
futu_order_history, futu_deals, futu_deal_history, futu_market_snapshot,
futu_history_kl_quota, futu_history_kline, futu_cur_kline,
futu_option_expiration_date, futu_option_chain, futu_option_quote,
futu_market_state, futu_stock_filter, futu_place_order, futu_modify_order,
futu_cancel_order.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any, Optional

from pydantic import Field

try:
    from mcp_servers._bootstrap import MCPServer
except ModuleNotFoundError:  # script launch: put the repository root on sys.path
    _ROOT = next(
        p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file()
    )
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))
    from mcp_servers._bootstrap import MCPServer

from mcp_servers._inputs import READ_ONLY
from mcp_servers.futu_opend import history_store
from mcp_servers.futu_opend.adapter import (
    FutuAdapterError,
    FutuOpenD,
    OpenDConfig,
)

mcp = MCPServer("futu_opend")

_MARKET = Field(
    description="Trading market code: HK, US, CN, SG, JP ... passed to OpenD."
)
_TRD_ENV = Field(description="REAL or SIMULATE; passed to OpenD verbatim.")
_ACCOUNT = Field(description="OpenD account id from futu_list_accounts.")


def _client() -> FutuOpenD:
    return FutuOpenD(OpenDConfig.from_env())


def _run(fn: Any, *, idempotency_key: str | None = None) -> dict[str, Any]:
    try:
        return {"ok": True, "data": fn()}
    except FutuAdapterError as exc:
        error = exc.as_dict()
        if idempotency_key is not None:
            error["idempotency_key"] = idempotency_key
        return {"ok": False, "error": error}


@mcp.tool(annotations=READ_ONLY)
def futu_list_accounts() -> dict[str, Any]:
    """List every OpenD account: id, environment (REAL/SIMULATE), type, markets.

    Opens the trade context across all markets, so simulated accounts that
    only appear under one market are included.
    """
    return _run(_client().list_accounts)


@mcp.tool(annotations=READ_ONLY)
def futu_account_info(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    currency: Optional[str] = Field(
        default=None, description="Currency, e.g. HKD or USD."
    ),
    asset_category: Optional[str] = Field(
        default=None, description="OpenD asset_category, e.g. N/A or SECURITIES."
    ),
    refresh_cache: bool = Field(
        default=False, description="Bypass OpenD's cached response when true."
    ),
) -> dict[str, Any]:
    """Account funds and buying power (OpenD accinfo_query), one row."""
    return _run(
        lambda: _client().account_info(
            account_id,
            trd_env,
            market,
            currency=currency,
            asset_category=asset_category,
            refresh_cache=refresh_cache,
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_positions(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    code: str = Field(
        default="", description="Optional security filter, e.g. US.AAPL."
    ),
    refresh_cache: bool = Field(
        default=False, description="Bypass OpenD's cached response when true."
    ),
) -> dict[str, Any]:
    """Current positions (OpenD position_list_query)."""
    return _run(
        lambda: _client().positions(
            account_id, trd_env, market, code=code, refresh_cache=refresh_cache
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_orders(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    order_id: str = Field(default="", description="Optional single order id filter."),
    status_filter_list: Optional[list[str]] = Field(
        default=None, description="Optional OpenD order status filter list."
    ),
    code: str = Field(default="", description="Optional security code filter."),
    start: str = Field(default="", description="Optional start time filter."),
    end: str = Field(default="", description="Optional end time filter."),
    refresh_cache: bool = Field(
        default=False, description="Bypass OpenD's cached response when true."
    ),
) -> dict[str, Any]:
    """Today's orders (OpenD order_list_query). Rows carry the remark field."""
    return _run(
        lambda: _client().orders(
            account_id,
            trd_env,
            market,
            order_id=order_id,
            status_filter_list=status_filter_list,
            code=code,
            start=start,
            end=end,
            refresh_cache=refresh_cache,
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_order_history(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    start: Annotated[str, Field(description="Start date, YYYY-MM-DD.")],
    end: Annotated[str, Field(description="End date, YYYY-MM-DD.")],
    status_filter_list: Optional[list[str]] = Field(
        default=None, description="Optional OpenD order status filter list."
    ),
    code: str = Field(default="", description="Optional security code filter."),
) -> dict[str, Any]:
    """Historical orders in a date range (OpenD history_order_list_query)."""
    return _run(
        lambda: _client().order_history(
            account_id,
            trd_env,
            market,
            start=start,
            end=end,
            status_filter_list=status_filter_list,
            code=code,
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_deals(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    code: str = Field(default="", description="Optional security code filter."),
    refresh_cache: bool = Field(
        default=False, description="Bypass OpenD's cached response when true."
    ),
) -> dict[str, Any]:
    """Today's fills (OpenD deal_list_query). Simulated accounts do not support deals."""
    return _run(
        lambda: _client().deals(
            account_id, trd_env, market, code=code, refresh_cache=refresh_cache
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_deal_history(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    start: Annotated[str, Field(description="Start date, YYYY-MM-DD.")],
    end: Annotated[str, Field(description="End date, YYYY-MM-DD.")],
    code: str = Field(default="", description="Optional security code filter."),
) -> dict[str, Any]:
    """Historical fills in a date range (OpenD history_deal_list_query)."""
    return _run(
        lambda: _client().deal_history(
            account_id, trd_env, market, start=start, end=end, code=code
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_market_snapshot(
    codes: Annotated[
        list[str], Field(description="Security codes, e.g. ['US.AAPL', 'HK.00700'].")
    ],
) -> dict[str, Any]:
    """Real-time quote snapshot rows (OpenD get_market_snapshot)."""
    return _run(lambda: _client().market_snapshot(codes))


@mcp.tool(annotations=READ_ONLY)
def futu_history_kl_quota(
    detail: bool = Field(
        default=True,
        description="Include the per-symbol list of requests already counted.",
    ),
) -> dict[str, Any]:
    """History-K-line quota for the OpenD account: used and remaining slots."""
    return _run(lambda: _client().history_kl_quota(detail=detail))


@mcp.tool(annotations=READ_ONLY)
def futu_history_kline(
    code: Annotated[str, Field(description="Security code, e.g. HK.00700 or US.AAPL.")],
    start: Annotated[str, Field(description="Start date, YYYY-MM-DD.")],
    end: Annotated[str, Field(description="End date, YYYY-MM-DD.")],
    ktype: str = Field(
        default="K_DAY",
        description="OpenD KLType, e.g. K_DAY, K_WEEK, K_MON, K_60M, K_5M.",
    ),
    autype: str = Field(default="QFQ", description="OpenD AuType: QFQ, HFQ or NONE."),
) -> dict[str, Any]:
    """Historical K-line bars in [start, end], cached on disk.

    Bars already in the local cache are read from disk; only missing date
    ranges are requested from OpenD, so re-runs spend no quota. Today's,
    future and empty ranges are never cached as complete.
    """
    return _run(
        lambda: history_store.load_bars(
            code, start, end, ktype=ktype, autype=autype, client=_client()
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_cur_kline(
    code: Annotated[str, Field(description="Security code, e.g. HK.00700 or US.AAPL.")],
    num: int = Field(default=100, description="Number of most recent bars, max 1000."),
    ktype: str = Field(default="K_DAY", description="OpenD KLType, e.g. K_DAY, K_5M."),
    autype: str = Field(default="QFQ", description="OpenD AuType: QFQ, HFQ or NONE."),
) -> dict[str, Any]:
    """Most recent K-line bars for a symbol (OpenD get_cur_kline, max 1000)."""
    return _run(lambda: _client().cur_kline(code, num, ktype=ktype, autype=autype))


@mcp.tool(annotations=READ_ONLY)
def futu_option_expiration_date(
    code: Annotated[
        str, Field(description="Underlying code, e.g. US.AAPL or HK.00700.")
    ],
    start: Optional[str] = Field(
        default=None, description="Optional earliest expiry date, YYYY-MM-DD."
    ),
    end: Optional[str] = Field(
        default=None, description="Optional latest expiry date, YYYY-MM-DD."
    ),
    index_option_type: str = Field(
        default="NORMAL", description="OpenD IndexOptionType, normally NORMAL."
    ),
) -> dict[str, Any]:
    """Option expiry dates for an underlying (OpenD get_option_expiration_date)."""
    return _run(
        lambda: _client().option_expiration_date(
            code, start, end, index_option_type=index_option_type
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_option_chain(
    code: Annotated[
        str, Field(description="Underlying code, e.g. US.AAPL or HK.00700.")
    ],
    start: Optional[str] = Field(
        default=None,
        description="Earliest expiry date, YYYY-MM-DD (not a past date).",
    ),
    end: Optional[str] = Field(
        default=None,
        description="Latest expiry date, YYYY-MM-DD; window at most 30 days.",
    ),
    option_type: str = Field(
        default="ALL", description="ALL, CALL or PUT (OpenD option_type)."
    ),
    index_option_type: str = Field(
        default="NORMAL", description="OpenD IndexOptionType, normally NORMAL."
    ),
) -> dict[str, Any]:
    """Option chain contracts for an underlying (OpenD get_option_chain).

    start and end are expiry dates, not quote dates; expired chains cannot be
    queried and the span is limited to 30 days by OpenD.
    """
    return _run(
        lambda: _client().option_chain(
            code,
            start,
            end,
            option_type,
            index_option_type=index_option_type,
        )
    )


@mcp.tool(annotations=READ_ONLY)
def futu_option_quote(
    legs: Annotated[
        list[dict[str, Any]],
        Field(
            description="Option legs: [{'code': 'US.AAPL270104C265000', "
            "'action': 'BUY', 'quantity': 1}]."
        ),
    ],
) -> dict[str, Any]:
    """Quotes with Greeks for option legs (OpenD get_option_quote)."""
    return _run(lambda: _client().option_quote(legs))


@mcp.tool(annotations=READ_ONLY)
def futu_market_state(
    codes: Annotated[
        list[str], Field(description="Security codes, e.g. ['HK.00700', 'US.AAPL'].")
    ],
) -> dict[str, Any]:
    """Current market state of each security's market (OpenD get_market_state)."""
    return _run(lambda: _client().market_state(codes))


@mcp.tool(annotations=READ_ONLY)
def futu_stock_filter(
    market: Annotated[str, Field(description="Market code, e.g. HK or US.")],
    filter_list: Optional[list[Any]] = Field(
        default=None, description="OpenD StockField filter list, passed through."
    ),
    plate_code: Optional[str] = Field(
        default=None, description="Optional plate code, e.g. HK.BK1001."
    ),
    begin: int = Field(default=0, description="Start offset into the result."),
    num: int = Field(default=200, description="Page size."),
) -> dict[str, Any]:
    """Stock screener rows for a market or plate (OpenD get_stock_filter)."""
    return _run(
        lambda: _client().stock_filter(
            market,
            filter_list=filter_list,
            plate_code=plate_code,
            begin=begin,
            num=num,
        )
    )


@mcp.tool()
def futu_place_order(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    code: Annotated[str, Field(description="Security code, e.g. US.AAPL or HK.00700.")],
    trd_side: Annotated[str, Field(description="BUY or SELL.")],
    qty: Annotated[float, Field(description="Order quantity.")],
    price: Optional[float] = Field(
        default=None, description="Limit price; rounded to the market tick."
    ),
    order_type: str = Field(
        default="NORMAL", description="OpenD order_type, e.g. NORMAL or MARKET."
    ),
    time_in_force: str = Field(default="DAY", description="OpenD time_in_force."),
    remark: Optional[str] = Field(
        default=None, description="Order remark stored by OpenD."
    ),
    idempotency_key: Optional[str] = Field(
        default=None,
        description="Caller's idempotency key; written verbatim to OpenD remark and echoed back.",
    ),
    fill_outside_rth: bool = Field(
        default=False, description="Allow fills outside regular trading hours."
    ),
    session: str = Field(
        default="N/A", description="OpenD trading session, e.g. RTH or N/A."
    ),
) -> dict[str, Any]:
    """Place one order via OpenD place_order. Pass trd_env verbatim; no policy here."""
    return _run(
        lambda: _client().place_order(
            account_id,
            trd_env,
            market,
            code=code,
            trd_side=trd_side,
            qty=qty,
            price=price,
            order_type=order_type,
            time_in_force=time_in_force,
            remark=remark,
            idempotency_key=idempotency_key,
            fill_outside_rth=fill_outside_rth,
            session=session,
        ),
        idempotency_key=idempotency_key,
    )


@mcp.tool()
def futu_modify_order(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    order_id: Annotated[str, Field(description="OpenD order id.")],
    qty: float = Field(default=0, description="New quantity for NORMAL modify."),
    price: Optional[float] = Field(
        default=0, description="New price; rounded to the market tick."
    ),
    op: str = Field(
        default="NORMAL",
        description="OpenD modify_order_op: NORMAL, CANCEL, DISABLE, ENABLE or DELETE.",
    ),
    idempotency_key: Optional[str] = Field(
        default=None,
        description="Echoed back by the adapter; OpenD has no remark on modify.",
    ),
) -> dict[str, Any]:
    """Modify or cancel an order via OpenD modify_order."""
    return _run(
        lambda: _client().modify_order(
            account_id,
            trd_env,
            market,
            order_id=order_id,
            qty=qty,
            price=price,
            op=op,
            idempotency_key=idempotency_key,
        ),
        idempotency_key=idempotency_key,
    )


@mcp.tool()
def futu_cancel_order(
    account_id: Annotated[int, _ACCOUNT],
    trd_env: Annotated[str, _TRD_ENV],
    market: Annotated[str, _MARKET],
    order_id: Annotated[str, Field(description="OpenD order id.")],
    idempotency_key: Optional[str] = Field(
        default=None, description="Echoed back by the adapter."
    ),
) -> dict[str, Any]:
    """Cancel an order (OpenD modify_order with op=CANCEL)."""
    return _run(
        lambda: _client().cancel_order(
            account_id,
            trd_env,
            market,
            order_id=order_id,
            idempotency_key=idempotency_key,
        ),
        idempotency_key=idempotency_key,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
