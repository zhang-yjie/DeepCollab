"""orchestration/delegate.py — 委派逻辑（§5.1/§6.2/§6.4）。

deep-agent 的 delegate.py 是 declare 声明式编排（34KB，迭代 2 起废弃，§12#15）；
Deep Collab 版为**普通工具形态**（模型直接调 delegate 锚点通道，opencode task 模式）：

- 交接包构造（§5.1 大哥→专家：requirement + known + unknown + context_brief 截断 20000）
- 子会话执行（调 SubtaskTool，role profile 决定模型/档位/工具集/persona，§2.2）
- 回填解析（§5.1 专家→大哥：requirement_confirm + plan_list + assumptions）
- 摘要回填 ≤600 字符（§5.2 委派摘要回填）
- 嵌套深度管理（§12#17 全局 ≤2 跳；delegate_depth_var ContextVar 传递）
- 连续失败 3 次硬收敛 + 重复 goal 拒绝（§6.3）
"""

import asyncio
import json
import logging
import re
from contextvars import ContextVar
from typing import Optional

logger = logging.getLogger(__name__)


DEEP_LIMIT = 2


delegate_depth_var: ContextVar[int] = ContextVar("delegate_depth", default=0)



subtask_role_var: ContextVar[str] = ContextVar("subtask_role", default="")


DELEGATE_FAIL_LIMIT = 3


SUMMARY_MAX_CHARS = 600


def _summary_600(text: str) -> str:
    """委派摘要回填截断（§5.2 ≤600 字符，含省略号）。"""
    text = (text or "").strip()
    if len(text) <= SUMMARY_MAX_CHARS:
        return text
    return text[: SUMMARY_MAX_CHARS - 1] + "…"


def build_handoff(goal: str, known: list, unknown: list, context_brief: str = "") -> dict:
    """§5.1 大哥→专家交接包。context_brief 截断 ≤20000 字符。"""
    return {
        "requirement": goal,
        "known": list(known or []),
        "unknown": list(unknown or []),
        "context_brief": (context_brief or "")[:20000],
    }


_PLAN_JSON_RE = re.compile(r"\{[\s\S]*\"plan_list\"[\s\S]*\}")


def parse_expert_output(text: str) -> dict:
    """§5.1 专家→大哥回填解析：{requirement_confirm, plan_list, assumptions}.

    18 号细则 10 + 附录 A：stage_list（探索模式阶段列表）已随探索阶段机制删除；
    解析结构不再含 stage_list 字段（兼容旧输出静默忽略）。
    """
    empty = {"requirement_confirm": "", "plan_list": [], "assumptions": []}
    if not text:
        return empty
    candidates = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text):
        candidates.append(m.group(1))
    m = _PLAN_JSON_RE.search(text)
    if m:
        candidates.append(m.group(0))
    candidates.append(text)

    for cand in candidates:
        try:
            data = json.loads(cand.strip())
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        lst = data.get("plan_list")
        if not isinstance(lst, list):
            continue
        plan_list = []
        for i, item in enumerate(lst):
            if isinstance(item, str):
                plan_list.append({
                    "id": i + 1, "step": item, "verifiable": "",
                    "tests": [], "done": False,
                })
            elif isinstance(item, dict):
                plan_list.append({
                    "id": item.get("id", i + 1),
                    "step": item.get("step") or item.get("title") or str(item),
                    "verifiable": item.get("verifiable", ""),
                    "tests": [str(t).strip() for t in (item.get("tests") or []) if str(t).strip()],
                    "done": bool(item.get("done", False)),
                })
        
        return {
            "requirement_confirm": data.get("requirement_confirm") or "",
            "plan_list": plan_list,
            "assumptions": data.get("assumptions") or [],
        }
    return empty


async def run_delegate(state, ctx, args: dict) -> dict:
    """delegate 锚点通道 execute（§6.2）：拉起独立子会话 → 回填解析 → 摘要 ≤600。

    Args:
        state: PipelineState（锚点触发统计/plan_list/requirement_confirm 写入）
        ctx: FsmContext
        args: {goal, role, known, unknown, context_brief}

    Returns:
        {success, summary(≤600), plan_list, requirement_confirm, assumptions, guard_info}

    14 号 §3.3：实现按职责拆为 DelegatePolicy（护栏）/ DelegateExecutor（执行）/
    DelegateRecorder（落盘+事件+摘要）三件（backend/orchestration/delegation.py）；
    本函数保持签名与输出结构不变（行为锁定）。
    """
    from backend.orchestration.delegation import (
        DelegateExecutor, DelegatePolicy, DelegateRecorder, summary_600,
    )
    from backend.tools.delegation import delegation_service

    role = args.get("role") or "expert"
    goal = (args.get("goal") or "").strip()

    policy = DelegatePolicy()
    guard = policy.check(state, role, goal)
    if not guard["ok"]:
        return {"success": False, "summary": guard["summary"],
                "guard_info": {"ok": False, "reason": guard["reason"]}}

    
    handoff = build_handoff(goal, args.get("known") or [], args.get("unknown") or [],
                            args.get("context_brief") or "")
    executor = DelegateExecutor(subtask_factory=lambda: delegation_service.subtask_tool())
    result = await executor.execute(role=role, handoff=handoff,
                                    workspace=getattr(ctx, "workspace", "") or "")

    
    output_text = ""
    if result.success and isinstance(result.data, dict):
        output_text = result.data.get("result") or ""
    parsed = parse_expert_output(output_text) if role == "expert" else {
        "requirement_confirm": "", "plan_list": [], "assumptions": [],
    }

    if not result.success:
        fail_count = policy.record_failure(state, role, goal)
        
        
        
        
        if fail_count >= 2:
            summary = (
                f"[unverified] 委派{role}连续失败 {fail_count} 次（同一 goal 累计 ≥2）："
                f"{summary_600(result.message or '子会话执行失败')}"
                "——已阻塞自动重试：必须换方法（换工具/换拆法/换委派目标）或先检查已有产出。"
                "委派返回含 ref 时可 read_subtask_result 读取完整 transcript 再决策。"
            )
            reason = "repeat_failure_blocked"
        else:
            summary = (
                f"[unverified] {summary_600(result.message or '子会话执行失败')}"
                "——委派失败：不要不检查已产出就重跑同一份工作；先看证据（返回含 ref 时"
                "可 read_subtask_result 读完整 transcript），再自行决定重试/换法/放弃。"
            )
            reason = "delegate_failed"
        return {
            "success": False,
            "summary": summary,
            "guard_info": {"ok": False, "reason": reason},
        }
    policy.record_success(state, role, goal)

    
    if parsed["plan_list"]:
        state.plan_list = parsed["plan_list"]
        
        
        try:
            from backend.orchestration.emit import emit
            await emit(ctx.websocket, {
                "type": "plan_emitted",
                "conversation_id": state.conv_id,
                "plan_list": list(parsed["plan_list"]),
                "mode": getattr(state, "mode", None),
            })
        except Exception:
            pass
        
        
        
        try:
            _plan_lines = []
            for _i, _item in enumerate(parsed["plan_list"], 1):
                _step = (_item.get("step") if isinstance(_item, dict) else "") or ""
                _v = (_item.get("verifiable") if isinstance(_item, dict) else "") or ""
                _plan_lines.append(f"{_i}. {_step}" + (f"（验证：{_v}）" if _v else ""))
            _plan_text = "## 专家计划\n" + "\n".join(_plan_lines)
            if _plan_text.strip():
                ctx.memory.add_message(
                    ctx.conv_id, "assistant", _plan_text,
                    msg_type="normal", source="direct", speaker="expert",
                )
                try:
                    from backend.orchestration.emit import emit
                    await emit(ctx.websocket, {
                        "type": "assistant_message",
                        "conversation_id": state.conv_id,
                        "role": "expert",
                        "speaker": "expert",
                        "content": _plan_text,
                    })
                except Exception:
                    pass
        except Exception as _e:
            logger.warning("delegate: conv=%s 专家计划正文展示失败: %s", state.conv_id, _e)
    if parsed["requirement_confirm"]:
        state.requirement_confirm = {"content": parsed["requirement_confirm"]}

    summary = summary_600(
        parsed["requirement_confirm"] or output_text
    ) if role == "expert" else summary_600(output_text)

    
    recorder = DelegateRecorder()
    await recorder.record_collaborators(state, ctx, role)

    
    
    
    
    recorder.record_backfill(state, ctx, summary, role)

    return {
        "success": True,
        "summary": summary,
        "plan_list": parsed["plan_list"],
        "requirement_confirm": parsed["requirement_confirm"],
        "assumptions": parsed["assumptions"],
        "guard_info": {},
    }
