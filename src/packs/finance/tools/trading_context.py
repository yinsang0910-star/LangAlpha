"""Owner-scoped ledger and trial data for a research turn."""

import json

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
async def get_trading_context(config: RunnableConfig) -> str:
    """Read saved simulation balances, holdings, orders, reconciliation, rotation, trial results and active rules. Check snapshot times before treating positions as current."""
    cfg = config.get("configurable", {})
    owner = cfg.get("user_id")
    if not owner:
        return "缺少当前用户身份，无法读取交易上下文。"
    data = await trading_snapshot(owner)
    selected = await trading_rules(owner, cfg, _SCOPES)
    data["rules"] = [
        {
            "asset_id": a["asset_id"],
            "kind": a["kind"],
            "scope": a.get("scope"),
            **{k: a["version"].get(k) for k in ("version_no", "title", "structured")},
        }
        for a in selected
    ]

    def summary(value):
        if isinstance(value, dict):
            return {
                key: summary(item)
                for key, item in value.items()
                if key not in {"raw", "owner_id"}
            }
        if isinstance(value, list):
            return [summary(item) for item in value]
        return value

    return json.dumps(summary(data), default=str, ensure_ascii=False)
