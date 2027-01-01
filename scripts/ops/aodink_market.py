#!/usr/bin/env python3
"""Real market-data provider for rotation runs and strategy trials (Futu OpenD).

Read-only wiring, no order API: daily bars go through ``mcp_servers.futu_opend.history_store``
(disk cache; only uncovered ranges call ``FutuOpenD.history_kline`` with K_DAY/QFQ)
and snapshots through ``FutuOpenD.market_snapshot``. Both accept an injected
adapter so tests run without OpenD.

    from scripts.ops.aodink_market import fetch_daily_bars, fetch_snapshots
    bars_by_code = fetch_daily_bars(["HK.00700", "US.AAPL"], 60)
    snapshots = fetch_snapshots(["HK.00700", "US.AAPL"])
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo
from market_protocol.symbology import market_home
from pathlib import Path
from typing import Any

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mcp_servers.futu_opend import history_store  # noqa: E402
from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig  # noqa: E402
from src.server.services.rotation import _code_market, decision_time, select_closed_bars  # noqa: E402


def _day(value: date | str | datetime | None, default: date) -> date:
    if value is None:
        return default
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _codes(codes: Sequence[str]) -> list[str]:
    normalized = [str(code).strip().upper() for code in codes if str(code).strip()]
    if not normalized:
        raise ValueError("codes must not be empty")
    return list(dict.fromkeys(normalized))


def _adapter(adapter: Any | None) -> Any:
    return adapter if adapter is not None else FutuOpenD(OpenDConfig.from_env())


def _bar(code: str, row: Mapping[str, Any]) -> dict[str, Any]:
    time_key = str(row.get("time_key") or row.get("date") or "").strip()
    return {
        "code": str(row.get("code") or code),
        "time_key": time_key,
        "date": time_key[:10],
        "open": _num(row.get("open")),
        "high": _num(row.get("high")),
        "low": _num(row.get("low")),
        "close": _num(row.get("close")),
        "volume": _num(row.get("volume")),
        "turnover": _num(row.get("turnover")),
        "ktype": "K_DAY",
        "autype": row["autype"].upper(),
        "adjustment_version": row.get("adjustment_version"),
    }


def fetch_daily_bars(
    codes: Sequence[str],
    days: int | None = None,
    adapter: Any | None = None,
    *,
    start: date | str | None = None,
    end: date | str | None = None,
    as_of: date | str | datetime | None = None,
    history_root: str | Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Daily K_DAY/QFQ bars per code, closed by ``as_of`` (default today).

    ``days`` is the lookback window ending today; ``start``/``end`` override it
    for a fixed range (a trial's date span). ``history_store`` caches bars on
    disk. Only sessions closed by the exchange-local cutoff are eligible.
    """
    requested = _codes(codes)
    today = date.today()
    if start is not None or end is not None:
        if start is None or end is None:
            raise ValueError("start and end must be given together")
        start_day, end_day = _day(start, today), _day(end, today)
    else:
        if days is None or isinstance(days, bool) or int(days) < 1:
            raise ValueError("days must be a positive integer")
        end_day = today
        start_day = end_day - timedelta(days=int(days))
    if start_day > end_day:
        raise ValueError("start must not be after end")
    cutoff = decision_time(as_of) if as_of is not None else datetime.now(UTC)
    api = _adapter(adapter)
    result: dict[str, list[dict[str, Any]]] = {}
    for code in requested:
        rows = history_store.load_bars(
            code,
            start_day.isoformat(),
            end_day.isoformat(),
            ktype="K_DAY",
            autype="QFQ",
            client=api,
            root=history_root,
            as_of=cutoff,
        )
        bars = [
            bar
            for bar in (_bar(code, row) for row in rows if isinstance(row, Mapping))
            if bar["time_key"]
        ]
        bars.sort(key=lambda bar: bar["time_key"])
        result[code] = select_closed_bars(bars, cutoff, market=_code_market(code, {}))
    return result


def fetch_snapshots(
    codes: Sequence[str], adapter: Any | None = None
) -> list[dict[str, Any]]:
    """Current snapshots (code, last_price, bid_price, ask_price, turnover, market) for ``codes``."""
    requested = _codes(codes)
    rows = _adapter(adapter).market_snapshot(requested)
    snapshots: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("code") or "").strip().upper()
        if not code:
            continue
        market = _code_market(code, row)
        stamp = row.get("as_of") or row.get("update_time")
        if stamp:
            try:
                observed = datetime.fromisoformat(str(stamp))
                if observed.tzinfo is None:
                    observed = observed.replace(
                        tzinfo=ZoneInfo(market_home(market.lower())[1])
                    )
                stamp = observed.astimezone(UTC).isoformat()
            except (ValueError, TypeError):
                stamp = None
        else:
            stamp = datetime.now(UTC).isoformat()
        snapshots.append(
            {
                "code": code,
                "last_price": _num(row.get("last_price")),
                "bid_price": _num(row.get("bid_price")),
                "ask_price": _num(row.get("ask_price")),
                "turnover": _num(row.get("turnover")),
                "market": market,
                "as_of": stamp,
                "currency": row.get("currency")
                or {"HK": "HKD", "US": "USD"}.get(market),
                "suspension": row.get("suspension", row.get("suspended", False)),
                "lot_size": _num(row.get("lot_size")),
            }
        )
    return snapshots


class ScreeningOpenD(FutuOpenD):
    def _settle(self, result):
        payload = self._settle_payload(result)
        # get_stock_filter returns (last_page, all_count, FilterStockData[]).
        if (
            isinstance(payload, tuple)
            and len(payload) == 3
            and isinstance(payload[0], bool)
        ):
            return [
                dict(code=stock.stock_code, last_page=payload[0])
                for stock in payload[2]
            ]
        return super()._settle(result)
