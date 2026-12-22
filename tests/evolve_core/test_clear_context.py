# -*- coding: utf-8 -*-
"""清空会话上下文（clear_conversation_context / DELETE /api/conversations/{id}/context）：
删除全部消息 + 重置压缩水位 + 清 pipeline_state/doc_cache；会话本身与标题保留。
v3.97：激活中的技能实例随清空一并结束（aborted 终态，含 transition_pending）。
"""
import shutil
import tempfile

import pytest

from conftest import make_env


@pytest.fixture
def mm_env():
    tmp = tempfile.mkdtemp(prefix="dc_clear_")
    mm, st, _ = make_env(tmp)
    yield mm, st
    try:
        mm.conn.close()
    except Exception:
        pass
    shutil.rmtree(tmp, ignore_errors=True)


def _mk_conv(mm) -> str:
    return mm.create_conversation(model="deepseek-v4-flash")["id"]


def _row(mm, sql, args=()):
    return mm.conn.execute(sql, args).fetchone()


def test_clear_context_deletes_messages_and_keeps_conv(mm_env):
    mm, st = mm_env
    conv_id = _mk_conv(mm)
    mm.add_message(conv_id, "user", "你好")
    mm.add_message(conv_id, "assistant", "我在")
    mm.add_message(conv_id, "system", "摘要", msg_type="summary")
    
    mm.conn.execute(
        "INSERT INTO pipeline_state (conv_id) VALUES (?)",
        (conv_id,),
    )
    mm.conn.commit()

    mm.clear_conversation_context(conv_id)

    assert mm.get_messages(conv_id) == []
    assert mm.get_conversation(conv_id) is not None  
    
    assert tuple(_row(mm, "SELECT compress_watermark, pyramid_level0_count, last_compress_id FROM conversations WHERE id = ?", (conv_id,))) == (0, 0, 0)
    
    assert _row(mm, "SELECT COUNT(*) FROM pipeline_state WHERE conv_id = ?", (conv_id,))[0] == 0
    
    mm.clear_conversation_context(conv_id)
    assert mm.get_conversation(conv_id) is not None


def test_clear_context_keeps_title(mm_env):
    mm, _ = mm_env
    conv_id = _mk_conv(mm)
    mm.update_title(conv_id, "我的标题")
    mm.add_message(conv_id, "user", "内容")

    mm.clear_conversation_context(conv_id)

    after = mm.get_conversation(conv_id)
    assert after is not None and after["title"] == "我的标题"


def test_drop_conv_events_filters_replay():
    from backend import ws_replay

    ws_replay.reset_for_test()
    try:
        ws_replay.record({"type": "token", "conversation_id": "conv-a", "delta": "x"})
        ws_replay.record({"type": "token", "conversation_id": "conv-a", "delta": "y"})
        ws_replay.record({"type": "token", "conversation_id": "conv-b", "delta": "z"})

        ws_replay.drop_conv_events("conv-a")

        out = ws_replay.replay(after=0, epoch=ws_replay._epoch)
        conv_ids = {e.get("conversation_id") for e in out["events"]}
        assert conv_ids == {"conv-b"}  
    finally:
        ws_replay.reset_for_test()


# ------------------------------------------------------------ v3.97 技能实例随清空结束

def _endpoint_env(monkeypatch):
    """端点级环境：SUPERGUY_DATA_DIR 指向临时目录，startup 重建 memory+skill 服务。"""
    from fastapi.testclient import TestClient
    from conftest import api_headers

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_clear_skill_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    client = TestClient(main_mod.app, headers=api_headers())
    return client, main_mod, tmp


def _insert_skill_instance(repo, conv_id: str, instance_id: str, status: str):
    from backend.skill_engine.engine import SkillInstance

    repo.insert_instance(SkillInstance(
        instance_id=instance_id, conversation_id=conv_id,
        skill_id="collaboration-workflow", definition_version="4.2",
        state="STAGE_EXECUTION", status=status,
        created_at="2026-01-01T00:00:00", updated_at="2026-01-01T00:00:00",
    ))


def test_clear_context_aborts_active_skill_instance(monkeypatch):
    """激活中的技能实例随清空上下文置 aborted 终态；flow-status 面板失活。"""
    from backend.skill_engine.service import get_skill_service

    client, main_mod, tmp = _endpoint_env(monkeypatch)
    try:
        with client:  # 进入 lifespan → startup 重建 memory + skill 服务
            conv_id = main_mod.memory.create_conversation(model="deepseek-v4-flash")["id"]
            repo = get_skill_service().repository
            _insert_skill_instance(repo, conv_id, "inst-ctx-clear-a", status="active")

            r = client.delete(f"/api/conversations/{conv_id}/context")
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True
            assert data["skill_aborted"] is True

            after = repo.get_instance("inst-ctx-clear-a")
            assert after is not None and after.status == "aborted"
            # 仲裁视角：实例已不在激活集合 → 路由回 Solo
            assert repo.get_active_by_conv(conv_id) is None
            # 协作面板数据源失活（前端「工作流」页签不再显示激活状态）
            fr = client.get("/api/skills/flow-status",
                            params={"conversation_id": conv_id})
            assert fr.status_code == 200
            assert fr.json()["active"] is False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_clear_context_aborts_transition_pending_instance(monkeypatch):
    """两阶段确认挂起（transition_pending）实例同样被结束——
    区别于 /api/collab/cancel 的 release（该态拒绝释放），清空语义是终止。"""
    from backend.skill_engine.service import get_skill_service

    client, main_mod, tmp = _endpoint_env(monkeypatch)
    try:
        with client:  # 进入 lifespan → startup 重建 memory + skill 服务
            conv_id = main_mod.memory.create_conversation(model="deepseek-v4-flash")["id"]
            repo = get_skill_service().repository
            _insert_skill_instance(repo, conv_id, "inst-ctx-clear-p",
                                   status="transition_pending")

            r = client.delete(f"/api/conversations/{conv_id}/context")
            assert r.status_code == 200
            assert r.json()["skill_aborted"] is True
            assert repo.get_instance("inst-ctx-clear-p").status == "aborted"
            assert repo.get_active_by_conv(conv_id) is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_clear_context_without_skill_instance_reports_not_aborted(monkeypatch):
    """无技能实例的会话清空：ok 不受影响，skill_aborted=false（回归保障）。"""
    client, main_mod, tmp = _endpoint_env(monkeypatch)
    try:
        with client:  # 进入 lifespan → startup 重建 memory + skill 服务
            conv_id = main_mod.memory.create_conversation(model="deepseek-v4-flash")["id"]
            r = client.delete(f"/api/conversations/{conv_id}/context")
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True
            assert data["skill_aborted"] is False
            assert main_mod.memory.get_conversation(conv_id) is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
