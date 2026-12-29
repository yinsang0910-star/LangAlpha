"""Fee schedule truth tables: HK/US stocks and options, min, cap, stamp, ORF."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    FeeSchedule,
    HkStockRates,
    UsOptionRates,
    compute_fee,
    hk_option_fee,
    hk_option_settlement,
    hk_stock_fee,
    us_option_fee,
    us_option_settlement,
    us_stock_fee,
)

pytestmark = pytest.mark.pack("finance")

D = Decimal


def test_hk_stock_normal_trade_positive() -> None:
    f = hk_stock_fee(side="buy", price=100, shares=100)
    assert f.currency == "HKD"
    assert f.items == {
        "commission": D("3.00"),
        "platform": D("15.00"),
        "stamp_duty": D("10.00"),
        "settlement": D("0.42"),
        "trading_fee": D("0.57"),
        "sfc_levy": D("0.27"),
        "frc_levy": D("0.02"),
    }
    assert f.total == D("29.28")
    assert f.mode is FeeMode.ESTIMATED
    assert f.is_estimate and not f.is_paper
    assert hk_stock_fee(side="sell", price=100, shares=100).total == f.total


def test_hk_stock_stamp_duty_rounds_up_to_dollar() -> None:
    # value 1234.50 -> stamp 1.2345 -> ceil to 2.00
    f = hk_stock_fee(side="buy", price=12.345, shares=100)
    assert f.items["stamp_duty"] == D("2.00")
    # exact whole dollar stays exact
    f2 = hk_stock_fee(side="buy", price=10, shares=100)
    assert f2.items["stamp_duty"] == D("1.00")


def test_hk_stock_minimum_commission_and_sfc_floor() -> None:
    f = hk_stock_fee(side="buy", price=1, shares=100)  # value 100
    assert f.items["commission"] == D("3.00")  # 0.03 -> min 3
    assert f.items["sfc_levy"] == D("0.01")  # 0.0027 -> min 0.01
    assert f.items["platform"] == D("15.00")


def test_hk_stock_commission_above_minimum() -> None:
    f = hk_stock_fee(side="buy", price=1000, shares=1000)  # value 1,000,000
    assert f.items["commission"] == D("300.00")  # 0.03% of 1M


def test_hk_stock_paper_mode_marked_virtual() -> None:
    f = hk_stock_fee(side="buy", price=100, shares=100, mode=FeeMode.PAPER)
    assert f.is_paper
    assert any("paper" in note for note in f.notes)
    actual = hk_stock_fee(side="buy", price=100, shares=100, mode=FeeMode.ACTUAL)
    assert actual.mode is FeeMode.ACTUAL and actual.notes == ()


def test_hk_option_normal_no_stamp() -> None:
    # premium 1.0 * 100 * 2 = 200 notional; commission 0.4 -> min 3
    f = hk_option_fee(side="buy", premium=1.0, contracts=2)
    assert f.currency == "HKD"
    assert f.items["commission"] == D("3.00")
    assert f.items["platform"] == D("15.00")
    assert f.items["classification_fee"] == D("6.00")  # 3/contract tier
    assert f.items["stamp_duty"] == D("0.00")
    assert f.total == D("24.00")


def test_hk_option_classification_tiers_and_exempt() -> None:
    # 0.05 -> <0.1 tier 0.5/contract
    f = hk_option_fee(side="buy", premium=0.05, contracts=4)
    assert f.items["classification_fee"] == D("2.00")
    # 0.01 is exempt per documented assumption
    exempt = hk_option_fee(side="buy", premium=0.01, contracts=4)
    assert exempt.items["classification_fee"] == D("0.00")
    assert any("exempt" in note for note in exempt.notes)
    # 0.5 -> 1/contract tier
    mid = hk_option_fee(side="buy", premium=0.5, contracts=3)
    assert mid.items["classification_fee"] == D("3.00")
    # large notional commission above min: 0.2% of 10 * 100 * 1 = 2? still min
    big = hk_option_fee(side="buy", premium=10, contracts=100, multiplier=100)
    assert big.items["commission"] == D("200.00")


def test_hk_option_exercise_and_expiry() -> None:
    ex = hk_option_settlement(kind="exercise", contracts=3)
    assert ex.total == D("6.00")
    assert hk_option_settlement(kind="expiry", contracts=3).total == D("0.00")
    with pytest.raises(ValueError):
        hk_option_settlement(kind="assign", contracts=1)  # type: ignore[arg-type]


def test_us_stock_buy_and_sell() -> None:
    buy = us_stock_fee(side="buy", price=10, shares=100)
    assert buy.currency == "USD"
    assert buy.items == {
        "commission": D("0.99"),
        "platform": D("1.00"),
        "settlement": D("0.30"),
        "sec_fee": D("0.00"),
    }
    assert buy.total == D("2.29")
    sell = us_stock_fee(side="sell", price=10, shares=100)
    assert sell.items["sec_fee"] == D("0.02")  # max(1000*0.00206%, 0.01)
    assert sell.total == D("2.31")


def test_us_stock_five_tenths_cap_and_min_priority() -> None:
    # price 0.5, 1,000,000 shares -> value 500,000; cap 0.5% = 2,500
    capped = us_stock_fee(side="buy", price=0.5, shares=1_000_000)
    assert capped.items["commission"] == D("2500.00")  # per-share 4900 capped
    assert capped.items["platform"] == D("2500.00")  # per-share 5000 capped
    assert capped.items["settlement"] == D("3000.00")
    sell = us_stock_fee(side="sell", price=0.5, shares=1_000_000)
    assert sell.items["sec_fee"] == D("10.30")
    # tiny trade: minimum wins (最低优先)
    tiny = us_stock_fee(side="buy", price=1, shares=10)  # value 10, cap 0.05
    assert tiny.items["commission"] == D("0.99")
    assert tiny.items["platform"] == D("1.00")


def test_us_stock_large_per_share_above_min() -> None:
    f = us_stock_fee(side="buy", price=10, shares=1000)  # value 10k, cap 50
    assert f.items["commission"] == D("4.90")  # 0.0049 * 1000
    assert f.items["platform"] == D("5.00")  # 0.005 * 1000
    assert f.items["settlement"] == D("3.00")


def test_us_option_normal_single_contract() -> None:
    f = us_option_fee(
        side="buy", premium=1.0, contracts=1, trade_date=date(2026, 12, 29)
    )
    assert f.currency == "USD"
    assert f.items == {
        "commission": D("1.99"),  # 0.65 -> min 1.99
        "platform": D("0.30"),
        "clearing": D("0.03"),  # 0.025 rounds half-up
        "settlement": D("0.18"),
        "orf": D("0.01"),  # 0.0122 -> 0.01
        "cat": D("0.00"),  # 0.0003 -> 0.00
    }
    assert f.total == D("2.51")


def test_us_option_low_premium_rate() -> None:
    # premium 0.05 <= 0.1 -> 0.15/contract; 10 contracts = 1.50 -> min 1.99
    f = us_option_fee(
        side="buy", premium=0.05, contracts=10, trade_date=date(2026, 12, 29)
    )
    assert f.items["commission"] == D("1.99")
    assert f.items["platform"] == D("3.00")
    assert f.items["clearing"] == D("0.25")
    assert f.items["settlement"] == D("1.80")
    assert f.items["orf"] == D("0.12")
    assert f.items["cat"] == D("0.00")
    assert f.total == D("7.16")


def test_us_option_volume_above_minimum_and_legs() -> None:
    f = us_option_fee(
        side="sell", premium=2.0, contracts=100, trade_date=date(2026, 12, 29)
    )
    assert f.items["commission"] == D("65.00")  # 0.65 * 100
    assert f.items["platform"] == D("30.00")
    assert f.items["clearing"] == D("2.50")
    assert f.items["settlement"] == D("18.00")
    assert f.items["orf"] == D("1.22")
    assert f.items["cat"] == D("0.03")
    assert f.total == D("116.75")

    two_legs = us_option_fee(
        side="buy",
        premium=2.0,
        contracts=10,
        legs=2,
        trade_date=date(2026, 12, 29),
    )
    assert two_legs.items["commission"] == D("13.00")  # 6.50 per leg
    assert two_legs.items["platform"] == D("6.00")
    assert two_legs.items["orf"] == D("0.24")
    assert two_legs.items["cat"] == D("0.01")


def test_us_option_orf_effective_date() -> None:
    with pytest.raises(ValueError):
        us_option_fee(side="buy", premium=1, contracts=1, trade_date=date(2026, 8, 31))
    before_ok = us_option_fee(
        side="buy", premium=1, contracts=100, trade_date=date(2026, 9, 1)
    )
    assert before_ok.items["orf"] == D("1.22")


def test_us_option_settlement_and_custom_exercise_fee() -> None:
    assert us_option_settlement(kind="expiry", contracts=5).total == D("0.00")
    assert us_option_settlement(kind="exercise", contracts=5).total == D("0.00")
    custom = FeeSchedule(us_option=UsOptionRates(exercise_fee_per_contract=D("2")))
    assert us_option_settlement(
        custom, kind="exercise", contracts=5, legs=2
    ).total == D("20.00")


def test_compute_fee_dispatch_and_schedule_override() -> None:
    assert compute_fee(
        market="HK", instrument="stock", side="buy", price=100, quantity=100
    ).total == D("29.28")
    assert compute_fee(
        market="US", instrument="stock", side="buy", price=10, quantity=100
    ).total == D("2.29")
    assert compute_fee(
        market="HK", instrument="option", side="buy", price=1.0, quantity=2
    ).total == D("24.00")
    assert compute_fee(
        market="US",
        instrument="option",
        side="buy",
        price=1.0,
        quantity=1,
        trade_date=date(2026, 12, 29),
    ).total == D("2.51")
    with pytest.raises(ValueError):
        compute_fee(market="JP", instrument="stock", side="buy", price=1, quantity=1)  # type: ignore[arg-type]

    custom = FeeSchedule(
        hk_stock=HkStockRates(commission_rate=D("0.001"), platform_fee=D("20"))
    )
    f = hk_stock_fee(custom, side="buy", price=1000, shares=1000)
    assert f.items["commission"] == D("1000.00")
    assert f.items["platform"] == D("20.00")
    assert DEFAULT_FEE_SCHEDULE.hk_stock.commission_rate == D("0.0003")


def test_invalid_side_rejected() -> None:
    with pytest.raises(ValueError):
        hk_stock_fee(side="long", price=1, shares=1)  # type: ignore[arg-type]
