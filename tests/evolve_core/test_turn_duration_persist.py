"""金标集：turn 耗时持久化（v3.74）。

验证：done 事件带出的 turn_duration_ms 随消息落库，get_messages 读回——
重启服务/重开会话后角色标签旁耗时不再丢失（此前只推事件不落库）。
"""
import pytest
from conftest import make_env


@pytest.mark.evolve_core
def test_turn_duration_persist(tmp_path):
    """add_message 带 turn_duration_ms → get_messages 原样带回（None 不落库）。"""
    mm, _st, _ws = make_env(str(tmp_path))
    cid = mm.create_conversation()["id"]

    mm.add_message(cid, "user", "q1")
    mm.add_message(cid, "assistant", "a1", turn_duration_ms=42100)

    rows = mm.get_messages(cid)
    assert len(rows) == 2
    assert rows[0].get("turn_duration_ms") is None
    assert rows[1]["turn_duration_ms"] == 42100


@pytest.mark.evolve_core
def test_turn_duration_persist_default_none(tmp_path):
    """未传 turn_duration_ms（存量调用方）→ 列默认为 None，不影响既有行为。"""
    mm, _st, _ws = make_env(str(tmp_path))
    cid = mm.create_conversation()["id"]

    mm.add_message(cid, "assistant", "a1")

    rows = mm.get_messages(cid)
    assert rows[0].get("turn_duration_ms") is None
