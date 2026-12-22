"""collaboration/skill_turn.py — 协作技能轮次入口（turn_handler=collaboration）。

main.py 经声明式路由调用：把主链 state/ctx/store 原样带入阶段流引擎，
阶段执行完全复用 solo 链路（流式思考/正文、工具循环、落库、done 事件）。
无激活实例或缺少执行上下文时返回 handled=False 回退 Solo。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


async def run_skill_chat_turn(conv_id: str, content: str, emit_fn,
                              *, state=None, ctx=None, store=None,
                              definition=None) -> dict:
    if state is None or ctx is None or definition is None:
        return {"handled": False, "reason": "execution_context_missing"}
    try:
        from backend.collaboration.flow import run_flow_turn

        return await run_flow_turn(conv_id, content, emit_fn, state, ctx, definition,
                                   store=store)
    except Exception as e:
        logger.exception("conv=%s 协作技能轮次执行异常", conv_id)
        text = f"协作技能轮次执行失败：{e}"
        try:
            ctx.memory.add_message(conv_id, "assistant", text, msg_type="normal",
                                   source="direct", speaker="system")
        except Exception:
            pass
        state.turn_done = True
        try:
            await emit_fn({"type": "done", "conversation_id": conv_id,
                           "mode": "skill", "speaker": "system", "content": text,
                           "cost_total": getattr(state, "cost_total", 0.0),
                           "tokens_total": sum((getattr(state, "tokens_by_role", {})
                                                or {}).values())})
        except Exception:
            pass
        return {"handled": True, "ok": False, "turn_finished": True,
                "error": str(e)}
