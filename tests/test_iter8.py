"""test_iter8.py — 迭代 8 验收：成本打点与全量验收（M5 后半）。

覆盖：
1. 8-4 交付物收集：declare_deliverables 声明 → _finish_turn 落盘 state.deliverables →
   评审输入包非空（迭代 6 备注 3 欠账）
2. 8-1 预算确认 gate（75% 预警一次 / 100% 超限转确认 / 确认继续解除预算 / 修改停止）
3. 8-8 provider 降级链：重试配置消费 + 备用 provider 切换（fallback）→ 转人工
4. 8-11 失败三档：护栏拒绝不重试直接回注（guard 层）
5. 8-12 工具权限标签（read/write/command/web + 幂等标签，标签驱动只读判定）
6. 8-14 知识库 L0：索引 + FTS 检索（0 LLM）；L1 默认关零依赖、开启缺依赖自动回退 L0
7. 8-13 回放视图：trace 事件按 request_id 配对（llm_request/response）
8. 8-9 vision 通道：user 消息带 images → content 数组归一化
9. 8-3 REST：/api/stats 与 /api/budget（TestClient 冒烟）
"""
from conftest import api_headers
import asyncio
import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25},
    "checkpoint": {"enabled": False},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
}


class _Ws:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.Event().wait()


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st, _Ws()




class _DeliverLLM:
    """主链路：声明交付物（declare_deliverables）→ 完成。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        n_tool = sum(1 for m in messages if m.get("role") == "tool")
        if n_tool == 0:
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "tc-d1",
                "function": {"name": "declare_deliverables",
                             "arguments": json.dumps({"files": ["out/report.md"]})},
            }])
        else:
            yield ("text", "已完成，交付物为 out/report.md。")
        yield ("usage", usage)


def test_deliverables_collected_to_state():
    """声明交付物 → _finish_turn 落盘 state.deliverables（评审输入包前置）。"""
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import Gate, PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_i8_deliver_")
    mm, st, ws = _make_env(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", "生成报告", msg_type="normal")
    os.makedirs(os.path.join(tmp, "out"), exist_ok=True)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DeliverLLM(), config=_CFG,
                     conv_id=conv_id, user_message="生成报告", workspace=tmp)
    asyncio.run(step(state, ctx, st))
    
    if state.gate == Gate.WAIT_CONFIRM:
        ctx2 = FsmContext(websocket=ws, memory=mm, llm_manager=_DeliverLLM(), config=_CFG,
                          conv_id=conv_id, user_message="确认", workspace=tmp)
        asyncio.run(step(state, ctx2, st))
    assert any(d.replace("\\", "/").endswith("out/report.md") for d in state.deliverables), \
        "声明交付物应落盘 state.deliverables（8-4 欠账修复）"




def test_tool_permission_labels():
    """read/write/command/web 标签 + 幂等标签（§12#48，标签驱动）。"""
    from backend.tools import tool_registry

    labels = {t.name: (sorted(t.permissions), t.idempotent) for t in tool_registry._tools.values()}
    assert labels["file_read"][0] == ["read"]
    assert labels["apply_patch"][0] == ["write"]
    assert labels["command"][0] == ["command"] and labels["command"][1] is False
    assert labels["web_fetch"][0] == ["read", "web"]
    assert labels["delegate"][0] == ["write"]
    assert labels["request_review"][0] == ["write"]
    
    def _ro(perms):
        return "write" not in perms and "command" not in perms
    assert _ro(labels["file_read"][0]) and not _ro(labels["apply_patch"][0])
    assert not _ro(labels["command"][0])




class _FakeOpenAIError(Exception):
    def __init__(self, status):
        self.status_code = status


def test_retry_settings_consumed():
    """llm_retry 配置消费（窗口/退避参数化；次数上限 max_attempts 已退役）。"""
    from backend.llm.client import LLMManager

    mgr = LLMManager()
    mgr.configure(retry_cfg={"retry_window_s": 30.0, "backoff_base_s": 0.1, "backoff_max_s": 0.5})
    window, base, cap = mgr._retry_settings()
    assert window == 30.0 and base == 0.1 and cap == 0.5


def test_no_fallback_resolver_removed():
    """备用 provider 降级链已删除（2026-10-10 拍板）：_resolve_fallbacks 不再存在。"""
    from backend.llm.client import LLMManager

    mgr = LLMManager()
    mgr.configure(
        providers=[
            {"id": "a", "base_url": "https://a.example/v1", "api_key": "k1"},
            {"id": "b", "base_url": "https://b.example/v1", "api_key": "k2"},
        ],
        retry_cfg={"retry_window_s": 1.0},
    )
    assert not hasattr(mgr, "_resolve_fallbacks"), "备用 provider 降级链应已删除"


def test_guard_rejection_no_retry():
    """评审一次制：第 2 次调用被护栏 0-token 拒绝并反向提示（不重试直接回注）。"""
    from backend.orchestration.anchors import _request_review_guard
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="g1")
    state.review_counter = {"deliverable:x": 1}

    class _Ctx:
        config = {"guards": {"review_max_count": 1}}

    ok, reason = asyncio.run(_request_review_guard(state, _Ctx(), {"kind": "deliverable", "target": "x"}))
    assert not ok
    assert "已评审过" in reason and "再次调用直接拒绝" in reason




def test_kb_l0_index_and_search():
    """L0 索引 + FTS 检索（0 LLM）；L1 默认关零依赖。"""
    from backend.knowledge.indexer import KnowledgeIndexer

    tmp = tempfile.mkdtemp(prefix="dc_i8_kb_")
    idx = KnowledgeIndexer(tmp)
    with open(os.path.join(tmp, "guide.md"), "w", encoding="utf-8") as f:
        f.write("# 项目指南\n\n提交信息必须遵循 conventional commits 规范。\n\n## 测试\n\n跑 pytest 前先装依赖。")
    r = idx.index_document(os.path.join(tmp, "guide.md"))
    assert r["indexed"] and r["changed"]
    
    r2 = idx.index_document(os.path.join(tmp, "guide.md"))
    assert r2["changed"] is False
    hits = idx.search("conventional commits")
    assert hits and "conventional commits" in hits[0]["snippet"]
    
    assert idx.vector is None
    info = idx.enable_semantic({"semantic_enabled": True})
    assert info["status"] in ("dep_missing", "ready", "error"), "L1 状态应可见（缺依赖/就绪/失败均可，失败自动回退 L0）"
    
    assert idx.search("pytest")




def test_replay_conversation_pairs_llm_calls(monkeypatch):
    """trace 回放：llm_request/response 按 request_id 配对成 turn。"""
    import sqlite3

    import backend.trace as tr

    tmp = tempfile.mkdtemp(prefix="dc_i8_replay_")
    conn = sqlite3.connect(os.path.join(tmp, "trace.db"))
    conn.executescript(tr._TRACE_TABLE_SQL)
    monkeypatch.setattr(tr, "_get_db", lambda: conn)
    tr._enabled = True
    tr._full_payload = True
    tr._buffers.clear()
    tr._seq.clear()
    tr.trace_event(
        "llm_request", conv_id="r1", request_id="rq1",
        messages=[{"role": "user", "content": "hi"}], model="m1",
    )
    tr.trace_event(
        "llm_response", conv_id="r1", request_id="rq1",
        content="hello", reasoning="think", tool_calls=[], usage={"total_tokens": 5},
        elapsed_ms=12,
    )
    tr._write_batch(tr._drain())  
    rep = tr.replay_conversation("r1")
    turns = rep["turns"]
    llm_turns = [t for t in turns if t.get("request_id") == "rq1"]
    assert llm_turns, "回放应包含 LLM turn"
    assert llm_turns[0]["response_text"] == "hello"
    assert llm_turns[0]["messages"][0]["content"] == "hi"
    conn.close()




def test_messages_with_images_normalized():
    """user 消息带 images → content 数组（text + image_url）；无图零侵入。"""
    from backend.llm.client import _messages_with_images

    msgs = [{"role": "user", "content": "看图", "images": ["data:image/png;base64,AAA"]}]
    out = _messages_with_images(msgs)
    assert isinstance(out[0]["content"], list)
    assert out[0]["content"][0] == {"type": "text", "text": "看图"}
    assert out[0]["content"][1]["type"] == "image_url"
    assert out[0]["content"][1]["image_url"]["url"].startswith("data:image")
    
    plain = _messages_with_images([{"role": "user", "content": "x"}])
    assert plain[0]["content"] == "x"
    
    assert "images" not in out[0]




def test_api_stats_and_budget():
    """REST：/api/stats 对账数据 + /api/budget 读写（TestClient）。"""
    from fastapi.testclient import TestClient
    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i8_rest_")
    
    main_mod.memory = None
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    
    
    r = client.get("/api/stats", params={"conv_id": "x"})
    assert r.status_code == 404
    r2 = client.put("/api/budget", json={"conv_id": "x", "budget": 5})
    assert r2.status_code == 200


def test_api_stats_conversation_without_pipeline_state():
    """2026-08-09 事故回归：会话存在（conversations 表）但 pipeline_state 缺失
    （turn 中途 WebSocket 断连，step 尾部 save 未执行）→ /api/stats 返回 200 空
    对账结构，而非 200+{error:"会话不存在"}（后者被前端当 stats 渲染崩溃白屏）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_i8_stats_")
    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None  

    conv = mm.create_conversation()
    conv_id = conv["id"]

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/stats", params={"conv_id": conv_id})
    assert r.status_code == 200, "会话存在时不得误报会话不存在"
    data = r.json()
    assert "error" not in data
    assert data["cost_total"] == 0
    assert data["tokens_total"] == 0
    assert data["review"]["plan_review_verdicts"] == []
    assert data["anchor_stats"] == {}
    assert data["checkpoint"] == {}
    assert data["deliverables"] == []

    
    r2 = client.get("/api/stats", params={"conv_id": "no-such-conv"})
    assert r2.status_code == 404
