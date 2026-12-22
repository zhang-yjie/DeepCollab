"""协作委派角色白名单回归：main 必须被 SubtaskTool 接受。

协作引擎按状态把轮次委派给 main 角色（engine.py 状态-owner 映射
PLAN_REVIEW/PLAN_APPROVAL/STAGE_* → "main"），SubtaskRoleExecutor 原样
透传 role 到 SubtaskTool.execute；白名单缺 main 时规划推进报
「未知委派角色: main」。阶段实施 assigned_role=main 同路径。
"""

from __future__ import annotations

import pytest

import backend.tools.subtask_tool as st
from backend.tools.subtask_tool import SubtaskTool


class _Sentinel(Exception):
    pass


class _FakeMemory:
    def create_conversation(self, **kwargs):
        raise _Sentinel()


def _fake_ctx():
    return {
        "ws": None,
        "llm_manager": None,
        "memory": _FakeMemory(),
        "config": {},
        "parent_conv_id": "pc1",
        "project_id": None,
        "workspace": "",
        "reasoning_effort": "",
    }


@pytest.mark.asyncio
async def test_main_role_passes_role_gate(monkeypatch):
    """role=main 穿过角色门禁到达建会话（以哨兵异常证明走过白名单）。"""
    monkeypatch.setattr(st, "_ctx", _fake_ctx)
    with pytest.raises(_Sentinel):
        await SubtaskTool().execute(role="main", goal="评审计划")


@pytest.mark.asyncio
async def test_unknown_role_still_rejected(monkeypatch):
    """白名单外的角色仍被拒绝，错误消息列出全部支持角色（含 main）。"""
    monkeypatch.setattr(st, "_ctx", _fake_ctx)
    r = await SubtaskTool().execute(role="planner", goal="x")
    assert not r.success
    assert "未知委派角色" in r.message
    assert "main" in r.message
