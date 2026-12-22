"""backend/ws_replay.py — WS 断线补拉：事件环形缓冲 + 全局序号 + 游标重放（v3.57）。

根治「WS 断线丢事件」机制性缺陷（2026-08-12 trace 实证：断线期间后端照常
emit tool_event/done，前端重连后无补拉 → 工具 running 永真、消息 streaming
永真，界面永久卡「工具调用中/等待中」）。

设计：
  - emit 统一出口（backend/orchestration/emit.py）同步调用 record()：给每条
    事件注入全局单调递增 `_seq` 与进程纪元 `_epoch`，写入环形缓冲（保留最近
    _BUFFER_MAXLEN 条）。先记录后发送——send 失败（断线）的事件也在缓冲内，
    重连后可补。
  - 前端记录最后收到的 `_seq`/`_epoch`（payload 内），断线重连后调
    GET /api/ws/replay?after=<seq>&epoch=<epoch> 拉取缺失事件重放（复用 onEvent
    分发）。重放事件同样带 _seq/_epoch，游标随重放推进。
  - 断层判定（truncated=True，前端降级全量刷新会话状态）：
    a) epoch 不匹配 = 后端进程重启（seq 从头计，前端旧游标指向已失效序号）；
    b) 同进程缓冲淘汰（after < 缓冲最老 seq，事件已被挤出）。
    「after 恰好等于最新 seq」的正常重连不误判 truncated（无新事件 ≠ 断层）。

并发：record/replay 均为同步段，只在 asyncio 事件循环内被调用（emit 同步段
无 await 间隙；REST handler 为 async def）→ 天然互斥，无需锁。
"""
import time
from collections import deque



_BUFFER_MAXLEN = 10000


_epoch = time.time_ns()

_buffer: deque = deque(maxlen=_BUFFER_MAXLEN)  
_next_seq = 0


def record(payload: dict) -> int:
    """记录一条事件（emit 统一出口调用）：注入 _seq/_epoch 并写入环形缓冲。"""
    global _next_seq
    _next_seq += 1
    payload["_seq"] = _next_seq
    payload["_epoch"] = _epoch
    _buffer.append({"seq": _next_seq, "payload": payload})
    return _next_seq


def replay(after: int = 0, epoch: int | None = None) -> dict:
    """返回全局缓冲中 seq > after 的事件（按 seq 升序）；断层时 truncated=True。

    epoch 传前端记录的进程纪元（断线前最后收到事件的 _epoch）：
      - 与当前 _epoch 不符 → 后端已重启 → truncated=True（游标失效）；
      - 同进程且 after < 缓冲最老 seq → 缓冲淘汰 → truncated=True。
    返回 {"events": [payload...], "next_seq": int, "epoch": int, "truncated": bool}。
    缓冲内事件无论是否 truncated 都照常返回（重放有效部分），由前端决定是否
    额外全量刷新。
    """
    events = []
    truncated = False
    if epoch is not None and epoch != _epoch:
        
        truncated = True
        return {
            "events": [item["payload"] for item in _buffer],
            "next_seq": _next_seq,
            "epoch": _epoch,
            "truncated": True,
        }
    if after > 0 and (not _buffer or after < _buffer[0]["seq"]):
        
        truncated = True
    for item in _buffer:
        if item["seq"] > after:
            events.append(item["payload"])
    return {"events": events, "next_seq": _next_seq, "epoch": _epoch, "truncated": truncated}


def reset_for_test() -> None:
    """清空缓冲与序号（测试隔离）。"""
    global _next_seq
    _buffer.clear()
    _next_seq = 0


def drop_conv_events(conv_id: str) -> None:
    """移除缓冲中指定会话的全部事件（清空会话上下文后调用）。

    防断线重连重放：重放会把清空前的事件重新分发给前端，复活已删消息。
    移除后 seq 出现空洞；若前端游标落于空洞前，重放判定 after < 缓冲最老 seq
    → truncated 降级全量刷新（消息已删，刷新结果正确），不会复活旧事件。
    """
    global _buffer
    _buffer = deque(
        (item for item in _buffer if item["payload"].get("conversation_id") != conv_id),
        maxlen=_BUFFER_MAXLEN,
    )
