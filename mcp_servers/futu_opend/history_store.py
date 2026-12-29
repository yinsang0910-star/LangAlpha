"""Local on-disk cache for Futu history K-line bars.

One JSONL file per (code, ktype, autype) holds every bar fetched so far,
deduplicated on (code, ktype, time_key). A sibling ``.coverage.json`` records
the date ranges already requested, so a re-run only asks OpenD for the gaps
and a symbol already on disk never costs another weekly quota slot.

Only completed past ranges with data become coverage: today, future dates and
empty answers are never marked covered and are requested again next time.

Directory: ``FUTU_HISTORY_DIR`` (default ``./data/futu_history``), evicted
oldest-first once total bytes exceed ``FUTU_HISTORY_MAX_BYTES`` (default 256 MiB).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import date, timedelta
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


def _load_cache(
    bars_path: Path, coverage_path: Path
) -> tuple[list[dict[str, Any]], list[list[str]]]:
    """Read bars and coverage; a damaged file is treated as absent so it rebuilds."""
    cached: list[dict[str, Any]] = []
    bars_damaged = False
    if bars_path.exists():
        try:
            cached = _read_jsonl(bars_path)
        except (OSError, ValueError):
            cached, bars_damaged = [], True
    covered: list[list[str]] = []
    if coverage_path.exists():
        try:
            loaded = json.loads(coverage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = None
        if isinstance(loaded, list):
            covered = loaded
    if bars_damaged:
        # forget coverage so the damaged series is fetched and rewritten
        return [], []
    return cached, covered


def _merge(ranges: list[list[str]]) -> list[list[str]]:
    merged: list[list[str]] = []
    valid = [
        list(r)
        for r in ranges
        if isinstance(r, (list, tuple))
        and len(r) == 2
        and all(isinstance(x, str) for x in r)
    ]
    for start, end in sorted(valid):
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
        try:
            c_start, c_end = _day(cov_start), _day(cov_end)
        except FutuAdapterError:
            continue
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


def _evict(base: Path, keep_stem: str, max_bytes: int) -> None:
    if max_bytes <= 0:
        return
    groups: dict[str, list[Path]] = {}
    for path in base.iterdir():
        if not path.is_file():
            continue
        if path.name.endswith(".jsonl"):
            stem = path.name[: -len(".jsonl")]
        elif path.name.endswith(".coverage.json"):
            stem = path.name[: -len(".coverage.json")]
        else:
            continue
        groups.setdefault(stem, []).append(path)
    total = sum(p.stat().st_size for files in groups.values() for p in files)
    for stem in sorted(groups, key=lambda s: max(p.stat().st_mtime for p in groups[s])):
        if total <= max_bytes:
            break
        if stem == keep_stem:
            continue
        for path in groups[stem]:
            total -= path.stat().st_size
            path.unlink(missing_ok=True)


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
    code = str(code).strip().upper()
    ktype = str(ktype).strip().upper()
    autype = str(autype).strip().lower()
    base = _root(root)
    stem = _stem(code, ktype, autype)
    bars_path = _path_in(base, f"{stem}.jsonl")
    coverage_path = _path_in(base, f"{stem}.coverage.json")

    cached, covered = _load_cache(bars_path, coverage_path)
    gaps = _gaps(start, end, covered)
    if gaps:
        api = client or FutuOpenD(OpenDConfig.from_env())
        fetched: list[dict[str, Any]] = []
        new_ranges: list[list[str]] = []
        yesterday = date.today() - timedelta(days=1)
        for gap_start, gap_end in gaps:
            rows = api.history_kline(
                code, gap_start, gap_end, ktype=ktype, autype=autype
            )
            fetched.extend(rows)
            covered_end = min(_day(gap_end), yesterday)
            if rows and covered_end >= _day(gap_start):
                new_ranges.append([gap_start, covered_end.isoformat()])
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
        try:
            _write_atomic(
                bars_path,
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cached),
            )
            _write_atomic(
                coverage_path,
                json.dumps(_merge(covered + new_ranges)),
            )
        except OSError as exc:
            raise FutuAdapterError(
                "source_error", f"cannot write history cache: {exc}"
            ) from exc
        _evict(base, stem, _max_bytes())
    return [row for row in cached if start <= str(row.get("time_key", ""))[:10] <= end]


def quota_status(
    *, client: FutuOpenD | None = None, detail: bool = False
) -> dict[str, Any]:
    """Current history-K-line quota: used, remain and (optional) detail rows."""
    api = client or FutuOpenD(OpenDConfig.from_env())
    return api.history_kl_quota(detail=detail)
