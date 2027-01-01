"""The exchange-calendar precheck the Windows wrappers call before a cycle."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from scripts.ops import check_trading_day as check


@pytest.mark.parametrize("market", ["hk", "us", "cn"])
def test_new_year_day_is_closed(market):
    verdict = check.judge(market, day=date(2027, 1, 1))[0]
    assert verdict.trading_day is False and verdict.open is False
    assert verdict.reason == "holiday_or_weekend"
    assert check._exit_code([verdict]) == 1


@pytest.mark.parametrize("market", ["hk", "us", "cn"])
def test_a_normal_monday_is_a_trading_day(market):
    verdict = check.judge(market, day=date(2027, 1, 4))[0]
    assert verdict.trading_day is True and verdict.open is True
    assert check._exit_code([verdict]) == 0


def test_require_open_follows_the_regular_session_in_hong_kong():
    morning = datetime.fromisoformat("2027-01-04T10:00:00+08:00")
    lunch = datetime.fromisoformat("2027-01-04T12:30:00+08:00")
    afternoon = datetime.fromisoformat("2027-01-04T13:10:00+08:00")
    assert check.judge("hk", at=morning, require_open=True)[0].open is True
    assert check.judge("hk", at=lunch, require_open=True)[0].reason == "outside_regular_session"
    assert check.judge("hk", at=afternoon, require_open=True)[0].open is True


def test_require_open_handles_us_winter_and_summer_time():
    winter_open = datetime.fromisoformat("2027-01-04T22:30:00+08:00")
    winter_pre = datetime.fromisoformat("2027-01-04T21:25:00+08:00")
    summer_open = datetime.fromisoformat("2027-07-06T21:35:00+08:00")
    summer_pre = datetime.fromisoformat("2027-07-06T21:25:00+08:00")
    assert check.judge("us", at=winter_open, require_open=True)[0].phase == "regular"
    assert check.judge("us", at=winter_open, require_open=True)[0].open is True
    assert check.judge("us", at=winter_pre, require_open=True)[0].open is False
    assert check.judge("us", at=summer_open, require_open=True)[0].open is True
    assert check.judge("us", at=summer_pre, require_open=True)[0].open is False


def test_force_opens_a_holiday_for_debugging():
    verdict = check.judge("hk", day=date(2027, 1, 1), force=True)[0]
    assert verdict.open is True and verdict.forced is True
    assert verdict.reason == "forced"
    assert check._exit_code([verdict]) == 0


def test_main_exit_codes_and_json(capsys):
    assert check.main(["--market", "hk", "--date", "2027-01-01"]) == 1
    assert "CLOSED" in capsys.readouterr().out
    assert check.main(["--market", "hk", "--date", "2027-01-04"]) == 0
    assert "OPEN" in capsys.readouterr().out
    assert check.main(["--market", "hk", "--date", "2027-01-01", "--force"]) == 0
    assert check.main(["--market", "hk", "--date", "2027-01-01", "--json"]) == 1
    out = capsys.readouterr().out
    assert '"trading_day": false' in out
    with pytest.raises(SystemExit) as bad:
        check.main(["--market", "nope"])
    assert bad.value.code == 2


def test_all_market_is_open_when_any_calendar_is():
    verdicts = check.judge("all", day=date(2027, 1, 4))
    assert [v.calendar_id for v in verdicts] == ["XHKG", "XNYS", "XSHG"]
    assert check._exit_code(verdicts) == 0
