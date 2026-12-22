"""v3.57：WS 断线补拉——事件环形缓冲 + 全局 _seq + 进程纪元 + 游标重放。

根治「断线丢事件 → 工具 running/消息 streaming 永久卡死」：
- record() 给每条事件注入全局单调递增 _seq 与进程纪元 _epoch 并写入环形缓冲；
- replay(after, epoch) 返回 seq > after 的事件；后端重启（epoch 不符）或缓冲
  淘汰（after < 缓冲最老 seq）→ truncated=True。
"""
import pytest

from backend import ws_replay


@pytest.fixture(autouse=True)
def _clean_buffer():
    ws_replay.reset_for_test()
    yield
    ws_replay.reset_for_test()


def test_record_injects_seq_and_epoch():
    p = {"type": "token", "delta": "a"}
    assert ws_replay.record(p) == 1
    assert p["_seq"] == 1
    assert p["_epoch"] == ws_replay._epoch  


def test_replay_returns_events_after_cursor_in_order():
    for i in range(3):
        ws_replay.record({"type": "x", "i": i})

    data = ws_replay.replay(after=1, epoch=ws_replay._epoch)
    assert data["truncated"] is False
    assert data["next_seq"] == 3
    
    assert [e["_seq"] for e in data["events"]] == [2, 3]
    assert [e["i"] for e in data["events"]] == [1, 2]

    
    assert len(ws_replay.replay(after=0, epoch=ws_replay._epoch)["events"]) == 3
    
    data = ws_replay.replay(after=3, epoch=ws_replay._epoch)
    assert data["events"] == []
    assert data["truncated"] is False


def test_truncated_when_process_restarted_epoch_mismatch():
    for i in range(3):
        ws_replay.record({"type": "old", "i": i})
    old_epoch = ws_replay._epoch
    
    ws_replay.reset_for_test()
    ws_replay._epoch = old_epoch + 1
    ws_replay.record({"type": "new"})

    
    data = ws_replay.replay(after=3, epoch=old_epoch)
    assert data["truncated"] is True
    assert [e["type"] for e in data["events"]] == ["new"]  
    assert data["next_seq"] == 1
    assert data["epoch"] == ws_replay._epoch  


def test_truncated_when_buffer_evicted():
    
    import collections

    ws_replay._buffer = collections.deque(maxlen=3)
    ws_replay._next_seq = 0
    for i in range(5):
        ws_replay.record({"type": "x", "i": i})

    data = ws_replay.replay(after=1, epoch=ws_replay._epoch)  
    assert data["truncated"] is True
    assert [e["i"] for e in data["events"]] == [2, 3, 4]
    ws_replay.reset_for_test()


def test_emit_records_event_with_seq_and_epoch():
    """集成：emit 统一出口（ws=None 只旁路）→ payload 注入 _seq/_epoch 并入缓冲。"""
    import asyncio

    from backend.orchestration.emit import emit

    payload = {"type": "token", "delta": "好"}
    asyncio.run(emit(None, payload))
    assert payload["_seq"] == 1
    assert payload["_epoch"] == ws_replay._epoch
    data = ws_replay.replay(after=0, epoch=ws_replay._epoch)
    assert len(data["events"]) == 1
    assert data["events"][0]["type"] == "token"
    assert data["events"][0]["delta"] == "好"
