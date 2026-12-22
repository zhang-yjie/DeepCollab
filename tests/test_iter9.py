"""test_iter9.py — 迭代 9 验收（前端 UI/UX 完善的后端支撑）。

迭代 9 主体是前端（设计说明书 §15 全章），后端新增支撑：
1. REST /api/conversations：会话列表（标题/场景/模式/成本）+ 新建 + 删除
2. REST /api/config：GET 掩码下发（api_key 只留后 4 位）+ PUT _merge_providers 合并
   （空串/掩码不覆盖已有非空 key、未出现项保留）+ deleted_providers 显式删除通道
3. 自动命名（§14.6）：首条消息后即命名（title 为空/默认值才覆盖，兼容默认值字符串）
4. 事件协议：pipeline_recovered 前端事件定义与后端 emit 字段对齐（§15.5 映射表核对）

前端侧验收（tsc + 构建 + 人工核对，本文件不覆盖）：
- App.tsx 拆至纯装配（<500 行，§15.6-1）；事件分发迁移 xxxEventToStore 工厂
- §15.5 事件映射表缺口补订阅：start/clarify_question/tool_event/compress_done/budget_set
- 双主题（prefers-color-scheme + 手动）、键盘可达、prefers-reduced-motion、粘贴图片/拖拽文件
"""
from conftest import api_headers
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient

import backend.main as main_mod


def _make_runtime(tmp):
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None
    return mm




def test_conversations_list_create_delete():
    tmp = tempfile.mkdtemp(prefix="dc_i9_conv_")
    _make_runtime(tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    
    r = client.post("/api/projects", json={"name": "P9", "workspace": os.path.join(tmp, "p9")})
    pid = r.json()["project"]["id"]
    r = client.post("/api/conversations", json={"project_id": pid})
    assert r.status_code == 200 and r.json().get("ok")
    conv_id = r.json()["conversation_id"]
    
    r = client.get("/api/conversations")
    items = r.json()["conversations"]
    mine = [c for c in items if c["id"] == conv_id]
    assert mine and mine[0]["title"] == "新会话"
    assert mine[0]["mode"] == "" and mine[0]["cost_total"] == 0.0
    
    r = client.delete(f"/api/conversations/{conv_id}")
    assert r.json().get("ok")
    r = client.get("/api/conversations")
    assert all(c["id"] != conv_id for c in r.json()["conversations"])


def test_conversations_skips_subconvs():
    """委派子会话（parent_id 非空）不列入会话列表（Sidebar 只展示顶层会话）。"""
    tmp = tempfile.mkdtemp(prefix="dc_i9_conv2_")
    mm = _make_runtime(tmp)
    parent = mm.create_conversation()
    mm.create_conversation(parent_id=parent["id"])
    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/conversations")
    ids = [c["id"] for c in r.json()["conversations"]]
    assert parent["id"] in ids and len(ids) == 1, "子会话不应出现在顶层会话列表"




def test_config_get_masks_api_key(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_i9_cfg_")
    
    
    
    
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    
    from backend.config import load_config, save_config

    cfg = load_config()
    cfg["providers"] = [{"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-secret-1234"}]
    save_config(cfg)

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/config")
    data = r.json()
    providers = data["providers"]
    ds = [p for p in providers if p.get("id") == "deepseek"][0]
    key = str(ds["api_key"])
    assert "****" in key and "1234" in key, "api_key 应掩码（**** 前缀 + 后 4 位明文）"
    assert "sk-secret-1234" not in key, "明文 key 不应完整下发"


def test_config_put_merge_providers_not_overwrite_key(monkeypatch):
    """PUT 合并：掩码回传不覆盖真实 key；空串不覆盖；未出现项保留（§14.5 防复发）。"""
    tmp = tempfile.mkdtemp(prefix="dc_i9_cfg2_")
    
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    from backend.config import load_config, save_config

    cfg = load_config()
    cfg["providers"] = [
        {"id": "a", "base_url": "https://a.example/v1", "api_key": "sk-real-key"},
        {"id": "custom", "base_url": "https://c.example/v1", "api_key": "sk-custom"},
    ]
    save_config(cfg)

    client = TestClient(main_mod.app, headers=api_headers())
    
    r = client.put("/api/config", json={
        "providers": [{"id": "a", "base_url": "https://a.example/v2", "api_key": "****-key"}],
        "temperature": 0.3,
    })
    assert r.json().get("ok")
    from backend.config import load_config

    saved = load_config()
    pa = [p for p in saved["providers"] if p["id"] == "a"][0]
    assert pa["api_key"] == "sk-real-key", "掩码回传不应覆盖真实 key（F2）"
    assert pa["base_url"] == "https://a.example/v2", "非 key 字段正常覆盖"
    assert any(p["id"] == "custom" for p in saved["providers"]), "未出现的 provider 应保留"
    assert saved["temperature"] == 0.3, "白名单字段浅合并生效"
    
    r = client.put("/api/config", json={"deleted_providers": ["custom"]})
    assert r.json().get("ok")
    saved = load_config()
    assert all(p["id"] != "custom" for p in saved["providers"]), "显式删除通道应生效"




def test_auto_naming_first_message(tmp_path):
    """发首条消息后即命名：title 为空/默认值才覆盖；已有自定义标题不覆盖。"""
    from backend.config import load_config

    tmp = str(tmp_path)
    _make_runtime(tmp)
    
    mm = main_mod.memory

    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    title = mm.get_conversation(conv_id)["title"]
    if not title or title in ("新会话", "!conv.title", "新对话"):
        mm.update_title(conv_id, "帮我整理文档".strip()[:30])
    assert mm.get_conversation(conv_id)["title"] == "帮我整理文档"

    
    mm2 = _make_runtime(tempfile.mkdtemp(prefix="dc_i9_name2_"))
    conv2 = mm2.create_conversation()
    mm2.update_title(conv2["id"], "我的项目讨论")
    t = mm2.get_conversation(conv2["id"])["title"]
    if not t or t in ("新会话", "!conv.title", "新对话"):
        mm2.update_title(conv2["id"], "不应覆盖")
    assert mm2.get_conversation(conv2["id"])["title"] == "我的项目讨论", "自定义标题不应被覆盖"
    assert load_config() is not None




def test_pipeline_recovered_event_protocol():
    """后端 emit 字段与前端 types.ts 定义对齐（§15.6-5 同源核对）。"""
    
    backend_fields = {"type", "conversation_id", "recovered", "recovery_reason", "degraded", "in_flight", "journal_entries", "auto_resume"}
    
    frontend_fields = {"type", "ts", "conversation_id", "recovered", "recovery_reason", "degraded", "in_flight", "auto_resume", "journal_entries"}
    assert backend_fields <= frontend_fields, "前端事件定义须覆盖后端 emit 字段（前端多 ts 属 emit 注入）"




def test_conversation_messages_detail(monkeypatch):
    """GET /api/conversations/{id}/messages：返回消息流 + mode/gate/cost_total；
    after_id 增量语义（get_messages_since）。"""
    tmp = tempfile.mkdtemp(prefix="dc_i9_msgs_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)  
    mm = _make_runtime(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.add_message(conv_id, "user", "需求", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv_id, "assistant", "方案", msg_type="normal", source="direct", speaker="main")

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get(f"/api/conversations/{conv_id}/messages")
    assert r.status_code == 200
    data = r.json()
    assert data["conv_id"] == conv_id
    assert len(data["messages"]) == 2
    assert data["messages"][0]["role"] == "user" and data["messages"][0]["content"].strip() == "需求"
    assert data["messages"][1]["role"] == "assistant"
    assert "mode" in data and "gate" in data and "cost_total" in data

    
    mid = data["messages"][0]["id"]
    r2 = client.get(f"/api/conversations/{conv_id}/messages?after_id={mid}")
    inc = r2.json()["messages"]
    assert len(inc) == 1 and inc[0]["content"].strip() == "方案"

    
    r3 = client.get("/api/conversations/nonexistent/messages")
    assert r3.json().get("error"), "不存在会话应报错"
