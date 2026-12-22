import tempfile

from backend.memory.store import MemoryManager


def make_manager(tmpdir: str) -> MemoryManager:
    return MemoryManager(data_dir=tmpdir)


def test_incremental_skips_draft_returns_finalized():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-draft"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "问题")
            draft_id = m.upsert_draft_message(conv, "", reasoning_content="思考中", speaker="main")
            assert draft_id is not None
            rows, has_more = m.get_messages_incremental(conv, after_id=1, limit=10)
            assert rows == []
            assert has_more is True
            m.finalize_draft_message(draft_id, "最终回复", "思考全文", msg_type="normal")
            rows, _ = m.get_messages_incremental(conv, after_id=1, limit=10)
            assert [r["content"] for r in rows] == ["最终回复"]
            assert rows[0]["msg_type"] == "normal"
        finally:
            m.conn.close()


def test_incremental_after_draft_id_returns_later_rows():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-draft2"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "问题")
            draft_id = m.upsert_draft_message(conv, "", reasoning_content="x")
            m.add_message(conv, "user", "下一条", msg_type="normal")
            rows, _ = m.get_messages_incremental(conv, after_id=draft_id, limit=10)
            assert [r["content"] for r in rows] == ["下一条"]
        finally:
            m.conn.close()
