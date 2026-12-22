# -*- coding: utf-8 -*-
"""explore 工具单测：只读白名单路由、契约强校验、findings 归一化、运行时白名单拦截。

单测纯机械 / monkeypatch SubtaskTool.execute，0 真实 LLM 调用。
"""

import asyncio
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from backend.tools.base import ToolResult


_CFG = {
    "permission_mode": "ask",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class _Mem:
    def __init__(self, tags):
        self._tags = list(tags or [])

    def get_expertise(self, conv_id):
        return list(self._tags)


def _fsm_ctx():
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=None, memory=_Mem(["programming"]), llm_manager=None,
        config=_CFG, conv_id="c1", user_message="x", workspace="",
    )


def _capture_execute(captured, result=None):
    async def _fake(self, role="subtask", goal="", context="", known=None,
                    unknown=None, output_contract="", allow_commands=None, **kw):
        captured.update(role=role, goal=goal, contract=output_contract, kw=kw)
        return result or ToolResult(success=True, message="ok", data={"result": ""})

    return _fake


def _envelope_result(envelope):
    return ToolResult(success=True, message="ok", data={"result": json.dumps(envelope, ensure_ascii=False)})


def test_explore_registered_and_visible_to_main():
    from backend.tools import MAIN_TOOLSET, tool_registry
    from backend.orchestration.fsm import _tools_for_ctx

    assert tool_registry.get("explore") is not None, "explore 应已注册"
    assert "explore" in MAIN_TOOLSET, "explore 应在 MAIN_TOOLSET 白名单"
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in _tools_for_ctx(_fsm_ctx())}
    assert "explore" in names, "main 会话工具集应含 explore"


def test_explore_routes_to_worker_readonly(monkeypatch):
    from backend.tools.semantic_tasks import EXPLORE_TOOL_WHITELIST, ExploreTool

    captured = {}
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute", _capture_execute(captured))
    asyncio.run(ExploreTool().execute(goal="定位 max_tokens 配置", scope=["backend/tools"]))
    assert captured["role"] == "worker"
    kw = captured["kw"]
    assert set(kw["tool_whitelist"]) == set(EXPLORE_TOOL_WHITELIST)
    assert {"file_read", "grep", "command"} <= set(kw["tool_whitelist"])
    assert "apply_patch" not in kw["tool_whitelist"], "探索不应开放写工具"
    assert kw["write_scope"] == [], "探索应显式传空白名单 scope（deny-all 写目标）"
    assert kw["command_readonly_only"] is False, "探索应与主模型命令权限对齐"
    assert kw["deny_commands"], "探索必须接入禁止前缀表（写/破坏类、测试构建类命令）"
    assert any(p.startswith("del") for p in kw["deny_commands"])
    assert any(p.startswith("git add") for p in kw["deny_commands"])
    assert "findings" in captured["contract"]
    assert "探索并回答" in captured["goal"]


def test_explore_requires_goal_or_resume():
    from backend.tools.semantic_tasks import ExploreTool

    r = asyncio.run(ExploreTool().execute())
    assert not r.success and "goal" in r.message


def test_explore_resume_allows_empty_goal(monkeypatch):
    from backend.tools.semantic_tasks import ExploreTool

    captured = {}
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute", _capture_execute(captured))
    resume = {"conv_id": "conv-123", "task_id": "0123456789ab"}
    asyncio.run(ExploreTool().execute(resume=resume))
    assert captured["kw"]["resume"] == resume


def test_explore_completed_requires_findings(monkeypatch):
    from backend.tools.semantic_tasks import ExploreTool

    env = {
        "status": "completed", "summary": "结论",
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    }
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _capture_execute({}, result=_envelope_result(env)))
    r = asyncio.run(ExploreTool().execute(goal="g"))
    assert not r.success, "completed 缺 findings 必须判契约失败"


def test_explore_confidence_normalized(monkeypatch):
    from backend.tools.semantic_tasks import ExploreTool

    env = {
        "status": "completed", "summary": "s",
        "findings": [
            {"claim": "c1", "confidence": "HIGH", "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}]},
            {"claim": "c2", "confidence": "certain", "evidence": "not-a-list"},
            "junk",
        ],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    }
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _capture_execute({}, result=_envelope_result(env)))
    r = asyncio.run(ExploreTool().execute(goal="g"))
    assert r.success, r.message
    findings = r.data["findings"]
    assert len(findings) == 2, "非 dict 项应丢弃"
    assert findings[0]["confidence"] == "high"
    assert findings[1]["confidence"] == "medium", "非法 confidence 应落 medium"
    assert findings[1]["evidence"] == []


def test_explore_alias_rescue_conclusions(monkeypatch):
    from backend.tools.semantic_tasks import ExploreTool

    env = {
        "status": "completed", "summary": "s",
        "conclusions": [{"claim": "c", "confidence": "high", "evidence": [{"path": "p", "lines": "1", "detail": "d"}]}],
        "evidence": [{"kind": "file", "detail": "d", "source": "p:1"}],
        "errors": [],
    }
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _capture_execute({}, result=_envelope_result(env)))
    r = asyncio.run(ExploreTool().execute(goal="g"))
    assert r.success, r.message
    assert r.data["findings"][0]["claim"] == "c"


def test_explore_partial_without_findings_not_failed_contract(monkeypatch):
    from backend.tools.semantic_tasks import ExploreTool

    env = {
        "status": "partial", "summary": "查了一半",
        "open_questions": ["q"],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": ["未完成"],
    }
    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute",
        _capture_execute({}, result=_envelope_result(env)))
    r = asyncio.run(ExploreTool().execute(goal="g"))
    assert r.data["status"] == "partial", "partial 不触发 completed 强校验"


def test_whitelist_rejection_runtime_guard():
    from backend.tools.subtask_tool import _whitelist_rejection, subtask_tool_whitelist_var

    assert _whitelist_rejection("apply_patch") is None, "未设置白名单不拦截"
    tok = subtask_tool_whitelist_var.set({"file_read", "grep"})
    try:
        assert "白名单" in _whitelist_rejection("apply_patch")
        assert _whitelist_rejection("file_read") is None
    finally:
        subtask_tool_whitelist_var.reset(tok)
    assert _whitelist_rejection("apply_patch") is None


def test_empty_write_scope_blocks_all_redirects(tmp_path):
    from backend.tools.subtask_tool import _scope_violations

    inside = str(tmp_path / "out.txt")
    cmd = f"echo hi > {inside}"
    assert _scope_violations("command", {"command": cmd}, [], str(tmp_path)) != [], \
        "空白名单 scope 应拦截一切重定向"
    assert _scope_violations("command", {"command": cmd}, [str(tmp_path)], str(tmp_path)) == []


def test_resume_scope_merge_respects_explicit_empty():
    from backend.tools.subtask_tool import _merge_resume_scope

    orig = {"scope": ["a", " b "]}
    assert _merge_resume_scope(None, orig) == ["a", "b"]
    assert _merge_resume_scope(None, {}) is None, "原请求无 scope 时保持 None（不激活守卫）"
    assert _merge_resume_scope([], orig) == [], "显式空 write_scope 不被合并吞掉"
    assert _merge_resume_scope(["a", "c"], orig) == ["a"]
    assert _merge_resume_scope(["c"], orig) == ["a", "b"]
    assert _merge_resume_scope(["a"], {}) == ["a"]
