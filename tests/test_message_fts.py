# -*- coding: utf-8 -*-
"""消息 FTS 全文检索测试（v3.20：message_fts FTS5 索引 + LIKE 兜底）。

覆盖：
- test_fts_search_hits：FTS 命中检索，结果第一条 content 含关键字
- test_like_fallback：_fts_ok=False 时 LIKE 兜底仍可命中
- test_fts_insert_trigger：add_message 触发 message_fts 索引写入
- test_delete_conversation_clears_fts：删会话连带清空 FTS 索引
- test_conv_isolation：检索按会话隔离

单测纯机械，0 真实 API 调用。
"""

import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from backend.memory.store import MemoryManager  # noqa: E402


def _make_manager(tmp_path):
    return MemoryManager(data_dir=str(tmp_path))


def test_fts_search_hits(tmp_path):
    """同一会话插入 3 条 normal 消息，检索"预算闭环"命中包含该词的条。"""
    mm = _make_manager(tmp_path)
    conv = mm.create_conversation()["id"]
    mm.add_message(conv, "user", "预算闭环 已达成", msg_type="normal")
    mm.add_message(conv, "assistant", "pipeline budget 说明", msg_type="normal")
    mm.add_message(conv, "user", "今天天气不错", msg_type="normal")
    results = mm.search_messages(conv, "预算闭环")
    assert results, "search_messages 应返回命中结果"
    assert "预算闭环" in results[0]["content"]


def test_like_fallback(tmp_path):
    """_fts_ok=False 时 search_messages 走 LIKE 兜底，仍能命中。"""
    mm = _make_manager(tmp_path)
    conv = mm.create_conversation()["id"]
    mm.add_message(conv, "user", "预算闭环 说明", msg_type="normal")
    mm._fts_ok = False
    results = mm.search_messages(conv, "预算闭环")
    assert results, "LIKE 兜底应返回命中结果"
    assert "预算闭环" in results[0]["content"]


def test_fts_insert_trigger(tmp_path):
    """add_message 3 条后 message_fts 索引行数 == 3（AFTER INSERT 触发器同步）。"""
    mm = _make_manager(tmp_path)
    conv = mm.create_conversation()["id"]
    for i in range(3):
        mm.add_message(conv, "user", f"消息{i} 预算闭环", msg_type="normal")
    count = mm.conn.execute("SELECT COUNT(*) FROM message_fts").fetchone()[0]
    assert count == 3


def test_delete_conversation_clears_fts(tmp_path):
    """delete_conversation 删除消息时 AFTER DELETE 触发器同步清空 FTS 索引。"""
    mm = _make_manager(tmp_path)
    conv = mm.create_conversation()["id"]
    mm.add_message(conv, "user", "预算闭环 一", msg_type="normal")
    mm.add_message(conv, "user", "预算闭环 二", msg_type="normal")
    mm.delete_conversation(conv)
    count = mm.conn.execute("SELECT COUNT(*) FROM message_fts").fetchone()[0]
    assert count == 0


def test_conv_isolation(tmp_path):
    """两个会话各含"预算闭环"消息，检索 conv1 只返回 conv1 的结果。"""
    mm = _make_manager(tmp_path)
    conv1 = mm.create_conversation()["id"]
    conv2 = mm.create_conversation()["id"]
    mm.add_message(conv1, "user", "预算闭环 conv1", msg_type="normal")
    mm.add_message(conv2, "user", "预算闭环 conv2", msg_type="normal")
    results = mm.search_messages(conv1, "预算闭环")
    assert results, "conv1 应命中结果"
    ids_conv1 = {m["id"] for m in mm.get_messages(conv1)}
    assert all(r["id"] in ids_conv1 for r in results), "检索结果应全部属于 conv1"
