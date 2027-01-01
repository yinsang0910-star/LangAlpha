"""Private-asset agent tools: search, read and propose the owner's rules.

Reads only ever return approved versions in force at ``as_of`` (the service
filters active + PIT). ``propose_private_asset`` writes a candidate only; an
agent can never approve or make a constraint effective.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import Field

from src.server.services import private_assets as assets

_MAX_EVIDENCE_CHARS = 240
_KINDS = (
    "principle, framework, parameter, strategy_version, hypothesis, review, "
    "note, constraint, policy"
)


async def record_reads(owner: str, items: list[dict], cfg: dict) -> None:
    from src.server.services.policy_evaluator import record_asset_use

    turn = cfg.get("run_id") or cfg.get("turn_id")
    used_by = f"turn:{turn}" if turn else f"thread:{cfg.get('thread_id') or 'agent'}"
    seen = cfg.get("__private_asset_reads", set())
    for item in items:
        await record_asset_use(owner, item, used_by, seen)


def _owner(config: RunnableConfig) -> str | None:
    return ((config or {}).get("configurable") or {}).get("user_id")


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.strip())
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _fmt_time(value: datetime | None) -> str:
    if value is None:
        return "open"
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _window(version: dict[str, Any]) -> str:
    return f"{_fmt_time(version.get('effective_from'))}..{_fmt_time(version.get('effective_to'))}"


def _citation(asset: dict[str, Any]) -> str:
    version = asset.get("version") or {}
    return f"[asset:{asset['asset_id']} v{version.get('version_no', '?')}]"


def _evidence(evidence: list[Any]) -> str:
    if not evidence:
        return ""
    parts = [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in evidence]
    text = "; ".join(parts)
    if len(text) > _MAX_EVIDENCE_CHARS:
        text = text[: _MAX_EVIDENCE_CHARS - 1].rstrip() + "…"
    if len(parts) > 2:
        text += f" (+{len(parts) - 2} more)"
    return text


def _snippet(body: str, limit: int) -> str:
    text = " ".join((body or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _summary(asset: dict[str, Any], *, body_chars: int = 240) -> str:
    version = asset.get("version") or {}
    lines = [
        (
            f"{_citation(asset)} {version.get('title', asset.get('title', ''))}"
            f" (kind={asset['kind']}, effective={_window(version)})"
        )
    ]
    evidence = _evidence(version.get("evidence") or [])
    if evidence:
        lines.append(f"  evidence: {evidence}")
    snippet = _snippet(version.get("body") or "", body_chars)
    if snippet:
        lines.append(f"  {snippet}")
    return "\n".join(lines)


def _unavailable(error: assets.PrivateAssetError) -> str:
    return f"Private assets: {error.message}"


@tool
async def search_private_assets(
    config: RunnableConfig,
    query: str,
    kinds: list[str] | None = None,
    scope: dict[str, Any] | None = None,
    as_of: str | None = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 5,
) -> str:
    """Search the owner's approved private assets that are in force at a point in time.

    Use before relying on the owner's rules, preferences or past lessons, and
    before proposing a new one. Only active, approved versions whose effective
    window covers as_of are searched; candidates, rejected and expired versions
    never appear.

    Args:
        query: Keywords or a ticker to match in title and body.
        kinds: Optional kind filter. Vocabulary: principle, framework, parameter,
            strategy_version, hypothesis, review, note, constraint, policy.
        scope: Optional scope subset, JSON object; the asset must contain it.
        as_of: ISO-8601 time for point-in-time reads (default now).
        limit: Maximum hits, 1-20 (default 5).

    Returns:
        One line per hit, each citing its source as [asset:<id> v<version>] with
        its kind, effective window, evidence and a body snippet.
    """
    owner = _owner(config)
    if not owner:
        return "Private assets unavailable: no user context."
    try:
        when = _parse_time(as_of)
    except ValueError:
        return (
            "Private assets: as_of must be an ISO-8601 time, e.g. 2026-06-01T00:00:00Z."
        )
    try:
        found = await assets.search(
            owner, query, kinds=kinds, scope=scope, as_of=when, limit=limit
        )
    except assets.PrivateAssetError as e:
        return _unavailable(e)
    if not found:
        return "No approved private asset in force matches."
    return "\n".join(f"- {_summary(asset)}" for asset in found)


@tool
async def get_private_asset(
    config: RunnableConfig,
    asset_id: str,
    as_of: str | None = None,
) -> str:
    """Read one approved private asset's full text, version and effective window.

    Returns the version in force at as_of (default now); a candidate or a
    version outside its window is not readable this way.

    Args:
        asset_id: The asset id from a [asset:<id> v<n>] citation.
        as_of: ISO-8601 time for point-in-time reads (default now).

    Returns:
        The cited asset: kind, version status, effective window, scope,
        content hash, evidence, structured fields and full body.
    """
    owner = _owner(config)
    if not owner:
        return "Private assets unavailable: no user context."
    try:
        when = _parse_time(as_of)
    except ValueError:
        return (
            "Private assets: as_of must be an ISO-8601 time, e.g. 2026-06-01T00:00:00Z."
        )
    try:
        asset = await assets.get_asset(owner, asset_id, as_of=when)
    except assets.PrivateAssetError as e:
        return _unavailable(e)
    await record_reads(owner, [asset], config["configurable"])
    version = asset["version"]
    lines = [
        f"{_citation(asset)} {version['title']}",
        f"kind: {asset['kind']} | status: {version['status']} | version: {version['version_no']}",
        f"effective: {_window(version)}",
        f"scope: {json.dumps(asset.get('scope') or {}, ensure_ascii=False, sort_keys=True)}",
        f"content_hash: {version['content_hash']}",
    ]
    evidence = _evidence(version.get("evidence") or [])
    if evidence:
        lines.append(f"evidence: {evidence}")
    structured = version.get("structured") or {}
    if structured:
        lines.append(
            f"structured: {json.dumps(structured, ensure_ascii=False, sort_keys=True)}"
        )
    lines.append(f"body:\n{version.get('body') or ''}")
    return "\n".join(lines)


@tool
async def propose_private_asset(
    config: RunnableConfig,
    kind: str,
    title: str,
    body: str = "",
    structured: dict[str, Any] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    scope: dict[str, Any] | None = None,
    change_reason: str | None = None,
) -> str:
    """Propose a new private asset as a candidate for the owner to approve.

    The candidate is NOT in force: only the owner's approval makes it active,
    and reads keep returning the current approved version until then.

    Args:
        kind: One of principle, framework, parameter, strategy_version,
            hypothesis, review, note, constraint, policy.
        title: Short name for the asset.
        body: The rule, note or lesson in full.
        structured: Optional structured fields (JSON object).
        evidence: Optional list of evidence objects (sources, refs, quotes).
        scope: Optional scope object (market, symbols, tags, ...).
        change_reason: Why the candidate is proposed.

    Returns:
        The candidate citation [asset:<id> v1] and a note that it awaits the
        owner's approval.
    """
    owner = _owner(config)
    if not owner:
        return "Private assets unavailable: no user context."
    try:
        asset = await assets.create_proposal(
            owner,
            created_by="agent",
            kind=kind,
            title=title,
            body=body,
            structured=structured,
            evidence=evidence,
            scope=scope,
            change_reason=change_reason,
        )
    except assets.PrivateAssetError as e:
        return _unavailable(e)
    version = asset["version"]
    return (
        f"Proposed candidate {_citation(asset)} {version['title']} "
        f"(kind={asset['kind']}, status={asset['status']}).\n"
        "Not in force: the owner must approve it before it affects any decision. "
        f"Proposal id: {asset['asset_id']}"
    )


__all__ = [
    "get_private_asset",
    "propose_private_asset",
    "search_private_assets",
]
