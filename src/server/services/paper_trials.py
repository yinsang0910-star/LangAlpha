"""Paper trial ledger: simulated positions, closed trades and their summary.

A paper trial is one simulated run (optionally linked to a ``strategy_trial``
through ``strategy_trial_id``) and is owned by one user. Every operation filters
by ``owner_id``; another owner's trial answers ``PaperTrialForbidden`` and a
missing one ``PaperTrialNotFound``.

Accounting / 口径:
- ``net_return`` of a closed trade is ``net_pnl / (entry_price * qty * multiplier)`` where
  ``net_pnl`` is the directional price PnL minus **all** fees (opening fees
  stored on the position plus closing fees passed to ``record_close``).
- ``summary.total_return`` compounds the closed-trade ``net_return`` series.
- ``summary.max_drawdown`` is the peak-to-trough drawdown of that compounded
  equity curve as a positive fraction.
- ``summary.expectancy`` is the mean net PnL in currency per closed trade
  (``entry_price * qty * multiplier * net_return``); ``mean_net_return`` is the mean
  fractional return.
- ``paper_position.fees`` is the opening fee. Closing fees are recorded only on
  the appended ``paper_trade``, whose ``fees`` is the round-trip total; the
  position's ``net_return`` and the trade's ``net_return`` both include both.
- Opening fees, including zero, require a source. Sources are ``actual``
  (broker fill), ``estimated`` (published fee schedule) or ``paper``
  (simulated). A round-trip trade whose open/close legs differ in source is
  stored as ``mixed``. No writer invents a zero fee; a writer that knows the
  fill price and quantity computes the fee and names its source.
- ``open_positions[].new_risk`` handed to the L4 gate is the fraction of
  **account equity** at risk, per the L4 contract (``max_new_risk_per_position``
  = 0.5%, ``max_total_new_risk`` = 1.5% by default are equity shares): the
  caller supplies ``new_risk`` when it knows it (autopilot: position notional x
  stop distance / ``total_capital``). Without it, ``abs(entry_price -
  stop_price) / entry_price`` (entry-value fraction) is a fallback when a stop
  is supplied, else ``None`` (unknown). L4 fails ``new_risk_missing`` when risk
  is unknown instead of treating it as zero.
- ``oos_returns`` handed to L4 is the closed-trade net_return series in exit
  order; with no closed trades it is empty and L4 fails ``min_closed_trades``
  rather than reporting insufficient data.

The ledger never places a real order.
"""

from __future__ import annotations

import math
import statistics
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from mcp_servers.futu_opend.adapter import contract_multiplier

STATES = ("running", "stopped", "completed")
SIDES = ("long", "short")
FEE_SOURCES = ("actual", "estimated", "paper")


class PaperTrialError(Exception):
    """A refused paper-trial operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class PaperTrialForbidden(PaperTrialError):
    def __init__(self, message: str = "Paper trial belongs to another owner"):
        super().__init__("forbidden", message)


class PaperTrialNotFound(PaperTrialError):
    def __init__(self, message: str = "Paper trial not found"):
        super().__init__("not_found", message)


class PaperTrialInvalid(PaperTrialError):
    def __init__(self, message: str):
        super().__init__("invalid", message)


def _db():
    from src.server.database import paper_trials as db

    return db


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid_or_not_found(value: Any, message: str = "Paper trial not found") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        raise PaperTrialNotFound(message) from None


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PaperTrialInvalid(f"{field} must be a non-empty string")
    return value.strip()


def _number(
    value: Any,
    field: str,
    *,
    positive: bool = False,
    non_negative: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                raise PaperTrialInvalid(f"{field} must be a number") from None
        else:
            raise PaperTrialInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise PaperTrialInvalid(f"{field} must be finite")
    if positive and number <= 0:
        raise PaperTrialInvalid(f"{field} must be > 0")
    if non_negative and number < 0:
        raise PaperTrialInvalid(f"{field} must be >= 0")
    return number


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise PaperTrialInvalid(f"invalid number: {value!r}") from None


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _parse_time(value: Any, field: str, *, default: datetime | None = None) -> datetime:
    if value is None:
        if default is not None:
            return default
        raise PaperTrialInvalid(f"{field} is required")
    if isinstance(value, datetime):
        return _utc(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise PaperTrialInvalid(f"{field} must be an ISO datetime") from None
        return _utc(parsed)
    raise PaperTrialInvalid(f"{field} must be an ISO datetime")


def _normalize_side(value: Any) -> str:
    side = str(value or "long").strip().lower()
    if side not in SIDES:
        raise PaperTrialInvalid(f"side must be one of: {', '.join(SIDES)}")
    return side


def _fee_source(value: Any, field: str = "fee_source") -> str | None:
    if value is None:
        return None
    source = str(value).strip().lower()
    if source not in FEE_SOURCES:
        raise PaperTrialInvalid(
            f"{field} must be one of: {', '.join(FEE_SOURCES)}"
        )
    return source


def _normalize_symbols(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)) or not value:
        raise PaperTrialInvalid("symbols must be a non-empty list")
    out: list[str] = []
    for item in value:
        text = _text(item, "symbols[]")
        out.append(text)
    return list(dict.fromkeys(out))


async def create_trial(
    owner_id: str,
    data: Mapping[str, Any],
    *,
    db_module: Any | None = None,
    conn=None,
    strategy_version: str | None = None,
) -> dict[str, Any]:
    """Create a running paper trial, optionally linked to a strategy trial."""
    db = db_module or _db()
    if not isinstance(data, Mapping):
        raise PaperTrialInvalid("paper trial body must be an object")
    name = _text(data.get("name"), "name")
    template = _text(data.get("template"), "template")
    params = data.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise PaperTrialInvalid("params must be an object")
    symbols = _normalize_symbols(data.get("symbols"))
    account_id = data.get("account_id")
    if account_id is not None:
        account_id = _text(account_id, "account_id")
    raw_link = data.get("strategy_trial_id")
    link: str | None = None
    if raw_link is not None and str(raw_link).strip() != "":
        try:
            link = str(uuid.UUID(str(raw_link)))
        except (ValueError, AttributeError):
            raise PaperTrialInvalid("strategy_trial_id must be a UUID") from None
        strategy = await db.strategy_link(link)
        if strategy is None:
            raise PaperTrialInvalid("strategy_trial_id does not exist")
        if strategy["owner_id"] != owner_id:
            raise PaperTrialForbidden("Strategy trial belongs to another owner")
        strategy_version = strategy_version or strategy["strategy_version"]
    now = _now()
    if link:
        params = dict(params, linked_at=now.isoformat())
        if strategy_version is not None:
            params["strategy_version"] = strategy_version
    return await db.create_trial(
        owner_id,
        name=name,
        template=template,
        params=dict(params),
        symbols=symbols,
        account_id=account_id,
        strategy_trial_id=link,
        started_at=now,
        conn=conn,
    )


async def _require_trial(
    db: Any, owner_id: str, trial_id: Any, *, conn=None
) -> dict[str, Any]:
    tid = _uuid_or_not_found(trial_id)
    row = await db.get_trial(owner_id, tid, conn=conn)
    if row is not None:
        return row
    owner = await db.trial_owner(tid, conn=conn)
    if owner is not None and owner != owner_id:
        raise PaperTrialForbidden()
    raise PaperTrialNotFound()


async def list_trials(
    owner_id: str,
    *,
    state: str | None = None,
    limit: int = 100,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    if state is not None and state not in STATES:
        raise PaperTrialInvalid(f"state must be one of: {', '.join(STATES)}")
    return await (db_module or _db()).list_trials(
        owner_id, state=state, limit=max(1, min(int(limit), 500))
    )


def compute_summary(
    trades: Sequence[Mapping[str, Any]], open_count: int = 0
) -> dict[str, Any]:
    """Summary over closed trades (in chronological order) and open count."""
    groups = {}
    for trade in trades:
        key = (trade.get("currency"), trade.get("market"))
        groups.setdefault(key, []).append(trade)
    result = _closed_summary(trades, amounts=len(groups) <= 1)
    result.update(
        open_count=int(open_count),
        return_basis="sequential_compounded",
        groups=[
            dict(currency=currency, market=market, **_closed_summary(rows))
            for (currency, market), rows in groups.items()
        ],
    )
    return result


def _closed_summary(trades, *, amounts=True):
    returns = [float(t["net_return"]) for t in trades]
    closed_count = len(returns)
    if closed_count == 0:
        return {
            "closed_count": 0,
            "win_rate": 0.0,
            "mean_net_return": 0.0,
            "total_return": 0.0,
            "max_drawdown": 0.0,
            "expectancy": 0.0,
        }
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    pnls: list[float] = []
    for trade, net_return in zip(trades, returns, strict=True):
        equity *= max(0.0, 1.0 + net_return)
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, 1.0 - equity / peak)
        if not amounts:
            continue
        notional = float(trade.get("entry_price") or 0.0) * float(
            trade.get("qty") or 0.0
        )
        notional *= contract_multiplier(
            str(trade.get("symbol") or ""), trade.get("multiplier")
        )
        pnls.append(notional * net_return)
    return {
        "closed_count": closed_count,
        "win_rate": sum(1 for r in returns if r > 0) / closed_count,
        "mean_net_return": statistics.fmean(returns),
        "total_return": equity - 1.0,
        "max_drawdown": max_dd,
        "expectancy": statistics.fmean(pnls) if amounts else None,
    }


async def latest_trial_by_template(
    owner_id: str,
    template: str,
    *,
    state: str | None = None,
    account_id: str | None = None,
    db_module: Any | None = None,
    conn=None,
) -> dict[str, Any] | None:
    """Newest owner-scoped trial with this template (optionally one state)."""
    return await (db_module or _db()).latest_trial_by_template(
        owner_id, template, state=state, account_id=account_id, conn=conn
    )


async def summary(
    owner_id: str,
    trial_id: Any,
    *,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Summary for one owner-scoped trial."""
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    positions = await db.list_positions(owner_id, trial["id"])
    trades = await db.list_trades(owner_id, trial["id"])
    open_count = sum(1 for p in positions if p.get("status") == "open")
    return compute_summary(trades, open_count=open_count)


async def get_trial(
    owner_id: str,
    trial_id: Any,
    *,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """One trial with its positions, closed trades and summary."""
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    positions = await db.list_positions(owner_id, trial["id"])
    trades = await db.list_trades(owner_id, trial["id"])
    open_count = sum(1 for p in positions if p.get("status") == "open")
    return {
        **trial,
        "positions": positions,
        "trades": trades,
        "summary": compute_summary(trades, open_count=open_count),
    }


def _position_new_risk(
    *,
    entry_price: Any,
    stop_price: Any,
    new_risk: Any,
) -> float | None:
    if new_risk is not None:
        return float(new_risk)
    if stop_price is not None:
        entry = float(entry_price)
        if entry > 0:
            return abs(entry - float(stop_price)) / entry
    return None


async def record_open(
    owner_id: str,
    trial_id: Any,
    data: Mapping[str, Any],
    *,
    db_module: Any | None = None,
    conn=None,
) -> dict[str, Any]:
    """Open one simulated position in a running owner-scoped trial."""
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id, conn=conn)
    if trial["state"] != "running":
        raise PaperTrialInvalid("paper trial is not running")
    if not isinstance(data, Mapping):
        raise PaperTrialInvalid("open body must be an object")
    symbol = _text(data.get("symbol"), "symbol")
    market = _text(data.get("market"), "market")
    side = _normalize_side(data.get("side"))
    qty = _number(data.get("qty"), "qty", positive=True)
    entry_price = _number(data.get("entry_price"), "entry_price", positive=True)
    fees = _number(data.get("fees"), "fees", non_negative=True)
    fee_source = _fee_source(data.get("fee_source"))
    if fee_source is None:
        raise PaperTrialInvalid("fee_source is required")
    multiplier = data.get("multiplier")
    if multiplier is not None:
        multiplier = _number(multiplier, "multiplier", positive=True)
    stop_price = data.get("stop_price")
    if stop_price is not None:
        stop_price = _number(stop_price, "stop_price", positive=True)
    new_risk = data.get("new_risk")
    if new_risk is not None:
        new_risk = _number(new_risk, "new_risk", non_negative=True)
    new_risk = _position_new_risk(
        entry_price=entry_price, stop_price=stop_price, new_risk=new_risk
    )
    now = _now()
    entry_time = _parse_time(data.get("entry_time"), "entry_time", default=now)
    row = await db.create_position(
        owner_id,
        trial["id"],
        symbol=symbol,
        market=market,
        side=side,
        qty=qty,
        multiplier=contract_multiplier(symbol, multiplier),
        entry_price=entry_price,
        entry_time=entry_time,
        stop_price=stop_price,
        new_risk=new_risk,
        fees=fees,
        fee_source=fee_source,
        at=now,
        conn=conn,
    )
    if row is None:
        raise PaperTrialNotFound()
    return row


async def record_close(
    owner_id: str,
    trial_id: Any,
    position_id: Any,
    data: Mapping[str, Any],
    *,
    db_module: Any | None = None,
    conn=None,
) -> dict[str, Any]:
    """Close one open position, append a paper_trade and return that trade."""
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id, conn=conn)
    if trial["state"] != "running":
        raise PaperTrialInvalid("paper trial is not running")
    pid = _uuid_or_not_found(position_id, "Position not found")
    position = await db.get_position(owner_id, trial["id"], pid, conn=conn)
    if position is None:
        raise PaperTrialNotFound("Position not found")
    if position["status"] != "open":
        raise PaperTrialInvalid("position is not open")
    if not isinstance(data, Mapping):
        raise PaperTrialInvalid("close body must be an object")
    exit_price = _number(data.get("exit_price"), "exit_price", positive=True)
    close_fees = _number(data.get("fees", 0.0), "fees", non_negative=True)
    close_source = _fee_source(data.get("fee_source"))
    if close_fees > 0 and close_source is None:
        raise PaperTrialInvalid("fee_source is required when fees > 0")
    now = _now()
    exit_time = _parse_time(data.get("exit_time"), "exit_time", default=now)
    entry_time = _utc(position["entry_time"])
    if exit_time < entry_time:
        raise PaperTrialInvalid("exit_time must not be before entry_time")
    note = data.get("note", "")
    if not isinstance(note, str):
        raise PaperTrialInvalid("note must be a string")
    side = position["side"]
    entry = _decimal(position["entry_price"])
    exit_ = _decimal(exit_price)
    available = _decimal(position["qty"])
    qty = (
        available
        if data.get("qty") is None
        else _decimal(_number(data["qty"], "qty", positive=True))
    )
    if qty > available:
        raise PaperTrialInvalid("qty exceeds open position")
    multiplier = _decimal(
        contract_multiplier(position["symbol"], position.get("multiplier"))
    )
    open_fees = _decimal(position["fees"] or 0) * qty / available
    total_fees = open_fees + _decimal(close_fees)
    gross = (exit_ - entry) * qty if side == "long" else (entry - exit_) * qty
    net_pnl = gross * multiplier - total_fees
    notional = entry * qty * multiplier
    if notional <= 0:
        raise PaperTrialInvalid("position entry value must be > 0")
    net_return = float(net_pnl / notional)
    holding_days = (exit_time - entry_time).total_seconds() / 86400.0
    sources = {
        s for s in (position.get("fee_source"), close_source) if s
    }
    trade_source = None if not sources else (sources.pop() if len(sources) == 1 else "mixed")
    result = await db.close_position(
        owner_id,
        trial["id"],
        pid,
        qty=qty,
        expected_qty=available,
        multiplier=multiplier,
        exit_price=exit_price,
        exit_time=exit_time,
        fees=float(total_fees),
        fee_source=trade_source,
        net_return=net_return,
        holding_days=holding_days,
        note=note.strip(),
        at=now,
        conn=conn,
    )
    if result is None:
        raise PaperTrialInvalid("position is not open")
    # Autopilot owns the outer transaction. The daily job collects committed closes.
    if conn is None:
        try:
            await review_due(owner_id, trial, db)
        except Exception as exc:
            result["trade"]["review_error"] = str(exc)
    return result["trade"]


async def set_state(
    owner_id: str,
    trial_id: Any,
    state: str,
    *,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Move a trial to running, stopped or completed; completed is terminal."""
    if state not in STATES:
        raise PaperTrialInvalid(f"state must be one of: {', '.join(STATES)}")
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    if trial["state"] == "completed":
        if state != "completed":
            raise PaperTrialInvalid("completed paper trial cannot be reopened")
        return trial
    now = _now()
    try:
        row = await db.set_state(
            owner_id,
            trial["id"],
            state,
            at=now,
            ended_at=now if state == "completed" else None,
        )
    except ValueError as exc:
        raise PaperTrialInvalid(str(exc)) from exc
    if row is None:
        raise PaperTrialNotFound()
    return row


def _eligible_close(trade):
    note = str(trade.get("note") or "").lower()
    return "[legacy_backfilled]" not in note and "legacy_close" not in note


def build_candidate(
    positions: Sequence[Mapping[str, Any]],
    trades: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the L4 ``candidate['paper']`` payload from ledger rows.

    An open position with neither ``new_risk`` nor ``stop_price`` keeps
    ``new_risk: None`` so the L4 gate faults it as missing rather than zero.
    """
    open_positions = []
    for position in positions:
        if position.get("status") != "open":
            continue
        risk = _position_new_risk(
            entry_price=position["entry_price"],
            stop_price=position.get("stop_price"),
            new_risk=position.get("new_risk"),
        )
        open_positions.append(
            {
                "symbol": position["symbol"],
                "market": position["market"],
                "new_risk": float(risk) if risk is not None else None,
            }
        )
    closed = [float(t["net_return"]) for t in trades if _eligible_close(t)]
    return {
        "open_positions": open_positions,
        "closed_trades": closed,
        "oos_returns": list(closed),
    }


async def linked_candidate(
    owner_id: str,
    strategy_trial_id: str,
    *,
    version: str | None = None,
    db_module: Any | None = None,
) -> dict[str, Any] | None:
    """L4 paper payload of the newest paper trial linked to a strategy trial.

    Returns None when the owner has no paper trial pointing at this strategy
    trial, so the gate receives no ``paper`` and reports ``insufficient``.
    """
    db = db_module or _db()
    trial = await db.latest_for_strategy_trial(owner_id, strategy_trial_id)
    if trial is None:
        return None
    positions = await db.list_positions(
        owner_id, trial["id"], status="open"
    )
    trades = await db.list_trades(owner_id, trial["id"])
    from src.packs.finance.validation.gates import linked_closes

    return build_candidate(positions, linked_closes(trades, trial["params"], version))


async def review_due(owner_id, trial, db):
    from src.server.services import strategy_trials

    count = trial["params"].get("min_closed_trades")
    if count is None:
        count = (
            (await strategy_trials.load_gate_config(owner_id))
            .get("L4", {})
            .get("min_closed_trades")
        )
    if type(count) is not int or count <= 0:
        return
    trades = [
        t for t in await db.list_trades(owner_id, trial["id"]) if _eligible_close(t)
    ]
    if len(trades) < count:
        return
    trades = trades[:count]
    summaries = {}
    for market in sorted({t["market"] for t in trades}):
        group = [t for t in trades if t["market"] == market]
        summaries[market] = {
            **compute_summary(group),
            "total_fees": sum(float(t["fees"]) for t in group),
        }
    created = await strategy_trials.propose_once(
        owner_id,
        {"paper_trial": trial["id"], "closed_count": count},
        kind="review_case",
        title=f"{trial['name']} · {count} 笔模拟平仓",
        body="按市场复核手续费与净期望，再决定是否继续试验。",
        structured={"markets": summaries},
        evidence=[{"paper_trade": t["id"]} for t in trades],
    )
    if created and trial.get("strategy_trial_id"):
        await strategy_trials.run_trial(owner_id, trial["strategy_trial_id"])
