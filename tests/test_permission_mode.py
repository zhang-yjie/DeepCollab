# -*- coding: utf-8 -*-
"""权限模式两档（plan / yolo）测试。

- resolve_permission_mode：两档解析 + 缺省回落 yolo + 存量 ask/auto 与非法值归一到 plan；
- /api/config 往返：两档白名单保存/下发（已下线档位与非法值忽略保持原样）；
- 会话级权限模式：存储往返 + 列表与运行入口归一化（存量 ask → plan）；
- plan 档行为：只读工具放行 / 写与命令 fail-closed 拒绝；工具 schema 只注入只读类。
"""
import asyncio
import tempfile

from backend.core.context import resolve_permission_mode





def test_mode_default_yolo():
    assert resolve_permission_mode(None) == "yolo"
    assert resolve_permission_mode({}) == "yolo"
    assert resolve_permission_mode({"permission_mode": ""}) == "yolo"


def test_mode_two_tiers():
    assert resolve_permission_mode({"permission_mode": "plan"}) == "plan"
    assert resolve_permission_mode({"permission_mode": "yolo"}) == "yolo"
    
    assert resolve_permission_mode({"permission_mode": "YOLO"}) == "yolo"
    assert resolve_permission_mode({"permission_mode": "PLAN"}) == "plan"


def test_mode_invalid_and_retired_fall_back_plan():
    for raw in ("evil", "ask", "auto", "  Ask  "):
        assert resolve_permission_mode({"permission_mode": raw}) == "plan"


def test_normalize_permission_mode_keeps_empty():
    from backend.core.context import normalize_permission_mode

    assert normalize_permission_mode(None) == ""
    assert normalize_permission_mode("") == ""
    assert normalize_permission_mode("   ") == ""
    assert normalize_permission_mode("YOLO") == "yolo"
    assert normalize_permission_mode("ask") == "plan"


def test_legacy_auto_authorize_ignored():
    """旧字段退役：auto_authorize 不再参与解析（缺省档 yolo，显式档位优先）。"""
    assert resolve_permission_mode({"auto_authorize": True}) == "yolo"
    assert resolve_permission_mode({"auto_authorize": True, "permission_mode": ""}) == "yolo"
    
    assert resolve_permission_mode({"auto_authorize": True, "permission_mode": "ask"}) == "plan"
    assert resolve_permission_mode({"auto_authorize": True, "permission_mode": "yolo"}) == "yolo"
    assert resolve_permission_mode({"auto_authorize": False}) == "yolo"





def test_api_roundtrip(monkeypatch):
    from fastapi.testclient import TestClient
    from conftest import api_headers

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_perm_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    
    assert client.get("/api/config").json()["permission_mode"] == "yolo"

    for mode in ("plan", "yolo"):
        r = client.put("/api/config", json={"permission_mode": mode})
        assert r.json().get("ok"), r.text
        assert client.get("/api/config").json()["permission_mode"] == mode

    r = client.put("/api/config", json={"permission_mode": "ask"})
    assert r.json().get("ok"), "已下线档位应被忽略而不是报错"
    assert client.get("/api/config").json()["permission_mode"] == "yolo"

    r = client.put("/api/config", json={"permission_mode": "evil"})
    assert r.json().get("ok"), "非法档位应被忽略而不是报错"
    assert client.get("/api/config").json()["permission_mode"] == "yolo"




def test_conv_permission_mode_store(env):
    """会话级权限模式存储：get/set 往返 + 列表与详情返回字段 + 空串清除。"""
    mm, st, ws, tmp = env
    proj = mm.create_project("p", tmp)
    cid = mm.create_conversation(project_id=proj["id"])["id"]

    assert mm.get_permission_mode(cid) == ""
    mm.set_permission_mode(cid, "yolo")
    assert mm.get_permission_mode(cid) == "yolo"
    assert mm.get_conversation(cid)["permission_mode"] == "yolo"
    rows = mm.list_conversations(project_id=proj["id"])
    assert rows[0]["permission_mode"] == "yolo"

    mm.set_permission_mode(cid, "")
    assert mm.get_permission_mode(cid) == ""


def test_conv_permission_mode_api(monkeypatch):
    """会话级权限模式 API：PUT 白名单保存、列表返回（无覆盖回落全局默认）、运行入口合并覆盖。"""
    from fastapi.testclient import TestClient
    from conftest import api_headers

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_conv_perm_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    client = TestClient(main_mod.app, headers=api_headers())

    r = client.post("/api/projects", json={"name": "p", "scene": ""})
    assert r.json().get("ok"), r.text
    pid = r.json()["project"]["id"]
    r = client.post("/api/conversations", json={"project_id": pid})
    assert r.json().get("ok"), r.text
    cid = r.json()["conversation_id"]

    rows = client.get("/api/conversations").json()["conversations"]
    assert rows[0]["permission_mode"] == "yolo"

    r = client.put(f"/api/conversations/{cid}/permission-mode", json={"mode": "plan"})
    assert r.json().get("ok"), r.text
    rows = client.get("/api/conversations").json()["conversations"]
    assert rows[0]["permission_mode"] == "plan"
    assert main_mod._load_conv_config(cid)["permission_mode"] == "plan"

    main_mod.memory.set_permission_mode(cid, "ask")
    rows = client.get("/api/conversations").json()["conversations"]
    assert rows[0]["permission_mode"] == "plan", "存量 ask 应归一到 plan"
    assert main_mod._load_conv_config(cid)["permission_mode"] == "plan"

    for bad in ("evil", "ask", "auto"):
        r = client.put(f"/api/conversations/{cid}/permission-mode", json={"mode": bad})
        assert not r.json().get("ok"), f"{bad} 不应被接受为会话档位"

    r = client.put(f"/api/conversations/{cid}/permission-mode", json={"mode": ""})
    assert r.json().get("ok"), r.text
    rows = client.get("/api/conversations").json()["conversations"]
    assert rows[0]["permission_mode"] == "yolo"

    r = client.put("/api/conversations/not-exist/permission-mode", json={"mode": "yolo"})
    assert not r.json().get("ok")





class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def test_plan_mode_request_external_access():
    """plan 档：read/web 类工具直接放行（不弹窗）；write/command 类拒绝（fail-closed）。"""
    from backend.core.context import config_var, parent_conv_id_var, request_external_access, ws_var

    async def _run():
        
        for name in ("file_read", "web_fetch", "search_history", "search_knowledge_base"):
            ok = await request_external_access(name, "/tmp/x")
            assert ok is True, f"plan 档只读工具 {name} 应放行"
        
        for name in ("apply_patch", "cleanup_temp", "command", "subtask", "delegate"):
            ok = await request_external_access(name, "/tmp/x")
            assert ok is False, f"plan 档写工具 {name} 应拒绝"
        return True

    old_cfg, old_ws, old_conv = config_var.get(), ws_var.get(), parent_conv_id_var.get()
    try:
        config_var.set({"permission_mode": "plan"})
        ws_var.set(_FakeWs())
        parent_conv_id_var.set("c1")
        assert asyncio.run(_run())
    finally:
        config_var.set(old_cfg)
        ws_var.set(old_ws)
        parent_conv_id_var.set(old_conv)


def test_plan_mode_tools_only_readonly():
    """plan 档工具 schema 只含只读类（无 write/command）；yolo 档全量注入。"""
    from backend.tools import tool_registry
    from backend.orchestration.fsm import _tools_for_ctx

    class _Ctx:
        config = {"permission_mode": "plan"}

    schemas = _tools_for_ctx(_Ctx(), role="worker")
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in schemas}
    
    for n in ("file_read", "file_list", "file_tree", "web_fetch", "grep", "glob",
              "search_history", "search_knowledge_base", "read_large_file",
              "plan_review", "vision_analyze", "plan", "step_done"):
        assert n in names, f"plan 档应包含只读工具 {n}"
    
    for n in ("apply_patch", "cleanup_temp", "command", "declare_deliverables", "subtask", "delegate"):
        assert n not in names, f"plan 档不应包含写工具 {n}"

    class _CtxAll:
        config = {"permission_mode": "yolo"}

    schemas_all = _tools_for_ctx(_CtxAll(), role="worker")
    names_all = {strip_tool_prefix(s["function"]["name"]) for s in schemas_all}
    assert "apply_patch" in names_all and "command" in names_all, "yolo 档应全量注入工具"

    class _CtxRetired:
        config = {"permission_mode": "ask"}

    names_retired = {strip_tool_prefix(s["function"]["name"]) for s in _tools_for_ctx(_CtxRetired(), role="worker")}
    assert "apply_patch" not in names_retired, "存量 ask 档应归一到 plan（只读子集）"





def test_yolo_exempt_command_detection():
    """例外清单判定：丢弃改动形态命中；切分支形态不命中。"""
    from backend.core.context import is_yolo_exempt_command

    
    assert is_yolo_exempt_command("git checkout -- backend/x.py")
    assert is_yolo_exempt_command("git checkout .")
    assert is_yolo_exempt_command("git checkout -f main")
    assert is_yolo_exempt_command("git restore backend/x.py")
    assert is_yolo_exempt_command("git restore --staged x.py")
    assert is_yolo_exempt_command("git switch -f dev")
    assert is_yolo_exempt_command("git stash drop")
    assert is_yolo_exempt_command("GIT CHECKOUT -- X.PY")  
    
    assert not is_yolo_exempt_command("git checkout main")
    assert not is_yolo_exempt_command("git checkout -b feature/steer")
    assert not is_yolo_exempt_command("git switch dev")
    assert not is_yolo_exempt_command("git stash list")
    assert not is_yolo_exempt_command("git status")
    assert not is_yolo_exempt_command("")


def test_yolo_exempt_command_prompts_instead_of_auto_allow():
    """Yolo 下：普通命令直接放行；例外命令弹窗（用户允许才执行）。"""
    from backend.core.context import (
        config_var, parent_conv_id_var, request_external_access, resolve_permission, ws_var,
    )

    async def _run():
        ws = _FakeWs()
        old_cfg, old_ws, old_conv = config_var.get(), ws_var.get(), parent_conv_id_var.get()
        try:
            config_var.set({"permission_mode": "yolo"})
            ws_var.set(ws)
            parent_conv_id_var.set("c1")

            
            assert await request_external_access("command", "git checkout main") is True
            assert await request_external_access("command", "git checkout -b feature/x") is True
            assert not [e for e in ws.sent if e.get("type") == "permission_prompt"], "普通命令不应弹窗"

            
            async def _approve():
                while not any(e.get("type") == "permission_prompt" for e in ws.sent):
                    await asyncio.sleep(0.01)
                prompt = next(e for e in ws.sent if e.get("type") == "permission_prompt")
                assert "git checkout --" in prompt.get("message", "")
                
                assert "丢弃未提交的文件改动" in prompt.get("message", ""), "弹窗应提示风险"
                assert "不可恢复" in prompt.get("message", ""), "弹窗应提示不可恢复"
                resolve_permission(True, "c1", prompt.get("request_id"))

            appr = asyncio.create_task(_approve())
            ok = await request_external_access("command", "git checkout -- backend/orchestration/fsm.py")
            await appr
            assert ok is True, "用户允许后应执行"

            
            ws.sent.clear()
            async def _reject():
                while not any(e.get("type") == "permission_prompt" for e in ws.sent):
                    await asyncio.sleep(0.01)
                prompt = next(e for e in ws.sent if e.get("type") == "permission_prompt")
                resolve_permission(False, "c1", prompt.get("request_id"))

            rej = asyncio.create_task(_reject())
            ok2 = await request_external_access("command", "git restore backend/x.py")
            await rej
            assert ok2 is False, "用户拒绝后应取消执行"
        finally:
            config_var.set(old_cfg)
            ws_var.set(old_ws)
            parent_conv_id_var.set(old_conv)

    asyncio.run(_run())
