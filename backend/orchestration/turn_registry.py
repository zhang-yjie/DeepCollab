"""backend/orchestration/turn_registry.py — 连接级 turn 控制注册表（v3.7x 多会话并行）。

背景（2026-08-15 事故）：stop listener 独占 WS receive——run_role_turn 在 turn
期间启动 start_stop_listener 独占 websocket.receive_json()，其它会话的消息
（chat/set_role 等）被静默丢弃（实测：系统优化会话思考中，新项目会话发消息
无响应、指定角色无回推）。

方案：turn 不再独占 receive——
- chat_fsm 主循环保持唯一接收者；收到 chat 消息后 asyncio.create_task 后台执行
  （per-conv 锁保证同会话串行，异会话天然并行）；
- run_role_turn 把 cancel_event / user_stop_event / steer_queue 注册到本连接级
  注册表，主循环按 conversation_id 路由 stop/steer/steer_interrupt/
  permission_response（未命中 = 会话空闲 → 主循环走既有分支：steer_requeue 等）。

连接级隔离：ContextVar 默认值是进程级共享 dict（防多连接串注册表），chat_fsm
每个连接开头 set({})；asyncio.create_task 拷贝当前 context，turn 任务经
get_turn_registry() 读到与主循环同一个 dict 对象（mutate 双向可见，无需跨任务
传递引用）。
"""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class TurnControl:
    """单个进行中 turn 的控制句柄（主循环路由消费）。"""

    conv_id: str
    cancel_event: asyncio.Event
    user_stop_event: asyncio.Event
    steer_queue: asyncio.Queue | None = None
    tool_cancel: dict = field(default_factory=dict)


_turn_registry_ctx: ContextVar[dict[str, TurnControl]] = ContextVar(
    "turn_registry", default={}
)




_ws_router_active_ctx: ContextVar[bool] = ContextVar("ws_router_active", default=False)


def mark_ws_router_active() -> None:
    """chat_fsm 主循环连接开头调用：标记本连接由主循环路由 turn 控制消息。"""
    _ws_router_active_ctx.set(True)


def is_ws_router_active() -> bool:
    return _ws_router_active_ctx.get()


def get_turn_registry() -> dict[str, TurnControl]:
    """当前连接（context）的 turn 注册表；未 set 时是进程级共享 default。"""
    return _turn_registry_ctx.get()


def set_turn_registry(registry: dict[str, TurnControl]) -> None:
    """chat_fsm 主循环在连接开头调用——每连接独立注册表（防多连接串扰）。"""
    _turn_registry_ctx.set(registry)


def register_turn(conv_id: str, ctrl: TurnControl) -> None:
    get_turn_registry()[conv_id] = ctrl


def unregister_turn(conv_id: str) -> None:
    get_turn_registry().pop(conv_id, None)


def route_turn_message(msg: dict) -> bool:
    """主循环收到消息时的 turn 路由：命中进行中 turn 的控制消息 → 消费，返回 True。

    语义与旧 start_stop_listener（role_runner）逐项对齐：
    - stop：置位 cancel_event + user_stop_event（C1：用户主动停止与断线取消区分）；
    - tool_stop：按 tool_call_id 置位工具级取消事件（只中断该次工具调用，本轮继续跑）；
    - steer：入 steer_queue（排队模式，本轮不注入，turn 结束后由前端转 chat 续轮）；
    - steer_interrupt：入 steer_queue（立即模式，当前思考/操作结束后注入）；
    - permission_response：路由到 context.resolve_permission（授权弹窗响应）。
    未命中（会话空闲 / 非控制消息）→ 返回 False，主循环按既有分支处理。
    """
    mtype = msg.get("type")
    if mtype not in ("stop", "tool_stop", "steer", "steer_interrupt", "steer_force", "permission_response"):
        return False
    conv_id = str(msg.get("conversation_id") or "")
    ctrl = get_turn_registry().get(conv_id)
    if ctrl is None:
        return False
    if mtype == "tool_stop":
        tid = str(msg.get("tool_call_id") or "")
        if tid:
            ev = ctrl.tool_cancel.get(tid)
            if ev is not None:
                ev.set()
        else:
            for ev in list(ctrl.tool_cancel.values()):
                ev.set()
        return True
    if mtype == "stop":
        ctrl.cancel_event.set()
        ctrl.user_stop_event.set()
        return True
    if mtype == "steer":
        content = str(msg.get("content") or "").strip()
        if content and ctrl.steer_queue is not None:
            ctrl.steer_queue.put_nowait(
                {"content": content, "immediate": False, "id": str(msg.get("id") or "")}
            )
        return True
    if mtype == "steer_interrupt":
        content = str(msg.get("content") or "").strip()
        if content and ctrl.steer_queue is not None:
            ctrl.steer_queue.put_nowait(
                {"content": content, "immediate": True, "id": str(msg.get("id") or "")}
            )
            
            
            
            ctrl.steer_queue.immediate_pending = (
                getattr(ctrl.steer_queue, "immediate_pending", 0) + 1
            )
        return True
    if mtype == "steer_force":
        ctrl.cancel_event.set()
        content = str(msg.get("content") or "").strip()
        if content and ctrl.steer_queue is not None:
            ctrl.steer_queue.put_nowait(
                {"content": content, "immediate": True, "id": str(msg.get("id") or ""), "force": True}
            )
        return True
    
    from backend.core.context import resolve_permission

    resolve_permission(
        msg.get("allowed", False),
        msg.get("conversation_id"),
        msg.get("request_id"),
    )
    return True
