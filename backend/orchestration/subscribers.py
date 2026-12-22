"""backend/orchestration/subscribers.py — EventBus 默认订阅者注册（14 号 §3.0 修订注）。

将 emit 内硬编码的旁路挂钩迁移为 EventBus 订阅者：
- trace 落库订阅者（subscribe_all 全量订阅，原 emit.py 硬编码段迁移）；
- 阶段 3-6 新事件（stage_transition / shape_switched（已退役））订阅者随各阶段接入本模块。

ws 推送**不**迁移：emit 内直接 send_json 是刻意保留——断线异常必须原样上抛
触发断线清理序列（main.py:1271-1274、role_runner.py:589-594），而 EventBus
的异常隔离语义会吞掉它。订阅者只承载「旁路类」挂钩（trace/审计/前端事件加工），
主通道发送仍在 emit。
"""

import time

from backend.trace import trace_enabled, trace_event, HIGH_FREQ_KINDS
from backend.orchestration.event_bus import EventBus


def trace_subscriber(payload: dict) -> None:
    """trace 落库旁路（迁移自 emit.py 硬编码段，行为逐行保持一致）。

    - 高频内容流（token/reasoning/subtask_token/review_token）不落库；
    - kind = payload["type"]；payload 内同名 kind/task_id/ev_ts 键剔除
      （事件类型已由 kind 位置参数记录，剔除不丢信息，防 **kwargs 展开冲突）；
    - conv_id 解析：payload 内 conversation_id/conv_id 键 → trace_event 内部
      再兜底 ContextVar（parent_conv_id_var），优先级与原 emit 一致。
    """
    if not trace_enabled() or payload.get("type") in HIGH_FREQ_KINDS:
        return
    kwargs = dict(payload)
    kwargs.pop("kind", None)
    kwargs.pop("task_id", None)
    kwargs.pop("ev_ts", None)
    trace_event(payload["type"], ev_ts=time.time() * 1000, **kwargs)


def install_subscribers(bus: EventBus) -> None:
    """注册全部默认订阅者（幂等：重复调用不重复注册）。

    在 emit.py import 时调用一次；测试/嵌入场景可对独立 EventBus 实例调用。
    """
    bus.subscribe_all(trace_subscriber)
