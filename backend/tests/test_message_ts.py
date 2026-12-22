import tempfile

from backend.memory.store import MemoryManager, _created_at_to_ms


def test_get_messages_ts_matches_created_at():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-ts-1"
            m.ensure_conversation(conv)
            m.add_message(conv, "user", "u1")
            m.add_message(conv, "assistant", "a1", speaker="main")
            raw = {r[0]: r[1] for r in m.conn.execute(
                "SELECT id, created_at FROM messages WHERE conversation_id = ?", (conv,)
            ).fetchall()}
            rows = m.get_messages(conv)
            ts_list = [r["ts"] for r in rows]
            assert len(ts_list) == 2
            assert all(isinstance(t, int) for t in ts_list)
            assert all(1_600_000_000_000 < t < 2_000_000_000_000 for t in ts_list)
            for r in rows:
                assert r["ts"] == _created_at_to_ms(raw[r["id"]])
            assert ts_list[0] <= ts_list[1]
        finally:
            m.conn.close()


def test_page_and_incremental_rows_carry_ts():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-ts-2"
            m.ensure_conversation(conv)
            for i in range(3):
                m.add_message(conv, "user", f"u{i}")

            page, _ = m.get_messages_page(conv, limit=10)
            inc, _ = m.get_messages_incremental(conv, after_id=0, limit=10)
            around, _ = m.get_messages_page(conv, around_id=page[1]["id"], limit=10)

            for name, rows in (("page", page), ("incremental", inc), ("around", around)):
                assert rows, name
                for r in rows:
                    assert isinstance(r["ts"], int), (name, r.get("ts"))
            by_id = {r["id"]: r["ts"] for r in page}
            assert by_id == {r["id"]: r["ts"] for r in inc}
            assert by_id == {r["id"]: r["ts"] for r in around}
            raw = {r[0]: r[1] for r in m.conn.execute(
                "SELECT id, created_at FROM messages WHERE conversation_id = ?", (conv,)
            ).fetchall()}
            assert by_id == {mid: _created_at_to_ms(ca) for mid, ca in raw.items()}
        finally:
            m.conn.close()


def test_invalid_created_at_does_not_break_reads():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            conv = "conv-ts-3"
            m.ensure_conversation(conv)
            mid = m.add_message(conv, "user", "u1")
            m.conn.execute("UPDATE messages SET created_at = '' WHERE id = ?", (mid,))
            m.conn.commit()

            rows = m.get_messages(conv)
            target = [r for r in rows if r["id"] == mid]
            assert target and target[0]["ts"] is None

            page, _ = m.get_messages_page(conv, limit=10)
            assert page and page[0]["ts"] is None

            assert _created_at_to_ms(None) is None
            assert _created_at_to_ms("") is None
            assert _created_at_to_ms("not-a-time") is None
        finally:
            m.conn.close()
