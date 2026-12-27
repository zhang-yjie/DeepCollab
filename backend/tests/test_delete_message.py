# -*- coding: utf-8 -*-
"""delete_message_by_client_id：发送失败撤回/重发按 client_msg_id 删单条消息。"""
import tempfile

from backend.memory.store import MemoryManager


def test_delete_message_by_client_id():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-del"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "keep", client_msg_id="c-keep")
            m.add_message(conv, "user", "drop-me", client_msg_id="c-drop")
            assert len(m.get_messages(conv)) == 2

            assert m.delete_message_by_client_id(conv, "c-drop") == 1
            rows = m.get_messages(conv)
            assert [r["content"] for r in rows] == ["keep"]

            assert m.delete_message_by_client_id(conv, "c-drop") == 0
            assert m.delete_message_by_client_id(conv, "") == 0
        finally:
            m.conn.close()


def test_delete_message_by_client_id_other_conv_untouched():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            m.ensure_conversation("conv-a")
            m.ensure_conversation("conv-b")
            m.add_message("conv-a", "user", "a", client_msg_id="c-1")
            m.add_message("conv-b", "user", "b", client_msg_id="c-1")
            assert m.delete_message_by_client_id("conv-a", "c-1") == 1
            assert len(m.get_messages("conv-a")) == 0
            assert len(m.get_messages("conv-b")) == 1
        finally:
            m.conn.close()


def test_delete_message_by_client_id_removes_interrupted_notice():
    """撤回/重发时，紧随用户消息的 interrupted 失败提示一并删除；正常回复不受影响。"""
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-del-int"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "keep", client_msg_id="c-keep")
            m.add_message(conv, "assistant", "正常回答", client_msg_id="m-keep")
            m.add_message(conv, "user", "重发我", client_msg_id="c-drop")
            m.add_message(conv, "assistant", "连接超时，请检查网络或 API 地址",
                          msg_type="interrupted", client_msg_id="m-int")
            assert len(m.get_messages(conv)) == 4

            assert m.delete_message_by_client_id(conv, "c-drop") == 2
            rows = m.get_messages(conv)
            assert [r["content"] for r in rows] == ["keep", "正常回答"]
        finally:
            m.conn.close()
