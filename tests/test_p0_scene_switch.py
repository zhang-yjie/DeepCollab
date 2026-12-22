# -*- coding: utf-8 -*-
"""场景切换验收测试（v3.41+：场景选择权完全交给用户，仅手动切换）。

覆盖：
1. switch_scene 手动路径：仅切换 expertise 绑定，不折叠上下文（0 LLM 调用 / 无 summary 行 / 原消息不归档）
2. 幂等：同场景 no-op（switched=False, reason=same_scene）
3. 非法：空场景拒绝（reason=invalid_scene）
4. REST：PUT /api/conversations/{id}/expertise 手动切换 ok + 非法场景 400/error

自动识别/自动切换（规则命中、LLM 分类、后台补判）已退役，不再有自动路径测试。
单测纯机械 / 启发式摘要，0 真实 API 调用。
"""

from conftest import api_headers
import asyncio
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

async def _switch(mm, conv_id, scene):
    return await mm.switch_scene(conv_id, scene)


def _make_env(tmp):
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    return mm


def _seed_turns(mm, conv_id, n: int):
    """造 n 轮 user/assistant 消息（assistant 用普通正文，可被折叠）。"""
    for i in range(1, n + 1):
        mm.add_message(conv_id, "user", f"第 {i} 个问题", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"第 {i} 个回答（旧场景执行细节）", msg_type="normal", source="direct", speaker="assistant")


class _CountingSummarizer:
    def __init__(self):
        self.calls = 0

    async def __call__(self, msgs, style=None):
        self.calls += 1
        return "摘要（切换场景不应产生）"


def test_switch_scene_manual_binds_without_fold(tmp_path):
    """v3.89：切换场景仅换绑定，不折叠上下文（0 LLM 调用 / 无 summary 行 / 原消息不归档）。"""
    mm = _make_env(str(tmp_path))
    conv = mm.create_conversation()
    conv_id = conv["id"]
    _seed_turns(mm, conv_id, 3)
    mm.set_expertise(conv_id, ["软件开发"])
    sz = _CountingSummarizer()
    mm.summarizer = sz
    before = [m["id"] for m in mm.get_messages(conv_id)]

    r = asyncio.run(_switch(mm, conv_id, "文学创作"))
    assert r["switched"] is True
    assert r["folded"] is False
    assert r["scene"] == "文学创作"
    assert r["summary"] is None
    assert mm.get_expertise(conv_id) == ["文学创作"]
    assert sz.calls == 0, "切换场景不应调用摘要（不折叠上下文）"
    after = mm.get_messages(conv_id)
    assert [m["id"] for m in after] == before, "切换不应删除/归档任何原有消息"
    assert all(m["msg_type"] == "normal" for m in after)

    assert mm.get_skill(conv_id) == ""




def test_switch_scene_same_scene_noop(tmp_path):
    mm = _make_env(str(tmp_path))
    conv = mm.create_conversation()
    mm.set_expertise(conv["id"], ["软件开发"])
    r = asyncio.run(_switch(mm, conv["id"], "软件开发"))
    assert r["switched"] is False and r["reason"] == "same_scene"
    assert r["folded"] is False




def test_switch_scene_invalid_scene(tmp_path):
    mm = _make_env(str(tmp_path))
    conv = mm.create_conversation()
    r = asyncio.run(_switch(mm, conv["id"], ""))
    assert r["switched"] is False and r["reason"] == "invalid_scene"




def test_api_put_expertise_manual(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_scene_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    conv = mm.create_conversation()
    conv_id = conv["id"]

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "不存在的场景"})
    assert r.status_code == 200
    assert "error" in r.json() and "未知场景" in r.json()["error"]

    
    r = client.put("/api/conversations/conv-unknown-xyz/expertise", json={"scene": "软件开发"})
    assert r.status_code == 200 and "error" in r.json()

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "软件开发"})
    data = r.json()
    assert data.get("ok") is True and data.get("switched") is True
    assert data.get("folded") is False, "场景切换不应再做上下文折叠"
    assert mm.get_expertise(conv_id) == ["软件开发"]

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "软件开发"})
    data = r.json()
    assert data.get("switched") is False
