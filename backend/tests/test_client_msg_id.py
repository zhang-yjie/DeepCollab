# -*- coding: utf-8 -*-
"""client_msg_id 链路自测（c1-c5 数据层用例；c6 为读码复核，见任务报告）。

覆盖：
- c1: add_message 传入 client_msg_id 后落库，get_messages 回传一致；
- c2: get_messages_page / get_messages_incremental 每行都含 client_msg_id 字段；
- c3: upsert_draft_message 写入 client_msg_id，finalize_draft_message 后仍保留；
- c4: 存量库（无 client_msg_id 列）打开时自动补列，读写不报错；
- c5: draft_registry 绑定 client_msg_id 后 register+flush 落库草稿行带该值，
      定稿后仍保留且 turn_client_id 未清空（done 链条可取）。
"""
import sqlite3
import tempfile
from datetime import datetime, timezone

from backend.memory.store import MemoryManager
from backend.orchestration import draft_registry


def _cleanup(conv: str) -> None:
    draft_registry.unregister(conv)
    draft_registry.unbind_turn_client_id(conv)


def test_add_message_client_msg_id_roundtrip():
    """c1: add_message 传入 client_msg_id 后落库，get_messages 回传且值一致。"""
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-c1"
            m.ensure_conversation(conv)
            mid = m.add_message(conv, "user", "hello", client_msg_id="c-abc-1")
            assert mid is not None
            rows = m.get_messages(conv)
            assert len(rows) == 1
            assert rows[0]["client_msg_id"] == "c-abc-1"
        finally:
            m.conn.close()


def test_paged_and_incremental_rows_have_client_msg_id():
    """c2: get_messages_page 与 get_messages_incremental 每行都含 client_msg_id。"""
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-c2"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "u1", client_msg_id="c-u1")
            m.add_message(conv, "assistant", "a1", client_msg_id="c-a1")
            m.add_message(conv, "user", "u2")  # 未传 client_msg_id

            page, _ = m.get_messages_page(conv, limit=10)
            assert page, "分页应返回消息"
            for r in page:
                assert "client_msg_id" in r

            inc, _ = m.get_messages_incremental(conv, after_id=0, limit=10)
            assert inc, "增量应返回消息"
            for r in inc:
                assert "client_msg_id" in r

            by_content = {r["content"]: r["client_msg_id"] for r in page}
            assert by_content["u1"] == "c-u1"
            assert by_content["a1"] == "c-a1"
            assert by_content["u2"] == ""
        finally:
            m.conn.close()


def test_draft_client_msg_id_preserved_after_finalize():
    """c3: upsert_draft_message 写入 client_msg_id，finalize 后仍保留。"""
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-c3"
            m.ensure_conversation(conv)
            draft_id = m.upsert_draft_message(
                conv, "草稿正文", reasoning_content="思考", speaker="main",
                client_msg_id="c-draft-1",
            )
            assert draft_id is not None
            draft_rows = [r for r in m.get_messages(conv) if r["id"] == draft_id]
            assert draft_rows and draft_rows[0]["msg_type"] == "draft"
            assert draft_rows[0]["client_msg_id"] == "c-draft-1"

            ok = m.finalize_draft_message(draft_id, "定稿正文", "思考", msg_type="normal")
            assert ok is True
            after = [r for r in m.get_messages(conv) if r["id"] == draft_id]
            assert after and after[0]["msg_type"] == "normal"
            assert after[0]["client_msg_id"] == "c-draft-1"
        finally:
            m.conn.close()


def _make_legacy_db(db_path: str) -> None:
    """构造仅含旧列（无 client_msg_id）的最小存量库。"""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY,
                title TEXT DEFAULT '',
                scenario TEXT DEFAULT 'general',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                msg_type TEXT DEFAULT 'normal',
                source TEXT DEFAULT 'direct',
                created_at TEXT NOT NULL
            );
            """
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO conversations (id, title, scenario, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("legacy-conv", "旧会话", "general", now, now),
        )
        conn.commit()
    finally:
        conn.close()


def test_legacy_db_auto_adds_client_msg_id_column():
    """c4: 存量库（无 client_msg_id 列）打开时自动补列，读写不报错。"""
    with tempfile.TemporaryDirectory() as d:
        db_path = f"{d}/chat.db"
        _make_legacy_db(db_path)

        m = MemoryManager(data_dir=d)
        try:
            cols = {r[1] for r in m.conn.execute("PRAGMA table_info(messages)").fetchall()}
            assert "client_msg_id" in cols

            conv = "legacy-conv"
            mid = m.add_message(conv, "user", "存量后续写入", client_msg_id="c-legacy-1")
            assert mid is not None
            rows = m.get_messages(conv)
            target = [r for r in rows if r["id"] == mid]
            assert target and target[0]["client_msg_id"] == "c-legacy-1"
        finally:
            m.conn.close()


def test_draft_registry_bind_turn_client_id_flow():
    """c5: bind_turn_client_id 后 register+flush 落库草稿行带绑定值，定稿后仍保留。"""
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        conv = "conv-c5"
        try:
            m.ensure_conversation(conv)
            draft_registry.bind_memory(m)
            draft_registry.bind_turn_client_id(conv, "m-test-1")
            draft_registry.register(conv, lambda: ("模拟正文", "模拟思考"), speaker="main")

            assert draft_registry.flush_conv(conv) is True
            draft_rows = [r for r in m.get_messages(conv) if r["msg_type"] == "draft"]
            assert len(draft_rows) == 1
            assert draft_rows[0]["client_msg_id"] == "m-test-1"
            mid = draft_rows[0]["id"]

            assert m.finalize_draft_message(mid, "定稿正文", "模拟思考", msg_type="normal") is True
            after = [r for r in m.get_messages(conv) if r["id"] == mid]
            assert after and after[0]["client_msg_id"] == "m-test-1"
            # 定稿后 turn_client_id 未清空（done 链条仍可取其落库 client_msg_id）
            assert draft_registry.turn_client_id(conv) == "m-test-1"
        finally:
            _cleanup(conv)
            m.conn.close()
