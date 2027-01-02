"""OpenCode Go as a first-class manifest gateway.

The gateway's models must be listed under its own name (not once per API),
carry their real limits/modalities/reasoning surfaces, resolve price cards,
and put the ``x-opencode-session`` header the gateway refuses to route without
on every request's wire headers.
"""

from __future__ import annotations

import uuid

import pytest

from src.llms.gateway_names import gateway_index, gateway_slug
from src.llms.llm import ModelConfig, create_llm, get_configured_llm_models
from src.llms.pricing_utils import find_model_pricing
from src.server.services.llm.provider_models.matching import build_result, served_models

GATEWAY = "opencode-go"
#: manifest key -> (API model id, route provider the gateway serves it on)
GO_MODELS: dict[str, tuple[str, str]] = {
    "glm-5.3-go": ("glm-5.3", "opencode-go-chat"),
    "deepseek-v4.1-flash-go": ("deepseek-v4.1-flash", "opencode-go-chat"),
    "kimi-k3.1-pro-go": ("kimi-k3.1-pro", "opencode-go-chat"),
    "minimax-m4-go": ("minimax-m4", "opencode-go-chat"),
    "gpt-6-luna-go": ("gpt-6-luna", "opencode-go-responses"),
    "grok-4.7-go": ("grok-4.7", "opencode-go-responses"),
    "qwen4-max-go": ("qwen4-max", "opencode-go"),
    "claude-haiku-5-5-go": ("claude-haiku-5-5", "opencode-go"),
}
#: The API a route speaks, which decides where a declared reasoning level goes.
ROUTE_WRITE = {
    "opencode-go": "parameters.output_config.effort",
    "opencode-go-responses": "parameters.reasoning.effort",
    "opencode-go-chat": "parameters.reasoning_effort",
}


@pytest.fixture(scope="module")
def mc():
    return ModelConfig()


def _wire_headers(client) -> dict:
    """The headers the built SDK client attaches to every request."""
    for attr in ("_client", "root_client", "root_async_client"):
        sdk = getattr(client, attr, None)
        if sdk is None:
            continue
        if custom := getattr(sdk, "_custom_headers", None):
            return dict(custom)
        headers = getattr(sdk, "default_headers", None)
        if headers:
            return dict(headers)
    headers = getattr(client, "default_headers", None) or getattr(client, "additional_headers", None)
    return dict(headers or {})


class TestManifestRows:
    def test_the_gateway_lists_its_models_under_one_name(self):
        grouped = get_configured_llm_models()
        assert grouped[GATEWAY] == list(GO_MODELS)

    def test_every_model_names_its_api_route_and_real_id(self, mc):
        for name, (model_id, route) in GO_MODELS.items():
            entry = mc.get_model_config(name)
            assert entry["model_id"] == model_id, name
            assert entry["provider"] == route, name
            assert mc.get_provider_info(route)["sdk"], name

    def test_models_carry_limits_modalities_and_a_reasoning_surface(self, mc):
        for name in GO_MODELS:
            entry = mc.get_model_config(name)
            assert entry["visible"] is True, name
            assert entry["context"] >= 500_000, name
            assert "text" in entry["input_modalities"], name
            reasoning = entry["reasoning"]
            assert reasoning["efforts"], name
            assert reasoning["default"] in reasoning["efforts"], name
            assert reasoning["write"] == ROUTE_WRITE[entry["provider"]], name

    def test_price_cards_resolve_for_every_route(self, mc):
        for name, (model_id, route) in GO_MODELS.items():
            card = find_model_pricing(model_id, provider=route)
            assert card is not None, (name, route)
            assert 0 <= card["cached_input"] < card["input"], name
            assert card["output"] > 0, name

    def test_the_gateway_index_still_matches_other_vendors_rows(self, mc):
        # A gateway's own rows never shadow a vendor's model of the same id.
        index = gateway_index(mc)
        assert index["models"][gateway_slug("glm-5.3")] == "glm-5.3"
        assert {GATEWAY, *ROUTE_WRITE} <= set(index["routes"])

    def test_a_connection_serves_every_manifest_row_on_its_routes(self, mc):
        served = served_models(GATEWAY, mc)
        assert served == {model_id: [name] for name, (model_id, _) in GO_MODELS.items()}

    def test_a_failed_list_falls_back_to_the_manifest_rows(self, mc):
        result = build_result(GATEWAY, "openai", None, mc, reason="unreachable")
        assert result["status"] == "fallback"
        assert result["ready"] == list(GO_MODELS)


class TestSessionHeader:
    @pytest.mark.parametrize("name", list(GO_MODELS))
    def test_every_manifest_model_sends_a_session_header_derived_from_the_thread(self, name):
        first = create_llm(name, api_key="test-key", cache_key="thread-abc")
        expected = str(uuid.uuid5(uuid.NAMESPACE_URL, "codex-session:thread-abc"))
        assert _wire_headers(first).get("x-opencode-session") == expected, name
        # Another thread is another session; a UUID cache key is sent as itself.
        other = create_llm(name, api_key="test-key", cache_key="thread-xyz")
        assert _wire_headers(other).get("x-opencode-session") != expected, name
        literal = str(uuid.uuid4())
        exact = create_llm(name, api_key="test-key", cache_key=literal)
        assert _wire_headers(exact).get("x-opencode-session") == literal, name

    @pytest.mark.parametrize("name", list(GO_MODELS))
    def test_a_call_outside_a_thread_still_names_its_own_session(self, name):
        client = create_llm(name, api_key="test-key")
        value = _wire_headers(client).get("x-opencode-session")
        assert value and uuid.UUID(value), name

    def test_manifest_and_custom_pick_paths_send_the_same_header(self):
        from src.llms.llm import create_llm_from_custom

        manifest = create_llm("glm-5.3-go", api_key="test-key", cache_key="thread-abc")
        custom = create_llm_from_custom(
            {"name": "pick", "model_id": "glm-5.3", "provider": "opencode-go-chat"},
            api_key="test-key",
            cache_key="thread-abc",
        )
        expected = str(uuid.uuid5(uuid.NAMESPACE_URL, "codex-session:thread-abc"))
        assert _wire_headers(manifest).get("x-opencode-session") == expected
        assert _wire_headers(custom).get("x-opencode-session") == expected

@pytest.mark.asyncio
async def test_the_model_list_marks_opencode_rows_by_their_connection_key(monkeypatch):
    """The user's model list names who pays for a gateway row: the gateway's
    saved key is a coding-plan subscription, the deployment key a server key,
    and with neither the row asks for a key."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import src.config.settings as settings
    import src.server.services.llm.payers as payers
    from src.server.services.policy import ALLOW_ALL

    async def no_sign_in(user_id, provider):
        return None

    async def rows_for(keys, deployment):
        async def byok(user_id, slugs):
            return {slug: keys[slug] for slug in slugs if slug in keys}

        monkeypatch.setattr(settings, "HOST_MODE", "oss")
        monkeypatch.setattr(payers.user_models, "get_model_preference", AsyncMock(return_value={}))
        monkeypatch.setattr(payers, "own_access", AsyncMock(return_value=SimpleNamespace(api_keys=True, policy=ALLOW_ALL)))
        monkeypatch.setattr(payers, "get_oauth_connection", no_sign_in)
        monkeypatch.setattr(payers, "get_byok_configs_for_providers", byok)
        monkeypatch.setattr(payers, "deployment_key", deployment)
        monkeypatch.setattr(payers, "_claude_code", AsyncMock(return_value=(False, None)))
        monkeypatch.setattr(payers, "platform_gating_active", lambda: False)
        monkeypatch.setattr(payers, "deployment_llm", lambda: SimpleNamespace(name="claude-opus-5-6", background=None))
        monkeypatch.setattr(payers, "plan_exempt_models", lambda llm, slot: frozenset())
        monkeypatch.setattr("src.server.services.account.require_policy", AsyncMock(return_value=ALLOW_ALL))
        rows = await payers.model_payers("u1")
        return {row.name: row.model_dump(exclude_unset=True) for row in rows if row.name in GO_MODELS}

    byok_rows = await rows_for({"opencode-go": {"api_key": "k", "base_url": None}}, lambda p: None)
    for name in ("glm-5.3-go", "gpt-6-luna-go", "claude-haiku-5-5-go"):
        assert byok_rows[name]["payer"] == "subscription", name
        assert byok_rows[name]["plan"] == "OpenCode Go", name
        assert byok_rows[name]["signed_in"] is True, name

    env_rows = await rows_for({}, lambda p: "env" if p.startswith("opencode-") else None)
    assert env_rows["glm-5.3-go"]["payer"] == "server_key"

    none_rows = await rows_for({}, lambda p: None)
    assert none_rows["glm-5.3-go"]["payer"] is None
    assert none_rows["glm-5.3-go"]["needs"] == "key"

@pytest.mark.asyncio
async def test_the_models_endpoint_lists_the_gateway_once_with_its_models():
    from src.server.app.api_keys import list_models

    body = await list_models()
    group = body["models"][GATEWAY]
    assert group["display_name"] == "OpenCode Go"
    assert group["models"] == list(GO_MODELS)
    assert "glm-5.3-go" in body["model_metadata"]
    catalog = {row["provider"]: row for row in body["provider_catalog"]}
    assert catalog[GATEWAY]["byok_eligible"] is True
    assert catalog[GATEWAY]["access_type"] == "coding_plan"
    assert set(catalog[GATEWAY]["routes"]) == {"opencode-go-chat", "opencode-go-responses", "opencode-go-google"}
