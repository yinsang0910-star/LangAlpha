"""Evaluate the owner's constraint assets (``policy``/``constraint``) for an action.

Design semantics
----------------
All authorization constraints live only in the owner's private assets; this
module pre-seeds nothing and creates no assets. A common setup (the "授权甲"
pattern) is one global low-priority ``require_approval`` fallback asset plus
higher-priority scoped ``allow`` assets (for example stop-loss, take-profit or
rebalancing actions the owner lets run without asking). Deleting the fallback
asset removes default per-ticket confirmation: the owner arranges the assets,
the code only evaluates them.

Rules
-----
- Loads every active, approved, in-force (``as_of``) asset of kind ``policy``
  or ``constraint`` for ``owner_id`` by paging through the private-assets
  service, so the 201st rule is read too.
- An asset's ``scope`` (keys such as ``subject``, ``account``, ``trd_env``,
  ``market``, ``symbol``, ``tool``, ``action``; any other key is read from the
  facts too) must be contained in the evaluation facts: strings compare
  case-insensitively, a scope list is an allowed set, a scope object is a
  recursive subset. A missing fact never matches a scoped key; an empty scope
  matches everything.
- The asset's ``structured`` payload is validated as :class:`PolicySpec`; the
  ``when`` condition is evaluated against the facts (``context`` plus the
  ``action`` argument as fact ``action``). Missing indicators make a leaf
  false; ``all`` of none is true, ``any`` of none is false.
- Among matched rules the highest ``priority`` decides; at the same priority
  ``deny`` > ``require_approval`` > ``allow``. ``notify`` rules are recorded
  in ``matched``/``reasons`` but never change the verdict. No match means
  ``allow``.
- Read failures raise PolicyEvaluationError. Malformed rules are logged and skipped.

``input_digest`` is the SHA-256 of the canonical JSON form of ``context``
(sorted keys, datetimes as ISO strings), stable across equal inputs.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any

from pydantic import ValidationError

from src.server.models.policy import (
    Condition,
    Verdict,
    MatchedPolicy,
    PolicyEvaluation,
    PolicySpec,
)
from src.server.services import private_assets as assets

POLICY_KINDS = ("policy", "constraint")
PAGE_SIZE = 200
_EFFECT_RANK: dict[str, int] = {
    "deny": 3,
    "require_approval": 2,
    "allow": 1,
    "notify": 0,
}
_MISSING = object()


class PolicyEvaluationError(RuntimeError):
    """Policy assets could not be read or validated; the caller must not allow."""


def _scalar_eq(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if left is None or right is None:
        return left is None and right is None
    return False


def _scope_value_matches(have: Any, want: Any) -> bool:
    if isinstance(want, list):
        haves = have if isinstance(have, list) else [have]
        return any(_scope_value_matches(h, w) for h in haves for w in want)
    if isinstance(want, dict):
        return isinstance(have, dict) and all(
            key in have and _scope_value_matches(have[key], value)
            for key, value in want.items()
        )
    if isinstance(have, list):
        return any(_scope_value_matches(h, want) for h in have)
    return _scalar_eq(have, want)


def scope_matches(scope: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> bool:
    """Whether every key of ``scope`` is satisfied by ``facts`` (empty matches all)."""
    if not scope:
        return True
    for key, want in scope.items():
        if key not in facts:
            return False
        if not _scope_value_matches(facts[key], want):
            return False
    return True


def _lookup(indicator: str, facts: Mapping[str, Any]) -> Any:
    if indicator in facts:
        return facts[indicator]
    current: Any = facts
    for part in indicator.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return _MISSING
    return current


def _compare(have: Any, op: str, expected: Any) -> bool:
    if op == "==":
        return _scalar_eq(have, expected)
    if op == "!=":
        return not _scalar_eq(have, expected)
    if isinstance(have, bool) or not isinstance(have, (int, float)):
        return False
    if isinstance(expected, bool) or not isinstance(expected, (int, float)):
        return False
    left, right = float(have), float(expected)
    if op == "<=":
        return left <= right
    if op == "<":
        return left < right
    if op == ">=":
        return left >= right
    if op == ">":
        return left > right
    return False


def evaluate_condition(condition: Condition, facts: Mapping[str, Any]) -> bool:
    """Evaluate one parsed condition against the facts."""
    if condition.all is not None:
        return all(evaluate_condition(child, facts) for child in condition.all)
    if condition.any is not None:
        return any(evaluate_condition(child, facts) for child in condition.any)
    if condition.not_ is not None:
        return not evaluate_condition(condition.not_, facts)
    assert condition.indicator is not None and condition.op is not None
    have = _lookup(condition.indicator, facts)
    if have is _MISSING:
        return False
    return _compare(have, condition.op, condition.value)


def _normalize(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _normalize(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(
            (_normalize(item) for item in value),
            key=lambda v: json.dumps(v, sort_keys=True, default=str),
        )
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return _normalize(value.value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def input_digest(context: Mapping[str, Any] | None) -> str:
    """SHA-256 of the canonical JSON form of ``context`` (stable for equal inputs)."""
    canonical = json.dumps(
        _normalize(context or {}),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _load_policies(owner_id: str, as_of: datetime | None) -> list[dict[str, Any]]:
    """Read every active, in-force policy/constraint asset, paging past 200."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    while True:
        batch = await assets.list_assets(
            owner_id,
            kinds=list(POLICY_KINDS),
            as_of=as_of,
            limit=PAGE_SIZE,
            offset=offset,
        )
        for asset in batch:
            asset_id = str(asset.get("asset_id"))
            if asset_id in seen:
                continue
            seen.add(asset_id)
            rows.append(asset)
        if len(batch) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    return rows


def _parse_policy(asset: dict[str, Any]) -> PolicySpec:
    version = asset.get("version") or {}
    structured = version.get("structured") if isinstance(version, Mapping) else None
    try:
        return PolicySpec.model_validate(structured)
    except ValidationError as exc:
        raise PolicyEvaluationError(
            f"invalid policy asset {asset.get('asset_id')}: {type(exc).__name__}"
        ) from exc


async def record_asset_use(owner_id, asset, used_by, seen):
    version = asset.get("version") or {}
    key = (asset.get("asset_id"), version.get("version_no"))
    if not all(key) or key in seen:
        return
    seen.add(key)
    try:
        await assets.record_usage(owner_id, key[0], version_no=key[1], used_by=used_by)
    except Exception:
        logging.getLogger(__name__).warning(
            "Failed to record asset usage %s", key, exc_info=True
        )


async def evaluate(
    action: str,
    context: Mapping[str, Any] | None = None,
    as_of: datetime | None = None,
    owner_id: str | None = None,
    *,
    used_by: str | None = None,
    used_assets: set | None = None,
) -> PolicyEvaluation:
    """Evaluate the owner's active constraint assets for one action.

    Args:
        action: The action being evaluated (e.g. ``"order.place"``); also set
            as the ``action`` fact for scope/when evaluation.
        context: Facts about this action/account/instrument/tool, e.g.
            ``{"subject": "owner", "account": "A1", "trd_env": "REAL",
            "market": "us", "symbol": "US.AAPL", "tool": "place_order",
            "pnl_pct": -0.06}``.
        as_of: Point-in-time instant; defaults to now.
        owner_id: The asset owner whose policies are read.

    Returns:
        :class:`PolicyEvaluation` with ``verdict``, ``matched``, ``reasons``
        and ``input_digest``.

    Raises:
        PolicyEvaluationError: the policies could not be read.
    """
    if not owner_id:
        raise PolicyEvaluationError("owner_id is required")
    if not action or not isinstance(action, str):
        raise PolicyEvaluationError("action is required")
    when = as_of or datetime.now(UTC)
    try:
        rows = await _load_policies(owner_id, when)
    except PolicyEvaluationError:
        raise
    except Exception as exc:
        raise PolicyEvaluationError(f"policy read failed: {exc}") from exc

    facts: dict[str, Any] = dict(context or {})
    facts["action"] = action
    digest = input_digest(context)
    matched: list[MatchedPolicy] = []
    seen = used_assets if used_assets is not None else set()
    for asset in rows:
        scope = asset.get("scope") or {}
        if not isinstance(scope, Mapping):
            logging.getLogger(__name__).warning(
                "invalid scope on policy %s", asset.get("asset_id")
            )
            continue
        if not scope_matches(scope, facts):
            continue
        try:
            spec = _parse_policy(asset)
        except PolicyEvaluationError as exc:
            logging.getLogger(__name__).warning("%s", exc)
            continue
        await record_asset_use(owner_id, asset, used_by or f"policy:{action}", seen)
        if not evaluate_condition(spec.when, facts):
            continue
        version = asset.get("version") or {}
        reason = spec.reason or spec.name or str(asset.get("title") or "")
        matched.append(
            MatchedPolicy(
                asset_id=str(asset["asset_id"]),
                version=int(version.get("version_no") or 0),
                effect=spec.effect,
                priority=spec.priority,
                reason=reason,
            )
        )

    matched.sort(key=lambda m: (-m.priority, -_EFFECT_RANK[m.effect], m.asset_id))
    deciding = [m for m in matched if m.effect != "notify"]
    verdict: Verdict = "allow"
    if deciding:
        top_priority = deciding[0].priority
        same_priority = [m for m in deciding if m.priority == top_priority]
        verdict = max(same_priority, key=lambda m: _EFFECT_RANK[m.effect]).effect
    reasons = [f"{m.effect}: {m.reason}" if m.reason else m.effect for m in matched]
    return PolicyEvaluation(
        verdict=verdict,
        matched=matched,
        reasons=reasons,
        input_digest=digest,
    )


__all__ = [
    "PAGE_SIZE",
    "POLICY_KINDS",
    "PolicyEvaluationError",
    "evaluate",
    "evaluate_condition",
    "input_digest",
    "scope_matches",
]
