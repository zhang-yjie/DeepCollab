"""M-opt B5 + §5.4 v3.13：自动压缩双触发（A 轮数 / B 内容占比）测试。

验收点：
- 配置三参数生效：context.compress_turns（A 触发轮数，默认 6）/ compress_ratio（B 占比，默认 0.5）/
  max_context_tokens（C 最大 token 数，默认 600K）；非法值回退默认；旧键 compression_ratio 兼容
- 双触发先到先压：满 6 轮 或 沟通内容 > 600K×50% = 300K token
- 沟通内容含思维链（reasoning_content）
- compress_after_turn 自适应保留轮数：压后仍超 B 阈值 → 保留轮数逐级递减；本次结束后重置，
  下次触发仍从 compress_turns 开始

单测纯机械，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core.context import config_var  # noqa: E402
from backend.memory.store import (  # noqa: E402
    AUTO_COMPRESS_RATIO,
    DEFAULT_COMPRESS_TURNS,
    DEFAULT_MAX_CONTEXT_TOKENS,
    _estimate_tokens,
)


def _seed_conv(tmp, chars: int, turns: int = 1):
    """建会话 + 写入 turns 轮中文对话（每轮 user chars 字符 + assistant 1 字符）。

    used ≈ turns × chars × 1.8 tokens（中文系数 1.0 × 安全系数 1.8）。
    """
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mm.ensure_conversation(conv_id)
    for _ in range(turns):
        mm.add_message(conv_id, "user", "中" * chars, msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", "答", msg_type="normal", source="direct", speaker="main")
    return mm, conv_id


def test_default_config_values():
    """v3.19 参数放宽（用户拍板，§5.4/§12#57）：A=9 轮 / B=60% / C=600K（B 线 = 360K）。"""
    assert AUTO_COMPRESS_RATIO == 0.6
    assert DEFAULT_COMPRESS_TURNS == 9
    assert DEFAULT_MAX_CONTEXT_TOKENS == 600000


def test_compress_eligible_ratio_config():
    """B 触发：沟通内容 > max_context_tokens × compress_ratio（单轮 200K 中文字符，
    v3.80 口径 UTF-8 字节/4 ≈ 150K token）。

    150K > 0.5×240K=120K 触发；0.8×240K=192K 不触发；0.3×240K=72K 触发。
    单轮 user 计数 1 < 6，排除 A 干扰。
    """
    tmp = tempfile.mkdtemp(prefix="dc_b5_ratio_")
    mm, conv_id = _seed_conv(tmp, 200000)
    used = _estimate_tokens("中" * 200000)
    assert used > 120000, f"前置条件：used={used} 应 > 120K"

    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True
    finally:
        config_var.reset(tok)

    tok = config_var.set({"context": {"compress_ratio": 0.8, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)

    tok = config_var.set({"context": {"compress_ratio": 0.3, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True
    finally:
        config_var.reset(tok)


def test_compress_eligible_max_tokens_config():
    """C 生效：max_context_tokens 决定 B 阈值（150K used 在 200K/400K 阈值下的触发差异）。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_maxtok_")
    mm, conv_id = _seed_conv(tmp, 200000)

    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 200000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True  
    finally:
        config_var.reset(tok)

    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 400000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False  
    finally:
        config_var.reset(tok)


def test_compress_eligible_turns_trigger():
    """A 触发：user 提问计数 ≥ compress_turns（默认 6）即触发，与内容大小无关。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_turns_")
    
    mm, conv_id = _seed_conv(tmp, 10, turns=5)
    tok = config_var.set({"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)

    
    mm2, conv_id2 = _seed_conv(tmp, 10, turns=6)
    tok = config_var.set({"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000}})
    try:
        assert asyncio.run(mm2._auto_compress_eligible(conv_id2)) is True
    finally:
        config_var.reset(tok)

    
    mm3, conv_id3 = _seed_conv(tmp, 10, turns=7)
    tok = config_var.set({"context": {"compress_turns": 10, "compress_ratio": 0.5, "max_context_tokens": 600000}})
    try:
        assert asyncio.run(mm3._auto_compress_eligible(conv_id3)) is False
    finally:
        config_var.reset(tok)
    tok = config_var.set({"context": {"compress_turns": 7, "compress_ratio": 0.5, "max_context_tokens": 600000}})
    try:
        assert asyncio.run(mm3._auto_compress_eligible(conv_id3)) is True
    finally:
        config_var.reset(tok)


def test_compress_eligible_reasoning_content_counts():
    """v3.73：触发线丢弃思维链——content 小但 reasoning_content 大也不触发
    （思维链不进摘要也不影响触发，正文保留更久）。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_rsn_")
    mm, conv_id = _seed_conv(tmp, 100)  
    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 240000}})
    try:
        
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)

    
    with mm.conn_lock:
        mm.conn.execute(
            "UPDATE messages SET reasoning_content = ? WHERE conversation_id = ? AND role = 'assistant'",
            ("中" * 200000, conv_id),
        )
        mm.conn.commit()
    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)


def test_compress_eligible_default_and_invalid():
    """无配置 → 默认三参数生效；非法值 → 回退默认。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_default_")
    mm, conv_id = _seed_conv(tmp, 480000)  

    
    tok = config_var.set({})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True
    finally:
        config_var.reset(tok)

    
    for bad in (0, 1, -0.1, 1.5, "abc"):
        tok = config_var.set({"context": {"compress_ratio": bad}})
        try:
            assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True, f"ratio={bad!r} 应回退默认"
        finally:
            config_var.reset(tok)

    
    for bad in (0, -1, 500, True, "abc"):
        tok = config_var.set({"context": {"max_context_tokens": bad}})
        try:
            assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True, f"max_tokens={bad!r} 应回退默认"
        finally:
            config_var.reset(tok)

    
    mm2, conv_id2 = _seed_conv(tmp, 10, turns=8)
    tok = config_var.set({"context": {"compress_turns": 0}})
    try:
        assert asyncio.run(mm2._auto_compress_eligible(conv_id2)) is False
    finally:
        config_var.reset(tok)
    mm3, conv_id3 = _seed_conv(tmp, 10, turns=9)
    tok = config_var.set({"context": {"compress_turns": "abc"}})
    try:
        assert asyncio.run(mm3._auto_compress_eligible(conv_id3)) is True
    finally:
        config_var.reset(tok)


def test_compress_eligible_legacy_compression_ratio_key():
    """旧键 compression_ratio 兼容：旧 config.json 平滑迁移（0.5 触发 / 0.8 不触发）。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_legacy_")
    mm, conv_id = _seed_conv(tmp, 200000)

    tok = config_var.set({"context": {"compression_ratio": 0.5, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is True
    finally:
        config_var.reset(tok)

    tok = config_var.set({"context": {"compression_ratio": 0.8, "max_context_tokens": 240000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)


def test_compress_eligible_short_conv():
    """短会话（内容小且轮数少）不触发。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_short_")
    mm, conv_id = _seed_conv(tmp, 100)  

    tok = config_var.set({"context": {"compress_ratio": 0.5, "max_context_tokens": 600000}})
    try:
        assert asyncio.run(mm._auto_compress_eligible(conv_id)) is False
    finally:
        config_var.reset(tok)


def test_compress_after_turn_adaptive_retain():
    """compress_after_turn 自适应保留轮数：内容极大时 6→5→… 递减直到达标。

    8 轮 × (user 100K 字符 ≈180K token)。v3.19 P1：user 原话永不压——
    折叠只针对 assistant 轮（全部 user 保留），折叠后保留最近 1 轮 assistant。
    """
    tmp = tempfile.mkdtemp(prefix="dc_b5_adapt_")
    mm, conv_id = _seed_conv(tmp, 100000, turns=8)

    tok = config_var.set({"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        summary = asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)

    assert summary, "应触发压缩并返回摘要"
    with mm.conn_lock:
        rows = mm.conn.execute(
            "SELECT role FROM messages WHERE conversation_id = ? AND msg_type = 'normal' ORDER BY id",
            (conv_id,),
        ).fetchall()
        sum_rows = mm.conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND msg_type = 'summary'",
            (conv_id,),
        ).fetchone()[0]
    user_cnt = sum(1 for r in rows if r[0] == "user")
    assert user_cnt == 8, f"v3.19 P1：user 原话永不压（全部保留），实际保留 {user_cnt} 轮"
    assert sum_rows == 1, "旧摘要应合并为单条总摘要"


def test_compress_after_turn_reset_next_trigger():
    """本次压缩成功后重置：下次触发仍从 compress_turns（6 轮）开始保留（assistant 轮）。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_reset_")
    
    mm, conv_id = _seed_conv(tmp, 100000, turns=8)
    tok = config_var.set({"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        assert asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)

    
    for _ in range(6):
        mm.add_message(conv_id, "user", "新问题", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", "新答", msg_type="normal", source="direct", speaker="main")
    tok = config_var.set({"context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        assert asyncio.run(mm.compress_after_turn(conv_id))
    finally:
        config_var.reset(tok)

    with mm.conn_lock:
        rows = mm.conn.execute(
            "SELECT role FROM messages WHERE conversation_id = ? AND msg_type = 'normal' ORDER BY id",
            (conv_id,),
        ).fetchall()
    user_cnt = sum(1 for r in rows if r[0] == "user")
    assert user_cnt == 14, f"v3.19 P1：user 原话永不压（全部保留），实际保留 {user_cnt} 轮"


def test_compress_after_turn_short_conv_noop():
    """短会话（不足 MIN_COMPRESS_MESSAGES）不压缩。"""
    tmp = tempfile.mkdtemp(prefix="dc_b5_short2_")
    mm, conv_id = _seed_conv(tmp, 10, turns=2)  
    tok = config_var.set({"context": {"compress_turns": 2, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        assert asyncio.run(mm.compress_after_turn(conv_id)) is None
    finally:
        config_var.reset(tok)
