# -*- coding: utf-8 -*-
"""v3.62 语义任务工具（用户拍板：固定角色 + 回传契约，替换 delegate 自由委派）。

覆盖：
1. main 工具集：8 个语义工具注入、delegate/batch_subtasks/request_review/subtask 剔除
2. collab.mode=off 开关：语义工具全部剔除（单代理模式）
3. 路由：install_package → subtask（allow_commands 含 pip）、plan_review → expert
   （output_contract 裁决 JSON 注入）、read_large_file → worker（导航式笔记契约）
4. vision_analyze：无图片失败提示（不走子会话）

单测纯机械 / monkeypatch SubtaskTool.execute，0 真实 LLM 调用。
"""

import asyncio
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "permission_mode": "yolo",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}

_SEMANTIC = {"read_large_file", "vision_analyze", "plan_review"}
_HIDDEN = {"subtask", "delegate", "batch_subtasks", "request_review"}


def _names(schemas):
    from backend.tools.base import strip_tool_prefix

    return {strip_tool_prefix(s["function"]["name"]) for s in schemas}


def _ctx(cfg=None):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=None, memory=_Mem(["programming"]), llm_manager=None,
        config=cfg or _CFG, conv_id="c1", user_message="x", workspace="",
    )


def test_main_toolset_semantic_replaces_delegate():
    """v3.85：main 工具集 = MAIN_TOOLSET 白名单；4 语义工具可见；
    delegate/batch_subtasks/request_review/subtask 等内部通道剔除；写/只读工具全量保留。"""
    from backend.orchestration.fsm import _tools_for_ctx

    schemas = _tools_for_ctx(_ctx())
    names = _names(schemas)
    assert _SEMANTIC <= names, f"main 工具集应含全部语义工具，缺失: {_SEMANTIC - names}"
    assert not (_HIDDEN & names), f"自由委派通道应剔除，残留: {_HIDDEN & names}"
    assert "file_read" in names, "v3.85 固定 solo：只读工具保留"
    assert "web_fetch" in names and "apply_patch" in names and "command" in names


def test_collab_config_no_longer_affects_toolset():
    """v3.85：collab.mode=off 配置不再影响工具集（固定 solo，恒为白名单）。"""
    from backend.orchestration.fsm import _tools_for_ctx

    cfg = dict(_CFG)
    cfg["collab"] = {"mode": "off"}
    schemas = _tools_for_ctx(_ctx(cfg))
    names = _names(schemas)
    assert _SEMANTIC <= names, "固定 solo：语义工具不因 collab.mode=off 剔除"
    assert "file_read" in names and "apply_patch" in names and "command" in names


def _vision_cfg(multimodal: bool) -> dict:
    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": multimodal}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "sk-test", "base_url": "https://api.glm.cn/v1",
        "api_format": "chat_completions",
        "models": [{"name": "glm-5.2"}],
    }]
    return cfg


class _FakeVisionLLM:
    def __init__(self, desc="图片描述：一只猫"):
        self.desc = desc
        self.calls = []

    async def chat_completion(self, **kwargs):
        self.calls.append(kwargs)
        return self.desc


def _vision_ctx(cfg, images, workspace="", llm=None):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=None, memory=_Mem(["programming"]), llm_manager=llm,
        config=cfg, conv_id="c1", user_message="x", workspace=workspace,
        images=list(images or []),
    )


def test_vision_model_keeps_vision_analyze_tool():
    """v3.89（方案 B，用户拍板）：主角色开启多模态 → 工具集**保留**
    vision_analyze（历史轮次图/本地图/URL 图主模型看不到，仍需评审员识图）；
    只在执行层拒绝「本轮已直接可见的图片」的重复识别。"""
    from backend.orchestration.fsm import _tools_for_ctx

    cfg = _vision_cfg(True)
    names = _names(_tools_for_ctx(_ctx(cfg)))
    assert "vision_analyze" in names, "开多模态也应保留 vision_analyze（历史图/本地图仍需识图）"
    assert _SEMANTIC <= names, "语义工具应全部保留"
    worker_names = _names(_tools_for_ctx(_ctx(cfg), role="worker"))
    assert "vision_analyze" in worker_names


def test_no_vision_model_keeps_vision_analyze():
    """v3.81：主角色未开多模态 → vision_analyze 保留（主模型靠评审员识图）。"""
    from backend.orchestration.fsm import _tools_for_ctx

    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2"}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "sk-test", "base_url": "https://api.glm.cn/v1",
        "api_format": "chat_completions",
        "models": [{"name": "glm-5.2"}],
    }]
    names = _names(_tools_for_ctx(_ctx(cfg)))
    assert "vision_analyze" in names, "未开多模态应保留 vision_analyze"
    names2 = _names(_tools_for_ctx(_ctx()))
    assert "vision_analyze" in names2, "未配置角色开关应保留 vision_analyze"


def test_semantic_tools_visible_to_all_roles_but_not_subtasks():
    """v3.62（用户拍板）：语义工具对主循环所有执行角色可见（同角色委派无递归
    ——子会话独立上下文仅 goal 交接包，语义 = 另一个该角色去干这份重活）；
    仅子会话工具集剔除（防无限嵌套委派，子会话内委派走 delegate 深度控制）。"""
    from backend.orchestration.fsm import _tools_for_ctx
    from backend.tools.subtask_tool import _all_tools_schemas, _subtask_tools_schemas
    from backend.tools.semantic_tasks import SEMANTIC_TOOL_NAMES as SEM

    
    worker_names = _names(_tools_for_ctx(_ctx(), role="worker"))
    assert SEM <= worker_names, f"worker solo 应保留语义工具，缺失: {SEM - worker_names}"
    
    sub_names = _names(_all_tools_schemas(include_delegate=True))
    assert not (SEM & sub_names), f"子会话全工具不应有语义工具，残留: {SEM & sub_names}"
    subt_names = _names(_subtask_tools_schemas())
    assert not (SEM & subt_names), f"临时工白名单不应有语义工具，残留: {SEM & subt_names}"
    
    main_names = _names(_tools_for_ctx(_ctx()))
    assert SEM <= main_names, f"main 工具集应保留语义工具，缺失: {SEM - main_names}"


def test_install_package_routes_to_subtask(monkeypatch):
    """install_package → subtask 子会话，allow_commands 含 pip，契约注入。"""
    from backend.tools.semantic_tasks import InstallPackageTool

    captured = {}

    async def _fake_execute(self, role="subtask", goal="", context="", known=None,
                            unknown=None, output_contract="", allow_commands=None, **kw):
        captured.update(role=role, goal=goal, contract=output_contract, allow=allow_commands)
        from backend.tools.base import ToolResult
        return ToolResult(success=True, message="ok")

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    r = asyncio.run(InstallPackageTool().execute(package="rembg"))
    assert r.success
    assert captured["role"] == "subtask"
    assert "rembg" in captured["goal"]
    assert "pip" in (captured["allow"] or [])
    assert "JSON" in captured["contract"]


def test_plan_review_routes_to_expert_with_verdict_contract(monkeypatch):
    """plan_review → expert 子会话，output_contract 为裁决 JSON。"""
    from backend.tools.semantic_tasks import PlanReviewTool

    captured = {}

    async def _fake_execute(self, role="subtask", goal="", context="", known=None,
                            unknown=None, output_contract="", allow_commands=None, **kw):
        captured.update(role=role, goal=goal, contract=output_contract)
        from backend.tools.base import ToolResult
        return ToolResult(success=True, message="ok")

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    r = asyncio.run(PlanReviewTool().execute(plan="步骤1：调研"))
    assert r.success
    assert captured["role"] == "expert"
    assert "verdict" in captured["contract"]
    assert "步骤1" in captured["goal"]


def test_read_large_file_contract(monkeypatch):
    """read_large_file → worker，契约含行号引用要求（导航式笔记）。"""
    import os
    import tempfile

    from backend.tools.semantic_tasks import ReadLargeFileTool

    captured = {}

    async def _fake_execute(self, role="subtask", goal="", context="", known=None,
                            unknown=None, output_contract="", allow_commands=None, **kw):
        captured.update(role=role, goal=goal, contract=output_contract)
        from backend.tools.base import ToolResult
        return ToolResult(success=True, message="ok")

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as tf:
        tf.write(b"x = 1\n")
        tmp_path = tf.name
    try:
        r = asyncio.run(ReadLargeFileTool().execute(path=tmp_path))
    finally:
        os.unlink(tmp_path)
    assert r.success
    assert captured["role"] == "worker"
    assert "pages" in captured["contract"] and "分页" in captured["contract"]


def test_vision_analyze_requires_images(monkeypatch):
    """vision_analyze 无图片 → 失败提示（不调用 LLM）。"""
    from backend.tools.semantic_tasks import VisionAnalyzeTool
    from backend.core.context import fsm_ctx_var
    from backend.orchestration.fsm import FsmContext

    ctx = FsmContext(
        websocket=None, memory=None, llm_manager=None,
        config=_CFG, conv_id="c1", user_message="x", workspace="", images=[],
    )
    tok = fsm_ctx_var.set(ctx)
    try:
        r = asyncio.run(VisionAnalyzeTool().execute(question="描述图片"))
        assert not r.success
        assert "没有可识别的图片" in r.message
    finally:
        fsm_ctx_var.reset(tok)




def test_vision_analyze_rejects_current_images_when_role_has_vision():
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import VisionAnalyzeTool

    llm = _FakeVisionLLM()
    ctx = _vision_ctx(_vision_cfg(True), ["data:image/png;base64,AAA"], llm=llm)
    tok = fsm_ctx_var.set(ctx)
    try:
        r = asyncio.run(VisionAnalyzeTool().execute(question="描述图片"))
    finally:
        fsm_ctx_var.reset(tok)
    assert not r.success
    assert "已随消息直接提供" in r.message, r.message
    assert llm.calls == [], "已直接可见的图片不应再调用识图模型"


def test_vision_analyze_with_path_still_works_when_role_has_vision(tmp_path):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import VisionAnalyzeTool

    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    llm = _FakeVisionLLM("截图：设置面板")
    ctx = _vision_ctx(
        _vision_cfg(True), ["data:image/png;base64,AAA"], workspace=str(tmp_path), llm=llm,
    )
    tok = fsm_ctx_var.set(ctx)
    try:
        r = asyncio.run(VisionAnalyzeTool().execute(question="看这张图", path=str(img)))
    finally:
        fsm_ctx_var.reset(tok)
    assert r.success, r.message
    assert "已取到 1 张图片" in r.message
    assert r.data["inline_images"], "多模态角色的显式路径图片应内联进上下文"
    assert llm.calls == [], "原图已直接可见，不必再转述给识图模型"


def test_vision_analyze_allows_current_images_without_vision_role():
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import VisionAnalyzeTool

    llm = _FakeVisionLLM("图：报错弹窗")
    ctx = _vision_ctx(_vision_cfg(False), ["data:image/png;base64,AAA"], llm=llm)
    tok = fsm_ctx_var.set(ctx)
    try:
        r = asyncio.run(VisionAnalyzeTool().execute(question="描述图片"))
    finally:
        fsm_ctx_var.reset(tok)
    assert r.success and r.message == "图：报错弹窗", r.message
    assert llm.calls, "无多模态角色应走评审员识图"


def test_contract_extract_tail_json():
    """正文 + 尾部 JSON（常见形态）→ 提取结构化 data。"""
    from backend.tools.semantic_tasks import _extract_contract

    data = _extract_contract(
        "install_package",
        '安装完成。\n{"success": true, "installed": "rembg", "verify": "ok", "message": "done"}',
    )
    assert data and data["success"] is True and data["installed"] == "rembg"


def test_contract_extract_no_or_wrong_json():
    """纯散文 / JSON 缺契约必需键 → None（主模型读原文）。"""
    from backend.tools.semantic_tasks import _extract_contract

    assert _extract_contract("batch_run", "纯散文没有 JSON") is None
    assert _extract_contract("install_package", '{"wrong_key": 1}') is None


def test_contract_files_loadable():
    """契约提示词文件全部可加载（guides/contract-*.md）。"""
    from backend.core.prompt_registry import get_guide_content

    for n in ("batch-run", "read-large-file", "batch-fetch", "install",
              "download", "plan-review", "deliverable-audit", "task-envelope"):
        c = get_guide_content(f"contract-{n}")
        assert c, f"contract-{n}.md 缺失"
        assert "JSON" in c, f"contract-{n} 应要求 JSON 输出"




def test_contract_alias_rescue():
    """字段名拼写变体（success→ok、installed→package）→ 别名归一化救回 data。"""
    from backend.tools.semantic_tasks import _extract_contract

    data = _extract_contract(
        "install_package",
        '{"ok": true, "package": "rembg 2.0", "verify": "import ok", "msg": "done"}',
    )
    assert data is not None, "别名归一化应救回结构化 data"
    assert data["success"] is True, "ok → success 归一化"
    assert data["installed"] == "rembg 2.0", "package → installed 归一化"
    assert data["message"] == "done", "msg → message 归一化"


def test_contract_value_normalization():
    """值类型归一化：success "true"→bool、size "1.7MB"→数字。"""
    from backend.tools.semantic_tasks import _extract_contract

    data = _extract_contract(
        "download_file",
        '{"success": "true", "path": "E:/x.onnx", "size": "1.7MB", "verify": "ok", "message": "ok"}',
    )
    assert data and data["success"] is True
    assert data["size"] == int(1.7 * 1024 * 1024)


def test_contract_unrescuable_none():
    """别名也救不了（键完全不相关）→ None。"""
    from backend.tools.semantic_tasks import _extract_contract

    assert _extract_contract("install_package", '{"foo": 1, "bar": 2}') is None


def test_contract_safe_keeps_raw_result_on_failure():
    """契约解析失败时 _extract_contract_safe 保留原文兜底，不整单丢失。"""
    from backend.tools.semantic_tasks import _extract_contract_safe

    raw = "任务执行完成，但回传不是 JSON：任务1 成功，任务2 失败（超时）"
    env = _extract_contract_safe("batch_run", raw)
    assert env is not None
    assert env["status"] == "partial"
    assert env["contract_invalid"] is True
    assert env["errors"] == ["invalid_output_contract"]
    assert raw in env["raw_result"]

    ok = _extract_contract_safe(
        "install_package",
        '{"success": true, "installed": "pkg", "verify": "import ok", "message": "done"}',
    )
    assert ok is not None and ok["success"] is True

    assert _extract_contract_safe("batch_run", "") is None


def _task_envelope(status="completed"):
    import json

    return json.dumps({
        "status": status,
        "summary": "done",
        "artifacts": [],
        "changed_files": [],
        "evidence": [{"kind": "test", "detail": "1 passed", "source": "exit code 0"}],
        "errors": [] if status == "completed" else ["blocked"],
        "next_action": "",
    })


def test_implement_change_routes_to_worker_and_preserves_execution_metadata(monkeypatch):
    from backend.tools.semantic_tasks import ImplementChangeTool
    from backend.tools.base import ToolResult

    captured = {}

    async def _fake_execute(self, **kwargs):
        captured.update(kwargs)
        envelope = _task_envelope()
        import json
        data = json.loads(envelope)
        data["changed_files"] = [{"path": "backend/parser.py", "change": "modified", "verified": True}]
        return ToolResult(success=True, message="ok", data={
            "result": json.dumps(data), "task_id": "task-1", "ref": "task-1", "role": "worker",
        })

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(ImplementChangeTool().execute(
        goal="修复解析", scope=["backend/parser.py"], acceptance=["相关测试通过"],
        method=["读 backend/parser.py 现状", "修改解析逻辑", "重读核查改动"],
    ))
    assert result.success
    assert captured["role"] == "worker"
    assert "backend/parser.py" in captured["goal"]
    assert "严格执行以下操作步骤（method）" in captured["goal"]
    assert "1. 读 backend/parser.py 现状" in captured["goal"]
    assert result.data["execution"]["ref"] == "task-1"


def test_task_envelope_partial_is_not_success(monkeypatch):
    from backend.tools.semantic_tasks import RunVerificationTool
    from backend.tools.base import ToolResult

    async def _fake_execute(self, **kwargs):
        return ToolResult(success=True, message="ok", data={"result": _task_envelope("partial")})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(RunVerificationTool().execute(
        goal="跑测试", acceptance=["至少执行一个测试"],
        method=["读测试约定", "运行 pytest", "解析退出码与用例数"],
    ))
    assert not result.success
    assert result.data["status"] == "partial"


def test_task_envelope_invalid_fails_closed(monkeypatch):
    from backend.tools.semantic_tasks import InspectCodeTool
    from backend.tools.base import ToolResult

    async def _fake_execute(self, **kwargs):
        return ToolResult(success=True, message="ok", data={"result": "只有自然语言总结", "ref": "r1"})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数", "读调用链", "汇总结论"],
    ))
    assert not result.success
    assert result.data["errors"] == ["invalid_output_contract"]
    assert result.data["execution"]["ref"] == "r1"


def test_completed_without_evidence_fails_closed(monkeypatch):
    from backend.tools.semantic_tasks import InspectCodeTool
    from backend.tools.base import ToolResult
    import json

    async def _fake_execute(self, **kwargs):
        data = json.loads(_task_envelope())
        data["evidence"] = []
        return ToolResult(success=True, message="ok", data={"result": json.dumps(data)})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数", "读调用链", "汇总结论"],
    ))
    assert not result.success
    assert result.data["errors"] == ["invalid_completion_evidence"]


def test_inspect_code_requests_readonly_subtask_tools(monkeypatch):
    from backend.tools.semantic_tasks import InspectCodeTool
    from backend.tools.base import ToolResult

    captured = {}

    async def _fake_execute(self, **kwargs):
        captured.update(kwargs)
        return ToolResult(success=True, message="ok", data={"result": _task_envelope()})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数", "读调用链", "汇总结论"],
    ))
    assert result.success
    assert captured["readonly_tools"] is True
    assert "严格执行以下操作步骤（method）" in captured["goal"]


def test_task_tools_reject_without_method(monkeypatch):
    """v3.85 粒度改造：语义工具 method 必填——主模型不设计方法时直接拒绝。"""
    from backend.tools.semantic_tasks import (
        InspectCodeTool, ImplementChangeTool, RunVerificationTool, DeviceValidateTool,
    )

    assert not asyncio.run(InspectCodeTool().execute(goal="定位入口")).success
    assert not asyncio.run(ImplementChangeTool().execute(
        goal="改 bug", scope=["backend/parser.py"], acceptance=["测试通过"],
    )).success
    assert not asyncio.run(RunVerificationTool().execute(
        goal="跑测试", acceptance=["至少一个测试"],
    )).success
    assert not asyncio.run(DeviceValidateTool().execute(
        goal="验证登录页", acceptance=["页面可打开"],
    )).success


def test_envelope_missing_optional_keys_still_succeeds(monkeypatch):
    """v3.73：任务信封缺可选键（artifacts/changed_files/next_action）不再判契约失败。"""
    from backend.tools.semantic_tasks import InspectCodeTool
    from backend.tools.base import ToolResult
    import json

    async def _fake_execute(self, **kwargs):
        data = json.loads(_task_envelope())
        data.pop("artifacts")
        data.pop("changed_files")
        data.pop("next_action")
        return ToolResult(success=True, message="ok", data={"result": json.dumps(data)})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数", "读调用链", "汇总结论"],
    ))
    assert result.success
    assert result.data["changed_files"] == []
    assert result.data["artifacts"] == []
    assert result.data["next_action"] == ""


def test_envelope_alias_keys_rescued(monkeypatch):
    """v3.73：模型用别名键（files→changed_files、proof→evidence）时别名归一化救回。"""
    from backend.tools.semantic_tasks import InspectCodeTool
    from backend.tools.base import ToolResult
    import json

    async def _fake_execute(self, **kwargs):
        data = {
            "status": "completed",
            "summary": "done",
            "files": [{"path": "a.py", "change": "modified", "verified": True}],
            "proof": [{"kind": "file", "detail": "ok", "source": "a.py:1"}],
            "error": [],
            "next": "",
        }
        return ToolResult(success=True, message="ok", data={"result": json.dumps(data)})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数", "读调用链", "汇总结论"],
    ))
    assert result.success
    assert result.data["changed_files"][0]["path"] == "a.py"
    assert result.data["evidence"][0]["kind"] == "file"


def _debug_test_envelope(case_ids, status="completed", errors=None):
    import json

    return json.dumps({
        "status": status,
        "summary": "ok",
        "cases": [
            {"id": cid, "description": f"desc-{cid}", "passed": True,
             "evidence": f"cmd exit 0 for {cid}"}
            for cid in case_ids
        ],
        "changed_files": [],
        "evidence": [],
        "errors": errors or [],
    })


def _fake_subtask_ok(envelope_json):
    from backend.tools.base import ToolResult

    async def _fake_execute(self, **kwargs):
        return ToolResult(
            success=True, message="ok",
            data={"result": envelope_json, "task_id": "t1", "ref": "t1"},
        )

    return _fake_execute


def test_debug_test_id_mismatch_case_prefix_rescued(monkeypatch):
    """M5 实锤 bug：子会话照抄 goal「用例 1」回传 id="用例 1"，
    任务侧 id 是 "1"——严格匹配必失配。归一化匹配应救回（status=completed 全过不误判）。"""
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["用例 1", "用例 2", "用例 3"])),
    )
    result = asyncio.run(DebugTestTool().execute(
        cases=["用例一：初始化", "用例二：保存", "用例三：清除"],
        scope=["app/src"],
        method=["跑测试", "看报告"],
    ))
    assert result.success, f"用例 id 带「用例」前缀应归一化匹配成功：{result.message}"


def test_debug_test_id_mismatch_no_space_rescued(monkeypatch):
    """子会话回传 id="用例1"（无空格）也应匹配任务侧 id="1"。"""
    from backend.tools.semantic_tasks import DebugTestTool, _norm_case_id

    assert _norm_case_id("用例1") == _norm_case_id("1")
    assert _norm_case_id("用例 1") == _norm_case_id("1")
    assert _norm_case_id("L1") != _norm_case_id("1")
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["用例1", "用例2", "用例3"])),
    )
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化", "保存", "清除"],
        scope=["app/src"],
        method=["跑测试", "看报告"],
    ))
    assert result.success


def test_debug_test_order_fallback_matches(monkeypatch):
    """归一化也匹配不上时（如子会话自定义 id），按顺序位置兜底：cases[i] ↔ out_cases[i]。"""
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["A", "B", "C"])),
    )
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化", "保存", "清除"],
        scope=["app/src"],
        method=["跑测试", "看报告"],
    ))
    assert result.success


def test_debug_test_missing_case_still_fails(monkeypatch):
    """子会话漏回一个用例（cases 少 1 条）→ 顺序兜底不生效，判失败（防漏报）。"""
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["用例 1", "用例 2"])),
    )
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化", "保存", "清除"],
        scope=["app/src"],
        method=["跑测试", "看报告"],
    ))
    assert not result.success
    assert "3" in result.message or "未通过" in result.message


def test_debug_test_partial_status_fails(monkeypatch):
    """status=partial 即使 cases 全过也判失败（契约要求 completed 才算全过）。"""
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["用例 1", "用例 2", "用例 3"], status="partial")),
    )
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化", "保存", "清除"],
        scope=["app/src"],
        method=["跑测试", "看报告"],
    ))
    assert not result.success


class _Mem:
    def __init__(self, tags):
        self._tags = list(tags or [])

    def get_expertise(self, conv_id):
        return list(self._tags)


class _Fctx:
    def __init__(self, tags):
        self.memory = _Mem(tags)
        self.conv_id = "c1"


def test_debug_test_execute_rejected_outside_code_scenes(monkeypatch):
    """v3.88：执行层兜底——非编程场景（如文学创作）调用 debug_test 立即拒绝，
    不触发 SubtaskTool（防注入调用/续跑路径绕过注入层门禁）。"""
    from backend.core.context import fsm_ctx_var
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import DebugTestTool

    called = {"v": False}

    async def _fake_execute(self, **kwargs):
        called["v"] = True
        return ToolResult(success=True, message="should not reach")

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    tok = fsm_ctx_var.set(_Fctx(["writing"]))
    try:
        result = asyncio.run(DebugTestTool().execute(
            cases=[{"description": "x"}], scope=["a.py"], method=["m"],
        ))
    finally:
        fsm_ctx_var.reset(tok)
    assert not result.success and "软件开发/系统优化" in result.message, result.message
    assert called["v"] is False, "非编程场景不应触发 SubtaskTool"


def test_debug_test_execute_allowed_in_code_scene(monkeypatch):
    """v3.88：软件开发场景调用 debug_test 正常放行（回归：用例匹配逻辑不受影响）。"""
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_ok(_debug_test_envelope(["用例 1", "用例 2", "用例 3"])),
    )
    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        result = asyncio.run(DebugTestTool().execute(
            cases=["用例一：初始化", "用例二：保存", "用例三：清除"],
            scope=["app/src"],
            method=["跑测试", "看报告"],
        ))
    finally:
        fsm_ctx_var.reset(tok)
    assert result.success, f"编程场景应放行 debug_test：{result.message}"


def test_record_verification_fails_closed_when_journal_unhealthy(monkeypatch, tmp_path):
    """[4-2] journal 落盘失败时验收登记 fail-closed：_record_verification 不登记验收记录。

    MutationJournal.healthy()=False（落盘失败已标记不可靠）时，debug_test
    终态全通过也不得写入步骤 verification——宁可无验收，不可用不可靠的验收。
    """
    from types import SimpleNamespace

    from backend.tools.semantic_tasks import _record_verification

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        "backend.orchestration.verification.MutationJournal.healthy",
        lambda self: False,
    )
    state = SimpleNamespace(
        plan_list=[{"id": 1, "step": "s", "tests": ["t"], "done": False}],
    )
    touched = _record_verification(
        state, {1}, task_id="t1", ref="r1", cases_total=1,
        write_targets=["a.py"], workspace=str(tmp_path),
    )
    assert touched == [], "journal 不可靠时必须拒绝登记（fail-closed）"
    assert "verification" not in state.plan_list[0]


def _fake_subtask_raw(raw_text, message="ok", success=True):
    from backend.tools.base import ToolResult

    async def _fake_execute(self, **kwargs):
        return ToolResult(
            success=success, message=message,
            data={"result": raw_text, "task_id": "t1", "ref": "t1"},
        )

    return _fake_execute


def test_debug_test_contract_invalid_keeps_raw_text(monkeypatch):
    """契约解析失败但原文非空：判负时原文挂 raw_result，并提示不要重跑整批。"""
    from backend.tools.semantic_tasks import DebugTestTool

    raw = "会话核对结论全部通过：用例 1 passed、用例 2 passed，pytest 退出码 0"
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute", _fake_subtask_raw(raw))
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化", "保存"], scope=["app/src"], method=["跑测试"],
    ))
    assert not result.success
    assert result.data["status"] == "partial"
    assert result.data["contract_invalid"] is True
    assert raw in result.data["raw_result"]
    assert "raw_result" in result.message and "重跑整批" in result.message


def test_debug_test_no_result_carries_subtask_reason(monkeypatch):
    """子会话无任何回传：失败原因（如 API key 过期）透传到消息与 data。"""
    from backend.tools.semantic_tasks import DebugTestTool

    reason = "[子会话未产出结果] LLM 流式错误提前结束: api_key_expired"
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _fake_subtask_raw("", message=reason, success=False))
    result = asyncio.run(DebugTestTool().execute(
        cases=["初始化"], scope=["app/src"], method=["跑测试"],
    ))
    assert not result.success
    assert result.data["status"] == "failed"
    assert "api_key_expired" in result.message
    assert result.data["subtask_message"] == reason


def test_task_tool_result_no_result_carries_subtask_reason(monkeypatch):
    """任务信封类工具无回传：消息带上子会话失败原因，不再只报契约不合法。"""
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import InspectCodeTool

    reason = "[子会话未产出结果] LLM 流式错误提前结束: api_key_expired"

    async def _fake_execute(self, **kwargs):
        return ToolResult(success=False, message=reason, data={"result": ""})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    result = asyncio.run(InspectCodeTool().execute(
        goal="定位入口", method=["grep 入口函数"],
    ))
    assert not result.success
    assert result.data["errors"] == ["invalid_output_contract"]
    assert "api_key_expired" in result.message
    assert result.data["subtask_message"] == reason
