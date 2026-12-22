"""识图降级走临时工角色（subtask）+ 会话级角色覆盖回归测试（用户拍板 2026-09 第 4 轮）。

覆盖：
1. 内置 provider 顺序：deepseek → zhipu(glm) → mimo → opencode-go → opencode-zen
2. mimo 内置预设直连官网：https://api.xiaomimimo.com/v1，模型 mimo-v2.6 系列（无 vision 标注）
3. role_multimodal_enabled：只认显式布尔 True
4. resolve_vision_fallback：临时工显式开多模态才返回其角色凭证；未勾选 / 显式 False /
   角色未配置 / 无 api_key 一律 None（不再固定走 mimo）
5. 会话级 role_overrides 的 provider_id/model 优先于全局角色配置
6. _ensure_builtin_providers：注入缺失内置 + 顺序重排 + 旧端点刷成预设（models 保留用户现值）
7. main._resolve_image_recognition_target：source=subtask / 跟随会话覆盖 / 未开多模态返回 None
"""

from types import SimpleNamespace

import pytest

from backend.config import _ensure_builtin_providers
from backend.core.context import role_overrides_cache_var
from backend.llm.providers import (
    _BUILTIN_PROVIDERS,
    get_builtin_providers,
    resolve_role_model_credentials,
    resolve_vision_fallback,
    role_multimodal_enabled,
)

GLM_KEY = "sk-glm-test"
GLM_BASE = "https://open.bigmodel.cn/api/paas/v4"


@pytest.fixture(autouse=True)
def _clear_role_overrides_cache():
    role_overrides_cache_var.set(None)
    yield
    role_overrides_cache_var.set(None)


class _FakeMemory:
    def __init__(self, overrides: dict):
        self._overrides = overrides

    def get_role_overrides(self, conv_id: str) -> dict:
        return self._overrides


def _providers_with_keys() -> list[dict]:
    providers = get_builtin_providers()
    for p in providers:
        if p["id"] == "zhipu":
            p["api_key"] = GLM_KEY
        elif p["id"] == "mimo":
            p["api_key"] = "sk-mimo-test"
    return providers


def test_builtin_provider_order_deepseek_glm_mimo_opencode():
    ids = [p["id"] for p in _BUILTIN_PROVIDERS]
    assert ids == ["deepseek", "zhipu", "mimo", "opencode-go"]


def test_builtin_mimo_provider_official_site_direct():
    mimo = next(p for p in _BUILTIN_PROVIDERS if p["id"] == "mimo")
    assert mimo["builtin"] is True
    assert mimo["base_url"] == "https://api.xiaomimimo.com/v1"
    names = [m["name"] for m in mimo["models"]]
    assert "mimo-v2.6-flash" in names
    assert "mimo-v2.5-free" not in names
    assert all("vision" not in (m.get("capabilities") or {}) for m in mimo["models"])


def test_role_multimodal_enabled_only_explicit_true():
    assert role_multimodal_enabled({"roles": {"subtask": {"multimodal": True}}}, "subtask") is True
    assert role_multimodal_enabled({"roles": {"subtask": {"multimodal": False}}}, "subtask") is False
    assert role_multimodal_enabled({"roles": {"subtask": {"multimodal": "true"}}}, "subtask") is False
    assert role_multimodal_enabled({"roles": {"subtask": {"model": "glm-5.2"}}}, "subtask") is False
    assert role_multimodal_enabled({"roles": {}}, "subtask") is False
    assert role_multimodal_enabled(None, "subtask") is False


def test_resolve_vision_fallback_requires_explicit_multimodal():
    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"subtask": {"provider_id": "zhipu", "model": "glm-5.2"}},
    }
    assert resolve_vision_fallback(cfg) is None

    cfg["roles"]["subtask"]["multimodal"] = False
    assert resolve_vision_fallback(cfg) is None

    cfg["roles"]["subtask"]["multimodal"] = True
    assert resolve_vision_fallback(cfg) == (
        "glm-5.2", GLM_KEY, GLM_BASE, "chat_completions", "zhipu",
    )


def test_resolve_vision_fallback_subtask_absent_does_not_inherit_main_switch():
    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"main": {"provider_id": "zhipu", "model": "glm-5.2", "multimodal": True}},
    }
    assert resolve_vision_fallback(cfg) is None


def test_resolve_vision_fallback_none_without_key():
    providers = get_builtin_providers()
    cfg = {
        "providers": providers,
        "roles": {"subtask": {"provider_id": "zhipu", "model": "glm-5.2", "multimodal": True}},
    }
    assert resolve_vision_fallback(cfg) is None

    deepseek_fallback = {
        "providers": [],
        "roles": {"subtask": {"multimodal": True}},
    }
    assert resolve_vision_fallback(deepseek_fallback) is None


def test_resolve_vision_fallback_follows_conv_overrides():
    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "multimodal": True}},
    }
    overrides = {"subtask": {"provider_id": "zhipu", "model": "glm-5.2"}}
    assert resolve_vision_fallback(cfg, overrides) == (
        "glm-5.2", GLM_KEY, GLM_BASE, "chat_completions", "zhipu",
    )


def test_resolve_role_model_credentials_overrides_single_field():
    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"subtask": {"provider_id": "zhipu", "model": "glm-5.2", "multimodal": True}},
    }
    model, key, base, fmt, pid = resolve_role_model_credentials(cfg, "subtask", {"subtask": {"provider_id": "deepseek"}})
    assert pid == "deepseek"
    assert model == "glm-5.2"
    assert base == "https://api.deepseek.com/v1"
    assert fmt == "chat_completions"
    assert key == ""


def test_image_recognition_target_source_is_subtask():
    import backend.main as bm

    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"subtask": {"provider_id": "zhipu", "model": "glm-5.2", "multimodal": True}},
    }
    src, model, key, base, fmt, pid = bm._resolve_image_recognition_target(cfg, ctx=None)
    assert src == "subtask"
    assert model == "glm-5.2"
    assert key == GLM_KEY
    assert base == GLM_BASE
    assert fmt == "chat_completions"
    assert pid == "zhipu"


def test_image_recognition_target_follows_conv_overrides():
    import backend.main as bm

    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"},
                  "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "multimodal": True}},
    }
    ctx = SimpleNamespace(
        memory=_FakeMemory({"subtask": {"provider_id": "zhipu", "model": "glm-5.2"}}),
        conv_id="conv-test",
    )
    src, model, key, base, fmt, pid = bm._resolve_image_recognition_target(cfg, ctx=ctx)
    assert src == "subtask"
    assert model == "glm-5.2"
    assert key == GLM_KEY
    assert pid == "zhipu"


def test_image_recognition_target_none_without_subtask_multimodal():
    import backend.main as bm

    cfg = {
        "providers": _providers_with_keys(),
        "roles": {"subtask": {"provider_id": "zhipu", "model": "glm-5.2"}},
    }
    assert bm._resolve_image_recognition_target(cfg, ctx=None) is None
    assert bm._resolve_image_recognition_target({"providers": _providers_with_keys(), "roles": {}}, ctx=None) is None


def test_ensure_builtin_providers_injects_and_reorders():
    cfg = {"providers": [
        {"id": "opencode-go", "name": "OpenCode Go", "builtin": True, "api_key": "k-go"},
        {"id": "custom-x", "name": "gpt", "builtin": False},
        {"id": "deepseek", "name": "DeepSeek", "builtin": True, "api_key": "k-ds"},
    ]}
    _ensure_builtin_providers(cfg)
    ids = [p["id"] for p in cfg["providers"]]
    assert ids == ["deepseek", "zhipu", "mimo", "opencode-go", "custom-x"]
    mimo = next(p for p in cfg["providers"] if p["id"] == "mimo")
    assert any(m["name"] == "mimo-v2.6-flash" for m in mimo["models"])
    assert mimo["base_url"] == "https://api.xiaomimimo.com/v1"


def test_ensure_builtin_providers_migrates_legacy_mimo_endpoint():
    cfg = {"providers": [
        {"id": "mimo", "name": "Mimo", "builtin": True, "api_key": "sk-keep",
         "base_url": "https://opencode.ai/zen/v1", "api_format": "chat_completions",
         "models": [{"name": "mimo-v2.5-free", "label": "Mimo V2.5 Free",
                     "capabilities": {"vision": True, "image_gen": False, "tool_calling": True}}]},
    ]}
    _ensure_builtin_providers(cfg)
    mimo = next(p for p in cfg["providers"] if p["id"] == "mimo")
    assert mimo["base_url"] == "https://api.xiaomimimo.com/v1"
    assert [m["name"] for m in mimo["models"]] == ["mimo-v2.5-free"]
    assert mimo["api_key"] == "sk-keep"
