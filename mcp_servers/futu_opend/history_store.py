"""Local on-disk cache for Futu history K-line bars.

One atomic JSONL generation per code, interval, adjustment and exchange-local
retrieval date. Only returned closed sessions count as coverage. A current
adjustment cannot be relabelled as a historical observation.

Directory: ``FUTU_HISTORY_DIR`` (default ``./data/futu_history``), evicted
oldest-first once total bytes exceed ``FUTU_HISTORY_MAX_BYTES`` (default 256 MiB).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import UTC, date, datetime, timedelta
import math
from zoneinfo import ZoneInfo
from filelock import FileLock, Timeout
from market_protocol.calendars import get_calendar
from market_protocol.symbology import market_home
from pathlib import Path
from typing import Any

from mcp_servers.futu_opend.adapter import (
    FutuAdapterError,
    FutuOpenD,
    OpenDConfig,
)

_DEFAULT_DIR = "./data/futu_history"
_DEFAULT_MAX_BYTES = 256 * 1024 * 1024
_SAFE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _root(root: str | Path | None = None) -> Path:
    path = Path(root or os.environ.get("FUTU_HISTORY_DIR") or _DEFAULT_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def _max_bytes() -> int:
    raw = os.environ.get("FUTU_HISTORY_MAX_BYTES")
    try:
        return max(0, int(raw)) if raw else _DEFAULT_MAX_BYTES
    except ValueError:
        return _DEFAULT_MAX_BYTES


def _part(value: str, name: str) -> str:
    if not _SAFE_PART.match(value) or ".." in value:
        raise FutuAdapterError(
            "invalid_argument", f"{name} has unsafe characters: {value!r}"
        )
    return value


def _stem(code: str, ktype: str, autype: str) -> str:
    """Cache-key stem: normalized parts, allowlisted so it stays one filename."""
    return (
        f"{_part(str(code).strip().upper(), 'code')}_"
        f"{_part(str(ktype).strip().upper(), 'ktype')}_"
        f"{_part(str(autype).strip().lower(), 'autype')}"
    )


def _path_in(base: Path, name: str) -> Path:
    path = (base / name).resolve()
    if path.parent != base:
        raise FutuAdapterError("invalid_argument", f"cache path escapes root: {name!r}")
    return path


def _day(value: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise FutuAdapterError(
            "invalid_argument", f"date must be YYYY-MM-DD, not {value!r}"
        ) from exc


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _evict(base: Path, keep: Path, max_bytes: int) -> None:
    if max_bytes <= 0:
        return
    with FileLock(str(base / ".eviction.lock")):
        entries = [(p.stat(), p) for p in base.glob("*.jsonl")]
        total = sum(stat.st_size for stat, _ in entries)
        for stat, path in sorted(entries, key=lambda pair: pair[0].st_mtime):
            if total <= max_bytes:
                break
            if path == keep:
                continue
            with contextlib.suppress(Timeout):
                with FileLock(str(path) + ".lock", timeout=0):
                    path.unlink(missing_ok=True)
                    total -= stat.st_size


def _complete(row):
    return row.get("closed") is not False and all(
        isinstance(row.get(k), (float, int))
        and not isinstance(row[k], bool)
        and math.isfinite(row[k])
        and row[k] > 0
        for k in ("open", "close")
    )


def _missing_sessions(start, end, cached, calendar):
    first = last = None
    day = start
    while day <= end:
        if calendar.is_trading_day(day):
            if day.isoformat() not in cached:
                first = first or day
                last = day
            elif first:
                yield first.isoformat(), last.isoformat()
                first = None
        day += timedelta(days=1)
    if first:
        yield first.isoformat(), last.isoformat()


def load_bars(
    code: str,
    start: str,
    end: str,
    ktype: str = "K_DAY",
    autype: str = "QFQ",
    *,
    client: FutuOpenD | None = None,
    root: str | Path | None = None,
    as_of: datetime | None = None,
) -> list[dict[str, Any]]:
    """Bars for ``code`` in [start, end]: read disk first, fetch only the gaps."""
    if _day(start) > _day(end):
        raise FutuAdapterError("invalid_argument", "start must not be after end")
    code = str(code).strip().upper()
    ktype = str(ktype).strip().upper()
    autype = str(autype).strip().lower()
    base = _root(root)
    stem = _stem(code, ktype, autype)
    now = datetime.now(UTC)
    if as_of is not None and as_of.utcoffset() is None:
        raise FutuAdapterError("invalid_argument", "as_of must include timezone")
    at = min(as_of or now, now)
    prefix, _, suffix = code.partition(".")
    home = market_home((prefix if prefix in ("US", "HK") else suffix).lower())
    if not home or ktype != "K_DAY":
        # Intraday series cannot establish a complete session from a single row.
        api = client or FutuOpenD(OpenDConfig.from_env())
        return api.history_kline(code, start, end, ktype=ktype, autype=autype)
    calendar = get_calendar(home[0])
    zone = ZoneInfo(home[1])
    day = at.astimezone(zone).date()
    close = calendar.session_close_ms(day)
    last = (
        day
        if close is not None and close <= at.timestamp() * 1000
        else calendar.previous_session(day)
    )
    adjusted = autype in ("qfq", "hfq")
    version = day.isoformat() if adjusted else "raw"
    path = _path_in(base, f"{stem}_{version}.jsonl")
    with FileLock(str(path) + ".lock"):
        try:
            cached = {
                row["time_key"][:10]: row
                for row in _read_jsonl(path)
                if row["code"] == code
                and row["adjustment_version"] == version
                and _complete(row)
            }
        except (FileNotFoundError, KeyError, TypeError, ValueError):
            cached = {}
        gaps = list(
            _missing_sessions(_day(start), min(_day(end), last), cached, calendar)
        )
        if gaps and adjusted and day != now.astimezone(zone).date():
            raise FutuAdapterError(
                "source_error",
                f"no archived adjustment version for {code} at {version}",
            )
        if gaps:
            api = client or FutuOpenD(OpenDConfig.from_env())
            for first, final in gaps:
                rows = api.history_kline(code, first, final, ktype=ktype, autype=autype)
                for row in rows:
                    key = str(row.get("time_key", ""))[:10]
                    if (
                        row.get("code") != code
                        or not first <= key <= final
                        or not _complete(row)
                    ):
                        continue
                    if calendar.is_trading_day(_day(key)):
                        cached[key] = {
                            **row,
                            "ktype": ktype,
                            "autype": autype,
                            "adjustment_version": version,
                        }
            if adjusted and datetime.now(zone).date() != day:
                raise FutuAdapterError(
                    "source_error", "adjustment date changed during retrieval"
                )
            try:
                _write_atomic(
                    path,
                    "".join(
                        json.dumps(cached[k], ensure_ascii=False, allow_nan=False)
                        + "\n"
                        for k in sorted(cached)
                    ),
                )
            except (OSError, ValueError) as exc:
                raise FutuAdapterError(
                    "source_error", f"cannot write history cache: {exc}"
                ) from exc
            _evict(base, path, _max_bytes())
        return [
            cached[k]
            for k in sorted(cached)
            if start <= k <= min(end, last.isoformat())
        ]


def quota_status(
    *, client: FutuOpenD | None = None, detail: bool = False
) -> dict[str, Any]:
    """Current history-K-line quota: used, remain and (optional) detail rows."""
    api = client or FutuOpenD(OpenDConfig.from_env())
    return api.history_kl_quota(detail=detail)
