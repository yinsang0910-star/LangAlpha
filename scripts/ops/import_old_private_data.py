"""Import old Aodink private data (JSONL export) into LangAlpha private assets.

Source: the read-only export at ``D:\\Aodink-import`` (38 JSONL tables, see its
``manifest.json`` and ``README.md``). Target: ``private_asset`` /
``private_asset_version`` / ``private_asset_event`` (migrations 198/199),
written only through ``src.server.services.private_assets`` — propose, and
(with ``--as-candidate`` omitted) approve as the owner, so every imported row
keeps the full proposal -> approval audit trail.

Mapping (source table -> asset kind):

=================================  ===========  ==========================================
source table                       kind         notes
=================================  ===========  ==========================================
trading_principles                 principle    body = content; structured keeps enabled,
                                                source kind ("clause"), timestamps
strategy_parameters                parameter    one asset per strategy class; the ``value``
                                                JSON is parsed into structured.parameters;
                                                duplicate classes merge to the newest
                                                ``updated_at``
trading_rule_thresholds            parameter_threshold  rule/value/updated_at; threshold values are
                                                operating constraints a strategy must obey
strategy_allocations               note         historical allocation snapshots (not
                                                ``parameter``: that kind is a constraint);
                                                ``parameters`` JSON parsed; id includes
                                                strategy+version+market+day+account_key
research_parameter_versions        note         historical research parameter version:
                                                subject, parsed parameters/before/after,
                                                reason, basis
private_cases                      review       payload parsed; title = code/rule/observed;
                                                evidence carries work_id/operation_id
holding_rationale                  review       code/rule/side/session summary; value parsed;
                                                ``closed_holding_review`` rows are skipped
                                                (their payload is the same review already
                                                imported from ``private_cases``)
strategy_reviews                   review       observation.assessment as body; value parsed
execution_reports                  review       instruction/status summary; binding+value
execution_reviews                  review       verdict + one_line_reason; value parsed
research_judgments                 review       decision in title; reasons as body;
                                                controlled samples ("受控样本"/"不构成交易建议"
                                                text, same event_id, or citing/linked to a
                                                controlled judgment) are candidates, not active
review_judgment_learning           review       links to event review/candidate/asset;
                                                candidate when it references a controlled
                                                research judgment
seed_trials                        hypothesis   receipt JSON in structured (result/admission);
                                                title = code/rule/frozen
living_seeds                       hypothesis   thesis/framework/context/suggestion.text as
                                                body; structured keeps code, rule
                                                (backtest.rule), status (state); baseline_quote/
                                                last_quote are market cache and stripped at
                                                every depth. Rows without any body text are
                                                skipped (shells); draft/insufficient states are
                                                imported as candidates, pending/failed as active
=================================  ===========  ==========================================

Skipped on purpose (not owner private knowledge assets):
- works: metadata only (work_id / placeholder expression / state / saved_at), no body.
- trading_rule_threshold_events, trading_principle_operations, strategy_adoptions,
  living_seed_state: event/state logs; the current values live in the tables above.
- model_results: truncated model output snapshots (content cut at 2000 chars).
- equity_days, weekly_report_days, account_* , financial_actions, trading_loop_*,
  manual_trade_orders, order_blockades, terminal_watchlist*, market_watch_days,
  trading_rule_checks, trading_rule_evaluations, selection_framework (empty):
  account/order/equity snapshots and rule-evaluation logs, not private assets.
- No secrets or connection config are in the export; none are imported.

Idempotency: each asset's ``scope`` is
``{"source": "aodink", "source_table": <table>, "source_id": <natural id>}``.
A re-run looks up that scope containment and skips an already-approved asset
(or any existing asset under ``--as-candidate``); if a candidate was left
unapproved by an earlier ``--as-candidate`` run and the script now runs in
approve mode, that candidate is approved instead of duplicated.

Owner: assets belong to one user (``owner_id`` = ``users.user_id``).
``--owner-id`` is required; the owner must already exist in ``users``.

Usage:
    uv run python scripts/ops/import_old_private_data.py --owner-id <user_id> --dry-run
    uv run python scripts/ops/import_old_private_data.py --owner-id <user_id>
    uv run python scripts/ops/import_old_private_data.py --owner-id <user_id> --kinds review,hypothesis
    uv run python scripts/ops/import_old_private_data.py --owner-id <user_id> --src D:/Aodink-import --tables trading_principles --as-candidate
    uv run python scripts/ops/import_old_private_data.py --owner-id <user_id> --dsn postgresql://...

Approval: default approves substantive items as the owner (approved_by =
owner_id, created_by = owner). Items flagged as unverified by the mapping
(controlled-sample research judgments and the learnings that reference them,
draft/insufficient living seeds) stay candidates by default and are never
auto-approved on a re-run; ``--as-candidate`` leaves every asset as a
candidate for the owner to review. ``--dry-run`` connects, validates the
owner and counts what would happen, but writes nothing. One bad record is
logged and counted as ``failed`` without aborting the batch.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("import_old_private_data")

DEFAULT_SRC = "D:/Aodink-import"
MAX_TITLE = 500
MAX_BODY = 8000
_TRIM_DEPTH = 4
_TRIM_ITEMS = 20
_TRIM_STR = 1000
_NULLISH = (None, "None", "null")
#: Rough markers of synthetic/controlled samples (not market knowledge). The
#: relationship rules below catch linked rows that lack these words.
_CONTROLLED_MARKERS = ("受控样本", "非市场事实", "不构成交易建议", "受控")
#: Living-seed states that are unverified claims: import as candidates.
_SEED_CANDIDATE_STATES = ("draft", "insufficient")
#: Market-cache keys stripped from any nested JSON.
_QUOTE_KEYS = ("baseline_quote", "last_quote")

#: Source table order: defines processing order and the default set.
SOURCE_TABLES = (
    "trading_principles",
    "strategy_parameters",
    "trading_rule_thresholds",
    "strategy_allocations",
    "research_parameter_versions",
    "private_cases",
    "holding_rationale",
    "strategy_reviews",
    "execution_reports",
    "execution_reviews",
    "research_judgments",
    "review_judgment_learning",
    "seed_trials",
    "living_seeds",
)


@dataclass(frozen=True)
class Item:
    """One private-asset candidate derived from one export row (or group)."""

    source_table: str
    source_id: str
    kind: str
    title: str
    body: str
    structured: dict[str, Any]
    evidence: list[dict[str, Any]]
    #: True when the row is unverified/controlled: create as candidate, never auto-approve.
    candidate: bool = False


def _s(value: Any) -> str:
    """Scalar as text; SQL NULL sentinels ('None') become empty."""
    if value in _NULLISH:
        return ""
    return str(value).strip()


_MISSING = object()


def _json(value: Any, default: Any = _MISSING) -> Any:
    """Parse a JSON-text column; already-parsed values pass through."""
    fallback = {} if default is _MISSING else default
    if value in _NULLISH:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return value


def _one_line(text: Any, limit: int = 200) -> str:
    collapsed = " ".join(_s(text).split())
    return collapsed[:limit] or "(untitled)"


def _clip_body(text: Any, limit: int = MAX_BODY) -> str:
    s = _s(text)
    return s if len(s) <= limit else s[:limit] + "…"


def _trim(value: Any, depth: int = 0) -> Any:
    """Bound nested JSON so no large row (or cached quote) reaches the table."""
    if depth >= _TRIM_DEPTH:
        return _clip_body(json.dumps(value, ensure_ascii=False, default=str), _TRIM_STR)
    if isinstance(value, dict):
        items = list(value.items())[:_TRIM_ITEMS]
        return {str(k): _trim(v, depth + 1) for k, v in items}
    if isinstance(value, (list, tuple)):
        return [_trim(v, depth + 1) for v in value[:_TRIM_ITEMS]]
    if isinstance(value, str):
        return value if len(value) <= _TRIM_STR else value[:_TRIM_STR] + "…"
    return value


def _strip_keys(value: Any, keys: tuple[str, ...]) -> Any:
    """Recursively drop market-cache keys from nested JSON (e.g. resolution/review)."""
    if isinstance(value, dict):
        return {str(k): _strip_keys(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [_strip_keys(v, keys) for v in value]
    return value


def _is_controlled(text: str) -> bool:
    return any(marker in text for marker in _CONTROLLED_MARKERS)


def _evidence(table: str, source_id: Any, **extra: Any) -> list[dict[str, Any]]:
    entry: dict[str, Any] = {"source": "aodink", "table": table, "id": _s(source_id)}
    entry.update({k: _s(v) for k, v in extra.items() if _s(v)})
    return [entry]


def _item(
    table: str,
    source_id: Any,
    *,
    kind: str,
    title: str,
    body: str,
    structured: dict[str, Any],
    evidence: list[dict[str, Any]] | None = None,
    candidate: bool = False,
) -> Item:
    return Item(
        source_table=table,
        source_id=_s(source_id),
        kind=kind,
        title=_one_line(title, MAX_TITLE),
        body=_clip_body(body),
        structured=_trim(structured),
        evidence=evidence or _evidence(table, source_id),
        candidate=candidate,
    )


# -- per-table builders -----------------------------------------------------


def _principles(rows: list[dict], _src: Path) -> list[Item]:
    table = "trading_principles"
    out = []
    for r in rows:
        pid = _s(r.get("principle_id"))
        content = _s(r.get("content"))
        out.append(
            _item(
                table,
                pid,
                kind="principle",
                title=f"原则: {content}",
                body=content,
                structured={
                    "source": "aodink",
                    "principle_id": pid,
                    "enabled": bool(r.get("enabled")),
                    "kind": _s(r.get("kind")),
                    "created_at": _s(r.get("created_at")),
                    "updated_at": _s(r.get("updated_at")),
                },
            )
        )
    return out


def _strategy_parameters(rows: list[dict], _src: Path) -> list[Item]:
    table = "strategy_parameters"
    merged: dict[str, dict] = {}
    for r in rows:
        cls = _s(r.get("class"))
        if not cls:
            continue
        prev = merged.get(cls)
        if prev is None or _s(r.get("updated_at")) >= _s(prev.get("updated_at")):
            merged[cls] = r
    out = []
    for cls, r in merged.items():
        params = _json(r.get("value"), {})
        updated = _s(r.get("updated_at"))
        out.append(
            _item(
                table,
                cls,
                kind="parameter",
                title=f"策略参数: {cls}",
                body=f"旧 Aodink 策略 {cls} 的参数快照（updated_at {updated}）。",
                structured={
                    "source": "aodink",
                    "strategy": cls,
                    "parameters": params,
                    "updated_at": updated,
                },
                evidence=_evidence(table, cls, field="class"),
            )
        )
    return out


def _thresholds(rows: list[dict], _src: Path) -> list[Item]:
    table = "trading_rule_thresholds"
    out = []
    for r in rows:
        rule = _s(r.get("rule"))
        value = _s(r.get("value"))
        updated = _s(r.get("updated_at"))
        out.append(
            _item(
                table,
                rule,
                kind="parameter_threshold",
                title=f"交易规则阈值: {rule}",
                body=f"{rule} = {value}（旧 Aodink 阈值，更新于 {updated}）",
                structured={
                    "source": "aodink",
                    "rule": rule,
                    "value": value,
                    "updated_at": updated,
                },
            )
        )
    return out


def _allocations(rows: list[dict], _src: Path) -> list[Item]:
    table = "strategy_allocations"
    out = []
    for r in rows:
        strategy = _s(r.get("strategy"))
        version = _s(r.get("version"))
        market = _s(r.get("market"))
        session_day = _s(r.get("session_day"))
        account_key = _s(r.get("account_key"))
        sid = f"{strategy}:v{version}:{market}:{session_day}:{account_key}"
        out.append(
            _item(
                table,
                sid,
                kind="note",
                title=f"策略分配参数: {strategy} v{version} {market} {session_day}",
                body=(
                    f"策略 {strategy}（{market}/{_s(r.get('currency'))}）第 {version} 版资金分配参数，"
                    f"session {session_day}，deferred={r.get('deferred')}。"
                ),
                structured={
                    "source": "aodink",
                    "strategy": strategy,
                    "version": r.get("version"),
                    "market": market,
                    "currency": _s(r.get("currency")),
                    "session_day": session_day,
                    "account_key": account_key,
                    "created": r.get("created"),
                    "expires": r.get("expires"),
                    "deferred": r.get("deferred"),
                    "parameters": _json(r.get("parameters"), {}),
                },
            )
        )
    return out


def _research_params(rows: list[dict], _src: Path) -> list[Item]:
    table = "research_parameter_versions"
    out = []
    for r in rows:
        vid = _s(r.get("version_id"))
        subject_id = _s(r.get("subject_id"))
        subject_kind = _s(r.get("subject_kind"))
        body = "\n".join(x for x in (_s(r.get("reason")), _s(r.get("basis"))) if x)
        out.append(
            _item(
                table,
                vid,
                kind="note",
                title=f"研究参数版本: {subject_id} ({subject_kind})",
                body=body or f"研究参数版本 {vid}（{subject_kind}: {subject_id}）",
                structured={
                    "source": "aodink",
                    "version_id": vid,
                    "work_id": _s(r.get("work_id")),
                    "subject_kind": subject_kind,
                    "subject_id": subject_id,
                    "parameters": _json(r.get("parameters"), {}),
                    "parameters_sha256": _s(r.get("parameters_sha256")),
                    "before": _json(r.get("before"), None),
                    "after": _json(r.get("after"), None),
                    "parent_version_id": _s(r.get("parent_version_id")),
                    "reason": _s(r.get("reason")),
                    "basis": _s(r.get("basis")),
                    "created_at": _s(r.get("created_at")),
                },
                evidence=_evidence(table, vid, work_id=r.get("work_id")),
            )
        )
    return out


def _private_cases(rows: list[dict], _src: Path) -> list[Item]:
    table = "private_cases"
    out = []
    for r in rows:
        p = _json(r.get("payload"), {})
        if not isinstance(p, dict):
            p = {"value": p}
        sid = _s(r.get("id")) or _s(p.get("operation_id"))
        code = _s(p.get("code") or r.get("code"))
        rule = _s(p.get("rule") or r.get("rule"))
        observed = _s(r.get("observed"))
        exit_ = p.get("exit") if isinstance(p.get("exit"), dict) else {}
        entry = p.get("entry") if isinstance(p.get("entry"), dict) else {}
        body = "\n".join(
            [
                f"标的 {code}｜规则 {rule}｜观察 {observed}",
                f"入场 {_s(entry.get('at'))} @ {_s(entry.get('price'))} x {_s(entry.get('quantity'))}；"
                f"出场 {_s(exit_.get('at'))} @ {_s(exit_.get('average_price'))} x {_s(exit_.get('quantity'))}",
                f"估算净盈亏 {_s(p.get('estimated_net_pnl'))}；参数版本 {_s(p.get('parameter_version'))}",
                f"原因 {_s(p.get('reason'))}",
            ]
        )
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"私有案例: {code} {rule} {observed[:10]}",
                body=body,
                structured={
                    "id": sid,
                    "revision": r.get("revision"),
                    "observed": observed,
                    "code": code,
                    "rule": rule,
                    "payload": p,
                },
                evidence=_evidence(
                    table,
                    sid,
                    work_id=p.get("work_id"),
                    operation_id=p.get("operation_id"),
                ),
            )
        )
    return out


def _holding_rationale(rows: list[dict], _src: Path) -> list[Item]:
    table = "holding_rationale"
    out = []
    for r in rows:
        # Closed reviews duplicate the private_cases row (same payload, no top-level fields).
        if _s(r.get("kind")) == "closed_holding_review":
            continue
        v = _json(r.get("value"), {})
        if not isinstance(v, dict):
            v = {}
        sid = _s(r.get("record_id"))
        code = _s(v.get("code"))
        rule = _s(v.get("rule"))
        side = _s(v.get("side"))
        day = _s(v.get("session_day"))
        basis = v.get("basis") if isinstance(v.get("basis"), dict) else {}
        assessment = (
            v.get("assessment") if isinstance(v.get("assessment"), dict) else {}
        )
        body = "\n".join(
            [
                f"标的 {code}｜规则 {rule}｜方向 {side}｜session {day}",
                f"成交 {_s(v.get('filled_at'))} @ {_s(v.get('entry'))} x {_s(v.get('filled_quantity'))}；"
                f"止损 {_s(v.get('stop_price'))}；目标 {_s(v.get('target_price'))}",
                f"策略依据 {_s(basis.get('name'))}；评估 {_s(assessment.get('state'))} {_s(assessment.get('reason'))}",
            ]
        )
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"持仓理由: {code} {rule} {side} {day}",
                body=body,
                structured={
                    "record_id": sid,
                    "kind": _s(r.get("kind")),
                    "work_id": _s(r.get("work_id")),
                    "binding": _s(r.get("binding")),
                    "value": v,
                },
                evidence=_evidence(table, sid, work_id=r.get("work_id")),
            )
        )
    return out


def _strategy_reviews(rows: list[dict], _src: Path) -> list[Item]:
    table = "strategy_reviews"
    out = []
    for r in rows:
        v = _json(r.get("value"), {})
        if not isinstance(v, dict):
            v = {}
        sid = _s(r.get("review_id") or v.get("review_id"))
        kind_ = _s(v.get("kind"))
        created = _s(v.get("created_at"))
        obs = v.get("observation") if isinstance(v.get("observation"), dict) else {}
        assessment = _s(obs.get("assessment"))
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"策略复盘: {kind_} {created[:10]}",
                body=assessment
                or f"策略复盘 {sid}（{kind_}，状态 {_s(v.get('state'))}）",
                structured={
                    "review_id": sid,
                    "work_id": _s(r.get("work_id")),
                    "kind": kind_,
                    "state": _s(v.get("state")),
                    "created_at": created,
                    "value": v,
                },
                evidence=_evidence(table, sid, work_id=r.get("work_id")),
            )
        )
    return out


def _execution_reports(rows: list[dict], _src: Path) -> list[Item]:
    table = "execution_reports"
    out = []
    for r in rows:
        v = _json(r.get("value"), {})
        if not isinstance(v, dict):
            v = {}
        b = _json(r.get("binding"), {})
        if not isinstance(b, dict):
            b = {}
        sid = _s(r.get("report_id") or v.get("report_id"))
        code = _s(v.get("code") or b.get("code"))
        status = _s(v.get("status"))
        created = _s(v.get("created_at"))
        instruction = _s(v.get("instruction") or b.get("instruction"))
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"执行报告: {code} {status} {created[:10]}",
                body=f"指令：{instruction}\n状态：{status}\n创建：{created}\n标的：{code}",
                structured={
                    "report_id": sid,
                    "operation_id": _s(r.get("operation_id") or v.get("operation_id")),
                    "binding": b,
                    "value": v,
                },
                evidence=_evidence(
                    table,
                    sid,
                    operation_id=r.get("operation_id"),
                    code=code,
                ),
            )
        )
    return out


def _execution_reviews(rows: list[dict], _src: Path) -> list[Item]:
    table = "execution_reviews"
    out = []
    for r in rows:
        v = _json(r.get("value"), {})
        if not isinstance(v, dict):
            v = {}
        sid = _s(r.get("review_id") or v.get("review_id"))
        code = _s(v.get("code"))
        verdict = _s(v.get("verdict"))
        created = _s(v.get("created_at"))
        conditions = v.get("falsification_conditions")
        cond_text = (
            "；".join(_s(c) for c in conditions) if isinstance(conditions, list) else ""
        )
        body = "\n".join(
            x
            for x in (
                f"标的 {code}｜方向 {_s(v.get('direction'))}｜判定 {verdict}｜触发 {_s(v.get('trigger'))}",
                _s(v.get("one_line_reason")),
                f"证伪条件：{cond_text}" if cond_text else "",
            )
            if x
        )
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"执行复盘: {code} {verdict} {created[:10]}",
                body=body,
                structured={
                    "review_id": sid,
                    "report_id": _s(r.get("report_id") or v.get("report_id")),
                    "value": v,
                },
                evidence=_evidence(table, sid, report_id=r.get("report_id")),
            )
        )
    return out


def _citation_ids(raw: Any) -> set[str]:
    citations = _json(raw, [])
    if not isinstance(citations, list):
        return set()
    ids = set()
    for c in citations:
        cid = _s(c.get("id") if isinstance(c, dict) else c)
        if cid:
            ids.add(cid)
    return ids


def _controlled_judgment_ids(rows: list[dict]) -> set[str]:
    """Ids tied to a controlled sample: marker text, same event, or linked judgment."""
    by_id = {_s(r.get("judgment_id")): r for r in rows if _s(r.get("judgment_id"))}
    controlled = {
        sid
        for sid, r in by_id.items()
        if _is_controlled(json.dumps(r, ensure_ascii=False))
    }
    links: dict[str, set[str]] = {sid: set() for sid in by_id}
    events: dict[str, set[str]] = {}
    for sid, r in by_id.items():
        event = _s(r.get("event_id"))
        if event:
            events.setdefault(event, set()).add(sid)
        # A row citing/continuing a controlled judgment inherits control.
        for other in _citation_ids(r.get("citations")):
            if other in by_id:
                links[other].add(sid)
        prev = _s(r.get("previous_judgment_id"))
        if prev in by_id:
            links[prev].add(sid)
        # A controlled judgment passes control forward to the one superseding it.
        sup = _s(r.get("superseded_by"))
        if sup in by_id:
            links[sid].add(sup)
    for group in events.values():
        for sid in group:
            links[sid] |= group
    stack = list(controlled)
    while stack:
        for other in links.get(stack.pop(), ()):
            if other not in controlled:
                controlled.add(other)
                stack.append(other)
    return controlled


def _research_judgments(rows: list[dict], _src: Path) -> list[Item]:
    table = "research_judgments"
    controlled = _controlled_judgment_ids(rows)
    out = []
    for r in rows:
        sid = _s(r.get("judgment_id"))
        decision = _s(r.get("decision"))
        created = _s(r.get("created_at"))
        reasons = _s(r.get("reasons"))
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"研究判读: {decision} {created[:10]}",
                body=reasons or f"研究判读 {sid}（{decision}）",
                structured={str(k): v for k, v in r.items()},
                evidence=_evidence(table, sid, plan_id=r.get("plan_id")),
                candidate=sid in controlled,
            )
        )
    return out


def _reachable_controlled_ids(src: Path) -> set[str]:
    path = src / "research_judgments.jsonl"
    if not path.exists():
        return set()
    return _controlled_judgment_ids(_read_jsonl(path))


def _review_judgment_learning(rows: list[dict], src: Path) -> list[Item]:
    table = "review_judgment_learning"
    controlled = _reachable_controlled_ids(src)
    out = []
    for r in rows:
        sid = _s(r.get("judgment_id"))
        at = _s(r.get("at"))
        applicability = _json(r.get("applicability"), {})
        candidate = sid in controlled or _is_controlled(
            json.dumps(r, ensure_ascii=False)
        )
        out.append(
            _item(
                table,
                sid,
                kind="review",
                title=f"复盘判读学习: {sid[:8]} {at[:10]}",
                body=(
                    f"判读 {sid}；关联复盘 {_s(r.get('event_review_id'))}；"
                    f"候选 {_s(r.get('candidate_id'))}；原资产 {_s(r.get('asset_id'))}；"
                    f"适用 {json.dumps(applicability, ensure_ascii=False, default=str)}"
                ),
                structured={
                    **{str(k): v for k, v in r.items()},
                    "applicability": applicability,
                },
                evidence=_evidence(
                    table,
                    sid,
                    event_review_id=r.get("event_review_id"),
                    candidate_id=r.get("candidate_id"),
                ),
                candidate=candidate,
            )
        )
    return out


def _seed_trials(rows: list[dict], _src: Path) -> list[Item]:
    table = "seed_trials"
    out = []
    for r in rows:
        rec = _json(r.get("receipt"), {})
        if not isinstance(rec, dict):
            rec = {"value": rec}
        sid = _s(r.get("operation_id") or rec.get("operation_id"))
        code = _s(rec.get("code"))
        rule = _s(rec.get("rule"))
        frozen = _s(rec.get("frozen_at"))
        body = (
            f"标的 {code}，规则 {rule}，准入 {_s(rec.get('admission'))}，"
            f"冻结时净期望 {_s(rec.get('net_at_freeze'))}，持有 {_s(rec.get('hold_sessions'))} 个交易日，"
            f"排名 {_s(rec.get('rank'))}/{_s(rec.get('pool_size'))}，模型分 {_s(rec.get('model_score'))}，"
            f"冻结于 {frozen}。"
        )
        out.append(
            _item(
                table,
                sid,
                kind="hypothesis",
                title=f"种子试验: {code} {rule} {frozen[:10]}",
                body=body,
                structured={
                    "operation_id": sid,
                    "adoption_id": _s(r.get("adoption_id")),
                    "account_key": _s(r.get("account_key")),
                    "receipt": rec,
                },
                evidence=_evidence(
                    table,
                    sid,
                    adoption_id=r.get("adoption_id"),
                    seed_id=rec.get("seed_id"),
                ),
            )
        )
    return out


def _living_seeds(rows: list[dict], _src: Path) -> list[Item]:
    table = "living_seeds"
    out = []
    for r in rows:
        v = _json(r.get("value"), {})
        if not isinstance(v, dict):
            v = {}
        sid = _s(r.get("seed_id") or v.get("seed_id"))
        state = _s(r.get("state") or v.get("state"))
        code = _s(v.get("code"))
        direction = _s(v.get("direction"))
        thesis = _s(v.get("thesis"))
        framework = _s(v.get("framework"))
        backtest = v.get("backtest") if isinstance(v.get("backtest"), dict) else {}
        rule = backtest.get("rule")
        suggestion = (
            v.get("suggestion") if isinstance(v.get("suggestion"), dict) else {}
        )
        body = "\n\n".join(
            x
            for x in (
                thesis,
                framework,
                _s(v.get("context")),
                _s(suggestion.get("text")),
            )
            if x
        )
        if not body:
            # Shell seed (no thesis/framework/context/suggestion text): skip.
            continue
        structured = _strip_keys(
            {
                "seed_id": sid,
                "code": code,
                "rule": rule,
                "status": state,
                "direction": direction,
                "privilege": v.get("privilege"),
                "created_at": _s(v.get("created_at")),
                "due_at": _s(v.get("due_at")),
                "revision": v.get("revision"),
                "source": v.get("source"),
                "condition": v.get("condition"),
                "thesis": thesis,
                "framework": framework,
                "framework_refs": v.get("framework_refs"),
                "suggestion": v.get("suggestion"),
                "resolution": v.get("resolution"),
                "review": v.get("review"),
                "backtest": v.get("backtest"),
                "catalyst_model": v.get("catalyst_model"),
            },
            _QUOTE_KEYS,
        )
        out.append(
            _item(
                table,
                sid,
                kind="hypothesis",
                title=f"活性种子: {code} {direction} {framework or thesis}",
                body=body,
                structured=structured,
                evidence=_evidence(table, sid, code=code),
                candidate=state in _SEED_CANDIDATE_STATES,
            )
        )
    return out


LOADERS: dict[str, Callable[[list[dict], Path], list[Item]]] = {
    "trading_principles": _principles,
    "strategy_parameters": _strategy_parameters,
    "trading_rule_thresholds": _thresholds,
    "strategy_allocations": _allocations,
    "research_parameter_versions": _research_params,
    "private_cases": _private_cases,
    "holding_rationale": _holding_rationale,
    "strategy_reviews": _strategy_reviews,
    "execution_reports": _execution_reports,
    "execution_reviews": _execution_reviews,
    "research_judgments": _research_judgments,
    "review_judgment_learning": _review_judgment_learning,
    "seed_trials": _seed_trials,
    "living_seeds": _living_seeds,
}


# -- reading the export ------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("skip malformed JSON in %s:%d", path, lineno)
                continue
            if not isinstance(row, dict):
                logger.warning("skip non-object JSON in %s:%d", path, lineno)
                continue
            rows.append(row)
    return rows


def _iter_tables(src: Path, tables: Iterable[str] | None) -> Iterator[str]:
    chosen = tuple(tables) if tables else SOURCE_TABLES
    unknown = [t for t in chosen if t not in LOADERS]
    if unknown:
        raise ValueError(f"unknown source table(s): {', '.join(unknown)}")
    explicit = bool(tables)
    for table in chosen:
        path = src / f"{table}.jsonl"
        if not path.exists():
            if explicit:
                raise FileNotFoundError(path)
            logger.warning("skip %s: %s not found", table, path)
            continue
        yield table


def build_items(
    src: Path,
    *,
    tables: Iterable[str] | None = None,
    kinds: Iterable[str] | None = None,
) -> list[Item]:
    """Map every selected export table into private-asset items (no DB access)."""
    wanted_kinds = set(kinds) if kinds else None
    if wanted_kinds is not None:
        from src.server.services.private_assets import KINDS

        unknown = sorted(wanted_kinds - set(KINDS))
        if unknown:
            raise ValueError(
                f"unknown --kinds value(s): {', '.join(unknown)}; "
                f"valid kinds: {', '.join(KINDS)}"
            )
    items: list[Item] = []
    for table in _iter_tables(src, tables):
        rows = _read_jsonl(src / f"{table}.jsonl")
        items.extend(LOADERS[table](rows, src))
    if wanted_kinds is not None:
        items = [it for it in items if it.kind in wanted_kinds]
    return items


# -- applying through the service --------------------------------------------


def _scope(item: Item) -> dict[str, Any]:
    return {
        "source": "aodink",
        "source_table": item.source_table,
        "source_id": item.source_id,
    }


def _action(existing: dict | None, *, as_candidate: bool) -> str:
    """Whether an item creates an asset, approves a stranded candidate, or skips."""
    if existing is None:
        return "create"
    if as_candidate or existing["approved"]:
        return "skip"
    return "approve"


async def _existing_asset(owner_id: str, scope: dict[str, Any]) -> dict | None:
    from psycopg.rows import dict_row
    from psycopg.types.json import Json

    from src.server.database.pool import get_db_connection

    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT a.asset_id, a.status, EXISTS ("
            " SELECT 1 FROM private_asset_version v"
            " WHERE v.asset_id = a.asset_id AND v.approved_at IS NOT NULL"
            ") AS approved FROM private_asset a "
            "WHERE a.owner_id = %s AND a.scope @> %s::jsonb LIMIT 1",
            (owner_id, Json(scope)),
        )
        return await cur.fetchone()


async def _resolve_owner(owner_id: str) -> str:
    if not owner_id:
        raise SystemExit("--owner-id is required")
    from psycopg.rows import dict_row

    from src.server.database.pool import get_db_connection

    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT user_id FROM users WHERE user_id = %s", (owner_id,))
        row = await cur.fetchone()
    if row is None:
        raise SystemExit(f"owner_id {owner_id!r} is not in users")
    return str(row["user_id"])


async def import_items(
    owner_id: str,
    items: list[Item],
    *,
    as_candidate: bool = False,
    dry_run: bool = False,
) -> dict[str, dict[str, int]]:
    """Import items as ``owner_id``; returns per-kind counts of create/approve/skip."""
    from src.server.services import private_assets as service

    stats: dict[str, dict[str, int]] = {}
    for item in items:
        bucket = stats.setdefault(
            item.kind,
            {"create": 0, "candidate": 0, "approve": 0, "skip": 0, "failed": 0},
        )
        try:
            scope = _scope(item)
            existing = await _existing_asset(owner_id, scope)
            candidate = as_candidate or item.candidate
            action = _action(existing, as_candidate=candidate)
            if dry_run or action == "skip":
                bucket[action] += 1
                if action == "create" and candidate:
                    bucket["candidate"] += 1
                continue
            if action == "approve":
                await service.approve(
                    owner_id, existing["asset_id"], approved_by=owner_id
                )
                bucket["approve"] += 1
                continue
            created = await service.create_proposal(
                owner_id,
                created_by="owner",
                kind=item.kind,
                title=item.title,
                body=item.body,
                structured=item.structured,
                evidence=item.evidence,
                scope=scope,
                change_reason=f"imported from old Aodink export: {item.source_table}/{item.source_id}",
            )
            bucket["create"] += 1
            if candidate:
                bucket["candidate"] += 1
            else:
                await service.approve(
                    owner_id, created["asset_id"], approved_by=owner_id
                )
        except Exception:
            bucket["failed"] += 1
            logger.exception(
                "failed %s/%s (kind=%s); continuing",
                item.source_table,
                item.source_id,
                item.kind,
            )
    return stats


async def _run(args: argparse.Namespace) -> int:
    from src.server.database import pool as db_pool

    pool = db_pool.get_or_create_pool()
    await pool.open()
    try:
        return await _run_open(args)
    finally:
        await pool.close()


async def _run_open(args: argparse.Namespace) -> int:
    items = build_items(
        Path(args.src),
        tables=_split(args.tables),
        kinds=_split(args.kinds),
    )
    owner_id = await _resolve_owner(args.owner_id)
    stats = await import_items(
        owner_id,
        items,
        as_candidate=args.as_candidate,
        dry_run=args.dry_run,
    )
    verb = "would create" if args.dry_run else "created"
    verb_existing = "would approve" if args.dry_run else "approved existing candidate"
    for kind in sorted(stats):
        c = stats[kind]
        logger.info(
            "%-12s %s=%d (candidate=%d)  %s=%d  skipped=%d  failed=%d",
            kind,
            verb,
            c["create"],
            c["candidate"],
            verb_existing,
            c["approve"],
            c["skip"],
            c["failed"],
        )
    totals = {
        k: sum(c[k] for c in stats.values())
        for k in ("create", "candidate", "approve", "skip", "failed")
    }
    logger.info(
        "total: %s=%d (candidate=%d)  %s=%d  skipped=%d  failed=%d"
        "  (owner=%s, candidate=%s, dry_run=%s)",
        verb,
        totals["create"],
        totals["candidate"],
        verb_existing,
        totals["approve"],
        totals["skip"],
        totals["failed"],
        owner_id,
        args.as_candidate,
        args.dry_run,
    )
    return 1 if totals["failed"] else 0


def _split(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--src", default=DEFAULT_SRC, help="export directory (JSONL)")
    parser.add_argument(
        "--owner-id",
        required=True,
        help="owner user_id (required; must exist in users)",
    )
    parser.add_argument("--kinds", help="comma-separated asset kinds to import")
    parser.add_argument(
        "--tables", help="comma-separated source tables to import (default: all mapped)"
    )
    parser.add_argument(
        "--as-candidate",
        action="store_true",
        help="leave imported assets as candidates instead of approving as owner",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="count only; write nothing"
    )
    parser.add_argument("--dsn", help="Postgres URI; defaults to DB_* env")
    args = parser.parse_args(argv)
    point_app_pool_at(args.dsn or build_db_uri())
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
