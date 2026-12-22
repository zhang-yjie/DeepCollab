"""迭代 11（v3.19，详细设计 06）：上下文重置折叠与压缩改革——单测。

覆盖（对应详细设计 06 §12 验收标准）：
1. `_partition_fold` 折叠区划分：user 原话永不压（P1）/ 已有摘要不重折叠（P5）/
   文档类行（reading）不进摘要（§7.6）
2. `reset_fold` 深度重置折叠：user 全保留 + reset 摘要 + 最近 N 轮；旧内容 archived；
   水位更新（last_compress_id / last_fold_msg_id）；reset 风格摘要不含旧决策
   （2026-08-17：深度折叠仅手动按钮/手动切场景触发，修改意图词表机制已删除；
   摘要统一带「以最后用户对话为准」提醒）
3. 压缩防抖：连续实际压缩 +1 / 未压缩清零 / ≥ pause_limit 暂停 / 手动 force_compress 不受限
4. 思维链按需回传：tools_only 下历史 assistant 不带 reasoning_content、full 下带；
   恢复回放同规则裁剪（工具轮带 / 无工具轮不带）
5. 文档前置区：提及注入（最近 3 轮含路径 → 前置区原文）/ 5 轮无提及 → 归档 /
   文件 mtime/size 变更 → 失效移除；配额 LRU 淘汰

单测纯机械，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core.context import config_var  # noqa: E402

_CFG = {
    "context": {
        "compress_turns": 9,
        "compress_ratio": 0.6,
        "max_context_tokens": 600000,
        "reset_fold_turns": 3,
        "reset_fold_keep_recent": 2,
        "compress_pause_limit": 2,
        "reasoning_roundtrip": "tools_only",
        "doc": {"mention_window": 3, "quiescent_rounds": 5, "max_files": 2, "max_chars": 20000},
    },
}


def _mk_mm():
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_iter11_")
    return MemoryManager(data_dir=tmp), tmp


def _seed(mm, conv_id, turns: int):
    """写入 turns 轮 user/assistant 对话（第 2 条 assistant 带 marker 供归档断言）。"""
    for i in range(turns):
        mm.add_message(conv_id, "user", f"需求{i}", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"回答{i}", msg_type="normal", source="direct", speaker="main")




def test_partition_fold_user_never_folded():
    """P1：user 原话永不压；已有 summary 不重折叠（P5）；保留最近 keep_recent 轮 assistant。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 8)  
    
    with mm.conn_lock:
        mm.conn.execute(
            "UPDATE messages SET role='system', msg_type='summary' WHERE id = "
            "(SELECT MIN(id) FROM messages WHERE conversation_id = ? AND role = 'assistant')",
            (conv_id,),
        )
        mm.conn.commit()
    rows = mm.conn.execute(
        "SELECT id, role, content, msg_type FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
    ).fetchall()
    msgs = [{"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3]} for r in rows]

    kept, fold = mm._partition_fold(msgs, keep_recent=2)
    
    kept_users = [m for m in kept if m["role"] == "user"]
    assert len(kept_users) == 8, "user 原话永不压（P1）"
    
    assert any(m["msg_type"] == "summary" for m in kept), "已有摘要不重折叠（P5）"
    
    last_assistants = [m for m in kept if m["role"] == "assistant"]
    assert len(last_assistants) == 2, f"保留最近 2 轮 assistant，实际 {len(last_assistants)}"
    
    fold_assistants = [m for m in fold if m["role"] == "assistant"]
    assert len(fold_assistants) == 5, f"折叠更早 5 条 assistant，实际 {len(fold_assistants)}"


def test_partition_fold_doc_line_skipped_in_summary_input():
    """§7.6：文档类行（reading）跳过摘要输入；普通 assistant 行进摘要输入。"""
    mm, tmp = _mk_mm()
    msgs = [
        {"id": 1, "role": "user", "content": "需求", "msg_type": "normal"},
        {"id": 2, "role": "assistant", "content": "读文档", "msg_type": "normal"},
        {"id": 3, "role": "system", "content": "阅读笔记产物", "msg_type": "reading"},
        {"id": 4, "role": "user", "content": "继续", "msg_type": "normal"},
        {"id": 5, "role": "assistant", "content": "汇报", "msg_type": "normal"},
    ]
    kept, fold = mm._partition_fold(msgs, keep_recent=1)
    summary_input = [m for m in fold if not mm._is_doc_line(m)]
    assert not any(m["msg_type"] == "reading" for m in summary_input), "reading 行不进摘要"
    assert any(m["msg_type"] == "reading" for m in fold), "reading 行仍在 fold（归档）"
    assert any(m["role"] == "assistant" and m["id"] == 2 for m in summary_input), "普通 assistant 行进摘要"




def test_reset_fold_basic():
    """reset_fold：user 全保留 + reset 摘要 + 最近 2 轮；旧 assistant archived；水位更新。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 6)  

    class _Summarizer:
        def __init__(self):
            self.calls = []
            self.styles = []

        async def __call__(self, msgs, style=None):
            self.calls.append(msgs)
            self.styles.append(style)
            return "## 需求演变史\n（需求0 → 需求5）\n## 当前状态事实\n文件 /tmp/x.py\n## 硬约束\n路径保留\n## 待办与下一步\n继续\n## 已归档说明\n可用 search_history 检索"

    sz = _Summarizer()
    mm.summarizer = sz
    tok = config_var.set(_CFG)
    try:
        summary = asyncio.run(mm.reset_fold(conv_id))
    finally:
        config_var.reset(tok)

    assert summary and "需求演变史" in summary, "reset 风格摘要应含需求演变史分桶"
    assert sz.styles and sz.styles[0] == "reset", "reset_fold 应使用 reset 风格摘要"
    
    rows = mm.conn.execute(
        "SELECT role, msg_type, content FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
    ).fetchall()
    users = [r for r in rows if r[0] == "user"]
    assert len(users) == 6 and all(r[1] == "normal" for r in users), "user 原话永不压"
    
    assert any(r[1] == "summary" for r in rows), "应生成 summary 行"
    archived = [r for r in rows if r[1] == "archived"]
    assert len(archived) >= 1, "旧 assistant 应归档"
    
    recent_assist = [r for r in rows if r[0] == "assistant" and r[1] == "normal"]
    assert len(recent_assist) == 2, f"保留最近 2 轮 assistant，实际 {len(recent_assist)}"
    
    conv = mm.conn.execute(
        "SELECT last_compress_id, last_fold_msg_id FROM conversations WHERE id = ?", (conv_id,)
    ).fetchone()
    assert conv[0] > 0 and conv[1] > 0, "折叠后应更新压缩水位 + 折叠水位"


def test_reset_fold_no_foldable():
    """无折叠内容（user 不足保留轮数）→ 返回 None。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "user", "需求", msg_type="normal", source="direct", speaker="user")
    tok = config_var.set(_CFG)
    try:
        assert asyncio.run(mm.reset_fold(conv_id)) is None
    finally:
        config_var.reset(tok)


def test_fold_interval():
    """get_fold_interval：总轮数与距上次折叠轮数。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 5)
    total, since = mm.get_fold_interval(conv_id)
    assert total == 5 and since == 5, "无折叠记录：since = 总轮数"
    
    with mm.conn_lock:
        mm.conn.execute(
            "UPDATE conversations SET last_fold_msg_id = "
            "(SELECT MAX(id) FROM messages WHERE conversation_id = ?) WHERE id = ?",
            (conv_id, conv_id),
        )
        mm.conn.commit()
    mm.add_message(conv_id, "user", "改一下", msg_type="normal", source="direct", speaker="user")
    total, since = mm.get_fold_interval(conv_id)
    assert total == 6 and since == 1, "距上次折叠后 1 轮"




def _seed_compressible(mm, conv_id, turns=12):
    """12 轮对话（≥ MIN_COMPRESS_MESSAGES=8），turns=9 可压最早几轮。"""
    _seed(mm, conv_id, turns)


def test_compress_debounce_pause_and_reset():
    """防抖：连续 2 次实际压缩 → 第 3 次暂停；水位推进（force_compress 后）→ 复位清零。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    cfg = {"context": {"compress_turns": 9, "compress_ratio": 0.6, "max_context_tokens": 600000,
                       "compress_pause_limit": 2, "summary_pyramid": False}}
    tok = config_var.set(cfg)
    try:
        _seed_compressible(mm, conv_id)
        
        assert asyncio.run(mm.compress_after_turn(conv_id)) is not None
        assert mm.get_compress_consecutive(conv_id) == 1
        
        _seed(mm, conv_id, 12)
        assert asyncio.run(mm.compress_after_turn(conv_id)) is not None
        assert mm.get_compress_consecutive(conv_id) == 2
        
        _seed(mm, conv_id, 12)
        assert asyncio.run(mm.compress_after_turn(conv_id)) is None
        assert mm.get_compress_consecutive(conv_id) == 2, "暂停不清零"
        
        with mm.conn_lock:
            mm.conn.execute(
                "UPDATE conversations SET last_compress_id = (SELECT MAX(id) FROM messages WHERE conversation_id = ?) WHERE id = ?",
                (conv_id, conv_id),
            )
            mm.conn.commit()
        assert asyncio.run(mm.compress_after_turn(conv_id)) is None
        assert mm.get_compress_consecutive(conv_id) == 0, "未压缩 → 清零复位"
    finally:
        config_var.reset(tok)


def test_force_compress_not_limited_by_debounce():
    """手动 force_compress 不受防抖暂停限制（事件驱动）。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    cfg = {"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000,
                       "compress_pause_limit": 2, "summary_pyramid": False}}
    tok = config_var.set(cfg)
    try:
        _seed_compressible(mm, conv_id)
        
        with mm.conn_lock:
            mm.conn.execute(
                "UPDATE conversations SET compress_consecutive = 2 WHERE id = ?", (conv_id,)
            )
            mm.conn.commit()
        
        assert asyncio.run(mm.force_compress(conv_id)) is not None, "force_compress 不受防抖限制"
    finally:
        config_var.reset(tok)




def test_history_reasoning_roundtrip_tools_only():
    """tools_only（默认）：历史 assistant 消息不带 reasoning_content；user 不带。"""
    from backend.orchestration.fsm import _history_messages, FsmContext

    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "user", "需求", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv_id, "assistant", "汇报", msg_type="normal", source="direct", speaker="main",
                   reasoning_content="思考过程A")
    cfg = {"context": {"reasoning_roundtrip": "tools_only"}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="继续", workspace="")
    out = _history_messages(None, ctx)
    for m in out:
        assert "reasoning_content" not in m, "tools_only：历史不回传思维链"
    assert any(m["content"].endswith("汇报") for m in out), "历史文本仍在（前置本地时间戳）"


def test_history_reasoning_roundtrip_full():
    """full：历史 assistant 消息带 reasoning_content（回归 v3.8 全传语义）。"""
    from backend.orchestration.fsm import _history_messages, FsmContext

    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "user", "需求", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv_id, "assistant", "汇报", msg_type="normal", source="direct", speaker="main",
                   reasoning_content="思考过程A")
    cfg = {"context": {"reasoning_roundtrip": "full"}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="继续", workspace="")
    out = _history_messages(None, ctx)
    asst = [m for m in out if m["role"] == "assistant"]
    assert asst and asst[0].get("reasoning_content") == "思考过程A", "full：assistant 历史带思维链"


def test_recovery_journal_roundtrip_tools_only():
    """恢复回放同规则裁剪：tools_only 下无工具轮 assistant 不带 reasoning、工具轮带。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, _maybe_recover_checkpoint
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    ckpt.mark_started(turn=1, mode="collab", token_total=10)
    for e in [
        {"seq": 1, "role": "assistant", "content": "无工具轮思考", "reasoning_content": "思考X",
         "tool_calls": []},
        {"seq": 2, "role": "assistant", "content": "调用工具", "reasoning_content": "思考Y",
         "tool_calls": [{"id": "tc-1", "function": {"name": "file_read", "arguments": "{}"}}]},
        {"seq": 3, "role": "tool", "tool_call_id": "tc-1", "name": "file_read",
         "content": "<tool_result>ok</tool_result>", "success": True},
    ]:
        ckpt.append_journal(e)

    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(_maybe_recover_checkpoint(state, ctx))
    journal = ctx.recovered_journal
    assert journal, "应恢复 journal"
    no_tool = [j for j in journal if j["role"] == "assistant" and not j.get("tool_calls")]
    with_tool = [j for j in journal if j["role"] == "assistant" and j.get("tool_calls")]
    assert no_tool and no_tool[0].get("content") == "无工具轮思考"
    assert "reasoning_content" not in no_tool[0], "tools_only：无工具轮不带 reasoning"
    assert with_tool and with_tool[0].get("reasoning_content") == "思考Y", "工具轮必带 reasoning"


def test_recovery_journal_roundtrip_full():
    """full：恢复回放全量带 reasoning_content。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, _maybe_recover_checkpoint
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    cfg_full = {"context": {"reasoning_roundtrip": "full"}}
    ckpt = CheckpointManager(tmp, conv_id, cfg_full)
    ckpt.mark_started(turn=1, mode="collab", token_total=10)
    ckpt.append_journal({"seq": 1, "role": "assistant", "content": "无工具轮思考",
                         "reasoning_content": "思考X", "tool_calls": []})
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg_full,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(_maybe_recover_checkpoint(state, ctx))
    journal = ctx.recovered_journal
    assert journal and journal[0].get("reasoning_content") == "思考X", "full：无工具轮也带 reasoning"




def _mk_doc_env():
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    doc1 = os.path.join(tmp, "guide.md")
    doc2 = os.path.join(tmp, "spec.md")
    with open(doc1, "w", encoding="utf-8") as f:
        f.write("指南内容：/tmp/guide 相关说明" * 10)
    with open(doc2, "w", encoding="utf-8") as f:
        f.write("规格内容：API v2 接口说明" * 10)
    return mm, conv_id, doc1, doc2, tmp


def _inject(ctx):
    from backend.orchestration.fsm import _inject_doc_front

    return _inject_doc_front(None, ctx)


def test_doc_front_mention_inject():
    """提及注入：最近窗口内消息含路径 → 前置区原文注入（稳定前缀后/历史前）。"""
    from backend.orchestration.fsm import FsmContext

    mm, conv_id, doc1, doc2, tmp = _mk_doc_env()
    _seed(mm, conv_id, 2)
    
    mm.record_doc_file(conv_id, doc1, os.path.getmtime(doc1), os.path.getsize(doc1), "h1")
    
    cfg = {"context": {"doc": {"mention_window": 3, "quiescent_rounds": 5, "max_files": 2, "max_chars": 20000}}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="看看 guide.md 的指南", workspace=tmp)
    out = _inject(ctx)
    assert "指南内容" in out, "提及文件应前置注入原文"
    assert "规格内容" not in out, "从未读取/提及的文件不注入"


def test_doc_front_quiescent_archive():
    """inactive 归档：超过 quiescent_rounds 轮无提及 → 缓存移除（不再注入）。"""
    mm, conv_id, doc1, doc2, tmp = _mk_doc_env()
    _seed(mm, conv_id, 6)
    mm.record_doc_file(conv_id, doc1, os.path.getmtime(doc1), os.path.getsize(doc1), "h1")
    
    from backend.orchestration.fsm import FsmContext

    cfg = {"context": {"doc": {"mention_window": 3, "quiescent_rounds": 5, "max_files": 2, "max_chars": 20000}}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="继续其他话题", workspace=tmp)
    
    _seed(mm, conv_id, 5)
    _inject(ctx)
    cache = mm.get_doc_cache(conv_id)
    assert not any(c["path"] == doc1 for c in cache), "连续 5 轮无提及 → doc_cache 归档移除"


def test_doc_front_stale_on_file_change():
    """失效检测：文件 mtime/size 变更 → 旧内容移除（stale），不再注入旧内容。"""
    mm, conv_id, doc1, doc2, tmp = _mk_doc_env()
    _seed(mm, conv_id, 2)
    mm.record_doc_file(conv_id, doc1, os.path.getmtime(doc1), os.path.getsize(doc1), "h1")
    
    time.sleep(0.05)
    with open(doc1, "w", encoding="utf-8") as f:
        f.write("新内容：完全不同的指南")
    from backend.orchestration.fsm import FsmContext

    cfg = {"context": {"doc": {"mention_window": 3, "quiescent_rounds": 5, "max_files": 2, "max_chars": 20000}}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="继续看 guide.md", workspace=tmp)
    out = _inject(ctx)
    assert "新内容" not in out, "文件被改 → 移除旧内容（stale），不注入旧内容"
    cache = mm.get_doc_cache(conv_id)
    assert not any(c["path"] == doc1 for c in cache), "失效 → 缓存条目移除（下次提及重新 file_read）"


def test_doc_front_quota_lru():
    """配额 LRU：超过 max_files=2 → 只注入最近提及的 2 个。"""
    mm, conv_id, doc1, doc2, tmp = _mk_doc_env()
    doc3 = os.path.join(tmp, "third.md")
    with open(doc3, "w", encoding="utf-8") as f:
        f.write("第三份文档内容" * 20)
    _seed(mm, conv_id, 3)
    for d in (doc1, doc2, doc3):
        mm.record_doc_file(conv_id, d, os.path.getmtime(d), os.path.getsize(d), "h")
    
    from backend.orchestration.fsm import FsmContext

    cfg = {"context": {"doc": {"mention_window": 3, "quiescent_rounds": 5, "max_files": 2, "max_chars": 20000}}}
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id,
                     user_message=f"三份都要 {os.path.basename(doc1)} {os.path.basename(doc2)} {os.path.basename(doc3)}",
                     workspace=tmp)
    out = _inject(ctx)
    assert out.count("[active 文档") == 2, f"配额 max_files=2，实际注入 {out.count('[active 文档')} 份"


def test_reset_fold_uses_injected_summarizer_reset_style():
    """端到端：真实注入闭包（make_llm_summarizer）下 reset_fold 必须走 reset 指令
    （review 修复：闭包签名支持 style 参数动态选 prompt，P3 抗锚定在生产路径生效）。"""
    mm, tmp = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 5)

    class _LLM:
        def __init__(self):
            self.prompts = []

        async def stream_chat(self, messages, user_message="", **kw):
            self.prompts.append((messages[0].get("content") or "") if messages else "")
            yield ("content", "## 需求演变史\n初始需求 → 修改意见")

    llm = _LLM()
    from backend.memory.summarizer import make_llm_summarizer

    mm.summarizer = make_llm_summarizer(llm, {"model": "m", "api_key": "k", "base_url": "u"})
    tok = config_var.set(_CFG)
    try:
        summary = asyncio.run(mm.reset_fold(conv_id))
    finally:
        config_var.reset(tok)
    assert summary and "需求演变史" in summary, "reset_fold 应产出 reset 风格摘要"
    assert llm.prompts, "真实闭包应被调用"
    assert "需求演变史" in llm.prompts[0], f"reset_fold 必须走 _RESET_PROMPT，实际: {llm.prompts[0][:40]}"
    assert "Requirement Background" not in llm.prompts[0], "不得走 normal 五维指令（P3 失效）"




def test_summarizer_reset_style_prompt():
    """make_llm_summarizer(style='reset') 使用 _RESET_PROMPT（需求演变史分桶）。"""
    from backend.memory.summarizer import _RESET_PROMPT, make_llm_summarizer

    assert "需求演变史" in _RESET_PROMPT, "reset 摘要含需求演变史桶"
    assert "旧方案基于旧需求" in _RESET_PROMPT, "reset 摘要显式标注旧方案需重估（抗锚定）"

    class _LLM:
        def __init__(self):
            self.calls = []

        async def stream_chat(self, messages, user_message="", **kw):
            self.calls.append(messages)
            yield ("content", "reset 摘要输出")

    llm = _LLM()
    sz = make_llm_summarizer(llm, {"model": "m", "api_key": "k", "base_url": "u"}, style="reset")
    out = asyncio.run(sz([{"role": "user", "content": "内容"}]))
    assert out == "reset 摘要输出"
    assert "需求演变史" in llm.calls[0][0]["content"], "reset 风格走 _RESET_PROMPT"
    
    llm2 = _LLM()
    sz2 = make_llm_summarizer(llm2, {"model": "m", "api_key": "k", "base_url": "u"})
    asyncio.run(sz2([{"role": "user", "content": "x"}]))
    assert "Requirement Background" in llm2.calls[0][0]["content"], "normal 默认仍走 _PROMPT"
