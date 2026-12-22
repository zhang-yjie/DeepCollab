import asyncio
import os
import tempfile

from backend.memory.store import MemoryManager
from backend.tools import tool_registry


def _mk(tmp_prefix: str):
    tmp = tempfile.mkdtemp(prefix=tmp_prefix)
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    return mm, conv_id


def test_get_message_by_id_returns_full_content():
    mm, conv_id = _mk("dc_msgid_full_")
    long_text = "A" * 5000
    mid1 = mm.add_message(conv_id, "user", long_text, msg_type="normal")
    mid2 = mm.add_message(conv_id, "assistant", "普通回复", msg_type="normal")
    mm.conn.execute(
        "UPDATE messages SET msg_type='archived' WHERE id=?", (mid1,)
    )
    msg = mm.get_message_by_id(conv_id, mid1)
    assert msg and msg["content"] == long_text and msg["msg_type"] == "archived"
    msg2 = mm.get_message_by_id(conv_id, mid2)
    assert msg2 and msg2["content"] == "普通回复" and msg2["id"] == mid2
    assert mm.get_message_by_id(conv_id, 99999999) is None
    assert mm.get_message_by_id(conv_id, "abc") is None


def test_get_message_by_id_cross_conversation_returns_none():
    mm, conv_id = _mk("dc_msgid_cross_")
    mid = mm.add_message(conv_id, "user", "本会话消息")
    _, other_conv = _mk("dc_msgid_cross2_")
    assert mm.get_message_by_id(other_conv, mid) is None
    assert mm.get_message_by_id(conv_id, mid) is not None


def test_tool_msg_id_direct_fetch_full_content():
    mm, conv_id = _mk("dc_msgid_tool_")
    tool = tool_registry.get("search_history")
    assert tool is not None
    long_text = "X" * 25000
    mid = mm.add_message(conv_id, "user", long_text, msg_type="normal")
    r = asyncio.run(tool.execute(msg_id=mid, __memory__=mm, __conv_id__=conv_id))
    assert r.success
    assert r.data and r.data[0]["id"] == mid
    assert r.data[0]["content"] == long_text


def test_tool_msg_id_truncates_over_30000():
    mm, conv_id = _mk("dc_msgid_cap_")
    tool = tool_registry.get("search_history")
    huge = "Y" * 40000
    mid = mm.add_message(conv_id, "user", huge, msg_type="normal")
    r = asyncio.run(tool.execute(msg_id=mid, __memory__=mm, __conv_id__=conv_id))
    assert r.success
    c = r.data[0]["content"]
    assert len(c) < 40000 and "40000" in c and "截断" in c
    assert c.startswith("Y" * 100)


def test_tool_msg_id_invalid_and_missing():
    mm, conv_id = _mk("dc_msgid_bad_")
    tool = tool_registry.get("search_history")
    r = asyncio.run(tool.execute(msg_id="not-an-int", __memory__=mm, __conv_id__=conv_id))
    assert not r.success and "整数" in r.message
    r2 = asyncio.run(tool.execute(msg_id=987654321, __memory__=mm, __conv_id__=conv_id))
    assert r2.success and r2.data == []
    r3 = asyncio.run(tool.execute(keyword="zzz", __memory__=mm, __conv_id__=conv_id))
    assert r3.success and r3.data == []
