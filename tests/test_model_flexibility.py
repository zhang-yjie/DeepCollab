"""模型能力声明化测试：思考档位映射（thinking_map）与价格声明（pricing）。

背景（用户拍板 2026-09）：模型下线时用户只需在设置里换模型，不应出现「换了型号但
思考开关静默失效 / 费用记 0 导致预算门失效」这类按模型名猜行为的故障。
"""

import pytest

from backend.core.context import role_overrides_cache_var
from backend.llm.client import _build_reasoning_kwargs, reasoning_effort_supported
from backend.llm.image_gen import ImageGenUnavailable, resolve_image_gen_target
from backend.llm.pricing import MODEL_PRICING, calc_cost
from backend.llm.providers import get_builtin_providers
from backend.orchestration.budget import record_cost
from backend.orchestration.handlers.analyze import role_has_vision
from backend.orchestration.state import PipelineState


def _usage(prompt=1_000_000, completion=1_000_000, cached=0):
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "prompt_cache_hit_tokens": cached,
    }


def _providers_with_thinking_map():
    return [{
        "id": "p-mimo",
        "base_url": "https://api.xiaomimimo.com/v1",
        "models": [{
            "name": "mimo-v2.6-flash",
            "thinking_map": {
                "none": {"thinking": {"type": "disabled"}},
                "high": {"thinking": {"type": "enabled"}},
                "*": {"thinking": {"type": "enabled"}},
            },
        }],
    }]


def test_thinking_map_declared_takes_effect():
    providers = _providers_with_thinking_map()
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "none", "p-mimo", providers) == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "high", "p-mimo", providers) == {
        "extra_body": {"thinking": {"type": "enabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "low", "p-mimo", providers) == {
        "extra_body": {"thinking": {"type": "enabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "max", "p-mimo", providers) == {
        "extra_body": {"thinking": {"type": "enabled"}}}


def test_thinking_map_empty_effort_does_not_intervene():
    providers = _providers_with_thinking_map()
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "", "p-mimo", providers) == {}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "bogus", "p-mimo", providers) == {}
    assert reasoning_effort_supported("p-mimo", "mimo-v2.6-flash", "high", "chat_completions", providers)
    assert not reasoning_effort_supported("p-mimo", "mimo-v2.6-flash", "", "chat_completions", providers)


def test_thinking_map_absent_keeps_builtin_rules():
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "none", "mimo") == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.6-flash", "high", "mimo") == {
        "extra_body": {"thinking": {"type": "enabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-tts-1", "high", "mimo") == {}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "none", "deepseek") == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "none", "zhipu") == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "opencode-go", [
        {"id": "opencode-go", "models": [{"name": "glm-5.2"}]}]) == {"reasoning_effort": "high"}


def test_model_config_takes_priority_over_endpoint_format():
    providers = [{
        "id": "p-custom",
        "models": [{
            "name": "gpt-6.3-astra",
            "reasoning": {"key": "reasoning.effort", "options": ["low", "high", "max"], "default": "max"},
        }],
    }]
    assert _build_reasoning_kwargs("responses", "gpt-6.3-astra", "low", "p-custom", providers) == {
        "extra_body": {"reasoning": {"effort": "low"}}}
    assert _build_reasoning_kwargs("responses", "gpt-6.3-astra", "", "p-custom", providers) == {
        "extra_body": {"reasoning": {"effort": "max"}}}
    assert _build_reasoning_kwargs("anthropic", "gpt-6.3-astra", "high", "p-custom", providers) == {
        "extra_body": {"reasoning": {"effort": "high"}}}
    assert _build_reasoning_kwargs("responses", "gpt-6.3-astra", "low", "p-custom", []) == {
        "reasoning": {"effort": "low"}}
    assert _build_reasoning_kwargs("anthropic", "claude-x", "low", "p-custom", []) == {
        "output_config": {"effort": "low"}, "thinking": {"type": "enabled", "budget_tokens": 2048}}


def test_thinking_map_takes_priority_over_reasoning_cfg_and_endpoint_format():
    providers = [{
        "id": "p-custom",
        "models": [{
            "name": "gpt-x",
            "reasoning": {"key": "reasoning.effort", "options": ["low", "high"], "default": "high"},
            "thinking_map": {"high": {"reasoning": {"effort": "high"}},
                             "max": {"reasoning": {"effort": "max"}}},
        }],
    }]
    assert _build_reasoning_kwargs("responses", "gpt-x", "high", "p-custom", providers) == {
        "extra_body": {"reasoning": {"effort": "high"}}}
    assert _build_reasoning_kwargs("responses", "gpt-x", "low", "p-custom", providers) == {}
    assert _build_reasoning_kwargs("anthropic", "gpt-x", "max", "p-custom", providers) == {
        "extra_body": {"reasoning": {"effort": "max"}}}


def test_builtin_presets_declare_thinking_map():
    providers = get_builtin_providers()
    by_key = {(p["id"], m["name"]): m for p in providers for m in p["models"]}
    assert list(by_key[("deepseek", "deepseek-v4-flash")]["thinking_map"]) == ["none", "low", "high", "max"]
    assert by_key[("zhipu", "glm-5.2")]["thinking_map"]["low"] == {
        "thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    assert list(by_key[("zhipu", "glm-5.3-flash")]["thinking_map"]) == ["low", "high", "max"]
    assert "thinking_map" not in by_key[("zhipu", "glm-image")]
    assert by_key[("opencode-go", "glm-5.2")]["thinking_map"] == {
        "high": {"reasoning_effort": "high"}, "max": {"reasoning_effort": "max"}}
    assert list(by_key[("opencode-go", "glm-5.1")]["thinking_map"]) == ["none", "low", "high"]


def test_builtin_declared_thinking_map_takes_priority():
    providers = get_builtin_providers()
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "opencode-go", providers) == {
        "extra_body": {"reasoning_effort": "high"}}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "low", "opencode-go", providers) == {}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.3-flash", "none", "zhipu", providers) == {}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.3-flash", "high", "zhipu", providers) == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}}


def test_ensure_builtin_providers_backfills_thinking_map():
    from backend.config import _ensure_builtin_providers

    cfg = {"providers": [{
        "id": "mimo", "name": "Mimo", "builtin": True,
        "base_url": "https://api.xiaomimimo.com/v1", "api_key": "sk-keep",
        "api_format": "chat_completions",
        "models": [
            {"name": "mimo-v2.6-flash", "label": "Mimo V2.6 Flash"},
            {"name": "mimo-v2.6-pro", "label": "Mimo V2.6 Pro",
             "thinking_map": {"high": {"thinking": {"type": "enabled"}}}},
            {"name": "custom-model", "label": "Custom"},
        ],
    }]}
    _ensure_builtin_providers(cfg)
    mimo = next(p for p in cfg["providers"] if p["id"] == "mimo")
    models = {m["name"]: m for m in mimo["models"]}
    assert models["mimo-v2.6-flash"]["thinking_map"]["none"] == {"thinking": {"type": "disabled"}}
    assert models["mimo-v2.6-flash"]["thinking_map"]["max"] == {"thinking": {"type": "enabled"}}
    assert models["mimo-v2.6-pro"]["thinking_map"] == {"high": {"thinking": {"type": "enabled"}}}
    assert "thinking_map" not in models["custom-model"]
    assert [m["name"] for m in mimo["models"]] == ["mimo-v2.6-flash", "mimo-v2.6-pro", "custom-model"]


def test_builtin_mimo_v26_declares_thinking_map():
    providers = get_builtin_providers()
    mimo = next(p for p in providers if p["id"] == "mimo")
    for m in mimo["models"]:
        assert list(m["thinking_map"]) == ["none", "low", "high", "max"]
        assert m["thinking_map"]["none"] == {"thinking": {"type": "disabled"}}
        assert m["thinking_map"]["high"] == {"thinking": {"type": "enabled"}}
        for effort in ("none", "low", "high", "max"):
            assert _build_reasoning_kwargs(
                "chat_completions", m["name"], effort, "mimo", providers) == {
                "extra_body": m["thinking_map"][effort]}


def test_declared_pricing_takes_effect():
    providers = [{"id": "p-x", "models": [{"name": "custom-model", "pricing": {"input": 2.0, "output": 4.0}}]}]
    assert calc_cost("custom-model", _usage(), providers) == 6.0


def test_declared_pricing_cached_defaults_to_input_price():
    providers = [{"id": "p-x", "models": [{"name": "custom-model", "pricing": {"input": 2.0, "output": 4.0}}]}]
    assert calc_cost("custom-model", _usage(prompt=1_000_000, completion=0, cached=1_000_000), providers) == 2.0
    providers_full = [{"id": "p-x", "models": [{"name": "custom-model", "pricing": {
        "input": 2.0, "output": 4.0, "cached_input": 0.5}}]}]
    assert calc_cost("custom-model", _usage(prompt=1_000_000, completion=0, cached=1_000_000), providers_full) == 0.5


def test_declared_pricing_overrides_builtin_table():
    providers = [{"id": "p-x", "models": [{"name": "mimo-v2.6-flash", "pricing": {
        "input": 10.0, "output": 20.0, "cached_input": 1.0}}]}]
    assert calc_cost("mimo-v2.6-flash", _usage(), providers) == 30.0
    assert calc_cost("mimo-v2.6-flash", _usage(), None) == 3.0


def test_invalid_declared_pricing_falls_back_to_builtin_table():
    providers = [{"id": "p-x", "models": [{"name": "mimo-v2.6-flash", "pricing": {"input": "abc"}}]}]
    assert calc_cost("mimo-v2.6-flash", _usage(), providers) == 3.0
    providers_other = [{"id": "p-y", "models": [{"name": "other-model"}]}]
    assert calc_cost("mimo-v2.6-flash", _usage(), providers_other) == 3.0


def test_unknown_model_cost_zero_without_exception():
    assert calc_cost("no-such-model-xyz", _usage(), None) == 0.0
    assert calc_cost("no-such-model-xyz", _usage(), [{"id": "p", "models": [{"name": "other"}]}]) == 0.0
    assert isinstance(calc_cost("mimo-v2.6-flash", None), float)


def test_record_cost_uses_declared_pricing():
    state = PipelineState(conv_id="c-declared")
    providers = [{"id": "p-x", "models": [{"name": "custom-model", "pricing": {"input": 2.0, "output": 4.0}}]}]
    record_cost(state, "main", "custom-model", _usage(), providers)
    assert state.cost_total == 6.0
    assert state.cost_by_role["main"] == 6.0
    assert state.tokens_by_role["main"] == 2_000_000


def test_builtin_mimo_preset_is_v26_with_pricing():
    mimo = next(p for p in get_builtin_providers() if p["id"] == "mimo")
    assert [m["name"] for m in mimo["models"]] == [
        "mimo-v2.6-flash", "mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed"]
    for m in mimo["models"]:
        assert m["pricing"] == MODEL_PRICING[m["name"]]
        assert "vision" not in m["capabilities"]


def test_builtin_opencode_go_drops_mimo_dead_entries():
    go = next(p for p in get_builtin_providers() if p["id"] == "opencode-go")
    names = [m["name"] for m in go["models"]]
    assert "mimo-v2.5" not in names
    assert "mimo-v2.5-pro" not in names
    assert names == ["deepseek-v4-flash", "deepseek-v4-pro", "glm-5.2", "glm-5.1"]


def test_mimo_pricing_matches_official_tariff():
    assert MODEL_PRICING["mimo-v2.5"] == {"input": 1.0, "output": 2.0, "cached_input": 0.02}
    assert MODEL_PRICING["mimo-v2.5-pro"] == {"input": 3.0, "output": 6.0, "cached_input": 0.025}
    assert MODEL_PRICING["mimo-v2.6-flash"] == {"input": 1.0, "output": 2.0, "cached_input": 0.02}
    assert MODEL_PRICING["mimo-v2.6-pro"] == {"input": 3.0, "output": 6.0, "cached_input": 0.025}
    assert MODEL_PRICING["mimo-v2.6-pro-ultraspeed"] == {"input": 30.0, "output": 60.0, "cached_input": 0.25}


def _image_gen_cfg():
    return {
        "roles": {"main": {"provider_id": "p-a", "model": "chat-model"}},
        "providers": [
            {"id": "p-a", "base_url": "https://a.example/v1", "api_key": "k-a",
             "models": [{"name": "chat-model", "capabilities": {"vision": False, "image_gen": False}}]},
            {"id": "p-b", "base_url": "https://b.example/v1", "api_key": "k-b",
             "models": [{"name": "chat-model", "capabilities": {"vision": False, "image_gen": True}}]},
        ],
    }


def test_image_gen_target_reads_session_override_cache():
    cfg = _image_gen_cfg()
    role_overrides_cache_var.set(None)
    try:
        with pytest.raises(ImageGenUnavailable, match="未配置生图模型"):
            resolve_image_gen_target(cfg)
        role_overrides_cache_var.set({"main": {"provider_id": "p-b"}})
        assert resolve_image_gen_target(cfg) == (
            "https://b.example/v1", "k-b", "chat-model", "provider:main")
    finally:
        role_overrides_cache_var.set(None)


def _vision_cfg():
    return {
        "roles": {
            "main": {"provider_id": "p-vision", "model": "vision-model", "multimodal": True},
            "worker": {"provider_id": "p-text", "model": "text-model"},
        },
        "providers": [
            {"id": "p-vision", "models": [{"name": "vision-model", "capabilities": {"vision": True}}]},
            {"id": "p-text", "models": [{"name": "text-model", "capabilities": {"vision": False}}]},
            {"id": "p-plain", "models": [{"name": "plain-model"}]},
        ],
    }


def test_role_has_vision_reads_role_switch_only():
    cfg = _vision_cfg()
    assert role_has_vision(cfg, "main") is True
    cfg["roles"]["main"]["multimodal"] = False
    assert role_has_vision(cfg, "main") is False
    cfg["roles"]["main"].pop("multimodal")
    assert role_has_vision(cfg, "main") is False
    assert role_has_vision(cfg, "worker") is False


def test_unset_switch_is_unsupported_even_with_model_mark():
    cfg = _vision_cfg()
    cfg["roles"]["main"].pop("multimodal")
    assert role_has_vision(cfg, "main") is False
    cfg["providers"][0]["models"][0]["capabilities"] = {"vision": True}
    assert role_has_vision(cfg, "main") is False


def test_role_has_vision_ignores_session_override():
    cfg = _vision_cfg()
    role_overrides_cache_var.set(None)
    try:
        role_overrides_cache_var.set({"main": {"provider_id": "p-text", "model": "text-model"}})
        assert role_has_vision(cfg, "main") is True
        cfg["roles"]["main"]["multimodal"] = False
        assert role_has_vision(cfg, "main") is False
    finally:
        role_overrides_cache_var.set(None)


def test_override_cache_still_drives_image_gen():
    cfg = _vision_cfg()
    cfg["providers"][1].update({"base_url": "https://text.example/v1", "api_key": "k-text"})
    cfg["providers"][1]["models"] = [
        {"name": "text-model", "capabilities": {"image_gen": True}}]
    role_overrides_cache_var.set(None)
    try:
        with pytest.raises(ImageGenUnavailable):
            resolve_image_gen_target(cfg)
        role_overrides_cache_var.set({"main": {"provider_id": "p-text", "model": "text-model"}})
        assert resolve_image_gen_target(cfg) == (
            "https://text.example/v1", "k-text", "text-model", "provider:main")
    finally:
        role_overrides_cache_var.set(None)
