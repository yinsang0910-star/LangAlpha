"""Owner-scoped ledger and trial data for a research turn."""

import json
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from src.server.services.brokerages import trading_rules, trading_snapshot

_SCOPES = {
    "autopilot": "config",
    "risk": "limits",
    "ledger": "recon",
    "rotation": "config",
    "allocation": "config",
    "validation": "gates",
}


@tool
async def get_trading_context(
    config: RunnableConfig,
    section: Literal[
        "accounts",
        "recon_finding",
        "autopilot",
        "rotation",
        "strategy_trials",
        "paper_trials",
        "rules",
    ]
    | None = None,
) -> str:
    """Read a simulation overview or one detailed section. Check snapshot times before treating positions as current."""
    cfg = config.get("configurable", {})
    owner = cfg.get("user_id")
    if not owner:
        return "缺少当前用户身份，无法读取交易上下文。"
    cfg.setdefault("__private_asset_reads", set())
    data = await trading_snapshot(owner, section, cfg)
    if section in (None, "rules"):
        selected = await trading_rules(owner, cfg, _SCOPES)
        data["rules"] = [
            {
                "asset_id": a["asset_id"],
                "kind": a["kind"],
                "scope": a.get("scope"),
                **{
                    k: a["version"].get(k)
                    for k in (
                        ("version_no", "title", "structured")
                        if section
                        else ("version_no", "title")
                    )
                },
            }
            for a in selected
        ]

    def summary(value, depth=0):
        if isinstance(value, dict):
            return {
                key: summary(item, depth + 1)
                for key, item in value.items()
                if key not in {"raw", "owner_id"}
                and (
                    section
                    or depth < 3
                    or not isinstance(item, (list, dict))
                    or key in {"layers", "verdict", "summary"}
                )
            }
        if isinstance(value, list):
            if not section and len(value) > 10:
                return [
                    *(summary(item, depth + 1) for item in value[:10]),
                    {"omitted": len(value) - 10},
                ]
            return [summary(item, depth + 1) for item in value]
        if not section and isinstance(value, str) and len(value) > 240:
            return value[:240] + "…"
        return value

    return json.dumps(
        summary(data), default=str, ensure_ascii=False, separators=(",", ":")
    )
