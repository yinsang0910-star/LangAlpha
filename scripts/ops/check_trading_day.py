#!/usr/bin/env python3
"""Exchange-calendar precheck for scheduled ops wrappers.

The autopilot wrappers run every few minutes inside their market's window.
On an exchange holiday that would be dozens of empty cycles. This asks
``market_protocol.calendars`` (the same calendar the data layer uses) whether
today is a trading day for the market, and optionally whether the regular
session is open right now.

Exit codes: 0 = open/trading day (or ``--force``), 1 = closed, 2 = usage or
calendar error. The wrappers keep a closed day's lightweight ledger sync and
skip only the selection cycle.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from market_protocol.calendars import get_calendar  # noqa: E402
from market_protocol.enums import MarketPhase  # noqa: E402

#: Market names the wrappers pass, mapped to their calendar ids.
MARKETS: dict[str, tuple[str, ...]] = {
    "hk": ("XHKG",),
    "us": ("XNYS",),
    "cn": ("XSHG",),
    "all": ("XHKG", "XNYS", "XSHG"),
}


@dataclass(frozen=True)
class Verdict:
    market: str
    calendar_id: str
    date: str
    trading_day: bool
    phase: str | None
    require_open: bool
    open: bool
    forced: bool
    reason: str


def parse_at(text: str | None) -> datetime:
    """The moment to judge (UTC when given naive), or now."""
    if not text:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def judge(
    market: str,
    *,
    at: datetime | None = None,
    day: date | None = None,
    require_open: bool = False,
    force: bool = False,
) -> list[Verdict]:
    """A verdict per calendar the market names."""
    if market not in MARKETS:
        raise ValueError(f"unknown market {market!r}; choose one of {', '.join(MARKETS)}")
    now = at or datetime.now(UTC)
    out: list[Verdict] = []
    for calendar_id in MARKETS[market]:
        cal = get_calendar(calendar_id)
        local_day = day or now.astimezone(cal.tz).date()
        trading = cal.is_trading_day(local_day)
        phase = cal.phase_at(now).value if require_open else None
        in_session = True if not require_open else cal.phase_at(now) == MarketPhase.REGULAR
        is_open = force or (trading and in_session)
        if force:
            reason = "forced"
        elif not trading:
            reason = "holiday_or_weekend"
        elif not in_session:
            reason = "outside_regular_session"
        else:
            reason = "trading_day" if not require_open else "market_open"
        out.append(
            Verdict(
                market=market,
                calendar_id=calendar_id,
                date=local_day.isoformat(),
                trading_day=trading,
                phase=phase,
                require_open=require_open,
                open=is_open,
                forced=force,
                reason=reason,
            )
        )
    return out


def _exit_code(verdicts: list[Verdict]) -> int:
    if verdicts[0].forced:
        return 0
    return 0 if any(v.open for v in verdicts) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--market",
        choices=sorted(MARKETS),
        default="all",
        help="exchange market to check (default: all)",
    )
    parser.add_argument("--date", help="exchange-local date (YYYY-MM-DD); default: today there")
    parser.add_argument(
        "--at",
        help="ISO timestamp to judge and to read the session phase from (default: now)",
    )
    parser.add_argument(
        "--require-open",
        action="store_true",
        help="also require the regular session to be open at --at/now",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="always report open, for debugging a wrapper outside market hours",
    )
    parser.add_argument("--json", action="store_true", help="print JSON instead of one line")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        day = date.fromisoformat(args.date) if args.date else None
        at = parse_at(args.at) if args.at else None
        verdicts = judge(
            args.market,
            at=at,
            day=day,
            require_open=args.require_open,
            force=args.force,
        )
    except (ValueError, KeyError) as exc:
        print(f"check_trading_day: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([asdict(v) for v in verdicts], ensure_ascii=False))
    else:
        summaries = []
        for v in verdicts:
            phase = f" phase={v.phase}" if v.phase else ""
            summaries.append(
                f"{v.calendar_id} {v.date} {'OPEN' if v.open else 'CLOSED'} "
                f"({v.reason}{phase})"
            )
        print("; ".join(summaries))
    return _exit_code(verdicts)


if __name__ == "__main__":
    sys.exit(main())
