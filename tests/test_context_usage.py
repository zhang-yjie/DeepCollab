# -*- coding: utf-8 -*-
"""上下文占用占比测试：context_window_for_model 解析 + /api/context-usage 接口。"""
import tempfile

from backend.orchestration.context_usage import DEFAULT_CONTEXT_WINDOW, context_window_for_model


def test_window_static_and_default():
    assert context_window_for_model("deepseek-v4-flash") == 1000000
    assert context_window_for_model("deepseek-v4-pro") == 1000000
    assert context_window_for_model("unknown-model-x") == DEFAULT_CONTEXT_WINDOW
    assert context_window_for_model("") == DEFAULT_CONTEXT_WINDOW


def test_window_custom_provider_declaration_wins():
    """供应商 models[].context_window 声明优先于静态表（自定义模型场景）。"""
    cfg = {
        "providers": [
            {"id": "glm-custom", "models": [{"name": "glm-5.2", "context_window": 200000}]},
        ]
    }
    assert context_window_for_model("glm-5.2", cfg) == 200000
    
    assert context_window_for_model("glm-5.1", cfg) == DEFAULT_CONTEXT_WINDOW
    
    assert context_window_for_model("deepseek-v4-flash", cfg) == 1000000


def test_api_context_usage_empty_conv(monkeypatch):
    """无会话/无消息 → used=0，window 为活跃模型窗口（不发真实 LLM 调用）。"""
    from fastapi.testclient import TestClient
    from conftest import api_headers

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_ctx_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/context-usage", params={"conv_id": "no-such-conv"})
    assert r.status_code == 200
    data = r.json()
    assert data["used"] == 0
    assert data["window"] > 0
    assert data["model"], "roles.main.model 应非空"
