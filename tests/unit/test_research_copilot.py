from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_windows_research_without_docker(monkeypatch):
    from src.server.services.setup_settings import step
    from src.server.handlers.chat.computer_acquire import acquire_session, research_only
    from src.server.database import workspace
    from harness.config import core

    monkeypatch.setattr(
        core,
        "kind_availability",
        AsyncMock(return_value={"docker": "daemon_unreachable"}),
    )
    monkeypatch.setattr(
        core, "research_mode", lambda p, error, env: p == "docker" and bool(error)
    )
    deployment = SimpleNamespace(sandbox=SimpleNamespace(provider="docker"))
    identity = AsyncMock(return_value={"computer_kind": "ssh"})
    monkeypatch.setattr(workspace, "get_workspace_identity", identity)
    assert not await research_only(deployment, "w", needs_startup=True)
    identity.return_value = {"computer_kind": "docker"}
    assert await research_only(deployment, "w", needs_startup=True)

    monkeypatch.setattr(
        step,
        "kind_availability",
        AsyncMock(
            return_value={
                "docker": "daemon_unreachable",
                "local": "not_offered",
                "daytona": "no_key",
                "e2b": "no_key",
            }
        ),
    )
    status = await step._sandbox_status({}, {"SANDBOX_PROVIDER": "none"})
    assert status["pure_research"] and not status["code_available"]
    config = SimpleNamespace(mcp=SimpleNamespace(servers=[]))
    config.to_core_config = lambda: config
    sessions = [
        s
        async for s in acquire_session(
            None,
            None,
            thread_id="t",
            run_id="r",
            workspace_id="w",
            runs_in="w",
            user_id="u",
            needs_startup=True,
            skills_signature=None,
            shared=False,
            research_config=config,
        )
    ]
    assert len(sessions) == 1 and sessions[0].sandbox is None


@pytest.mark.asyncio
async def test_context_owner_and_usage(monkeypatch):
    from src.packs.finance.tools.trading_context import get_trading_context
    from src.server.services import (
        autopilot,
        ledger,
        paper_trials,
        private_assets,
        rotation,
        strategy_trials,
    )

    assert set(
        get_trading_context.tool_call_schema.model_json_schema()["properties"]
    ) == {"section"}
    for service, names in [
        (autopilot, ("list_runs", "list_orders")),
        (rotation, ("list_runs",)),
        (strategy_trials, ("list_trials",)),
        (paper_trials, ("list_trials",)),
        (ledger, ("list_findings", "list_accounts")),
    ]:
        for name in names:
            monkeypatch.setattr(service, name, AsyncMock(return_value=[]))
    monkeypatch.setattr(autopilot, "load_configs", AsyncMock(return_value=([], [])))
    autopilot.list_orders.return_value = [
        {"symbol": "US.AAPL", "risk_basis": {"large": "x" * 68000}}
    ]
    ledger.list_accounts.return_value = [
        {"acc_id": 1, "trd_env": "REAL"},
        {"acc_id": 2, "trd_env": "SIMULATE", "raw": "private broker response"},
    ]
    monkeypatch.setattr(
        ledger, "latest_snapshot", AsyncMock(return_value={"snapshot_id": 7})
    )
    monkeypatch.setattr(
        ledger, "latest_positions", AsyncMock(return_value=(7, [{"code": "US.AAPL"}]))
    )
    monkeypatch.setattr(ledger, "list_orders", AsyncMock(return_value=[]))
    asset = {
        "asset_id": "a",
        "version": {"version_no": 2, "title": "rule"},
        "kind": "policy",
    }
    monkeypatch.setattr(
        private_assets, "active_policies", AsyncMock(return_value=[asset, asset])
    )
    monkeypatch.setattr(private_assets, "record_usage", AsyncMock())
    result = await get_trading_context.ainvoke(
        {}, config={"configurable": {"user_id": "u", "thread_id": "t"}}
    )
    assert "rule" in result and "US.AAPL" in result
    assert "risk_basis" not in result and len(result) < 2000
    assert "REAL" not in result and "private broker response" not in result
    ledger.latest_positions.assert_awaited_once_with("u", 2, "SIMULATE")
    ledger.list_accounts.assert_awaited_once_with("u")
    private_assets.record_usage.assert_awaited_once_with(
        "u", "a", version_no=2, used_by="thread:t"
    )


@pytest.mark.asyncio
async def test_research_graph_chats_without_computer():
    from langchain_core.language_models.fake_chat_models import (
        FakeMessagesListChatModel,
    )
    from langchain_core.messages import AIMessage
    from src.server.services.agent_build import build_agent_graph_with_session

    bound = []

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            bound.extend(t.name for t in tools)
            return self

    model = Model(responses=[AIMessage(content="研究就绪")])
    config = SimpleNamespace(
        feature_enabled=lambda _: False,
        get_llm_client=lambda: model,
        search_api=None,
        search_depth=None,
    )
    from harness.core.session import Session

    session = Session("w", SimpleNamespace(mcp=SimpleNamespace(servers=[])))
    session.pure_research = True
    graph = await build_agent_graph_with_session(session, config)
    result = await graph.ainvoke({"messages": [("user", "你好")]})
    assert result["messages"][-1].content == "研究就绪"
    assert {"get_private_asset", "WebSearch", "WebFetch"}.issubset(bound)
    assert not {"ExecuteCode", "execute_code", "read_file", "write_file"}.intersection(
        bound
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [None, "openai", "opencode-go-chat"])
async def test_missing_model_guidance_and_sole_key(monkeypatch, provider):
    from contextlib import nullcontext
    from fastapi import HTTPException
    from src.config import settings
    from src.server.services import thread_agent
    from src.server.services.llm import config

    monkeypatch.setattr(settings, "HOST_MODE", "oss")
    monkeypatch.setattr(
        config, "deployment_key", lambda p: "configured" if p == provider else None
    )

    async def resolve(base, user, name, *args, **kwargs):
        if name:
            return name
        raise ValueError(
            "No model configured. Set llm in agent_config.yaml or select a model in Settings."
        )

    monkeypatch.setattr(config, "resolve_llm_config", resolve)
    resolver = thread_agent.thread_resolver(
        "u",
        "t",
        SimpleNamespace(workspace_id="w", role="analyst"),
        identity=None,
        thread={},
        is_byok=False,
        bot=SimpleNamespace(scope=SimpleNamespace(bound=nullcontext)),
    )
    if provider:
        assert await resolver(None)
    else:
        with pytest.raises(HTTPException) as error:
            await resolver(None)
        assert error.value.status_code == 400
        assert "密钥" in error.value.detail["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("minimum", [None, 42])
async def test_paper_section_reads_owner_gate_only(monkeypatch, minimum):
    import json
    from src.server.services import private_assets, paper_trials
    from src.packs.finance.tools.trading_context import get_trading_context

    rows = (
        []
        if minimum is None
        else [
            {
                "asset_id": "g",
                "scope": {"validation": "gates"},
                "kind": "constraint",
                "version": {
                    "version_no": 1,
                    "structured": {"L4": {"min_closed_trades": minimum}},
                },
            }
        ]
    )
    monkeypatch.setattr(private_assets, "active_policies", AsyncMock(return_value=rows))
    monkeypatch.setattr(private_assets, "record_usage", AsyncMock())
    monkeypatch.setattr(
        paper_trials,
        "list_trials",
        AsyncMock(return_value=[{"id": "p", "state": "active"}]),
    )
    monkeypatch.setattr(
        paper_trials, "summary", AsyncMock(return_value={"closed_count": 3})
    )
    result = json.loads(
        await get_trading_context.ainvoke(
            {"section": "paper_trials"},
            config={"configurable": {"user_id": "u", "thread_id": "t"}},
        )
    )
    assert list(result) == ["paper_trials"]
    assert result["paper_trials"][0]["target_closed_count"] == minimum
    if minimum:
        private_assets.record_usage.assert_awaited_once_with(
            "u", "g", version_no=1, used_by="thread:t"
        )

@pytest.mark.asyncio
async def test_only_the_opencode_gateway_key_picks_its_first_model(monkeypatch):
    from src.server.services import thread_agent
    from src.server.services.llm import config

    monkeypatch.setattr(
        config, "deployment_key",
        lambda p: "configured" if p.startswith("opencode-") else None,
    )
    assert await thread_agent._connected_model("u", False) == "glm-5.3-go"


@pytest.mark.asyncio
async def test_an_opencode_byok_key_is_found_under_the_gateway_connection(monkeypatch):
    from src.server.services import thread_agent
    from src.server.services.llm import config, user_models
    import src.server.database.api_keys as api_keys

    monkeypatch.setattr(config, "deployment_key", lambda p: None)
    monkeypatch.setattr(user_models, "get_model_preference", AsyncMock(return_value={}))
    monkeypatch.setattr(
        api_keys,
        "get_byok_configs_for_providers",
        AsyncMock(return_value={"opencode-go": {"api_key": "k", "base_url": None}}),
    )
    assert await thread_agent._connected_model("u", True) == "glm-5.3-go"


@pytest.mark.asyncio
async def test_two_connected_providers_do_not_guess_a_model(monkeypatch):
    from src.server.services import thread_agent
    from src.server.services.llm import config

    monkeypatch.setattr(
        config, "deployment_key",
        lambda p: "configured" if p.startswith("opencode-") or p == "openai" else None,
    )
    assert await thread_agent._connected_model("u", False) is None
