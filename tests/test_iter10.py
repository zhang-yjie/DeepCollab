"""test_iter10.py — 迭代 10 验收：场景更名 + 按场景大文档阅读策略（v3.15）。

覆盖（详细设计 05 §5 测试设计表 + 迭代计划任务清单）：
1. 更名回归：rules 命中新名；fallback scenes 白名单新名；存量 expertise='商务办公' 归一
2. 关键词冲突三用例：`整理这几份文档`→文档整理、`学习这份资料`→知识充电、`帮我读文档`→知识充电
3. 四档分级（S/M/L/XL 边界）：classify_size 机械判定 0 LLM
4. 分批 token 预算：_split_batches 批数 = ceil(估算tokens / batch_tokens)，单批 ≤ batch_tokens×0.8
5. 六策略注册齐全 + 批 goal 构造（策略提示词 / 行区间 / 产物上限）
6. reading_notes 持久化：append → 回读 → 常驻注入（v3.74：按需匹配退役，
   存在笔记即注入全部；msg_type='reading'）→ 压缩后列仍在、注入消息并入总摘要（归档）
7. 评审侧复用：长交付物评审输入包注入阅读笔记（一次制计数不破坏）
8. 阅读方式校验：M/L 档 file_read(full=true) 降级为结构摘要 + 管线提示（幂等）；
   XL 档拒绝；S 档小文件全文不受影响
9. read_document 端到端：S 全文 / M 单轮委派 / L 分批 + reading_progress(i/n) +
   批数护栏拒绝 / XL 拒绝；reading_notes 落库
"""
import asyncio
import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)




_READING_CFG = {
    "reading": {
        "direct_chars": 1000,
        "strategy_chars": 2000,
        "batch_tokens": 600,
        "max_strategy_chars": 4000,
        "default_strategy": "fallback",
        "fallback_summary_chars": 2000,
        "max_batches": 5,
    },
}


class _Ws:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.Event().wait()


def _make_memory(tmp):
    from backend.memory.store import MemoryManager

    return MemoryManager(data_dir=tmp)


def _write_doc(tmp, name, chars, prefix="第%d章 测试内容 "):
    """生成指定字符数的中文测试文档（每 50 字符换行，便于按行分批）。"""
    path = os.path.join(tmp, name)
    text = ""
    i = 1
    while len(text) < chars:
        text += prefix % i
        i += 1
    text = text[:chars]
    text = "\n".join(text[i:i + 50] for i in range(0, len(text), 50))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _set_reading_ctx(tmp, mm, conv_id, ws=None, cfg=None):
    """设置阅读管线所需 ContextVar（read_document / file_read 消费）。"""
    from backend.core.context import config_var, memory_var, parent_conv_id_var, workspace_var, ws_var

    config_var.set(cfg or dict(_READING_CFG))
    workspace_var.set(tmp)
    memory_var.set(mm)
    parent_conv_id_var.set(conv_id)
    ws_var.set(ws or _Ws())




def test_rename_full_chain():
    """更名全链路：SCENE_META 新名 + 读取侧归一（skill 相关断言已随机制退役删除）。"""
    from backend.agents.scene_router import SCENE_META, _normalize_scene

    
    assert "文档整理" in SCENE_META and "知识充电" in SCENE_META
    assert "商务办公" not in SCENE_META and "阅读学习" not in SCENE_META
    
    assert SCENE_META["文档整理"]["expertise"] == ["office"]
    assert SCENE_META["知识充电"]["expertise"] == ["deep-learning"]
    
    assert _normalize_scene("商务办公") == "文档整理"
    assert _normalize_scene("阅读学习") == "知识充电"
    assert _normalize_scene("文档整理") == "文档整理"




def test_classify_size_four_tiers():
    """S/M/L/XL 四档机械分级（0 LLM，系统权威）。"""
    from backend.reading import classify_size

    cfg = dict(_READING_CFG)
    assert classify_size(1000, cfg) == "S"      
    assert classify_size(999, cfg) == "S"
    assert classify_size(1001, cfg) == "M"      
    assert classify_size(2000, cfg) == "M"      
    assert classify_size(2001, cfg) == "L"      
    assert classify_size(4000, cfg) == "L"      
    assert classify_size(4001, cfg) == "XL"     


def test_split_batches_token_budget():
    """分批按 _estimate_tokens 估算（中文 1.0×1.8 系数），单批 ≤ batch_tokens×0.8。"""
    from backend.memory.store import _estimate_tokens
    from backend.reading import _split_batches

    lines = ["第%d章 测试内容填充" % i for i in range(1, 500)]
    batch_tokens = 600
    batches = _split_batches(lines, batch_tokens)
    assert len(batches) > 1, "500 行文档应分成多批"
    for start, end, est in batches:
        assert est <= int(batch_tokens * 0.8) + max(1, _estimate_tokens(lines[-1])), \
            f"单批估算 {est} 应 ≤ batch_tokens×0.8（含行粒度超预算容忍）"
        assert start <= end and start >= 1
    
    assert batches[0][0] == 1 and batches[-1][1] == len(lines)
    
    total_est = sum(max(1, _estimate_tokens(l)) for l in lines)
    import math

    assert len(batches) == math.ceil(total_est / int(batch_tokens * 0.8))


def test_max_batches_guard(tmp_path):
    """批数护栏：超过 max_batches 拒绝（05 §4-P2-2）——分批逻辑自身保证。"""
    from backend.memory.store import _estimate_tokens
    from backend.reading import _split_batches

    lines = ["第%d章 测试内容" % i for i in range(1, 300)]
    batches = _split_batches(lines, 600)
    assert len(batches) > 1, "300 行文档按 600 token/批应分出多批"
    total_est = sum(max(1, _estimate_tokens(l)) for l in lines)
    import math

    assert len(batches) == math.ceil(total_est / int(600 * 0.8))




def test_six_strategies_registered():
    """六策略注册齐全 + 场景默认绑定 + 知识充电意图消歧。"""
    from backend.agents.scene_router import SCENE_META, resolve_reading_strategy
    from backend.reading import SCENE_DEFAULT_STRATEGY, STRATEGY_PROMPTS

    strategies = {"code_map", "story_bible", "notes_cards", "rolling_memo", "progressive", "fallback"}
    assert strategies == set(STRATEGY_PROMPTS.keys())
    
    assert SCENE_META["软件开发"]["reading_strategy"] == "code_map"
    assert SCENE_META["文学创作"]["reading_strategy"] == "story_bible"
    assert SCENE_META["文档整理"]["reading_strategy"] == "notes_cards"
    assert SCENE_META["头脑风暴"]["reading_strategy"] == "rolling_memo"
    assert SCENE_META["知识充电"]["reading_strategy"] == "progressive"
    assert SCENE_META["知识问答"]["reading_strategy"] == "fallback"
    assert SCENE_DEFAULT_STRATEGY["软件开发"] == "code_map"
    
    assert resolve_reading_strategy("知识充电", None, "") == "progressive"
    assert resolve_reading_strategy("知识充电", None, "整理这份文档") == "notes_cards"
    assert resolve_reading_strategy("文档整理", None, "") == "notes_cards"
    
    assert resolve_reading_strategy("未知场景", {"reading": {"default_strategy": "fallback"}}, "") == "fallback"


def test_batch_goal_contains_strategy_and_range():
    """批 goal 构造：策略提示词 + 行区间 + 产物上限（子会话执行依据）。"""
    from backend.reading import _build_batch_goal

    goal = _build_batch_goal("doc.md", 10, 50, 500, "progressive", 2000, _READING_CFG)
    assert "progressive" in goal or "渐进式精读" in goal
    assert "第 10-50 行" in goal and "共 500 行" in goal
    assert "≤2000 字符" in goal or "2000" in goal
    assert "file_read(path, start_line=..., end_line=...)" in goal




def test_reading_notes_persist_and_inject(tmp_path):
    """append → 回读 → 常驻注入（v3.74：按需匹配退役，存在笔记即注入全部）。"""
    from backend.core.context import config_var
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, _inject_reading_notes
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.append_reading_notes(conv_id, "docs/manual.md", "progressive", "第一章要点：A；第二章要点：B", batches=2)
    notes = mm.get_reading_notes(conv_id)
    assert len(notes) == 1 and notes[0]["file"] == "docs/manual.md"
    assert notes[0]["batches"] == 2
    
    mm.append_reading_notes(conv_id, "docs/manual.md", "progressive", "第三章要点：C", batches=1)
    notes = mm.get_reading_notes(conv_id)
    assert len(notes) == 1 and notes[0]["batches"] == 3
    assert "第三章要点：C" in notes[0]["notes"]
    
    state = PipelineState(conv_id=conv_id)
    ctx = FsmContext(websocket=_Ws(), memory=mm, llm_manager=None, config={},
                     conv_id=conv_id, user_message="manual.md 的第二章讲了什么？")
    injected = _inject_reading_notes(state, ctx)
    assert injected and "第一章要点：A" in injected and "第三章要点：C" in injected
    
    ctx2 = FsmContext(websocket=_Ws(), memory=mm, llm_manager=None, config={},
                      conv_id=conv_id, user_message="今天天气如何")
    injected2 = _inject_reading_notes(state, ctx2)
    assert injected2 and "第一章要点：A" in injected2, "常驻：未提及文件名也应注入"
    
    ctx3 = FsmContext(websocket=_Ws(), memory=mm, llm_manager=None, config={},
                      conv_id=conv_id, user_message="")
    injected3 = _inject_reading_notes(state, ctx3)
    assert injected3 and "第一章要点：A" in injected3, "常驻：无用户消息也应注入"


def test_reading_notes_survive_compression(tmp_path):
    """压缩协同（05 §3.5）：注入的 reading 消息并入总摘要（归档），列永久保留。"""
    from backend.core.context import config_var
    from backend.memory.store import MemoryManager

    tmp = str(tmp_path)
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    
    config_var.set({"context": {"compress_turns": 1, "compress_ratio": 0.5, "max_context_tokens": 600000,
                               "summary_pyramid": False}})
    for i in range(2):
        mm.add_message(conv_id, "user" if i % 2 == 0 else "assistant", f"对话内容 {i}", msg_type="normal")
    mm.add_message(conv_id, "system", "[阅读笔记 doc.md]\n要点A", msg_type="reading")
    for i in range(2, 5):
        mm.add_message(conv_id, "user" if i % 2 == 0 else "assistant", f"对话内容 {i}", msg_type="normal")
    mm.append_reading_notes(conv_id, "doc.md", "fallback", "要点A（工作记忆）", batches=1)
    summary = asyncio.run(mm.compress_if_needed(conv_id))
    assert summary is not None, "turns=1 时应触发压缩"
    
    notes = mm.get_reading_notes(conv_id)
    assert notes and notes[0]["notes"] == "要点A（工作记忆）"
    
    rows = mm.conn.execute(
        "SELECT msg_type FROM messages WHERE conversation_id = ?", (conv_id,)
    ).fetchall()
    types = [r[0] for r in rows]
    assert "reading" not in types, "reading 消息应随压缩并入总摘要（msg_type 不再为 reading）"
    assert "summary" in types, "压缩应产出总摘要"
    assert "archived" in types, "被压缩消息应归档标记"




def test_review_input_injects_reading_notes(tmp_path):
    """长交付物评审：输入包注入阅读笔记（消化产物），不含执行细节。"""
    from backend.core.context import config_var
    from backend.memory.store import MemoryManager
    from backend.orchestration.anchors import build_review_input
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.append_reading_notes(conv_id, "out/big.md", "notes_cards", "要点卡：概念X + 关系Y", batches=3)
    state = PipelineState(conv_id=conv_id)
    state.deliverables = [os.path.join(tmp, "out", "big.md")]
    ctx = FsmContext(websocket=_Ws(), memory=mm, llm_manager=None, config={},
                     conv_id=conv_id, user_message="")
    pack = build_review_input(state, "deliverable", ctx)
    assert "交付物清单" in pack
    assert "交付物阅读笔记" in pack and "要点卡：概念X + 关系Y" in pack
    
    state2 = PipelineState(conv_id=conv_id)
    state2.deliverables = ["out/other.md"]
    pack2 = build_review_input(state2, "deliverable", ctx)
    assert "交付物阅读笔记" not in pack2
    
    from backend.orchestration.anchors import _request_review_guard

    state3 = PipelineState(conv_id=conv_id)
    class _Ctx:
        config = {"guards": {"review_max_count": 1}}
    ok, reason = asyncio.run(_request_review_guard(state3, _Ctx(), {"kind": "deliverable", "target": "x"}))
    assert ok and reason == ""




def test_file_read_token_limit_enforcement(tmp_path):
    """v3.85：file_read 按 token（utf-8 字节/4，阈值 8000）统计——
    小文件全文；超限整读报错并引导 read_large_file；行区间精确读放行；
    超大行区间报错要求缩小。"""
    from backend.tools.file_tools import FileReadTool

    tmp = str(tmp_path)
    _set_reading_ctx(tmp, None, "r1", cfg={"reading": {"max_strategy_chars": 5000000}})
    tool = FileReadTool()

    
    s_path = _write_doc(tmp, "small.md", 500)
    r = asyncio.run(tool.execute(path=os.path.basename(s_path)))
    assert r.success
    assert len((r.data or {}).get("content", "").replace("\n", "")) == 500

    
    big_path = _write_doc(tmp, "big.md", 100000)
    r1 = asyncio.run(tool.execute(path=os.path.basename(big_path)))
    assert not r1.success
    assert "read_large_file" in r1.message and "8000" in r1.message

    
    r3 = asyncio.run(tool.execute(path=os.path.basename(big_path), start_line=1, end_line=10))
    assert r3.success and "1:" in (r3.data or {}).get("content", "")

    
    r4 = asyncio.run(tool.execute(path=os.path.basename(big_path), start_line=1, end_line=100000))
    assert not r4.success and "缩小" in r4.message




def test_read_document_s_tier_returns_full(tmp_path):
    """S 档：直接全文返回，不委派子会话。"""
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    _set_reading_ctx(tmp, _make_memory(tmp), "r-s")
    tool = ReadDocumentTool()
    s_path = _write_doc(tmp, "tiny.md", 500)
    result = asyncio.run(tool.execute(path=os.path.basename(s_path)))
    assert result.success
    data = result.data
    assert data["tier"] == "S" and len(data["content"].replace("\n", "")) == 500


def test_read_document_xl_rejected(tmp_path):
    """XL 档：拒绝 + 提示（超大文件建议手动分段/知识库索引）。"""
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    _set_reading_ctx(tmp, _make_memory(tmp), "r-xl")
    tool = ReadDocumentTool()
    xl_path = _write_doc(tmp, "huge.md", 4100)
    result = asyncio.run(tool.execute(path=os.path.basename(xl_path)))
    assert not result.success
    assert "max_strategy_chars" in result.message and "知识库索引" in result.message


def test_read_document_m_tier_single_batch(tmp_path, monkeypatch):
    """M 档：单轮委派 1 个子会话 → 产物回填 + reading_notes 持久化（原文不注入）。"""
    import backend.reading as rd
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    mm = _make_memory(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    ws = _Ws()
    _set_reading_ctx(tmp, mm, conv_id, ws)
    tool = ReadDocumentTool()

    calls = []
    async def _fake_batch(goal, workspace):
        calls.append((goal, workspace))
        return True, "【摘要】文件核心内容：A、B、C。"
    monkeypatch.setattr(rd, "_run_reading_batch", _fake_batch)

    m_path = _write_doc(tmp, "mid.md", 1500)
    result = asyncio.run(tool.execute(path=os.path.basename(m_path)))
    assert result.success
    data = result.data
    assert data["tier"] == "M" and data["batches"] == 1
    assert data["strategy"] == "fallback"  
    assert "A、B、C" in data["notes"]
    
    assert len(calls) == 1
    assert "mid.md" in calls[0][0]
    
    notes = mm.get_reading_notes(conv_id)
    assert len(notes) == 1 and notes[0]["file"] == os.path.basename(m_path)
    assert notes[0]["strategy"] == "fallback" and "A、B、C" in notes[0]["notes"]
    
    rows = mm.conn.execute(
        "SELECT msg_type FROM messages WHERE conversation_id = ?", (conv_id,)
    ).fetchall()
    assert any(r[0] == "reading" for r in rows)
    
    assert not any(e["type"] == "reading_progress" for e in ws.sent), "M 档不发进度事件"


def test_read_document_l_tier_batches_and_progress(tmp_path, monkeypatch):
    """L 档：分批委派 + reading_progress(i/n) 逐批 + 产物合并持久化。"""
    import backend.reading as rd
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    mm = _make_memory(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    ws = _Ws()
    _set_reading_ctx(tmp, mm, conv_id, ws, cfg={
        "reading": {**_READING_CFG["reading"], "batch_tokens": 1500, "max_batches": 5},
    })
    tool = ReadDocumentTool()

    calls = []
    async def _fake_batch(goal, workspace):
        calls.append((goal, workspace))
        return True, "【批次产物】要点 " + str(len(calls))
    monkeypatch.setattr(rd, "_run_reading_batch", _fake_batch)

    l_path = _write_doc(tmp, "big.md", 3000)  
    result = asyncio.run(tool.execute(path=os.path.basename(l_path)))
    assert result.success
    data = result.data
    assert data["tier"] == "L" and data["batches"] > 1
    assert data["strategy"] == "fallback"
    
    assert len(calls) == data["batches"]
    
    ranges = []
    for goal, _ in calls:
        import re as _re

        m = _re.search(r"第 (\d+)-(\d+) 行", goal)
        assert m, f"goal 应含行区间: {goal[:80]}"
        ranges.append((int(m.group(1)), int(m.group(2))))
    assert ranges[0][0] == 1 and ranges[-1][1] > ranges[-2][1]
    for i in range(1, len(ranges)):
        assert ranges[i][0] == ranges[i - 1][1] + 1, "批次行区间应连续"
    
    progs = [e for e in ws.sent if e["type"] == "reading_progress"]
    assert len(progs) == data["batches"]
    assert progs[0]["batch_index"] == 1 and progs[-1]["batch_index"] == data["batches"]
    assert progs[0]["batch_total"] == data["batches"]
    assert progs[0]["strategy"] == "fallback" and "big.md" in progs[0]["file"]
    
    notes = mm.get_reading_notes(conv_id)
    assert len(notes) == 1 and notes[0]["batches"] == data["batches"]
    assert "要点 1" in notes[0]["notes"] and f"要点 {data['batches']}" in notes[0]["notes"]
    
    rows = mm.conn.execute(
        "SELECT msg_type FROM messages WHERE conversation_id = ?", (conv_id,)
    ).fetchall()
    assert any(r[0] == "reading" for r in rows)


def test_read_document_partial_batch_failure(tmp_path, monkeypatch):
    """批次中途失败：已读批次产物保留（部分成功协议），失败信息回填。"""
    import backend.reading as rd
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    mm = _make_memory(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    _set_reading_ctx(tmp, mm, conv_id, cfg={
        "reading": {**_READING_CFG["reading"], "batch_tokens": 2000, "max_batches": 5},
    })
    tool = ReadDocumentTool()

    calls = {"n": 0}
    async def _fake_batch(goal, workspace):
        calls["n"] += 1
        if calls["n"] == 2:
            return False, "子会话超时"
        return True, "【批次产物】第一批要点"
    monkeypatch.setattr(rd, "_run_reading_batch", _fake_batch)

    l_path = _write_doc(tmp, "bigfail.md", 3000)
    result = asyncio.run(tool.execute(path=os.path.basename(l_path)))
    assert not result.success
    assert "第 2/" in result.message and "子会话超时" in result.message
    assert "已保存" in result.message
    
    notes = mm.get_reading_notes(conv_id)
    assert len(notes) == 1 and "第一批要点" in notes[0]["notes"]
    assert notes[0]["batches"] == 1


def test_max_batches_reject_via_tool(tmp_path, monkeypatch):
    """批数护栏：所需批数 > max_batches → 拒绝（05 §4-P2-2）。"""
    import backend.reading as rd
    from backend.tools.reading_tool import ReadDocumentTool

    tmp = str(tmp_path)
    mm = _make_memory(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    _set_reading_ctx(tmp, mm, conv_id, cfg={
        "reading": {**_READING_CFG["reading"], "batch_tokens": 200, "max_batches": 3},
    })
    tool = ReadDocumentTool()
    l_path = _write_doc(tmp, "guard.md", 3000)
    result = asyncio.run(tool.execute(path=os.path.basename(l_path)))
    assert not result.success
    assert "max_batches" in result.message and "3" in result.message
