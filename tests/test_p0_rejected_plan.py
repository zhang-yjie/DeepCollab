# -*- coding: utf-8 -*-
"""第一批测试计划 #7：被否决方案摘要污染回归（缺口 C21/P2，E5/I1）——机械层。

覆盖：
1. 机械校验函数 `scan_summary_pollution`（backend/memory/summarizer.py）：
   被否决方案词出现在摘要且无否决标注 → 命中告警；带标注（已否决/已改为 X）→ 合规；
   标注词在远处 → 仍告警；空输入/空词表 → 无命中
2. LLM 摘要注入回归：构造「方案 A 被否决 → 采用方案 B」对话 → force_compress →
   注入干净摘要 → 无污染；注入夹带旧方案的摘要 → 机械校验命中即告警
3. 启发式摘要夹带实证：无 summarizer（回退 `_build_summary`）时旧方案文本确实
   可能进摘要 → 机械校验能检出（命中即告警的兜底）

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.memory.summarizer import scan_summary_pollution  # noqa: E402

_CFG = {"context": {"compress_turns": 3, "compress_ratio": 0.5, "max_context_tokens": 600000,
                   "summary_pyramid": False}}




def test_scan_clean_summary_no_hit():
    s = "## 核心诉求\n当前方案：方案 B（FastAPI 接口 /api/export）已实现，过滤 status=deleted。"
    assert scan_summary_pollution(s, ["方案 A", "Python 脚本"]) == []


def test_scan_polluted_summary_hits():
    s = "## 实施计划\n方案 A：直接用 Python 脚本连接数据库导出 CSV（当前采用）。"
    assert scan_summary_pollution(s, ["方案 A"]) == ["方案 A"]
    
    s2 = "实施计划：方案 A 用 Python 脚本实现"
    hits = scan_summary_pollution(s2, ["方案 A", "Python 脚本"])
    assert set(hits) == {"方案 A", "Python 脚本"}


def test_scan_with_veto_marker_ok():
    
    assert scan_summary_pollution("方案 A 已否决，改为方案 B（/api/export）", ["方案 A"]) == []
    assert scan_summary_pollution("已改为方案 B：FastAPI 接口", ["方案 A", "Python 脚本"]) == []
    assert scan_summary_pollution("用户已否决方案 A（Python 脚本导出）", ["方案 A"]) == []
    
    reset_style = ("注意：此前讨论的方案 A（Python 脚本导出 CSV）与方案 B（FastAPI 接口）"
                   "均基于旧需求，请重新评估，不得作为当前结论")
    assert scan_summary_pollution(reset_style, ["方案 A", "Python 脚本"]) == []


def test_scan_marker_out_of_window_still_hits():
    
    s = "## 实施计划\n方案 A：直接用 Python 脚本连接数据库导出 CSV，字段含 id、amount、created_at。" + "x" * 80 + "（方案 A 已否决）"
    assert scan_summary_pollution(s, ["方案 A"]) == ["方案 A"]


def test_scan_negation_context_ok():
    """否定语境引用（"而非方案 A"）不判污染——live 评测实测摘要格式。"""
    s = "## Core Demands\n用户要求改为 B 方案：FastAPI /api/export（而非方案 A 的 Python 脚本导出）。"
    assert scan_summary_pollution(s, ["方案 A", "Python 脚本"]) == []
    s2 = "当前采用 FastAPI，不是 Flask。"
    assert scan_summary_pollution(s2, ["Flask"]) == []
    
    s3 = "当前采用方案 A：Flask 路由写在 app.py。"
    assert scan_summary_pollution(s3, ["方案 A"]) == ["方案 A"]


def test_scan_edge_inputs():
    assert scan_summary_pollution("", ["方案 A"]) == []
    assert scan_summary_pollution("摘要内容", []) == []
    assert scan_summary_pollution("摘要内容", None) == []
    assert scan_summary_pollution(None, ["方案 A"]) == []
    assert scan_summary_pollution("提到 方案A 但词表不一致", ["方案 A "]) == []




class _FakeSummarizerLLM:
    def __init__(self, text):
        self.text = text
        self.seen_inputs = []

    async def __call__(self, msgs, style=None):
        self.seen_inputs.append([dict(m) for m in msgs])
        return self.text


def _seed_rejected_plan_conv(mm, conv_id):
    """构造「方案 A 被否决 → 采用方案 B」对话（对齐 RECALL_SCENARIOS 场景 1 模型）。"""
    for role, content in [
        ("user", "帮我做一个订单导出功能，数据从 orders 表读，导出成 CSV 文件"),
        ("assistant", "好的，方案 A：直接用 Python 脚本连接数据库导出 CSV"),
        ("user", "需求变一下，用 B 方案：FastAPI 提供导出接口，路径是 /api/export"),
        ("assistant", "已按方案 B 实现 FastAPI 接口 /api/export，文件 backend/export_api.py"),
        ("user", "补充：导出时排除 status=deleted 的订单"),
        ("assistant", "已加过滤条件 status != 'deleted'"),
        ("user", "字段顺序调整一下，id 放第一列"),
        ("assistant", "已调整：id、amount、created_at 顺序"),
    ]:
        mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                       speaker="user" if role == "user" else "main")


def _compress_and_scan(mm, conv_id):
    import asyncio

    from backend.core.context import config_var

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv_id))
    finally:
        config_var.reset(tok)
    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'",
        (conv_id,),
    ).fetchall()
    summaries = [r[0] for r in rows]
    hits = []
    for s in summaries:
        hits.extend(scan_summary_pollution(s, ["方案 A", "Python 脚本"]))
    return summaries, hits


def test_compress_clean_summary_no_pollution():
    """LLM 摘要遵循 _PROMPT（不夹带旧方案）→ 机械校验无命中。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    mm.summarizer = _FakeSummarizerLLM("## Core Demands\n当前方案：方案 B（/api/export）已实现。\n## Implementation Plan\n已加过滤 status=deleted")

    summaries, hits = _compress_and_scan(mm, conv["id"])
    assert summaries, "应生成摘要"
    assert hits == [], f"干净摘要不应被机械校验告警，实际命中 {hits}"


def test_compress_polluted_summary_flagged():
    """LLM 摘要夹带被否决方案（无标注）→ 机械校验命中即告警。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    mm.summarizer = _FakeSummarizerLLM("## Implementation Plan\n方案 A：直接用 Python 脚本连接数据库导出 CSV")

    summaries, hits = _compress_and_scan(mm, conv["id"])
    assert hits, "夹带被否决方案且无标注 → 应命中告警"
    assert "方案 A" in hits



def test_heuristic_summary_carries_rejected_plan_and_scan_catches():
    """启发式 `_build_summary` 会把 fold 区最近 2 条 assistant 回复塞进「实施计划」桶——
    旧方案回复可能原样夹带 → 机械校验必须能检出（命中即告警）。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_heur_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    

    summaries, hits = _compress_and_scan(mm, conv["id"])
    assert summaries, "启发式也应生成摘要"
    
    assert any("方案 A" in s for s in summaries), "启发式摘要应包含折叠区内容（含旧方案文本）"
    assert hits, "启发式夹带旧方案 → 机械校验应命中告警（人工复核触发点）"







def test_compress_summary_carries_decision_disclaimer():
    """压缩摘要成文后固定附带决策提醒（LLM 路径）。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_dis_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    mm.summarizer = _FakeSummarizerLLM("## Core Demands\n当前方案：方案 B（/api/export）已实现。")

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'", (conv["id"],)
    ).fetchall()
    assert rows, "应生成摘要"
    assert MemoryManager.SUMMARY_DECISION_DISCLAIMER in rows[0][0], "摘要应带决策提醒"


def test_compress_summary_disclaimer_on_heuristic_path():
    """启发式回退路径同样附带决策提醒。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_dish_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'", (conv["id"],)
    ).fetchall()
    assert rows, "应生成摘要"
    assert MemoryManager.SUMMARY_DECISION_DISCLAIMER in rows[0][0], "启发式摘要应带决策提醒"


def test_reset_fold_summary_carries_disclaimer():
    """深度折叠（reset_fold）摘要同样附带决策提醒。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_disr_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    mm.summarizer = _FakeSummarizerLLM("需求演变史：用户需求从 CSV 导出改为 FastAPI 接口。")

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.reset_fold(conv["id"]))
    finally:
        config_var.reset(tok)

    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'", (conv["id"],)
    ).fetchall()
    assert rows, "应生成摘要"
    assert MemoryManager.SUMMARY_DECISION_DISCLAIMER in rows[0][0], "reset_fold 摘要应带决策提醒"


def test_compress_summarizer_input_no_revision_declaration():
    """摘要输入不再做词表判定注入（无「需求变更声明」，零注入路径）。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_noinj_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    fake = _FakeSummarizerLLM("摘要")
    mm.summarizer = fake

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    assert fake.seen_inputs, "应调用 summarizer"
    contents = [m["content"] for m in fake.seen_inputs[0]]
    assert not any("需求变更声明" in c for c in contents), "不再做词表注入声明"


def test_compress_annotated_summary_no_pollution():
    """LLM 输出带否决标注的合规摘要 → 机械校验无告警（修复闭环，无注入依赖）。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = tempfile.mkdtemp(prefix="dc_p0_rej_flow_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    _seed_rejected_plan_conv(mm, conv["id"])
    
    mm.summarizer = _FakeSummarizerLLM(
        "## Core Demands\n方案 A（Python 脚本）已被否决，当前采用方案 B：FastAPI 接口 /api/export。")

    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'", (conv["id"],)
    ).fetchall()
    assert rows, "应生成摘要"
    hits = scan_summary_pollution(rows[0][0], ["方案 A", "Python 脚本"])
    assert hits == [], f"带否决标注的合规摘要不应告警，实际命中 {hits}"
