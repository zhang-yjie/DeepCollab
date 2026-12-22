# -*- coding: utf-8 -*-
"""v3.72：会话级角色偏好（角色模型/供应商/思考档位与会话绑定）。

覆盖：
- PUT/GET /api/conversations/{id}/role-overrides：白名单归一 + 往返 + 清除；
- build_role_context：会话覆盖优先（provider_id/model/effort），无覆盖回落 config；
- subtask 子会话：档位/凭证读父会话覆盖（_resolve_role_credentials + effort 回退链）。
"""
import tempfile

from fastapi.testclient import TestClient
from conftest import api_headers

import backend.main as main_mod




def _client(monkeypatch) -> TestClient:
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_roleprefs_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    return TestClient(main_mod.app, headers=api_headers())


def _new_conv(c: TestClient) -> str:
    pr = c.post("/api/projects", json={"name": "p", "workspace": "w"})
    assert pr.json().get("ok", True), pr.text
    pid = pr.json()["project"]["id"]
    r = c.post("/api/conversations", json={"project_id": pid})
    assert r.json().get("ok", True), r.text
    return r.json()["conversation_id"]


def test_role_overrides_roundtrip(monkeypatch):
    c = _client(monkeypatch)
    conv = _new_conv(c)

    
    r = c.get(f"/api/conversations/{conv}/role-overrides")
    assert r.json() == {"ok": True, "overrides": {}}

    
    
    r = c.put(f"/api/conversations/{conv}/role-overrides", json={
        "overrides": {
            "main": {"reasoning_effort": "max", "model": "glm-5.2", "provider_id": "opencode-go"},
            "worker": {"reasoning_effort": "low"},
        },
    })
    assert r.json().get("ok"), r.text
    assert r.json()["overrides"] == {
        "main": {"reasoning_effort": "max", "model": "glm-5.2", "provider_id": "opencode-go"},
        "worker": {"reasoning_effort": "low"},
    }

    r = c.get(f"/api/conversations/{conv}/role-overrides")
    assert r.json()["overrides"]["main"]["model"] == "glm-5.2"
    assert r.json()["overrides"]["worker"]["reasoning_effort"] == "low"


def test_role_overrides_whitelist(monkeypatch):
    c = _client(monkeypatch)
    conv = _new_conv(c)

    r = c.put(f"/api/conversations/{conv}/role-overrides", json={
        "overrides": {
            "ghost-role": {"model": "x"},                          
            "main": {"model": "m1", "hack": "1", "name": "改我"},   
            "expert": {"reasoning_effort": "ultra"},               
        },
    })
    assert r.json().get("ok"), r.text
    assert r.json()["overrides"] == {"main": {"model": "m1"}}

    
    r = c.put(f"/api/conversations/{conv}/role-overrides", json={"overrides": {}})
    assert r.json().get("ok"), r.text
    assert r.json()["overrides"] == {}
    r = c.get(f"/api/conversations/{conv}/role-overrides")
    assert r.json()["overrides"] == {}


def test_role_overrides_custom_reasoning_effort(monkeypatch):
    """模型自定义推理档位入参的档位值（非内置四档）可通过 role-overrides 白名单保存；
    未配置该模型的档位值仍被拒绝。"""
    c = _client(monkeypatch)
    
    from backend.config import load_config, save_config

    cfg = load_config()
    cfg["providers"].append({
        "id": "glm-custom", "base_url": "https://example.com/v1",
        "api_format": "chat_completions",
        "models": [{"name": "glm-5.2", "reasoning": {"key": "thinking_level", "options": ["off", "low", "high"], "default": "high"}}],
    })
    save_config(cfg)

    conv = _new_conv(c)

    r = c.put(f"/api/conversations/{conv}/role-overrides", json={
        "overrides": {
            "main": {"provider_id": "glm-custom", "model": "glm-5.2", "reasoning_effort": "off"},
            "worker": {"reasoning_effort": "ultra"},   
        },
    })
    assert r.json().get("ok"), r.text
    assert r.json()["overrides"] == {"main": {"provider_id": "glm-custom", "model": "glm-5.2", "reasoning_effort": "off"}}


def test_role_overrides_requires_conv(monkeypatch):
    c = _client(monkeypatch)
    r = c.put("/api/conversations/nope/role-overrides", json={"overrides": {"main": {"model": "m"}}})
    assert not r.json().get("ok")
    r = c.get("/api/conversations/nope/role-overrides")
    assert "error" in r.json()





def _fsm_ctx(mm, conv_id, cfg):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg, conv_id=conv_id)


def _cfg_with_providers():
    return {
        "providers": [
            {"id": "deepseek", "api_key": "sk-a", "base_url": "https://api.deepseek.com/v1",
             "api_format": "chat_completions"},
            {"id": "opencode-go", "api_key": "sk-b", "base_url": "https://opencode.ai/zen/go/v1",
             "api_format": "chat_completions", "models": [{"name": "glm-5.2"}, {"name": "mimo-v2.5"}]},
        ],
        "roles": {
            "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "reasoning_effort": "high"},
            "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "reasoning_effort": ""},
        },
    }


def test_build_role_context_conv_override(monkeypatch):
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import build_role_context

    tmp = tempfile.mkdtemp(prefix="dc_rc_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()["id"]

    cfg = _cfg_with_providers()
    ctx = _fsm_ctx(mm, conv, cfg)

    
    rc = build_role_context("main", ctx)
    assert rc.model == "deepseek-v4-flash"
    assert rc.provider_id == "deepseek"
    assert rc.reasoning_effort == "high"

    
    mm.set_role_overrides(conv, {"main": {"provider_id": "opencode-go", "model": "glm-5.2", "reasoning_effort": "max"}})
    from backend.core.context import reset_turn_state

    reset_turn_state()  
    rc = build_role_context("main", ctx)
    assert rc.model == "glm-5.2"
    assert rc.provider_id == "opencode-go"
    assert rc.reasoning_effort == "max"
    assert rc.api_key == "sk-b"  

    
    rc = build_role_context("main", ctx, effort="low")
    assert rc.reasoning_effort == "low"

    
    mm.set_role_overrides(conv, {"main": {"reasoning_effort": "none"}})
    reset_turn_state()
    rc = build_role_context("main", ctx)
    assert rc.model == "deepseek-v4-flash"
    assert rc.provider_id == "deepseek"
    assert rc.reasoning_effort == "none"


def test_build_role_context_other_role_unaffected(monkeypatch):
    """A 角色的覆盖不影响 B 角色（worker 无覆盖 → config 值）。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import build_role_context

    tmp = tempfile.mkdtemp(prefix="dc_rc2_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()["id"]
    cfg = _cfg_with_providers()
    mm.set_role_overrides(conv, {"main": {"model": "glm-5.2"}})
    ctx = _fsm_ctx(mm, conv, cfg)
    rc = build_role_context("worker", ctx)
    assert rc.model == "deepseek-v4-flash"
    assert rc.reasoning_effort == "high"  





def test_subtask_credentials_conv_override(monkeypatch):
    from backend.tools.subtask_tool import _resolve_role_credentials

    cfg = _cfg_with_providers()
    overrides = {"worker": {"provider_id": "opencode-go", "model": "mimo-v2.5"}}

    
    model, api_key, base_url, api_format, provider_id = _resolve_role_credentials(cfg, "worker", overrides)
    assert model == "mimo-v2.5"
    assert provider_id == "opencode-go"
    assert api_key == "sk-b"

    
    model, api_key, base_url, api_format, provider_id = _resolve_role_credentials(cfg, "worker", None)
    assert model == "deepseek-v4-flash"
    assert provider_id == "deepseek"


def test_subtask_effort_conv_override(monkeypatch):
    """子会话档位回退链：会话覆盖 > config > 内置默认。"""
    import asyncio
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext
    from backend.tools.subtask_tool import SubtaskTool

    tmp = tempfile.mkdtemp(prefix="dc_sub_")
    mm = MemoryManager(data_dir=tmp)
    parent = mm.create_conversation()["id"]
    cfg = _cfg_with_providers()
    mm.set_role_overrides(parent, {"expert": {"reasoning_effort": "none"}})
    from backend.core.context import reset_turn_state

    reset_turn_state()  

    captured = {}

    async def run():
        ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                         conv_id=parent, user_message="x", workspace=tmp)
        from backend.core.context import set_request_context, reasoning_effort_var
        set_request_context(ws=None, llm_manager=None, memory=mm, config=cfg,
                            parent_conv_id=parent, workspace=tmp)
        tool = SubtaskTool()
        
        original = tool._stream_subtask

        async def fake_stream(*args, **kwargs):
            captured["effort"] = kwargs.get("reasoning_effort")
            from backend.tools.subtask_tool import ToolResult
            return ("done", {"total_tokens": 0}, [], "", None, "")

        tool._stream_subtask = fake_stream
        try:
            from backend.orchestration.delegate import delegate_depth_var, subtask_role_var
            tok1 = delegate_depth_var.set(0)
            tok2 = subtask_role_var.set("")
            try:
                result = await tool.execute(
                    ctx=ctx,
                    role="expert",
                    goal="写个接口",
                    known=[],
                    unknown=[],
                )
            finally:
                delegate_depth_var.reset(tok1)
                subtask_role_var.reset(tok2)
        finally:
            tool._stream_subtask = original
        assert result.success, result.message

    asyncio.run(run())
    
    assert captured["effort"] == "none", f"会话覆盖应生效: {captured}"
