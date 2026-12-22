# -*- coding: utf-8 -*-
"""自定义场景切换验收测试（v3.71）：设置面板新增的自定义场景可在顶栏切换。

链路（模拟用户操作）：PUT /api/config 保存自定义场景（settings 场景页签保存）
→ PUT /api/conversations/{id}/expertise 切换（顶栏 ScenePicker，传 key 或显示名）。

覆盖：
1. 自定义场景 key（scene-<时间戳>）切换成功，expertise 写入 key，提示词注入可解析
2. 自定义场景显示名切换成功
3. 未配置场景仍拒绝（未知场景）
4. 内置场景白名单不受影响（回归）
5. v3.88：「系统优化」为内部场景，用户不可手动切换（拒绝）
"""

from conftest import api_headers
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def test_api_put_expertise_custom_scene(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_custom_scene_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())

    
    r = client.put(
        "/api/config",
        json={
            "scenes": {
                "scene-123456": {"name": "我的自定义场景", "builtin": False, "system_prompt": "你是我的专属助手。"},
            }
        },
    )
    assert r.status_code == 200
    cfg = r.json()["config"]
    assert "我的自定义场景" in {s.get("name") for s in cfg.get("scenes", {}).values()}

    conv = mm.create_conversation()
    conv_id = conv["id"]

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "scene-123456"})
    data = r.json()
    assert data.get("ok") is True and data.get("switched") is True
    assert mm.get_expertise(conv_id) == ["scene-123456"]

    
    from backend.agents.scene_router import load_scene_prompts
    from backend.config import load_config

    view = load_scene_prompts(load_config())
    assert view["scene-123456"]["system_prompt"] == "你是我的专属助手。"
    assert view["scene-123456"]["builtin"] is False

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "我的自定义场景"})
    data = r.json()
    assert data.get("ok") is True and data.get("switched") is True
    assert mm.get_expertise(conv_id) == ["我的自定义场景"]

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "不存在的场景"})
    assert r.status_code == 200
    assert "error" in r.json() and "未知场景" in r.json()["error"]

    
    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "软件开发"})
    data = r.json()
    assert data.get("ok") is True and data.get("switched") is True
    assert mm.get_expertise(conv_id) == ["软件开发"]


def test_api_put_expertise_rejects_system_optimization(monkeypatch):
    """v3.88：系统优化为内部场景（系统优化会话专用），用户不可手动切换——中文名与 key 都拒绝。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_opt_reject_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    conv = mm.create_conversation()
    conv_id = conv["id"]

    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "系统优化"})
    data = r.json()
    assert data.get("ok") is False and "内部场景" in data.get("error", ""), data
    assert mm.get_expertise(conv_id) == [], "拒绝切换不应写入 expertise"

    r = client.put(f"/api/conversations/{conv_id}/expertise", json={"scene": "system-optimization"})
    data = r.json()
    assert data.get("ok") is False, data

    r = client.post("/api/projects", json={"name": "P", "workspace": tmp, "scene": "system-optimization"})
    assert "error" in r.json(), f"项目场景不应允许 system-optimization: {r.json()}"

    r = client.post("/api/projects", json={"name": "P2", "workspace": tmp})
    proj = r.json()["project"]
    r = client.put(f"/api/projects/{proj['id']}", json={"scene": "系统优化"})
    assert "error" in r.json(), f"项目场景不应允许中文名: {r.json()}"
