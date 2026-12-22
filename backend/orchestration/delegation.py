"""backend/orchestration/delegation.py — 委派域三拆（14 号 §3.3 阶段 5 重构先手）。

把 delegate.run_delegate（fsm 侧锚点通道）按职责拆为三件（13 号 §4.1 S5）：
- DelegatePolicy    护栏：重复 goal / 失败计数（角色+goal 双维度）/ 硬收敛；
- DelegateExecutor  子会话执行：经注入的 SubtaskTool 工厂拉起子会话；
- DelegateRecorder  落盘 + 事件 + 摘要回填（collaborators_changed / 回填落库）。

程序化委派门面 DelegationService（A7：取代 anchors.py:531 / delegate.py:174 /
reading.py:178 三处直接 new SubtaskTool）在 tools/delegation.py（依赖倒置：
应用层不直接持有具体工具类）。

行为锁定：run_delegate 组装三件后输出结构不变（{success, summary, plan_list,
requirement_confirm, assumptions, guard_info}）。
"""

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


DELEGATE_FAIL_LIMIT = 3


SUMMARY_MAX_CHARS = 600


def summary_600(text: str) -> str:
    """委派摘要回填截断（§5.2 ≤600 字符，含省略号）。"""
    text = (text or "").strip()
    if len(text) <= SUMMARY_MAX_CHARS:
        return text
    return text[: SUMMARY_MAX_CHARS - 1] + "…"


class DelegatePolicy:
    """委派护栏（12 号 §7.2② + §6.3）：重复 goal 拒绝 / 失败计数 / 硬收敛。

    - 重复 goal：与上次**成功**委派 goal 相同 → 拒绝（防换皮重委派空转）；
    - 失败计数双维度：`role:goal[:40]`（同角色失败链）+ `goal[:40]`（跨角色
      阻塞 key——防止换 role 清零失败链绕过阻塞，§6.3 换皮重试）；
    - 硬收敛：同一 goal 跨角色累计 ≥DELEGATE_FAIL_LIMIT → 不再自动委派。
    """

    def __init__(self, fail_limit: int = DELEGATE_FAIL_LIMIT) -> None:
        self.fail_limit = fail_limit

    def _stats(self, state) -> dict:
        stats = getattr(state, "anchor_stats", None)
        if stats is None:
            stats = {}
            state.anchor_stats = stats
        return stats

    def _fail_key(self, role: str, goal: str) -> str:
        return f"delegate_fail_{role}:{goal[:40]}"

    def _goal_key(self, goal: str) -> str:
        return f"delegate_fail_goal:{goal[:40]}"

    def check(self, state, role: str, goal: str) -> dict:
        """委派前护栏检查：返回 {ok: True} 或 {ok: False, summary, reason}。"""
        goal = (goal or "").strip()
        if not goal:
            return {"ok": False, "summary": "委派 goal 为空", "reason": "empty_goal"}
        stats = self._stats(state)
        last_goal = stats.get("last_delegate_goal")
        if last_goal and last_goal == goal:
            logger.warning("delegate: conv=%s 重复 goal 拒绝: %s", state.conv_id, goal[:40])
            return {
                "ok": False,
                "summary": f"委派目标与上一次完全相同（{goal[:40]}），已拒绝——避免空转。若确需重试请改写 goal 或先说明差异",
                "reason": "duplicate_goal",
            }
        if stats.get(self._goal_key(goal), 0) >= self.fail_limit:
            return {
                "ok": False,
                "summary": f"委派（同一 goal）已累计失败 {self.fail_limit} 次（跨角色），硬收敛：不再自动委派，请换策略或直接执行",
                "reason": "hard_converge",
            }
        return {"ok": True}

    def record_failure(self, state, role: str, goal: str) -> int:
        """失败计数（角色维度 + 跨角色 goal 维度）；返回角色维度累计次数。"""
        stats = self._stats(state)
        goal = goal or ""
        stats[self._fail_key(role, goal)] = stats.get(self._fail_key(role, goal), 0) + 1
        stats[self._goal_key(goal)] = stats.get(self._goal_key(goal), 0) + 1
        return stats[self._fail_key(role, goal)]

    def record_success(self, state, role: str, goal: str) -> None:
        """成功清零失败链 + 记录 last_delegate_goal（仅成功记录，失败可原样重试）。"""
        stats = self._stats(state)
        goal = goal or ""
        stats[self._fail_key(role, goal)] = 0
        stats[self._goal_key(goal)] = 0
        stats["last_delegate_goal"] = goal  


class DelegateExecutor:
    """子会话执行（策略可注入：默认 new SubtaskTool，经 DelegationService 门面）。

    职责单一：拉起子会话并返回结果；不碰护栏/统计/落盘（由 Policy/Recorder 承担）。
    """

    def __init__(self, subtask_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = subtask_factory

    def _make_tool(self):
        if self._factory is not None:
            return self._factory()
        from backend.tools.delegation import delegation_service
        return delegation_service.subtask_tool()

    async def execute(self, *, role: str, handoff: dict, workspace: str = ""):
        tool = self._make_tool()
        return await tool.execute(
            role=role,
            goal=handoff["requirement"],
            context="",
            known=handoff["known"],
            unknown=handoff["unknown"],
            context_brief=handoff["context_brief"],
            __workspace__=workspace or "",
        )


class DelegateRecorder:
    """委派结果记录（落盘 + 事件 + 摘要回填）。"""

    async def record_collaborators(self, state, ctx, role: str) -> None:
        """迭代 5：委派激活角色 → 发射 collaborators_changed。"""
        try:
            from backend.orchestration.emit import emit
            old = list(getattr(state, "collaborators", []) or [])
            if role not in old:
                old.append(role)
            state.collaborators = old
            await emit(ctx.websocket, {
                "type": "collaborators_changed",
                "conversation_id": state.conv_id,
                "active_role": role,
                "role_locked": bool(getattr(state, "role_locked", False)),
                "collaborators": list(old),
            })
        except Exception as e:
            logger.debug("delegate: collaborators_changed 发射失败: %s", e)

    def record_backfill(self, state, ctx, summary: str, role: str) -> None:
        """§6.4 回填落库：成功 summary 以 system 消息 + msg_type=delegate 落主会话。

        speaker=role（2026-08-10）：记录回填来源角色，历史注入按 speaker 标注
        【角色名】，模型明确知道这是哪个协作角色说的。
        """
        try:
            from backend.orchestration.role_runner import _wrap_tool_result
            ctx.memory.add_message(
                state.conv_id, "system", _wrap_tool_result(summary),
                msg_type="delegate", source=f"delegate_{role}", speaker=role,
            )
        except Exception as e:
            logger.warning("delegate: conv=%s 回填落库失败: %s", state.conv_id, e)
