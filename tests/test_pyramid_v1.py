"""层级摘要（记忆与上下文管理机制设计 v1.0 定稿）新增用例。

验收口径（§8）：
- A 触发：总轮数 ≥ compress_turns(12) 压最旧 stride(6) 轮块摘要，compress_watermark 幂等；
- B 触发：沟通内容 token > max_context_tokens × compress_ratio 触发，压到 safe_ratio 线以下停；
- 保留窗口恒为最近 keep_recent_turns(6) 轮原文；最小压缩间隔 compress_stride 轮防抖；
- 摘要金字塔：pyramid_merge_factor(4) 合 1 上层合并，注入每层最新 1 段；
- summary 行 content = 摘要文本 + JSON 元数据 {level, covers_turns, turns:[起,止]}；
- tool 占位指针注入 / user 超限截断 / archived 可经 search_history 检索；
- summary_pyramid=off 无损回退旧机制。

单测纯机械（FakeLLM 注入），0 真实 API 调用。
"""

import asyncio
import tempfile

from backend.core.context import config_var
from backend.memory.store import (
    MemoryManager,
    _estimate_tokens,
    _pack_summary_meta,
    _truncate_to_budget,
    _unpack_summary_meta,
)

_PYR_CFG = {
    "context": {
        "compress_turns": 12,
        "compress_ratio": 0.6,
        "max_context_tokens": 600000,
        "keep_recent_turns": 6,
        "compress_stride": 6,
        "compress_safe_ratio": 0.4,
        "pyramid_merge_factor": 4,
        "user_input_limit": 3000,
        "summary_pyramid": True,
    }
}


class _BlockLLM:
    """模拟摘要 LLM：记录 (style, msgs)，返回序号化块摘要文本。"""

    def __init__(self):
        self.calls = []

    async def __call__(self, msgs, style=None):
        self.calls.append((style, list(msgs)))
        return f"块摘要[{len(self.calls)}]"


def _seed(mm, conv_id, turns, big_first=0, small="小内容"):
    """写入 turns 轮 user/assistant；前 big_first 轮 user 内容为大文本（B 触发器素材）。"""
    for i in range(turns):
        user_content = ("大" * 100000) if i < big_first else f"{small}需求{i}"
        mm.add_message(conv_id, "user", user_content, msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"回答{i}", msg_type="normal", source="direct", speaker="main")


def _conv_row(mm, conv_id):
    return mm.conn.execute(
        "SELECT compress_watermark, pyramid_level0_count FROM conversations WHERE id = ?",
        (conv_id,),
    ).fetchone()


def _summaries(mm, conv_id):
    rows = mm.conn.execute(
        "SELECT content FROM messages WHERE conversation_id = ? AND msg_type = 'summary' ORDER BY id",
        (conv_id,),
    ).fetchall()
    return [_unpack_summary_meta(r[0]) for r in rows]




def test_summary_meta_roundtrip():
    text, meta = _unpack_summary_meta(_pack_summary_meta("正文", {"level": 0, "covers_turns": 6, "turns": [1, 6]}))
    assert text == "正文"
    assert meta == {"level": 0, "covers_turns": 6, "turns": [1, 6]}


def test_summary_meta_no_meta_passthrough():
    """无元数据内容（存量锚点/纯文本）原样返回、meta=None。"""
    text, meta = _unpack_summary_meta("纯文本摘要，无元数据")
    assert text == "纯文本摘要，无元数据"
    assert meta is None
    text2, meta2 = _unpack_summary_meta("尾部有花括号但不是元数据\n\n{'level': 破}")
    assert meta2 is None




def test_pyramid_a_trigger_and_watermark():
    tmp = tempfile.mkdtemp(prefix="dc_pyr_a_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    llm = _BlockLLM()
    mm.summarizer = llm
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary and summary.startswith("块摘要[1]"), "块摘要文本（附决策提醒后缀）"
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (6, 1), "首次压第 1-6 轮：watermark=6、level0_count=1"
    
    sums = _summaries(mm, conv_id)
    assert len(sums) == 1
    assert sums[0][1] == {"level": 0, "covers_turns": 6, "turns": [1, 6]}
    
    types = mm.conn.execute(
        "SELECT msg_type FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
    ).fetchall()
    assert sum(1 for r in types if r[0] == "archived") == 12
    assert sum(1 for r in types if r[0] == "normal") == 12
    
    assert llm.calls[0][0] == "block"
    
    tok = config_var.set(_PYR_CFG)
    try:
        assert asyncio.run(mm.compress_after_turn(conv_id)) is None
    finally:
        config_var.reset(tok)
    wm2, l02 = _conv_row(mm, conv_id)
    assert (wm2, l02) == (6, 1), "重复触发无重复压缩（compress_watermark 幂等）"
    assert len(_summaries(mm, conv_id)) == 1


def test_pyramid_second_batch_and_alignment():
    """第 18 轮：可压第 7-12 轮（12−6=6 对齐，整齐一批）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_a2_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))
        _seed(mm, conv_id, 6)  
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (12, 2), "第二批压第 7-12 轮"
    sums = _summaries(mm, conv_id)
    assert [s[1]["turns"] for s in sums] == [[1, 6], [7, 12]]




def test_pyramid_b_trigger_and_loop():
    """B 触发（A 线抬高不触发）：18 轮巨内容 → 连压 2 批直到无可压。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_b_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 18, big_first=18)
    cfg = dict(_PYR_CFG)
    cfg["context"] = dict(_PYR_CFG["context"], compress_turns=100)  
    tok = config_var.set(cfg)
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None, "B 触发应压缩"
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (12, 2), "巨内容连压 2 批（1-6、7-12），压到无可压"


def test_pyramid_b_stop_at_safe_line():
    """压一批即达标 → 停（前 6 轮巨内容、后 12 轮小内容）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_safe_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 18, big_first=6)
    tok = config_var.set(_PYR_CFG)
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (6, 1), "压掉巨内容前 6 轮后达标停（安全线），剩余可压轮不继续"




def test_pyramid_min_interval_debounce():
    """压一批达标停后，距上次压缩 < stride 轮 → 跳过；攒满 stride 轮 → 再压。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_gap_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 18, big_first=6)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))  
        _seed(mm, conv_id, 1)  
        assert asyncio.run(mm.compress_after_turn(conv_id)) is None, "最小压缩间隔内跳过"
        assert _conv_row(mm, conv_id)[0] == 6
        _seed(mm, conv_id, 5)  
        assert asyncio.run(mm.compress_after_turn(conv_id)) is not None, "攒满间隔后恢复压缩"
    finally:
        config_var.reset(tok)
    assert _conv_row(mm, conv_id)[0] == 12, "第二批压第 7-12 轮"


def test_pyramid_b_bypasses_stride():
    """B 线（token 超限）是紧急信号，不受 stride 最小间隔约束——距上次压缩
    < stride 轮但沟通内容超 B 线时仍压缩；A 线触发仍受 stride 间隔限制。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_bstride_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))  
        assert _conv_row(mm, conv_id)[0] == 6
        
        mm.add_message(conv_id, "user", "大" * 490000, msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", "回答", msg_type="normal", source="direct", speaker="main")
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None, "B 线超限不受 stride 间隔约束，应压缩"
    assert _conv_row(mm, conv_id)[0] == 7, "压掉窗口外可压的 1 轮（第 7 轮）"




def test_pyramid_merge_level1():
    """4 段 Level-0 满 → 合并 1 段 Level-1（covers 24 轮、turns 并集）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_merge_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        for _ in range(3):  
            asyncio.run(mm.compress_after_turn(conv_id))
            _seed(mm, conv_id, 6)
        asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (24, 4), "4 批块摘要，watermark=24、level0_count=4"
    sums = _summaries(mm, conv_id)
    assert len(sums) == 1, "4 段 Level-0 已合并为 1 段"
    text, meta = sums[0]
    assert meta == {"level": 1, "covers_turns": 24, "turns": [1, 24]}, "上层摘要覆盖 4×6 轮"
    assert text.startswith("块摘要"), "合并走 merge LLM 输出"


def test_pyramid_merge_level2():
    """16 批块摘要 → Level-1 满 4 段再合并 → Level-2（递归向上合并）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_merge2_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        for _ in range(16):
            asyncio.run(mm.compress_after_turn(conv_id))
            _seed(mm, conv_id, 6)
    finally:
        config_var.reset(tok)
    sums = _summaries(mm, conv_id)
    levels = [s[1]["level"] for s in sums]
    assert levels == [2], f"16 批 → 4×Level-1 → 1×Level-2，实际 {levels}"
    assert sums[0][1] == {"level": 2, "covers_turns": 96, "turns": [1, 96]}




def test_pyramid_injection_window_and_levels():
    tmp = tempfile.mkdtemp(prefix="dc_pyr_inj_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))  
        
        mm.add_message(conv_id, "tool", "工具执行结果：" + "X" * 500, msg_type="normal", source="direct", speaker="file_read")
        mm.add_message(conv_id, "user", "长" * 5000, msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", "收尾回答", msg_type="normal", source="direct", speaker="main")
        mm.add_message(conv_id, "user", "最后一个小问题", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", "最后回答", msg_type="normal", source="direct", speaker="main")
        recent = mm.get_recent_messages(conv_id)
    finally:
        config_var.reset(tok)
    contents = [m["content"] for m in recent]
    
    assert any(c.startswith("块摘要[1]") for c in contents), "每层最新 1 段注入（纯摘要文本）"
    
    tool_msgs = [m for m in recent if m["role"] == "tool"]
    assert len(tool_msgs) == 1
    assert "[tool: file_read 结果约" in tool_msgs[0]["content"]
    assert "XXX" not in tool_msgs[0]["content"], "tool 原文不注入，只占位"
    
    long_user = [m for m in recent if m["role"] == "user" and m["content"].startswith("长")]
    assert len(long_user) == 1
    assert len(long_user[0]["content"]) < 3500, "超限 user 截断到 user_input_limit 附近"
    assert "search_history" in long_user[0]["content"], "截断带检索指针"
    
    assert not any(c == "小内容需求0" for c in contents), "窗口外 user 原文不注入"
    
    assert any(c == "小内容需求11" for c in contents), "窗口内最近 6 轮原文注入"


def test_pyramid_injection_current_turn_not_truncated():
    """最后一条 user（当轮输入）超限也不截断——build_messages 按内容相等剔除
    当轮 user 后由 ctx.user_message 注入完整版；截断会破坏相等判定导致双注入。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_cur_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))
        mm.add_message(conv_id, "user", "长" * 5000, msg_type="normal", source="direct", speaker="user")
        recent = mm.get_recent_messages(conv_id)
    finally:
        config_var.reset(tok)
    long_user = [m for m in recent if m["role"] == "user" and m["content"].startswith("长")]
    assert len(long_user) == 1
    assert long_user[0]["content"] == "长" * 5000, "当轮 user 不截断（由 ctx.user_message 注入）"


def test_pyramid_injection_legacy_anchor():
    """存量无元数据 summary 行 → 锚点全量注入（与金字塔段并存）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_anchor_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    
    mm.add_message(conv_id, "system", "旧机制总摘要：需求是写个网站", msg_type="summary", source="direct")
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))
        recent = mm.get_recent_messages(conv_id)
    finally:
        config_var.reset(tok)
    contents = [m["content"] for m in recent]
    assert any(c == "旧机制总摘要：需求是写个网站" for c in contents), "存量锚点全量注入"
    assert any(c.startswith("块摘要[1]") for c in contents), "新金字塔段并注入"




def test_pyramid_force_compress_partial_batch():
    tmp = tempfile.mkdtemp(prefix="dc_pyr_force_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 8)  
    tok = config_var.set(_PYR_CFG)
    try:
        summary = asyncio.run(mm.force_compress(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None, "手动压缩忽略批量下限，partial 批也压"
    wm, l0 = _conv_row(mm, conv_id)
    assert (wm, l0) == (2, 1)
    sums = _summaries(mm, conv_id)
    assert sums[0][1] == {"level": 0, "covers_turns": 2, "turns": [1, 2]}




def test_pyramid_heuristic_degrade():
    """无 summarizer → 块摘要机械降级（截断 + 关键词 + 降级标注），不阻塞压缩。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_heur_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None
    assert MemoryManager._HEURISTIC_DEGRADE_MARK in summary, "降级标注"
    assert "关键词：" in summary, "TF 关键词行"
    assert _conv_row(mm, conv_id)[0] == 6, "降级也推进水位（不阻塞轮次）"


def test_pyramid_archived_searchable():
    """压缩归档后的原文仍可经 search_history 检索（§8 验收）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_search_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 12)
    tok = config_var.set(_PYR_CFG)
    try:
        asyncio.run(mm.compress_after_turn(conv_id))
        hits = mm.search_messages(conv_id, "小内容需求1")  
    finally:
        config_var.reset(tok)
    assert any(h["msg_type"] == "archived" and h["content"] == "小内容需求1" for h in hits), \
        "archived 行可检索（第 2 轮 user 已归档）"
    
    hits3 = mm.search_messages(conv_id, "块摘要")
    assert hits3 and hits3[0]["content"].startswith("块摘要[1]"), "summary 命中返回剥离后的摘要文本"
    
    hits2 = mm.search_messages(conv_id, "covers_turns")
    assert not hits2, "JSON 元数据不参与检索命中"




def test_pyramid_off_fallback_legacy():
    """summary_pyramid=False → 走旧整段折叠（单条总摘要、无元数据尾部）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pyr_off_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.summarizer = _BlockLLM()
    _seed(mm, conv_id, 10)
    cfg = dict(_PYR_CFG)
    cfg["context"] = dict(_PYR_CFG["context"], summary_pyramid=False, compress_turns=6)
    tok = config_var.set(cfg)
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)
    assert summary is not None, "off 回退旧机制仍可压缩"
    sums = _summaries(mm, conv_id)
    assert len(sums) == 1 and sums[0][1] is None, "旧路径摘要无层级元数据"




def test_summary_budget_truncate_and_mark():
    """超预算摘要 → 截断到预算内 + 显式截断标记（机械兜底，不靠 LLM 自觉）。"""
    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_budget_"))
    long_text = "长" * 1000  
    out = mm._finalize_summary_text(long_text, style="block")
    assert MemoryManager.SUMMARY_TRUNCATE_MARK in out, "超限必须带截断标记"
    body = out.split(MemoryManager.SUMMARY_TRUNCATE_MARK)[0]
    assert _estimate_tokens(body) <= MemoryManager.SUMMARY_BUDGETS["block"], \
        "截断后正文估算 ≤ 预算"
    assert "【摘要说明】" in out, "决策提醒仍附加"


def test_summary_budget_passthrough():
    """预算内摘要 → 原样保留 + 决策提醒，无截断标记。"""
    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_budget_"))
    short_text = "短" * 100  
    out = mm._finalize_summary_text(short_text, style="block")
    assert MemoryManager.SUMMARY_TRUNCATE_MARK not in out
    assert short_text in out, "正文原样保留"
    assert out.endswith(f"【摘要说明】{MemoryManager.SUMMARY_DECISION_DISCLAIMER}")


def test_summary_budget_style_diff():
    """预算按 style 区分：同一文本 block（700）截断、normal（1200）不截断。"""
    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_budget_"))
    mid_text = "中" * 1000  
    assert _estimate_tokens(mid_text) > MemoryManager.SUMMARY_BUDGETS["block"]
    assert _estimate_tokens(mid_text) <= MemoryManager.SUMMARY_BUDGETS["normal"]
    out_block = mm._finalize_summary_text(mid_text, style="block")
    out_normal = mm._finalize_summary_text(mid_text, style="normal")
    assert MemoryManager.SUMMARY_TRUNCATE_MARK in out_block
    assert MemoryManager.SUMMARY_TRUNCATE_MARK not in out_normal


def test_truncate_to_budget_monotonic():
    """截断函数返回估算 ≤ 预算的最长前缀（预算内文本原样返回）。"""
    text = "混" * 300 + "en" * 200
    assert _truncate_to_budget(text, 10**6) == text, "预算充足原样返回"
    cut = _truncate_to_budget(text, 300)
    assert _estimate_tokens(cut) <= 300
    assert _estimate_tokens(cut + "x") > 300, "截断点是预算内最长前缀"


def test_summary_budget_via_pyramid_call():
    """全链路：FakeLLM 返回超长块摘要 → _call_pyramid_summarizer 输出被截断。"""
    class _LongBlockLLM:
        async def __call__(self, msgs, style=None):
            return "超" * 2000  

    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_budget_"))
    mm.summarizer = _LongBlockLLM()
    out = asyncio.run(mm._call_pyramid_summarizer([{"role": "user", "content": "x"}], style="block"))
    assert MemoryManager.SUMMARY_TRUNCATE_MARK in out, "LLM 超长输出必须被兜底截断"
    body = out.split(MemoryManager.SUMMARY_TRUNCATE_MARK)[0]
    assert _estimate_tokens(body) <= MemoryManager.SUMMARY_BUDGETS["block"]
