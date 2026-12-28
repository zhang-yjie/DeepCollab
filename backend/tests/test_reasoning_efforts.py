from backend.llm.client import _build_reasoning_kwargs, reasoning_effort_supported
from backend.llm.providers import get_builtin_providers


def test_builtin_zhipu_display_name_glm():
    zhipu = next(p for p in get_builtin_providers() if p["id"] == "zhipu")
    assert zhipu["name"] == "GLM"
    assert zhipu["base_url"] == "https://open.bigmodel.cn/api/paas/v4"


def test_zhipu_glm52_full_efforts():
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "none", "zhipu") == {
        "extra_body": {"thinking": {"type": "disabled"}}
    }
    for effort in ("low", "high", "max"):
        assert _build_reasoning_kwargs("chat_completions", "glm-5.2", effort, "zhipu") == {
            "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
        }


def test_zhipu_flash_rejects_none():
    assert _build_reasoning_kwargs("chat_completions", "glm-5.3-flash", "none", "zhipu") == {}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.3-flash", "high", "zhipu") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
    }


def test_zhipu_image_model_untouched():
    assert _build_reasoning_kwargs("chat_completions", "glm-image", "high", "zhipu") == {}


def test_reasoning_effort_supported_zhipu():
    assert reasoning_effort_supported("zhipu", "glm-5.2", "none")
    assert reasoning_effort_supported("zhipu", "glm-5.2", "max")
    assert not reasoning_effort_supported("zhipu", "glm-5.3-flash", "none")
    assert reasoning_effort_supported("zhipu", "glm-5.3-flash", "low")
    assert not reasoning_effort_supported("zhipu", "glm-image", "high")


def test_third_party_glm_endpoints_stay_untouched():
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "glm-custom") == {}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "opencode-zen") == {}


def test_empty_effort_sends_nothing():
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "", "zhipu") == {}


def test_mimo_v25_offline_untouched():
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "none", "mimo") == {}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "high", "mimo") == {}


def test_mimo_non_chat_model_untouched():
    assert _build_reasoning_kwargs("chat_completions", "mimo-tts-1", "high", "mimo") == {}


def test_mimo_v26_efforts():
    for model in ("mimo-v2.6-flash", "mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed"):
        assert _build_reasoning_kwargs("chat_completions", model, "none", "mimo") == {
            "extra_body": {"thinking": {"type": "disabled"}}
        }
        for effort in ("low", "high", "max"):
            assert _build_reasoning_kwargs("chat_completions", model, effort, "mimo") == {
                "extra_body": {"thinking": {"type": "enabled"}}
            }
    assert reasoning_effort_supported("mimo", "mimo-v2.6-flash", "high")


def test_reasoning_effort_supported_mimo():
    assert reasoning_effort_supported("mimo", "mimo-v2.6-flash", "none")
    assert reasoning_effort_supported("mimo", "mimo-v2.6-flash", "max")
    assert not reasoning_effort_supported("mimo", "mimo-v2.5", "high")
    assert not reasoning_effort_supported("mimo", "mimo-tts-1", "high")
