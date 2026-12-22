from __future__ import annotations

import asyncio
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.memory.store import MemoryManager


def _make(tmp_path):
    return MemoryManager(data_dir=str(tmp_path / "data"))


def _conv(mem, conv_id, updated_at, sort_at=None):
    mem.conn.execute(
        "INSERT INTO conversations (id, title, scenario, created_at, updated_at, sort_at)"
        " VALUES (?,?,?,?,?,?)",
        (conv_id, conv_id, "general", updated_at, updated_at, sort_at),
    )
    mem.conn.commit()


def _order(mem):
    return [c["id"] for c in mem.list_conversations_with_stats()]


def test_reorder_moves_conv_to_top(tmp_path):
    mem = _make(tmp_path)
    _conv(mem, "old", "2026-01-01T00:00:00+00:00")
    _conv(mem, "new", "2026-06-01T00:00:00+00:00")
    assert _order(mem) == ["new", "old"]
    assert mem.set_conversation_sort("old") is True
    assert _order(mem) == ["old", "new"]
    mem.conn.close()


def test_reorder_keeps_updated_at(tmp_path):
    mem = _make(tmp_path)
    _conv(mem, "old", "2026-01-01T00:00:00+00:00")
    mem.set_conversation_sort("old")
    assert mem.get_conversation("old")["updated_at"] == "2026-01-01T00:00:00+00:00"
    sort_at = mem.conn.execute(
        "SELECT sort_at FROM conversations WHERE id = 'old'"
    ).fetchone()[0]
    assert sort_at
    mem.conn.close()


def test_reorder_persists_across_restart(tmp_path):
    mem = _make(tmp_path)
    _conv(mem, "old", "2026-01-01T00:00:00+00:00")
    _conv(mem, "new", "2026-06-01T00:00:00+00:00")
    mem.set_conversation_sort("old")
    mem.conn.close()
    again = _make(tmp_path)
    assert _order(again) == ["old", "new"]
    again.conn.close()


def test_sort_at_empty_falls_back_to_updated_at(tmp_path):
    mem = _make(tmp_path)
    _conv(mem, "a", "2026-01-01T00:00:00+00:00")
    _conv(mem, "b", "2026-02-01T00:00:00+00:00")
    _conv(mem, "c", "2026-03-01T00:00:00+00:00", "")
    assert _order(mem) == ["c", "b", "a"]
    mem.set_conversation_sort("a")
    assert _order(mem) == ["a", "c", "b"]
    mem.conn.close()


def test_reorder_is_order_not_pin(tmp_path):
    mem = _make(tmp_path)
    _conv(mem, "a", "2026-01-01T00:00:00+00:00")
    _conv(mem, "b", "2026-02-01T00:00:00+00:00")
    mem.set_conversation_sort("a")
    assert _order(mem) == ["a", "b"]
    mem.conn.execute("UPDATE conversations SET updated_at = '2030-01-01T00:00:00+00:00' WHERE id = 'b'")
    mem.conn.commit()
    assert _order(mem) == ["b", "a"]
    mem.conn.close()


def test_reorder_endpoint(tmp_path, monkeypatch):
    from backend import main as m

    mem = _make(tmp_path)
    _conv(mem, "old", "2026-01-01T00:00:00+00:00")
    _conv(mem, "new", "2026-06-01T00:00:00+00:00")
    monkeypatch.setattr(m, "memory", mem)
    assert asyncio.run(m.api_conversation_reorder("old"))["ok"] is True
    assert _order(mem)[0] == "old"
    assert asyncio.run(m.api_conversation_reorder("missing"))["ok"] is False
    mem.conn.close()


def test_reorder_requires_local_token():
    from fastapi.testclient import TestClient

    from backend.main import app

    client = TestClient(app)
    assert client.put("/api/conversations/c1/reorder").status_code == 403
