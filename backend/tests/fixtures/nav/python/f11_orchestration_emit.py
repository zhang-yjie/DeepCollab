"""backend/orchestration/emit.py — 事件统一出口（会话流转可视化方案 §5.3）。

所有 ws 事件经本函数发送：统一打 ts（前端耗时展示）→ 事件总线发布（trace
落库等旁路订阅者）→ 发送。替换点（实测 52 处）：fsm 7 + role_runner 12 +
main 7 + subtask_tool 1（_safe_send 内部）+ handlers/ 18 + delegate 3 +
review_tool 4。

**断线语义是最大回归面**：现有裸 send 的 WebSocketDisconnect 冒泡触发断线
清理序列（main.py:1271-1274、role_runner.py:589-594）；emit 只容错 ws=None
（原 subtask_tool._safe_send 语义），send 抛出的断线异常原样上抛、不吞——
清理序列照常执行。因此 ws 推送**不**走 EventBus 订阅者（订阅者异常隔离会
吞掉断线异常，见 subscribers.py docstring）——14 号 §3.0 修订注的「订阅者
迁移」仅涵盖 trace 落库等旁路挂钩。

删除式可插拔（方案 §8 #6）：trace 已摘除（subscribers.py 订阅者），本文件
不再 import backend.trace；若整体摘 trace，删 subscribers.py 中订阅者即可。
"""

import time

from backend.metrics import count_event, count_mode
from backend.orchestration.event_bus import event_bus
from backend.orchestration.subscribers import install_subscribers
from backend import ws_replay


install_subscribers(event_bus)


async def emit(ws, payload: dict, conv_id: str | None = None) -> None:
    """统一事件出口：加 ts → 断线补拉缓冲（v3.57）→ 事件总线发布 → 发送。

    - ts：发送时间（ms，前端耗时展示依赖；payload 已带 ts 时保留原值）。
    - v3.57 断线补拉：先 ws_replay.record（注入全局 _seq + 写入环形缓冲）再
      发送——send 失败（断线）的事件也在缓冲内，前端重连后按 _seq 游标补拉
      重放，根治断线丢事件（工具 running/消息 streaming 永久卡死）。
    - 旁路（trace 落库等）：EventBus 订阅者承载（subscribers.py）；conv_id
      显式参数按原 trace 优先级并入发布副本（显式 > payload 内 conversation_id/
      conv_id，trace 订阅者零感知）。
    - 差距 4（评审记录 02）：metrics 事件计数旁路（高频流不计，防膨胀）。
    - ws=None：只做旁路不发送（原 _safe_send 语义，subtask 断线场景）。
    - 断线异常不吞：依赖它冒泡触发断线清理序列（main.py:1271-1274、
      role_runner.py:589-594）。
    """
    payload.setdefault("ts", time.time() * 1000)
    ws_replay.record(payload)  
    count_event(payload.get("type") or "")
    if payload.get("type") == "mode_decided" and payload.get("mode"):
        count_mode(str(payload["mode"]))
    
    
    
    pub = dict(payload)
    if conv_id and "conversation_id" not in pub and "conv_id" not in pub:
        pub["conv_id"] = conv_id
    await event_bus.publish(pub)
    if ws is None:
        return
    await ws.send_json(payload)
