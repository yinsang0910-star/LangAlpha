"""Rotation review: "execute the rotation" vs "hold unchanged" at the end date.

口径 / Conventions:
- 两条线用同一 t0/t1、同一期初持仓 ``initial_holdings`` 和同一期初现金
  ``cash_start``；期初净值都按 ``prices_start`` 计，期末净值都按 ``prices_end`` 计。
- 组合 A「执行调仓」：t0 先把 ``action == "exit"`` 的持仓按 ``prices_start`` 全部
  卖出，再按预算买入 ``action == "enter"`` 的标的，``hold``（以及未出现在
  ``actions`` 里的持仓）不动；t1 按 ``prices_end`` 估值。
- 组合 B「持有不动」：t0 持仓与现金原封不动，无交易无费用；t1 按 ``prices_end``
  估值。
- 费用 / Fees: 每笔卖出/买入按成交额收费。默认 ``notional * cost_bps / 1e4``
  （``cost_bps`` 是单边费率，买卖各收一次）；也可传 ``fee_fn(code, side, price,
  qty) -> fee`` 换成券商费率表（CLI 默认用 ``packs.finance.validation.fees`` 的
  富途费率表）。
- 预算 / Budget: ``budget`` 为数字时是每个 enter 的现金预算；为 ``{code: weight}``
  映射时是该标的占期初净值的权重；为 ``None`` 时把卖出后的可用现金在 enter 标的
  间均分。不内置任何阈值，均由调用方传入。按整手向下取整并保留余股，余钱留在现金。
- 币种：单次复盘只接受同币种，无费率时只报告毛收益。
- 缺价 / Missing prices: 估值需要而缺失的价格（初始持仓与 enter 标的的
  ``prices_start`` / ``prices_end``）直接抛 ``RotationComparePriceMissing``，绝不
  瞎填；无仓可卖的 exit、预算不足一股的 enter 等跳过并记入 ``skipped``。
- 负贡献 / ``negative_contribution``: A 净收益 > 0（调仓盈利）但 A 期末净值 < B
  期末净值（跑输持有不动）时为 True，并给出中文原因，不自动当作成功经验。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from src.server.services.rotation import RotationInvalid, _code_market

ACTIONS = ("enter", "hold", "exit", "watch")


class RotationComparePriceMissing(RotationInvalid):
    """A price needed for valuation is missing; nothing is fabricated."""

    def __init__(self, missing_start: Sequence[str], missing_end: Sequence[str]):
        self.missing_start = list(missing_start)
        self.missing_end = list(missing_end)
        parts = []
        if self.missing_start:
            parts.append(f"prices_start missing for {self.missing_start}")
        if self.missing_end:
            parts.append(f"prices_end missing for {self.missing_end}")
        super().__init__("rotation compare: " + "; ".join(parts))


def _positive(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RotationInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise RotationInvalid(f"{field} must be a finite number > 0")
    return number


def _non_negative(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RotationInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise RotationInvalid(f"{field} must be a finite number >= 0")
    return number


def _holdings(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise RotationInvalid("initial_holdings must be an object of code -> qty")
    out: dict[str, float] = {}
    for key, value in raw.items():
        code = str(key).strip() if isinstance(key, str) else ""
        if not code:
            raise RotationInvalid("initial_holdings codes must be non-empty strings")
        if code in out:
            raise RotationInvalid(f"duplicate holding {code}")
        out[code] = _positive(value, f"initial_holdings.{code}")
    return out


def _actions(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise RotationInvalid("actions must be a list of {code, action} items")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise RotationInvalid(f"actions[{index}] must be an object")
        code = item.get("code")
        action = item.get("action")
        if not isinstance(code, str) or not code.strip():
            raise RotationInvalid(f"actions[{index}].code must be a non-empty string")
        code = code.strip()
        if action not in ACTIONS:
            raise RotationInvalid(
                f"actions[{index}].action must be one of {list(ACTIONS)}"
            )
        if code in seen:
            raise RotationInvalid(f"duplicate action for {code}")
        seen.add(code)
        out.append({"code": code, "action": str(action)})
    return out


def _prices(raw: Any, field: str) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise RotationInvalid(f"{field} must be an object of code -> price")
    out: dict[str, float] = {}
    for key, value in raw.items():
        code = str(key).strip() if isinstance(key, str) else ""
        if not code:
            raise RotationInvalid(f"{field} codes must be non-empty strings")
        out[code] = _positive(value, f"{field}.{code}")
    return out


def _resolve_budget(
    budget: float | Mapping[str, float] | None, initial_equity: float
) -> Callable[[str], float | None]:
    """Return (code -> amount cap, or None for equal split of available cash)."""
    if budget is None:
        return lambda code: None
    if isinstance(budget, Mapping):
        weights = {
            str(code).strip(): _non_negative(value, f"budget.{code}")
            for code, value in budget.items()
        }
        return lambda code: weights.get(code, 0.0) * initial_equity
    per_position = _non_negative(budget, "budget")
    return lambda code: per_position


def compare_rotation(
    initial_holdings: Mapping[str, float],
    actions: Sequence[Mapping[str, Any]],
    prices_start: Mapping[str, float],
    prices_end: Mapping[str, float],
    cash_start: float = 0.0,
    *,
    budget: float | Mapping[str, float] | None = None,
    cost_bps: float | None = None,
    lot_sizes: Mapping[str, int] | None = None,
    multipliers: Mapping[str, float] | None = None,
    fee_fn: Callable[[str, str, float, float], float] | None = None,
) -> dict[str, Any]:
    """Compare executing ``actions`` at t0 against holding t0 unchanged to t1.

    Pure: no I/O, no clock, no global state. See the module docstring for the
    conventions (fees, budget, missing prices, negative contribution).
    """
    holdings = _holdings(initial_holdings)
    items = _actions(actions)
    p0 = _prices(prices_start, "prices_start")
    p1 = _prices(prices_end, "prices_end")
    cash0 = _non_negative(cash_start, "cash_start")
    bps = _non_negative(cost_bps, "cost_bps") if cost_bps is not None else 0
    basis = "net" if fee_fn is not None or bps else "gross"
    if fee_fn is not None and not callable(fee_fn):
        raise RotationInvalid("fee_fn must be callable")

    by_action: dict[str, list[str]] = {name: [] for name in ACTIONS}
    for item in items:
        by_action[item["action"]].append(item["code"])
    enters = by_action["enter"]
    needed = list(dict.fromkeys([*holdings, *enters]))
    missing_start = [code for code in needed if code not in p0]
    missing_end = [code for code in needed if code not in p1]
    if missing_start or missing_end:
        raise RotationComparePriceMissing(missing_start, missing_end)

    markets = {_code_market(code, {}) for code in needed}
    if len(markets) > 1:
        raise RotationInvalid(
            "mixed currencies not comparable without FX; compare each market separately"
        )
    if "HK" in markets and any(
        code not in (lot_sizes or {})
        for code in needed
        if code in enters or code in by_action["exit"]
    ):
        raise RotationInvalid("Hong Kong orders require explicit lot_sizes")
    units = {
        code: _positive((multipliers or {}).get(code, 1), f"multipliers.{code}")
        for code in needed
    }
    lots = {
        code: _positive((lot_sizes or {}).get(code, 1), f"lot_sizes.{code}")
        for code in needed
    }
    if any(not lot.is_integer() for lot in lots.values()):
        raise RotationInvalid("lot_sizes must be positive integers")
    initial_equity = cash0 + sum(
        qty * p0[code] * units[code] for code, qty in holdings.items()
    )

    def fee_for(code: str, side: str, price: float, qty: float) -> float:
        if fee_fn is None:
            return price * qty * units[code] * bps / 1e4
        value = float(fee_fn(code, side, price, qty))
        if not math.isfinite(value) or value < 0:
            raise RotationInvalid(f"fee_fn returned {value!r} for {code} {side}")
        return value

    cash = cash0
    positions = dict(holdings)
    trades: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    fees_paid = 0.0

    for code in by_action["exit"]:
        qty = positions.get(code, 0.0)
        if qty <= 0:
            skipped.append(
                {"code": code, "action": "exit", "reason": "不在初始持仓中，无仓可卖"}
            )
            continue
        qty = math.floor(qty / lots[code]) * lots[code]
        if not qty:
            skipped.append(
                {"code": code, "action": "exit", "reason": "不足一手，保留原持仓"}
            )
            continue
        price = p0[code]
        gross = qty * price * units[code]
        fee = fee_for(code, "sell", price, qty)
        cash += gross - fee
        fees_paid += fee
        positions[code] -= qty
        if positions[code] == 0:
            del positions[code]
        trades.append(
            {
                "side": "sell",
                "code": code,
                "qty": qty,
                "price": price,
                "gross": gross,
                "fee": fee,
                "cash_after": cash,
            }
        )

    amount_for = _resolve_budget(budget, initial_equity)
    equal_split = cash / len(enters) if enters else 0.0
    for code in enters:
        price = p0[code]
        amount = amount_for(code)
        cap = equal_split if amount is None else amount
        cap = min(cap, cash)
        lot = lots[code]
        unit_price = price * units[code]
        qty = math.floor(cap / unit_price / lot) * lot
        fee = 0.0
        # Back off whole shares until the buy plus its fee fits available cash.
        while qty > 0:
            fee = fee_for(code, "buy", price, qty)
            if qty * unit_price + fee <= cap:
                break
            affordable = math.floor(max(0, cap - fee) / unit_price / lot) * lot
            qty = min(qty - lot, affordable)
        if qty <= 0:
            skipped.append(
                {
                    "code": code,
                    "action": "enter",
                    "reason": "预算或可用现金不足买入一手",
                }
            )
            continue
        gross = qty * price * units[code]
        cash -= gross + fee
        fees_paid += fee
        positions[code] = positions.get(code, 0.0) + qty
        trades.append(
            {
                "side": "buy",
                "code": code,
                "qty": qty,
                "price": price,
                "gross": gross,
                "fee": fee,
                "cash_after": cash,
            }
        )

    end_a = cash + sum(qty * p1[code] * units[code] for code, qty in positions.items())
    end_b = cash0 + sum(qty * p1[code] * units[code] for code, qty in holdings.items())
    pnl_a = end_a - initial_equity
    pnl_b = end_b - initial_equity
    diff = end_a - end_b
    negative = pnl_a > 1e-9 and diff < -1e-9
    reason = None
    if negative:
        under = f"，跑输 {-diff / end_b:.2%}" if end_b > 0 else ""
        reason = (
            f"调仓后{'净' if basis == 'net' else '毛'}收益 {pnl_a:+.2f}（盈利），但期末净值 {end_a:.2f} 低于"
            f"持有不动 {end_b:.2f}（差额 {diff:+.2f}{under}），记为负贡献："
            "本次调仓不如原持仓不动，不应自动当作成功经验"
        )

    return {
        "return_basis": basis,
        "fee_source": "estimated" if basis == "net" else "unavailable",
        "gross_diff": diff + fees_paid,
        "net_diff": diff if basis == "net" else None,
        "lot_sizes": lots,
        "multipliers": units,
        "initial_equity": initial_equity,
        "cash_start": cash0,
        "end_value_a": end_a,
        "end_value_b": end_b,
        "pnl_a": pnl_a,
        "pnl_b": pnl_b,
        "diff": diff,
        "negative_contribution": negative,
        "negative_contribution_reason": reason,
        "costs_a": fees_paid,
        "cash_a_end": cash,
        "cash_b_end": cash0,
        "positions_a_end": positions,
        "positions_b_end": dict(holdings),
        "trades": trades,
        "skipped": skipped,
    }
