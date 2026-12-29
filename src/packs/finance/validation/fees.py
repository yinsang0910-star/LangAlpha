"""Configurable brokerage fee schedule: Futu Securities (HK) rates, both sides.

费率模型：富途证券（香港）公开收费表快照（2026-12-29 查询），双向收取。
All amounts are in the instrument's currency: HKD for HK products, USD for US.

Design rules / 设计约定:
- Rates live in frozen dataclasses (``FeeSchedule``) rather than scattered
  constants, so a schedule can be versioned by effective date or swapped for
  another broker without touching callers.
- Every result carries a :class:`FeeMode` marker:
  - ``ACTUAL``: taken from a broker statement (实收，用 ``FeeBreakdown`` 包装 or
    caller marks a computed breakdown as actual only after reconciliation).
  - ``ESTIMATED``: this calculator's estimate from the published schedule (估算).
  - ``PAPER``: a simulated-account debit, not real money (模拟盘虚扣).
- Per-charge rounding: each line item is rounded half-up to 0.01 of the
  currency, except HK stamp duty which is rounded up to a whole HKD
  (印花税向上取整到元).

Documented assumptions / 需按实盘核对的口径:
- HK options classification fee (分类费) is tiered by premium per share:
  premium >= 1.0 -> 3/contract, >= 0.1 -> 1/contract, otherwise 0.5/contract;
  premium <= 0.01 is treated as exempt (spec note "价 0.01 免？"). Check against
  a real statement; all thresholds and amounts live in ``HkOptionRates``.
- HK options are 100 shares per contract unless the caller passes another
  multiplier; contract multipliers differ by underlying.
- US stock commission/platform "minimum first, then 0.5% cap"
  (最低优先): fee = max(minimum, min(per_share * shares, cap_rate * value)).
- US option commission minimum 1.99 USD is applied per leg (每条腿视为独立订单，
  保守口径); low-premium rate (0.15/contract) applies when premium <= 0.10.
- US SEC fee is sell-side only and has a 0.01 USD minimum. ADR custody fees are
  pass-through and not included (ADR 持有费另计).
- HK options: stamp duty exempt; exercise 2 HKD/contract, expiry free.
- US options exercise fee defaults to 0 (not in the supplied tariff); override
  in ``UsOptionRates`` if the broker charges one.

Source: Futu Securities (HK) published commission and fee pages, reviewed
2026-12-29 (user-supplied snapshot). HK Investor Compensation Levy is no
longer collected and is omitted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Literal

Side = Literal["buy", "sell"]

_CENT = Decimal("0.01")
_ZERO = Decimal("0")


class FeeMode(str, Enum):
    """How the fee figure was obtained / 费用来源标记."""

    ACTUAL = "actual"
    ESTIMATED = "estimated"
    PAPER = "paper"


def _d(value: Decimal | int | float | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _check_side(side: str) -> None:
    if side not in ("buy", "sell"):
        raise ValueError(f"side must be 'buy' or 'sell', got {side!r}")


@dataclass(frozen=True)
class HkStockRates:
    """HK equities / 港股正股 (HKD, both sides)."""

    commission_rate: Decimal = Decimal("0.0003")
    commission_min: Decimal = Decimal("3")
    platform_fee: Decimal = Decimal("15")  # per order / 每单
    stamp_duty_rate: Decimal = Decimal("0.001")  # both sides, ceil to whole HKD
    stamp_duty_round_to: Decimal = Decimal("1")
    settlement_rate: Decimal = Decimal("0.000042")
    trading_fee_rate: Decimal = Decimal("0.0000565")
    sfc_levy_rate: Decimal = Decimal("0.000027")
    sfc_levy_min: Decimal = Decimal("0.01")
    frc_levy_rate: Decimal = Decimal("0.0000015")


@dataclass(frozen=True)
class HkOptionRates:
    """HK stock options / 港股期权 (HKD, per order + per contract)."""

    commission_rate: Decimal = Decimal("0.002")
    commission_min: Decimal = Decimal("3")
    platform_fee: Decimal = Decimal("15")
    # (premium_per_share_floor, fee_per_contract), descending by floor.
    classification_fee_tiers: tuple[tuple[Decimal, Decimal], ...] = (
        (Decimal("1"), Decimal("3")),
        (Decimal("0.1"), Decimal("1")),
        (Decimal("0"), Decimal("0.5")),
    )
    classification_fee_exempt_at_or_below: Decimal | None = Decimal("0.01")
    exercise_fee_per_contract: Decimal = Decimal("2")
    stamp_duty_rate: Decimal = Decimal("0")  # exempt


@dataclass(frozen=True)
class UsStockRates:
    """US equities / 美股正股 (USD)."""

    commission_per_share: Decimal = Decimal("0.0049")
    commission_min: Decimal = Decimal("0.99")
    commission_cap_rate: Decimal = Decimal("0.005")
    platform_per_share: Decimal = Decimal("0.005")
    platform_min: Decimal = Decimal("1")
    platform_cap_rate: Decimal = Decimal("0.005")
    settlement_per_share: Decimal = Decimal("0.003")
    sec_fee_rate: Decimal = Decimal("0.0000206")  # sell only
    sec_fee_min: Decimal = Decimal("0.01")


@dataclass(frozen=True)
class UsOptionRates:
    """US options / 美股期权 (USD, per contract)."""

    commission_per_contract: Decimal = Decimal("0.65")
    low_premium_commission_per_contract: Decimal = Decimal("0.15")
    low_premium_threshold: Decimal = Decimal("0.1")
    commission_min_per_leg: Decimal = Decimal("1.99")
    platform_per_contract: Decimal = Decimal("0.3")
    clearing_per_contract: Decimal = Decimal("0.025")
    settlement_per_contract: Decimal = Decimal("0.18")
    orf_schedule: tuple[tuple[date, Decimal], ...] = (
        (date(2026, 9, 1), Decimal("0.0122")),
    )
    cat_per_contract: Decimal = Decimal("0.0003")
    exercise_fee_per_contract: Decimal = Decimal("0")


@dataclass(frozen=True)
class FeeSchedule:
    """One broker's fee schedule effective on a date / 单一券商费率表."""

    hk_stock: HkStockRates = field(default_factory=HkStockRates)
    hk_option: HkOptionRates = field(default_factory=HkOptionRates)
    us_stock: UsStockRates = field(default_factory=UsStockRates)
    us_option: UsOptionRates = field(default_factory=UsOptionRates)
    effective_date: date = date(2026, 12, 29)
    source: str = "Futu Securities (HK) fee schedule, snapshot 2026-12-29"


DEFAULT_FEE_SCHEDULE = FeeSchedule()


@dataclass(frozen=True)
class FeeBreakdown:
    """Itemised fee result / 费用明细."""

    currency: str
    items: dict[str, Decimal]
    total: Decimal
    mode: FeeMode = FeeMode.ESTIMATED
    notes: tuple[str, ...] = ()

    @property
    def is_estimate(self) -> bool:
        return self.mode is FeeMode.ESTIMATED

    @property
    def is_paper(self) -> bool:
        return self.mode is FeeMode.PAPER


def _note(mode: FeeMode) -> tuple[str, ...]:
    if mode is FeeMode.PAPER:
        return ("paper: simulated-account debit, not real money / 模拟盘虚扣",)
    if mode is FeeMode.ESTIMATED:
        return ("estimated from published schedule / 按公开费率估算",)
    return ()


def _breakdown(currency: str, items: dict[str, Decimal], mode: FeeMode) -> FeeBreakdown:
    total = sum(items.values(), _ZERO)
    return FeeBreakdown(
        currency=currency,
        items=items,
        total=_cents(total),
        mode=mode,
        notes=_note(mode),
    )


def hk_stock_fee(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    side: Side,
    price: Decimal | float,
    shares: Decimal | int,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """HK cash equity trade fee, both sides / 港股权证正股双边费用."""
    _check_side(side)
    r = schedule.hk_stock
    value = _d(price) * _d(shares)
    commission = max(value * r.commission_rate, r.commission_min)
    stamp = (value * r.stamp_duty_rate / r.stamp_duty_round_to).to_integral_value(
        rounding=ROUND_CEILING
    ) * r.stamp_duty_round_to
    sfc = max(value * r.sfc_levy_rate, r.sfc_levy_min)
    items = {
        "commission": _cents(commission),
        "platform": _cents(r.platform_fee),
        "stamp_duty": _cents(stamp),
        "settlement": _cents(value * r.settlement_rate),
        "trading_fee": _cents(value * r.trading_fee_rate),
        "sfc_levy": _cents(sfc),
        "frc_levy": _cents(value * r.frc_levy_rate),
    }
    return _breakdown("HKD", items, mode)


def _hk_option_classification(r: HkOptionRates, premium: Decimal) -> Decimal:
    exempt = r.classification_fee_exempt_at_or_below
    if exempt is not None and premium <= exempt:
        return _ZERO
    for floor, fee in r.classification_fee_tiers:
        if premium >= floor:
            return fee
    return _ZERO


def hk_option_fee(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    side: Side,
    premium: Decimal | float,
    contracts: Decimal | int,
    multiplier: int = 100,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """HK option trade fee / 港股期权交易费用（免印花税、不含行权费）."""
    _check_side(side)
    r = schedule.hk_option
    premium_d = _d(premium)
    contracts_d = _d(contracts)
    notional = premium_d * multiplier * contracts_d
    commission = max(notional * r.commission_rate, r.commission_min)
    per_contract = _hk_option_classification(r, premium_d)
    items = {
        "commission": _cents(commission),
        "platform": _cents(r.platform_fee),
        "classification_fee": _cents(per_contract * contracts_d),
        "stamp_duty": _cents(notional * r.stamp_duty_rate),
    }
    breakdown = _breakdown("HKD", items, mode)
    notes = breakdown.notes
    if r.classification_fee_exempt_at_or_below is not None and (
        premium_d <= r.classification_fee_exempt_at_or_below
    ):
        notes = notes + ("classification fee exempt at/below configured premium",)
    return FeeBreakdown(
        currency=breakdown.currency,
        items=breakdown.items,
        total=breakdown.total,
        mode=breakdown.mode,
        notes=notes,
    )


def hk_option_settlement(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    kind: Literal["exercise", "expiry"],
    contracts: Decimal | int,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """HK option exercise (2 HKD/contract) or expiry (free) / 行权或到期费用."""
    r = schedule.hk_option
    if kind == "exercise":
        items = {"exercise_fee": _cents(r.exercise_fee_per_contract * _d(contracts))}
    elif kind == "expiry":
        items = {"exercise_fee": _ZERO}
    else:
        raise ValueError(f"kind must be 'exercise' or 'expiry', got {kind!r}")
    return _breakdown("HKD", items, mode)


def _us_share_fee(
    shares: Decimal,
    value: Decimal,
    per_share: Decimal,
    minimum: Decimal,
    cap_rate: Decimal,
) -> Decimal:
    # Minimum takes priority over the 0.5% cap (最低优先).
    return max(minimum, min(shares * per_share, value * cap_rate))


def us_stock_fee(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    side: Side,
    price: Decimal | float,
    shares: Decimal | int,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """US equity trade fee; SEC fee on sells only; ADR fee excluded / 美股正股费用."""
    _check_side(side)
    r = schedule.us_stock
    shares_d = _d(shares)
    value = _d(price) * shares_d
    commission = _us_share_fee(
        shares_d,
        value,
        r.commission_per_share,
        r.commission_min,
        r.commission_cap_rate,
    )
    platform = _us_share_fee(
        shares_d,
        value,
        r.platform_per_share,
        r.platform_min,
        r.platform_cap_rate,
    )
    sec = max(value * r.sec_fee_rate, r.sec_fee_min) if side == "sell" else _ZERO
    items = {
        "commission": _cents(commission),
        "platform": _cents(platform),
        "settlement": _cents(shares_d * r.settlement_per_share),
        "sec_fee": _cents(sec),
    }
    return _breakdown("USD", items, mode)


def _orf_rate(r: UsOptionRates, trade_date: date | None) -> tuple[date, Decimal]:
    if not r.orf_schedule:
        return (date.min, _ZERO)
    ordered = sorted(r.orf_schedule, key=lambda row: row[0])
    if trade_date is None:
        return ordered[-1]
    applicable = [row for row in ordered if row[0] <= trade_date]
    if not applicable:
        raise ValueError(
            f"no ORF rate for trade_date {trade_date.isoformat()}; "
            f"earliest schedule date is {ordered[0][0].isoformat()}"
        )
    return applicable[-1]


def us_option_fee(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    side: Side,
    premium: Decimal | float,
    contracts: Decimal | int,
    legs: int = 1,
    trade_date: date | None = None,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """US option trade fee per leg / 美股期权每腿费用."""
    _check_side(side)
    if legs < 1:
        raise ValueError("legs must be >= 1")
    r = schedule.us_option
    premium_d = _d(premium)
    contracts_d = _d(contracts)
    per_contract = (
        r.low_premium_commission_per_contract
        if premium_d <= r.low_premium_threshold
        else r.commission_per_contract
    )
    leg_commission = max(per_contract * contracts_d, r.commission_min_per_leg)
    orf_effective, orf_rate = _orf_rate(r, trade_date)
    legs_d = Decimal(legs)
    items = {
        "commission": _cents(leg_commission * legs_d),
        "platform": _cents(r.platform_per_contract * contracts_d * legs_d),
        "clearing": _cents(r.clearing_per_contract * contracts_d * legs_d),
        "settlement": _cents(r.settlement_per_contract * contracts_d * legs_d),
        "orf": _cents(orf_rate * contracts_d * legs_d),
        "cat": _cents(r.cat_per_contract * contracts_d * legs_d),
    }
    breakdown = _breakdown("USD", items, mode)
    note = f"ORF rate {orf_rate} effective {orf_effective.isoformat()}"
    return FeeBreakdown(
        currency=breakdown.currency,
        items=breakdown.items,
        total=breakdown.total,
        mode=breakdown.mode,
        notes=breakdown.notes + (note,),
    )


def us_option_settlement(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    kind: Literal["exercise", "expiry"],
    contracts: Decimal | int,
    legs: int = 1,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """US option exercise/assignment or expiry / 美股期权行权或到期费用."""
    r = schedule.us_option
    if kind not in ("exercise", "expiry"):
        raise ValueError(f"kind must be 'exercise' or 'expiry', got {kind!r}")
    fee = r.exercise_fee_per_contract if kind == "exercise" else _ZERO
    items = {"exercise_fee": _cents(fee * _d(contracts) * Decimal(legs))}
    return _breakdown("USD", items, mode)


def compute_fee(
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    *,
    market: Literal["HK", "US"],
    instrument: Literal["stock", "option"],
    side: Side,
    price: Decimal | float,
    quantity: Decimal | int,
    multiplier: int = 100,
    legs: int = 1,
    trade_date: date | None = None,
    mode: FeeMode = FeeMode.ESTIMATED,
) -> FeeBreakdown:
    """Dispatch to the right product calculator / 按市场与品种分派."""
    if instrument == "stock":
        if market == "HK":
            return hk_stock_fee(
                schedule, side=side, price=price, shares=quantity, mode=mode
            )
        if market == "US":
            return us_stock_fee(
                schedule, side=side, price=price, shares=quantity, mode=mode
            )
    elif instrument == "option":
        if market == "HK":
            return hk_option_fee(
                schedule,
                side=side,
                premium=price,
                contracts=quantity,
                multiplier=multiplier,
                mode=mode,
            )
        if market == "US":
            return us_option_fee(
                schedule,
                side=side,
                premium=price,
                contracts=quantity,
                legs=legs,
                trade_date=trade_date,
                mode=mode,
            )
    raise ValueError(f"unsupported market/instrument: {market!r}/{instrument!r}")
