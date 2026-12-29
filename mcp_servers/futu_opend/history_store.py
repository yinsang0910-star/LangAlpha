"""Local on-disk cache for Futu history K-line bars.

One JSONL file per (code, ktype, autype) holds every bar fetched so far,
deduplicated on (code, ktype, time_key). A sibling ``.coverage.json`` records
the date ranges already requested, so a re-run only asks OpenD for the gaps
and a symbol already on disk never costs another weekly quota slot.

Directory: ``FUTU_HISTORY_DIR`` (default ``./data/futu_history``).
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from mcp_servers.futu_opend.adapter import (
    FutuAdapterError,
    FutuOpenD,
    OpenDConfig,
)

_DEFAULT_DIR = "./data/futu_history"


def _root(root: str | Path | None = None) -> Path:
    path = Path(root or os.environ.get("FUTU_HISTORY_DIR") or _DEFAULT_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stem(code: str, ktype: str, autype: str) -> str:
    return f"{code}_{ktype}_{autype}".replace("/", "_")


def _day(value: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise FutuAdapterError(
            "invalid_argument", f"date must be YYYY-MM-DD, not {value!r}"
        ) from exc


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _merge(ranges: list[list[str]]) -> list[list[str]]:
    merged: list[list[str]] = []
    for start, end in sorted((list(r) for r in ranges if len(r) == 2)):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _gaps(start: str, end: str, covered: list[list[str]]) -> list[tuple[str, str]]:
    """Uncovered sub-ranges of [start, end], inclusive."""
    gaps: list[tuple[str, str]] = []
    cursor = _day(start)
    last = _day(end)
    for cov_start, cov_end in _merge(covered):
        c_start, c_end = _day(cov_start), _day(cov_end)
        if c_end < cursor:
            continue
        if c_start > last:
            break
        if c_start > cursor:
            gaps.append((cursor.isoformat(), (c_start - timedelta(days=1)).isoformat()))
        cursor = max(cursor, c_end + timedelta(days=1))
        if cursor > last:
            break
    if cursor <= last:
        gaps.append((cursor.isoformat(), last.isoformat()))
    return gaps


def load_bars(
    code: str,
    start: str,
    end: str,
    ktype: str = "K_DAY",
    autype: str = "QFQ",
    *,
    client: FutuOpenD | None = None,
    root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Bars for ``code`` in [start, end]: read disk first, fetch only the gaps."""
    if _day(start) > _day(end):
        raise FutuAdapterError("invalid_argument", "start must not be after end")
    base = _root(root)
    stem = _stem(code, ktype, autype)
    bars_path = base / f"{stem}.jsonl"
    coverage_path = base / f"{stem}.coverage.json"

    cached = _read_jsonl(bars_path)
    covered = (
        json.loads(coverage_path.read_text(encoding="utf-8"))
        if coverage_path.exists()
        else []
    )
    gaps = _gaps(start, end, covered)
    if gaps:
        api = client or FutuOpenD(OpenDConfig.from_env())
        fetched: list[dict[str, Any]] = []
        for gap_start, gap_end in gaps:
            fetched.extend(
                api.history_kline(code, gap_start, gap_end, ktype=ktype, autype=autype)
            )
        by_key: dict[tuple[Any, str, Any], dict[str, Any]] = {
            (row.get("code"), ktype, row.get("time_key")): row for row in cached
        }
        for row in fetched:
            by_key[(row.get("code"), ktype, row.get("time_key"))] = {
                **row,
                "ktype": ktype,
                "autype": autype,
            }
        cached = sorted(by_key.values(), key=lambda row: str(row.get("time_key") or ""))
        _write_atomic(
            bars_path,
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cached),
        )
        _write_atomic(
            coverage_path,
            json.dumps(_merge(covered + [list(gap) for gap in gaps])),
        )
    return [row for row in cached if start <= str(row.get("time_key", ""))[:10] <= end]


def quota_status(
    *, client: FutuOpenD | None = None, detail: bool = False
) -> dict[str, Any]:
    """Current history-K-line quota: used, remain and (optional) detail rows."""
    api = client or FutuOpenD(OpenDConfig.from_env())
    return api.history_kl_quota(detail=detail)
