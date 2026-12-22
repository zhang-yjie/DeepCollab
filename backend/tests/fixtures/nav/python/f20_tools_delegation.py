"""backend/tools/delegation.py — 程序化委派门面（14 号 §3.3 阶段 5，A7）。

取代 anchors.py:531 / delegate.py:174 / reading.py:178 三处直接 `new SubtaskTool`：
程序化委派统一经本门面（DelegationService），实现 ports.DelegationPort 端口。
被委派方工具集不含 delegate（H11 叶子化）由 fsm/_all_tools_schemas 过滤承载。

依赖方向：应用层（delegation.py 的 DelegateExecutor）经本门面访问具体工具，
基础设施层工具不反向依赖应用层。
"""

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class DelegationService:
    """程序化委派门面（A7：零直接 new SubtaskTool）。

    - `subtask_tool()`：返回共享 SubtaskTool 实例（可注入工厂覆盖，测试友好）；
    - `delegate(state, ctx, goal, role, **kwargs)`：完整程序化委派（ports.DelegationPort）。
    """

    def __init__(self, subtask_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = subtask_factory

    def subtask_tool(self):
        """SubtaskTool 实例（每次从模块解析——不缓存：测试/嵌入场景对
        subtask_tool.SubtaskTool 的属性替换（monkeypatch）须即时生效，
        缓存会固化被替换前的类引用导致跨测试污染）。"""
        if self._factory is not None:
            return self._factory()
        from backend.tools.subtask_tool import SubtaskTool
        return SubtaskTool()

    async def delegate(self, state, ctx, goal: str, role: str, **kwargs: Any) -> dict:
        """程序化委派（DelegationPort）：经 SubTaskTool 拉起子会话。

        kwargs 透传：known/unknown/context_brief/__workspace__ 等。
        Returns: {"success": bool, "summary": str, "result": ToolResult}。
        """
        from backend.orchestration.delegation import (
            DelegateExecutor, DelegatePolicy, DelegateRecorder, summary_600,
        )
        from backend.orchestration.delegate import build_handoff

        policy = DelegatePolicy()
        guard = policy.check(state, role, goal)
        if not guard["ok"]:
            return {"success": False, "summary": guard["summary"],
                    "guard_info": {"ok": False, "reason": guard["reason"]}}
        handoff = build_handoff(goal, kwargs.get("known") or [],
                                kwargs.get("unknown") or [],
                                kwargs.get("context_brief") or "")
        executor = DelegateExecutor(subtask_factory=lambda: self.subtask_tool())
        result = await executor.execute(role=role, handoff=handoff,
                                        workspace=kwargs.get("__workspace__") or "")
        recorder = DelegateRecorder()
        if not result.success:
            count = policy.record_failure(state, role, goal)
            summary = _failure_summary(role, count, result.message or "子会话执行失败")
            return {"success": False, "summary": summary,
                    "guard_info": {"ok": False, "reason":
                                   "repeat_failure_blocked" if count >= 2 else "delegate_failed"}}
        policy.record_success(state, role, goal)
        await recorder.record_collaborators(state, ctx, role)
        output_text = ""
        if isinstance(result.data, dict):
            output_text = result.data.get("result") or ""
        summary = summary_600(output_text)
        recorder.record_backfill(state, ctx, summary, role)
        return {"success": True, "summary": summary, "result": result}


def _failure_summary(role: str, count: int, message: str) -> str:
    """12 号 §7.2②：首败回传证据+警告；累计 ≥2 阻塞并提示换方法。"""
    from backend.orchestration.delegation import summary_600
    if count >= 2:
        return (
            f"[unverified] 委派{role}连续失败 {count} 次（同一 goal 累计 ≥2）："
            f"{summary_600(message)}"
            "——已阻塞自动重试：必须换方法（换工具/换拆法/换委派目标）或先检查已有产出。"
            "委派返回含 ref 时可 read_subtask_result 读取完整 transcript 再决策。"
        )
    return (
        f"[unverified] {summary_600(message)}"
        "——委派失败：不要不检查已产出就重跑同一份工作；先看证据（返回含 ref 时"
        "可 read_subtask_result 读完整 transcript），再自行决定重试/换法/放弃。"
    )



delegation_service = DelegationService()
