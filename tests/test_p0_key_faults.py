# -*- coding: utf-8 -*-
"""第一批测试计划 #3：api key 异常故障注入（缺口 C8/P2，E8）。

注意：config 模块级 `_config_cache` 跨测试共享（mtime 失效隔离）——
本文件用例为串行执行设计（pytest 默认），xdist 并行会互相污染。

覆盖：
1. 删 config key → LLM 调用报错可归因到 key（"未配置 API Key"，非笼统网络错）
2. 坏 key（401/authentication）→ 报错归因 "API Key 无效或已过期"
3. key 带换行符 `\n` → 配置存取/凭证解析/调用链不崩溃
4. 修复后重试生效（恢复路径 100%）
5. config.json 损坏 → .bak 回退保留旧 key；损坏且无备份 → 回退默认并重建
6. 端到端（chat_fsm）：删 key → error 事件 + pipeline_abort(llm_error)；修复 → done

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import json
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "checkpoint": {"enabled": False},
    "context": {"reset_fold_turns": 3, "reset_fold_keep_recent": 2, "compress_turns": 100},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [
        {"id": "deepseek", "api_key": "sk-good", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}
    ],
    "scene_router": {"enabled": True, "rules": [], "default_expertise": ["encyclopedia"], "default_skill": "q-and-a",
                     "fallback_llm": {"enabled": False}},
}




def test_friendly_error_maps_key_issues():
    from backend.orchestration.role_runner import _friendly_error_text

    
    for msg in ("No API key provided.", "Missing credentials.", "openai.AuthenticationError: missing credentials"):
        text = _friendly_error_text(ValueError(msg), "main")
        assert "API Key" in text and "未配置" in text, f"{msg!r} 应归因到未配置 key，实际: {text}"

    
    for msg in ("Error code: 401 - Invalid API key provided",
                "unauthorized: authentication failed",
                "401 Unauthorized"):
        text = _friendly_error_text(RuntimeError(msg), "main")
        assert "API Key" in text and "无效" in text, f"{msg!r} 应归因到 key 无效，实际: {text}"

    
    assert "API Key" not in _friendly_error_text(TimeoutError("timed out"), "main")
    assert "API Key" not in _friendly_error_text(RuntimeError("404 not found"), "main")
    assert "API Key" not in _friendly_error_text(RuntimeError("connection refused"), "main")




def _cfg_dir(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_p0_key_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.config import load_config, save_config
    return tmp, load_config, save_config


def test_config_delete_key_and_restore(monkeypatch):
    tmp, load_config, save_config = _cfg_dir(monkeypatch)
    cfg = load_config()
    cfg["providers"][0]["api_key"] = "sk-original-123456"
    save_config(cfg)

    
    cfg2 = load_config()
    cfg2["providers"][0]["api_key"] = ""
    save_config(cfg2)
    cfg3 = load_config()
    assert cfg3["providers"][0]["api_key"] == ""

    
    cfg4 = load_config()
    cfg4["providers"][0]["api_key"] = "sk-fixed-123456"
    save_config(cfg4)
    cfg5 = load_config()
    assert cfg5["providers"][0]["api_key"] == "sk-fixed-123456", "修复后重试应生效"

    
    assert os.path.exists(os.path.join(tmp, "config.json.bak"))


def test_config_key_with_newline_no_crash(monkeypatch):
    """key 带换行符 `\n`：存取与凭证解析不崩溃、不丢失（json.dump 会转义存储）。"""
    tmp, load_config, save_config = _cfg_dir(monkeypatch)
    cfg = load_config()
    cfg["providers"][0]["api_key"] = "sk-line\nbreak-1234"
    save_config(cfg)

    cfg2 = load_config()
    key = cfg2["providers"][0]["api_key"]
    assert "sk-line" in key, "换行 key 不应丢失"
    assert key == "sk-line\nbreak-1234"

    
    from backend.llm.providers import resolve_provider_credentials
    model, api_key, base_url, api_format = resolve_provider_credentials(
        cfg2["providers"], "deepseek", "deepseek-v4-flash")
    assert api_key == "sk-line\nbreak-1234"
    assert model == "deepseek-v4-flash"


def test_config_corrupt_fallback_bak_keeps_key(monkeypatch):
    """config.json 损坏 → 回退 .bak 备份，旧 key 保留（S-7）。"""
    tmp, load_config, save_config = _cfg_dir(monkeypatch)
    cfg = load_config()
    cfg["providers"][0]["api_key"] = "sk-bak-keep-123456"
    save_config(cfg)

    
    with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
        f.write('{"providers": [{"id": "deepseek", "api_key": "sk-')

    cfg2 = load_config()
    keys = [p.get("api_key") for p in cfg2.get("providers", []) if p.get("id") == "deepseek"]
    assert "sk-bak-keep-123456" in keys, "损坏后应从 .bak 回退并保留旧 key"


def test_config_corrupt_no_bak_fallback_default(monkeypatch):
    """config.json 损坏且无 .bak → 回退默认配置并重建（不抛异常打断 chat 流）。"""
    tmp, load_config, save_config = _cfg_dir(monkeypatch)
    save_config(load_config())

    cfg_path = os.path.join(tmp, "config.json")
    bak_path = cfg_path + ".bak"
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write("{broken json!!")
    os.remove(bak_path)

    cfg2 = load_config()  
    assert isinstance(cfg2, dict) and cfg2.get("providers"), "应回退默认配置并重建"
    assert os.path.exists(cfg_path)




class _KeyFaultLLM:
    """按 api_key 值模拟故障：sk-good 正常；空 → 未配置；sk-bad → 401。"""

    def __init__(self):
        self.calls = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls.append(api_key)
        if not api_key:
            raise ValueError("No API key provided.")
        if api_key == "sk-bad":
            raise RuntimeError("Error code: 401 - Invalid API key provided")
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "已完成：任务已完成。")
        yield ("usage", usage)


class _Ws:
    def __init__(self, content):
        self.sent = []
        
        
        self._msgs = [
            {"type": "chat", "conversation_id": "conv-key-1", "content": content},
            {"type": "chat", "conversation_id": "conv-key-1", "content": "确认"},
            {"type": "chat", "conversation_id": "conv-key-1", "content": "确认"},
            {"type": "chat", "conversation_id": "conv-key-1", "content": "确认"},
        ]

    async def accept(self):
        pass

    async def receive_json(self):
        if self._msgs:
            return self._msgs.pop(0)
        from starlette.websockets import WebSocketDisconnect
        raise WebSocketDisconnect()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


def _drive(monkeypatch, cfg, content="登录接口怎么设计"):
    import backend.main as main_mod
    from backend.main import chat_fsm
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_p0_key_e2e_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _KeyFaultLLM())
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)

    ws = _Ws(content)
    asyncio.run(chat_fsm(ws))
    return ws


def test_e2e_missing_key_reports_and_recovers(monkeypatch):
    
    cfg = json.loads(json.dumps(_CFG))
    cfg["providers"][0]["api_key"] = ""

    ws = _drive(monkeypatch, cfg)
    errs = [e for e in ws.sent if e.get("type") == "error"]
    assert errs, "删 key 应推 error 事件"
    assert "未配置 API Key" in errs[0].get("content", ""), f"应归因到 key 未配置，实际: {errs[0].get('content')}"
    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert aborts and aborts[0].get("abort_reason") == "llm_error", "应置 ABORT(llm_error)"
    
    assert "missing" not in errs[0].get("content", "").lower()

    
    cfg["providers"][0]["api_key"] = "sk-good"
    ws2 = _drive(monkeypatch, cfg)
    assert any(e.get("type") == "done" for e in ws2.sent), "修复 key 后重试应正常完成"
    assert not any(e.get("type") == "error" for e in ws2.sent)


def test_e2e_bad_key_reports_invalid(monkeypatch):
    cfg = json.loads(json.dumps(_CFG))
    cfg["providers"][0]["api_key"] = "sk-bad"

    ws = _drive(monkeypatch, cfg)
    errs = [e for e in ws.sent if e.get("type") == "error"]
    assert errs, "坏 key 应推 error 事件"
    assert "API Key 无效" in errs[0].get("content", ""), f"应归因到 key 无效，实际: {errs[0].get('content')}"
    assert any(e.get("type") == "pipeline_abort" and e.get("abort_reason") == "llm_error" for e in ws.sent)


def test_e2e_key_with_newline_no_crash(monkeypatch):
    """key 带换行符 → 完整 chat 流不崩溃（fake LLM 直接消费该 key）。"""
    cfg = json.loads(json.dumps(_CFG))
    cfg["providers"][0]["api_key"] = "sk-good\nwith-newline"

    ws = _drive(monkeypatch, cfg)
    assert any(e.get("type") == "done" for e in ws.sent), "带换行 key 的调用链不应崩溃"
    assert not any(e.get("type") == "error" for e in ws.sent)
