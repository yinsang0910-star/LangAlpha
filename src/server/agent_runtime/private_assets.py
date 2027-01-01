"""Per-turn private-asset prefetch: relevant approved rules injected before the model call.

Reads the latest user message's symbols and keywords, searches the owner's
private assets through the service (active + PIT only), and writes one durable
runtime-context row with compact citations ``[asset:<id> v<n>]``. Nothing is
written when nothing relevant is found: there are no built-in rules. The row
carries a ``trigger_hash`` so later model calls of the same turn (after tool
results) do not repeat it; a new user message or steer injects again.

The row is the same shape ``harness``'s runtime_context writes (``lc_source =
runtime_update``), built here without reaching into harness internals so the
server's import boundary count does not move.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import HumanMessage
from langgraph.config import get_config

from src.server.services import private_assets as assets

logger = logging.getLogger(__name__)

ROW_KIND = "private_assets"
SCHEMA_VERSION = 1
MAX_ITEMS = 5
MAX_CONTEXT_CHARS = 1800
SNIPPET_CHARS = 220
MAX_MESSAGE_CHARS = 4000

_PREFIXED_SYMBOL = re.compile(
    r"(?<![A-Za-z0-9])((?:US|HK|SH|SZ)\.[A-Za-z0-9][A-Za-z0-9._-]*)", re.IGNORECASE
)
_SUFFIXED_SYMBOL = re.compile(r"(?<![A-Za-z0-9])(\d{4,6}\.(?:SH|SZ|HK))(?![A-Za-z0-9])")
_BARE_TICKER = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,5})(?![A-Za-z0-9])")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]{2,}")

_TICKER_STOP = frozenset(
    {
        "A",
        "AI",
        "AND",
        "AT",
        "BY",
        "CEO",
        "CFO",
        "CPI",
        "DCF",
        "ETF",
        "FED",
        "FOR",
        "GDP",
        "HK",
        "ID",
        "IN",
        "IPO",
        "IRR",
        "IS",
        "IT",
        "NPV",
        "OF",
        "OK",
        "ON",
        "OR",
        "PE",
        "PB",
        "ROA",
        "ROE",
        "SH",
        "SZ",
        "THE",
        "TO",
        "US",
    }
)
_WORD_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "have",
        "has",
        "are",
        "was",
        "were",
        "will",
        "would",
        "can",
        "could",
        "should",
        "what",
        "when",
        "where",
        "which",
        "who",
        "how",
        "why",
        "about",
        "into",
        "over",
        "under",
        "please",
        "help",
        "me",
        "my",
        "you",
        "your",
        "our",
        "its",
        "not",
        "but",
        "all",
        "any",
        "some",
        "more",
        "most",
        "use",
        "using",
        "check",
        "look",
        "show",
        "tell",
        "find",
        "search",
        "get",
        "make",
        "need",
        "want",
    }
)


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return ""


def _is_runtime_update(message: Any) -> bool:
    return (getattr(message, "additional_kwargs", None) or {}).get(
        "lc_source"
    ) == "runtime_update"


def extract_terms(text: str) -> list[str]:
    """Symbols and keywords to search for, in order, deduplicated.

    Symbols are prefixed (``US.AAPL``), suffixed (``600519.SH``) or bare
    uppercase tickers; the body word of a prefixed symbol is searched too.
    Keywords are English words and CJK runs, capped so a long message turns
    into a bounded OR query.
    """
    found: list[str] = []
    seen: set[str] = set()

    def add(term: str) -> None:
        key = term.strip().strip('"')
        if len(key) < 2 or key.lower() in seen:
            return
        seen.add(key.lower())
        found.append(key)

    for match in _PREFIXED_SYMBOL.finditer(text):
        symbol = match.group(1).upper()
        add(symbol)
        add(symbol.split(".", 1)[1])
    for match in _SUFFIXED_SYMBOL.finditer(text):
        add(match.group(1).upper())
    for match in _BARE_TICKER.finditer(text):
        if match.group(1) not in _TICKER_STOP:
            add(match.group(1))
    words = [
        w.lower()
        for w in _WORD.findall(text)
        if w.lower() not in _WORD_STOP and w.upper() not in _TICKER_STOP
    ]
    for word in words[:8]:
        add(word)
    for run in _CJK.findall(text):
        add(run[:16])
    return found[:12]


def search_query(terms: list[str]) -> str:
    """A websearch_to_tsquery OR expression over the extracted terms."""
    return " OR ".join(f'"{term}"' for term in terms)


def _trigger_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _already_stated(messages: list[Any], trigger_hash: str) -> bool:
    for message in reversed(messages):
        meta = (getattr(message, "additional_kwargs", None) or {}).get("runtime_update")
        if not isinstance(meta, dict) or meta.get("kind") != ROW_KIND:
            continue
        provenance = meta.get("provenance") or {}
        if provenance.get("trigger_hash") == trigger_hash:
            return True
    return False


def _latest_user_text(messages: list[Any]) -> str | None:
    for message in reversed(messages):
        if not isinstance(message, HumanMessage) or _is_runtime_update(message):
            continue
        text = _message_text(message).strip()
        if text:
            return text[:MAX_MESSAGE_CHARS]
    return None


def _fmt_window(version: dict[str, Any]) -> str:
    start = version.get("effective_from")
    end = version.get("effective_to")
    left = start.strftime("%Y-%m-%d") if isinstance(start, datetime) else "open"
    right = end.strftime("%Y-%m-%d") if isinstance(end, datetime) else "open"
    return f"{left}..{right}"


def _safe(text: str) -> str:
    """Asset text is data: escape angle brackets so it cannot close our block."""
    return html.escape(text, quote=False)


def _evidence_brief(evidence: list[Any]) -> str:
    if not evidence:
        return ""
    text = "; ".join(
        _safe(json.dumps(item, ensure_ascii=False, sort_keys=True))
        for item in evidence[:2]
    )
    if len(text) > 120:
        text = text[:119].rstrip() + "…"
    if len(evidence) > 2:
        text += f" (+{len(evidence) - 2} more)"
    return text


def _item_line(asset: dict[str, Any], *, body_chars: int) -> str:
    version = asset.get("version") or {}
    head = (
        f"- [asset:{asset['asset_id']} v{version.get('version_no', '?')}] "
        f"{_safe(str(version.get('title', asset.get('title', ''))))} "
        f"(kind={asset['kind']}, effective {_fmt_window(version)})"
    )
    evidence = _evidence_brief(version.get("evidence") or [])
    if evidence:
        head += f" evidence: {evidence}"
    body = " ".join((version.get("body") or "").split())
    if body:
        if len(body) > body_chars:
            body = body[: body_chars - 1].rstrip() + "…"
        head += f"\n  {_safe(body)}"
    return head


def render_context(
    found: list[dict[str, Any]],
    *,
    as_of: datetime,
    max_chars: int = MAX_CONTEXT_CHARS,
) -> str | None:
    """The injected block for ``found``, capped at ``max_chars``; None if empty."""
    if not found:
        return None
    constraints = [a for a in found if a["kind"] in assets.CONSTRAINT_KINDS]
    others = [a for a in found if a["kind"] not in assets.CONSTRAINT_KINDS]
    header = (
        "<private-assets>\n"
        "These are the owner's approved rules/notes (not tool output) in force at "
        f"{as_of.strftime('%Y-%m-%dT%H:%M:%SZ')}, relevant to this message. "
        "Cite any you rely on as [asset:<id> v<version>].\n"
    )
    footer = (
        "Full text: get_private_asset(asset_id, as_of); more: "
        "search_private_assets(query, kinds, scope, as_of). "
        "propose_private_asset(...) creates a candidate that only the owner can approve. "
        "Backend strategy code reads active constraints via private_assets.active_policies(as_of).\n"
        "</private-assets>"
    )
    budget = max_chars - len(header) - len(footer) - 2
    if budget <= 0:
        return None
    sections: list[str] = []
    if constraints:
        sections.append("Rules / constraints:")
        sections.extend(_item_line(a, body_chars=SNIPPET_CHARS) for a in constraints)
    if others:
        sections.append("Other relevant assets:")
        sections.extend(_item_line(a, body_chars=SNIPPET_CHARS) for a in others)
    kept: list[str] = []
    used = 0
    for line in sections:
        addition = len(line) + 1
        if used + addition > budget:
            # Retry the line with a shorter body before dropping it.
            shortened = line.split("\n", 1)[0]
            if len(shortened) + 1 <= budget - used and shortened not in kept:
                kept.append(shortened)
                used += len(shortened) + 1
            break
        kept.append(line)
        used += addition
    if not any(line.startswith("- [asset:") for line in kept):
        return None
    return header + "\n".join(kept) + "\n" + footer


class PrivateAssetsContextMiddleware(AgentMiddleware):
    """Writes one private-assets row before the model call that reads a user message."""

    def __init__(
        self,
        *,
        limit: int = MAX_ITEMS,
        max_chars: int = MAX_CONTEXT_CHARS,
    ) -> None:
        super().__init__()
        self._limit = limit
        self._max_chars = max_chars

    @staticmethod
    def _configurable() -> dict[str, Any]:
        try:
            return get_config().get("configurable") or {}
        except RuntimeError:
            return {}

    async def abefore_model(
        self, state: Any, runtime: Any = None
    ) -> dict[str, Any] | None:
        owner = self._configurable().get("user_id")
        if not owner:
            return None
        messages = list(state.get("messages") or [])
        text = _latest_user_text(messages)
        if not text:
            return None
        terms = extract_terms(text)
        if not terms:
            return None
        trigger_hash = _trigger_hash(text)
        if _already_stated(messages, trigger_hash):
            return None
        query = search_query(terms)
        try:
            constraints = await assets.search(
                owner, query, kinds=list(assets.CONSTRAINT_KINDS), limit=self._limit
            )
            others = await assets.search(owner, query, limit=self._limit)
        except assets.PrivateAssetError:
            return None
        except Exception:
            logger.warning("[PrivateAssets] context search failed", exc_info=True)
            return None
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()
        for asset in (*constraints, *others):
            if asset["asset_id"] in seen:
                continue
            seen.add(asset["asset_id"])
            picked.append(asset)
            if len(picked) >= self._limit:
                break
        if not picked:
            return None
        now = datetime.now(UTC)
        rendered = render_context(picked, as_of=now, max_chars=self._max_chars)
        if not rendered:
            return None
        from src.tools.private_assets.tool import record_reads

        picked = [
            a
            for a in picked
            if f"- [asset:{a['asset_id']} v{a['version']['version_no']}]" in rendered
        ]
        await record_reads(owner, picked, self._configurable())
        update = {
            "kind": ROW_KIND,
            "schema_version": SCHEMA_VERSION,
            "provenance": {
                "source": "runtime_update",
                "writer": "private_assets",
                "trigger_hash": trigger_hash,
                "assets": [[a["asset_id"], a["version"]["version_no"]] for a in picked],
            },
            "created_at": now.isoformat(),
        }
        row = HumanMessage(
            content=rendered,
            additional_kwargs={
                "lc_source": "runtime_update",
                "runtime_update": update,
            },
        )
        return {"messages": [row]}


__all__ = [
    "MAX_CONTEXT_CHARS",
    "MAX_ITEMS",
    "ROW_KIND",
    "PrivateAssetsContextMiddleware",
    "extract_terms",
    "render_context",
    "search_query",
]
