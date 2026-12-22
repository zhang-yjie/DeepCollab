"""backend/orchestration/event_bus.py — 观察者模式事件总线（14 号 §3.0 前置横切）。

emit() 保持为统一发布出口（签名与断线语义不变）；本总线提供订阅机制：
trace 旁路、前端事件、审计等以订阅者接入；阶段 3-6 新增事件
（stage_transition / shape_switched（已退役））无需改动 emit 核心，直接订阅即可。

关键语义：
- 订阅者异常隔离：单个订阅者抛异常不影响发布主流程（发布方零感知）；
- 支持按事件类型订阅与全量订阅（subscribe_all）；
- ws 发送不经过本总线——emit 内直接 send_json，保留「断线异常上抛
  触发清理序列」的既有语义（emit.py docstring）。
"""

import asyncio
from typing import Awaitable, Callable

EventHandler = Callable[[dict], Awaitable[None] | None]


class EventBus:
    """观察者模式事件总线：类型订阅 + 全量订阅，发布时异常隔离。"""

    def __init__(self) -> None:
        self._by_type: dict[str, list[EventHandler]] = {}
        self._all: list[EventHandler] = []

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        """按事件类型订阅（payload["type"] 匹配）。"""
        self._by_type.setdefault(event_type, []).append(handler)

    def subscribe_all(self, handler: EventHandler) -> None:
        """订阅全部事件（trace 落库/审计类旁路）。"""
        self._all.append(handler)

    def unsubscribe(self, event_type: str, handler: EventHandler) -> None:
        """取消类型订阅（按 handler 身份，允许重复注册逐一移除）。"""
        subs = self._by_type.get(event_type)
        if subs is None:
            return
        subs[:] = [h for h in subs if h is not handler]
        if not subs:
            self._by_type.pop(event_type, None)

    def unsubscribe_all(self, handler: EventHandler) -> None:
        """取消全量订阅。"""
        self._all[:] = [h for h in self._all if h is not handler]

    async def publish(self, payload: dict) -> None:
        """发布事件：先全量订阅者、后按类型订阅者；异常隔离不打断主流程。"""
        handlers = list(self._all)
        handlers += list(self._by_type.get(payload.get("type") or "", ()))
        for h in handlers:
            try:
                r = h(payload)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                
                
                continue



event_bus = EventBus()
