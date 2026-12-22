"""backend/trace.py — 会话流转 trace（可插拔式可观测性）。

设计文档：docs/会话流转可视化方案.md v2.2。

单一数据与开关核心：
  - 开关：`trace_enabled` / `trace_full_payload` / `trace_buffer_size`（进程内模块级
    缓存，启动读一次，改 config.json 需重启——这是「零开销」前提）。
  - 缓冲：按 conv_id 分桶的 deque(maxlen=buffer_size)，trace_event 只入内存队列，
    立即返回，不阻塞事件循环。
  - 落库：flush_loop 定时（1s 或 100 条阈值）批量写 SQLite（WAL + busy_timeout），
    写盘走 asyncio.to_thread，进程内一把 asyncio.Lock 串行（单写者）。
    连接独立于 store.py（store 是单连接 + threading 锁；trace 写线程走 to_thread，
    避免跨线程复用 store.conn）。
  - 归属：conv_id 来源优先级 = 显式参数 > payload 内 conversation_id/conv_id >
    parent_conv_id_var（ContextVar 继承，子会话 LLM 调用取到主会话 id）；取不到 →
    静默丢弃（场景识别等早期调用发生在 set_request_context 之前）。

删除式可插拔：删除本文件并按方案 §8 去除清单摘除其余引用，业务代码零残留。
"""

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from itertools import count
from typing import Any

from backend.core.context import parent_conv_id_var

logger = logging.getLogger(__name__)


_enabled: bool | None = None          
_full_payload: bool = False           
_buffer_size: int = 2000              


_buffers: dict[str, deque] = {}
_seq: dict[str, int] = {}             
_buffer_lock = threading.Lock()



_llm_request_seq = count(1)


_db_path: str | None = None
_db_conn: sqlite3.Connection | None = None
_db_lock: asyncio.Lock | None = None  


_db_thread_lock = threading.Lock()
_FLUSH_INTERVAL = 1.0                 
_FLUSH_THRESHOLD = 100                


HIGH_FREQ_KINDS = {"token", "reasoning", "subtask_token", "subtask_reasoning", "review_token"}

_TRACE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS conversation_trace (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_id        TEXT NOT NULL,
    parent_conv_id TEXT,
    task_id        TEXT,
    seq            INTEGER NOT NULL,
    ts             REAL NOT NULL,
    ev_ts          REAL,
    kind           TEXT NOT NULL,
    payload_json   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trace_conv ON conversation_trace(conv_id, seq);
CREATE INDEX IF NOT EXISTS idx_trace_parent ON conversation_trace(parent_conv_id);
"""




def _load_settings() -> None:
    """启动/首次访问时读一次配置（调用方修改 config.json 需重启生效）。"""
    global _enabled, _full_payload, _buffer_size
    try:
        from backend.config import load_config
        cfg = load_config()
        _enabled = bool(cfg.get("trace_enabled", False))
        _full_payload = bool(cfg.get("trace_full_payload", False))
        _buffer_size = int(cfg.get("trace_buffer_size", 2000) or 2000)
        if _buffer_size <= 0:
            _buffer_size = 2000
    except Exception as e:  
        logger.warning("trace: 配置读取失败，trace 默认关闭: %s", e)
        _enabled = False
        _full_payload = False
        _buffer_size = 2000


def trace_enabled() -> bool:
    """总开关（进程内缓存）。关闭时 emit/装饰器只做最小旁路，零落库。"""
    global _enabled
    if _enabled is None:
        _load_settings()
    return bool(_enabled)


def trace_full_payload() -> bool:
    """是否记录完整 messages / content（trace_full_payload 配置）。"""
    global _full_payload
    if _enabled is None:
        _load_settings()
    return _full_payload


def reset_trace_cache() -> None:
    """清空配置缓存与缓冲（测试隔离 / 配置热更新场景用）。

    生产路径不需要调用：配置变更按设计需重启生效。
    """
    global _enabled, _full_payload, _buffer_size, _db_conn
    _enabled = None
    _full_payload = False
    _buffer_size = 2000
    with _buffer_lock:
        _buffers.clear()
        _seq.clear()
    _db_conn = None




def trace_event(kind: str, *, conv_id: str | None = None, task_id: str | None = None,
                ev_ts: float | None = None, **payload) -> None:
    """记录一条 trace 事件（仅入内存缓冲，落库由 flush_loop 批量完成）。

    conv_id 来源优先级：显式参数 > parent_conv_id_var > payload 内 conv 字段；
    取不到 → 静默丢弃（场景识别等早期 LLM 调用发生在 set_request_context 之前）。
    """
    if not trace_enabled():
        return
    if not conv_id:
        conv_id = payload.pop("conversation_id", None) or payload.pop("conv_id", None)
    if not conv_id:
        
        conv_id = parent_conv_id_var.get()
    if not conv_id:
        return
    now_ms = time.time() * 1000
    try:
        payload_json = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        payload_json = json.dumps({"error": "payload 序列化失败"}, ensure_ascii=False)
    with _buffer_lock:
        bucket = _buffers.get(conv_id)
        if bucket is None:
            bucket = deque(maxlen=_buffer_size)
            _buffers[conv_id] = bucket
            _seq[conv_id] = 0
        _seq[conv_id] += 1
        
        
        
        parent = None
        ctx_conv = parent_conv_id_var.get()
        if ctx_conv and ctx_conv != conv_id:
            parent = ctx_conv
        bucket.append({
            "conv_id": conv_id,
            "parent_conv_id": parent,
            "task_id": task_id,
            "seq": _seq[conv_id],
            "ts": now_ms,
            "ev_ts": ev_ts if ev_ts is not None else now_ms,
            "kind": kind,
            "payload_json": payload_json,
        })




def _get_db() -> sqlite3.Connection:
    """trace 专用连接（独立于 store.py 的单连接，避免跨线程复用）。

    连接惰性创建；写与查询都经 to_thread，由 _db_lock 保证进程内串行。
    """
    global _db_path, _db_conn
    if _db_conn is None:
        from backend.config import get_data_dir
        _db_path = os.path.join(get_data_dir(), "chat.db")
        conn = sqlite3.connect(_db_path, check_same_thread=False)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error:
            pass
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
        except sqlite3.Error:
            pass
        conn.executescript(_TRACE_TABLE_SQL)
        conn.commit()
        _db_conn = conn
    return _db_conn


def ensure_trace_indexes() -> None:
    conn = _get_db()
    with _db_thread_lock:
        conn.executescript(_TRACE_TABLE_SQL)
        conn.commit()


def drop_conv_buffers(conv_id: str) -> None:
    """丢弃某会话的内存缓冲（会话删除时调用，防未落库事件写回成幽灵行）。"""
    with _buffer_lock:
        _buffers.pop(conv_id, None)
        _seq.pop(conv_id, None)


def _write_batch(items: list[dict]) -> None:
    """在线程池中批量写盘（executemany + 单次 commit，与查询互斥）。"""
    conn = _get_db()
    rows = [
        (it["conv_id"], it.get("parent_conv_id"), it["task_id"], it["seq"], it["ts"], it["ev_ts"],
         it["kind"], it["payload_json"])
        for it in items
    ]
    with _db_thread_lock:
        conn.executemany(
            "INSERT INTO conversation_trace (conv_id, parent_conv_id, task_id, seq, ts, ev_ts, kind, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()


def _drain() -> list[dict]:
    """取走全部缓冲（线程安全）。

    v3.33：不再回收空桶——此前空桶被删 → _seq.pop → 下次事件 seq 从 1 重来
    （会话内序号断裂，ORDER BY seq 乱序，实测 seq=1 出现 25 行）。空桶与 _seq
    保留至会话删除（drop_conv_buffers 统一清理）；每次 flush 只清空事件内容。
    """
    with _buffer_lock:
        items: list[dict] = []
        for cid in list(_buffers.keys()):
            bucket = _buffers[cid]
            if bucket:
                items.extend(bucket)
                bucket.clear()
    return items


def _buffered_count() -> int:
    with _buffer_lock:
        return sum(len(b) for b in _buffers.values())


async def flush_once() -> None:
    """手动 flush（退出钩子/测试用）：取走缓冲并写盘。"""
    global _db_lock
    if not trace_enabled():
        return
    items = _drain()
    if not items:
        return
    if _db_lock is None:
        
        _db_lock = asyncio.Lock()
    async with _db_lock:
        try:
            await asyncio.to_thread(_write_batch, items)
        except Exception as e:
            logger.warning("trace flush 失败，丢弃 %d 条: %s", len(items), e)


async def flush_loop() -> None:
    """后台定时批量落库任务（由应用 lifespan 注册/取消）。

    每 1s 无条件落库一次（_drain 空缓冲时零开销返回）——**不能只按条数阈值触发**：
    此前 `if _buffered_count() >= _FLUSH_THRESHOLD` 导致小会话（<100 条事件）在
    进程运行期间永不落库，REST 回放查不到任何数据（2026-08-04 conv=048f822b 实证：
    会话仅 ~30 条事件，流转图空白；而 2a5a49fb 撞上限烧出 104 条才碰巧触发落库）。
    退出时最多丢 ≤1s 缓冲（排查场景可接受；退出钩子会再 flush 一次）。
    """
    global _db_lock
    _db_lock = asyncio.Lock()
    while True:
        await asyncio.sleep(_FLUSH_INTERVAL)
        try:
            
            
            await flush_once()
        except Exception as e:
            logger.warning("trace flush_loop 异常: %s", e)




def query_trace(conv_id: str, tail: int | None = None) -> dict:
    """按 seq 升序返回会话 trace 事件 + summary 汇总（在线程池中调用）。

    子会话的 LLM 行 conv_id = 主会话 id（装饰器 ContextVar 继承），因此主会话
    查询天然包含其子会话/评审的 LLM 调用，靠 task_id 列区分归属。
    """
    conn = _get_db()
    with _db_thread_lock:
        
        
        sql = "SELECT seq, ts, ev_ts, kind, payload_json, task_id FROM conversation_trace WHERE conv_id = ? ORDER BY rowid ASC"
        params: tuple = (conv_id,)
        if tail:
            
            total_row = conn.execute(
                "SELECT COUNT(*) FROM conversation_trace WHERE conv_id = ?", (conv_id,)
            ).fetchone()
            total = total_row[0] if total_row else 0
            offset = max(0, total - int(tail))
            rows = conn.execute(
                sql + " LIMIT ? OFFSET ?",
                (conv_id, int(tail), offset),
            ).fetchall()
        else:
            rows = conn.execute(sql, params).fetchall()

    events = []
    for seq, ts, ev_ts, kind, payload_json, task_id in rows:
        try:
            payload = json.loads(payload_json or "{}")
        except Exception:
            payload = {}
        events.append({
            "seq": seq,
            "ts": ts,
            "ev_ts": ev_ts,
            "kind": kind,
            "task_id": task_id,
            **payload,
        })
    return {"events": events, "summary": _build_summary(events)}




_ALERT_KINDS = {"error", "abort", "llm_error", "llm_truncated", "disconnect", "protocol_error"}


def recent_alert_events(limit: int = 10) -> list:
    """最近告警事件（跨会话，按 ts 倒序）。trace 关闭/无数据时返回空列表（不抛错）。"""
    try:
        conn = _get_db()
    except Exception:
        return []
    try:
        with _db_thread_lock:
            rows = conn.execute(
                "SELECT conv_id, ts, ev_ts, kind, payload_json FROM conversation_trace "
                "WHERE kind IN (?,?,?,?,?) ORDER BY id DESC LIMIT ?",
                tuple(sorted(_ALERT_KINDS)) + (int(limit),),
            ).fetchall()
    except Exception:
        return []
    out = []
    for conv_id, ts, ev_ts, kind, payload_json in rows:
        try:
            payload = json.loads(payload_json or "{}")
        except Exception:
            payload = {}
        out.append({
            "conv_id": conv_id,
            "ts": ev_ts or ts,
            "kind": kind,
            "reason": payload.get("abort_reason") or payload.get("error") or payload.get("message") or "",
        })
    return out


def replay_conversation(conv_id: str, tail: int | None = None) -> dict:
    """8-13 回放调试视图（§12#49）：按 request_id 配对 LLM 请求/响应 + 重建消息序列。

    以 conversation_trace 落盘为基础，把 llm_request / llm_response / llm_error 按
    request_id 成组（一次 LLM 调用 = 一组），并重建该轮的 messages 序列（输入消息）。
    委派/评审事件（delegate/review_done）按序保留在 events 中，失败可复现定位。
    """
    data = query_trace(conv_id, tail=tail)
    events = data["events"]
    by_req: dict[str, dict] = {}
    turns: list[dict] = []
    for ev in events:
        rid = ev.get("request_id")
        if rid and ev["kind"] in ("llm_request", "llm_response", "llm_error"):
            grp = by_req.setdefault(rid, {"request_id": rid})
            grp[ev["kind"].replace("llm_", "")] = ev
            continue
        
        
        
    for rid, grp in by_req.items():
        req = grp.get("request") or {}
        resp = grp.get("response")
        err = grp.get("error")
        
        
        
        _msg = req.get("messages")
        if isinstance(_msg, dict):
            msg_items = _msg.get("messages") or []
            msg_meta = {"count": _msg.get("count"), "est_tokens": _msg.get("est_tokens")}
        elif isinstance(_msg, list):
            msg_items, msg_meta = _msg, {}
        else:
            msg_items, msg_meta = [], {}
        turns.append({
            "request_id": rid,
            "model": req.get("model") or (resp or {}).get("model"),
            "role": req.get("role") or (resp or {}).get("role"),
            "task_id": req.get("task_id") or (resp or {}).get("task_id"),
            "messages": msg_items,
            "messages_meta": msg_meta,
            "response_text": (resp or {}).get("content", "") if resp else "",
            "reasoning": (resp or {}).get("reasoning", "") if resp else "",
            "tool_calls": (resp or {}).get("tool_calls") if resp else [],
            "usage": (resp or {}).get("usage") if resp else None,
            "elapsed_ms": (resp or {}).get("elapsed_ms") or (err or {}).get("elapsed_ms"),
            "error": (err or {}).get("error") if err else None,
        })
    
    
    
    def _req_sort_key(t: dict):
        rid = str(t.get("request_id") or "")
        if rid.startswith("r") and rid[1:].isdigit():
            return (0, int(rid[1:]))
        return (1, rid)

    return {
        "conv_id": conv_id,
        "events": events,
        "turns": sorted(turns, key=_req_sort_key),
        "summary": data["summary"],
    }


def _build_summary(events: list[dict]) -> dict:
    """汇总统计（前端汇总卡直接消费，避免前端自行统计）。

    计数口径（方案 §5.4）：review_count 按 review_done 计数；llm_errors 含
    llm_error + llm_retry 重试次数；total_tokens 从 llm_response.usage 逐次
    累加（全角色口径，与 done payload 的 main 汇总不同）。
    """
    scene = ""
    skill = ""
    models_by_role: dict[str, str] = {}
    llm_calls = 0
    llm_errors = 0
    tool_calls = 0
    tool_errors = 0
    delegate_count = 0
    delegate_fails = 0
    review_count = 0
    trunc_count = 0
    fallback_count = 0
    aborts: list[str] = []
    total_tokens = 0
    total_ms = 0.0
    first_ts = None
    last_ts = None

    for ev in events:
        kind = ev.get("kind", "")
        ts = ev.get("ts") or 0
        if first_ts is None:
            first_ts = ts
        last_ts = ts
        if kind == "start":
            exp = ev.get("expertise") or []
            if isinstance(exp, list) and exp:
                scene = exp[0]
            elif isinstance(exp, str):
                scene = exp
            skill = ev.get("skill") or skill
        elif kind == "llm_response":
            llm_calls += 1
            role = ev.get("role") or ""
            model = ev.get("model") or ""
            if role and model:
                models_by_role[role] = model
            usage = ev.get("usage") or {}
            total_tokens += int(usage.get("total_tokens", 0) or 0)
        elif kind == "llm_error":
            llm_errors += 1
        elif kind == "llm_retry":
            llm_errors += 1
        elif kind == "llm_truncated":
            trunc_count += 1
        elif kind in ("tool_call", "tool_result"):
            tool_calls += 1
        elif kind == "tool_error":
            tool_errors += 1
            tool_calls += 1
        elif kind == "delegate":
            delegate_count += 1
        elif kind == "delegate_fail":
            delegate_fails += 1
        elif kind == "review_done":
            review_count += 1
        elif kind == "fallback":
            fallback_count += 1
        elif kind == "abort":
            reason = ev.get("abort_reason") or ""
            if reason and reason not in aborts:
                aborts.append(reason)

    if first_ts is not None and last_ts is not None:
        total_ms = max(0.0, (last_ts or 0) - (first_ts or 0))

    return {
        "scene": scene if isinstance(scene, str) else "",
        "skill": skill if isinstance(skill, str) else "",
        "models_by_role": models_by_role,
        "total_ms": total_ms,
        "llm_calls": llm_calls,
        "llm_errors": llm_errors,
        "llm_truncated": trunc_count,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "delegate_count": delegate_count,
        "delegate_fails": delegate_fails,
        "review_count": review_count,
        "fallback_count": fallback_count,
        "aborts": aborts,
        "total_tokens": total_tokens,
    }




def _trunc(s: Any, n: int) -> str:
    if s is None:
        return ""
    text = str(s)
    return text if len(text) <= n else text[:n] + "…"


def truncate_messages(messages: list[dict]) -> dict:
    """LLM 请求 messages → trace 用摘要（方案 §5.2 粒度）。

    system 前 500 字符、user/assistant 前 200 字符/条 + 总条数 + 估算 token
    （近似：中英混排 1 字符 ≈ 0.6 token，仅作数量级参考）。
    """
    if not messages:
        return {"count": 0, "messages": [], "est_tokens": 0}
    full = trace_full_payload()
    items = []
    total_chars = 0
    for m in messages:
        role = m.get("role", "")
        content = m.get("content", "")
        if isinstance(content, list):
            content = json.dumps(content, ensure_ascii=False, default=str)
        content = str(content or "")
        total_chars += len(content)
        if full:
            items.append({"role": role, "content": content[:5000]})
        else:
            limit = 500 if role == "system" else 200
            items.append({"role": role, "content": _trunc(content, limit)})
    return {
        "count": len(messages),
        "messages": items,
        "est_tokens": max(1, int(total_chars * 0.6)),
    }




def traced_llm(fn):
    """LLM 四入口统一 trace 装饰器（llm/client.py 的 chat_completion /
    chat_with_tools / stream_chat_with_tools / stream_chat 挂载）。

    关闭 trace 时每次调用只做一次 bool 检查后直通原函数（纳秒级旁路，
    比「import 时快照」更利于测试热切换；方案「装饰器工厂返回原函数」的
    零开销语义由此近似等价）。

    路径 B（async generator）收尾是 v2.2 必改点：`completed` 标志 + `finally`
    ——消费方 break（role_runner 用户停止 / subtask cancel）时 yield 处抛
    AsyncGeneratorExit（不是 Exception，except 不捕获），finally 中正常结束
    打 llm_response、提前终止打 llm_truncated（错误红类）。content/reasoning/
    tool_calls/usage 在 wrapper 内从 yield 流聚合（client.py 的收尾事件），
    yield 循环内零埋点（性能红线）。

    trace 专用 kwargs（装饰器 pop，不透传 LLM）：
      - trace_task_id：subtask_tool 传 task_id、review_tool 传 "review"，
        前端按 task_id 区分「子任务/评审」的 LLM 行；主会话行为空。
      - trace_role：调用方角色（role_runner 传 rc.role 等），供汇总卡
        models_by_role 分组展示。
    """
    import functools
    import inspect

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        task_id = kwargs.pop("trace_task_id", None)
        role = kwargs.pop("trace_role", None)
        request_id = f"r{next(_llm_request_seq)}"
        
        
        if args and isinstance(args[0], (list, tuple)):
            messages = args[0]
            model = args[1] if len(args) > 1 else kwargs.get("model")
        else:
            messages = args[1] if len(args) > 1 else kwargs.get("messages")
            model = args[3] if len(args) > 3 else kwargs.get("model")
        t0 = time.perf_counter()
        if trace_enabled():
            trace_event(
                "llm_request",
                messages=truncate_messages(messages),
                model=model,
                max_tokens=kwargs.get("max_tokens"),
                reasoning_effort=kwargs.get("reasoning_effort"),
                provider_id=kwargs.get("provider_id"),
                role=role,
                task_id=task_id,
                request_id=request_id,
            )
        try:
            result = await fn(*args, **kwargs)
        except Exception as e:
            if trace_enabled():
                trace_event(
                    "llm_error",
                    error=_trunc(e, 200),
                    model=model,
                    role=role,
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                    task_id=task_id,
                    request_id=request_id,
                )

            from backend.metrics import record_llm_latency
            record_llm_latency((time.perf_counter() - t0) * 1000)
            raise
        if trace_enabled():
            payload = dict(model=model, role=role,
                           elapsed_ms=(time.perf_counter() - t0) * 1000,
                           request_id=request_id)
            if isinstance(result, str):
                payload["content"] = _trunc(result, 200)
            elif isinstance(result, tuple) and len(result) >= 4:
                payload["content"] = _trunc(result[0], 200)
                payload["reasoning"] = _trunc(result[1], 100)
                payload["tool_calls"] = result[2] or []
                payload["usage"] = result[3]
            else:
                payload["content"] = _trunc(result, 200)
            trace_event("llm_response", task_id=task_id, **payload)
        
        from backend.metrics import record_llm_latency
        record_llm_latency((time.perf_counter() - t0) * 1000)
        return result

    @functools.wraps(fn)
    async def agen_wrapper(*args, **kwargs):
        task_id = kwargs.pop("trace_task_id", None)
        role = kwargs.pop("trace_role", None)
        request_id = f"r{next(_llm_request_seq)}"
        if args and isinstance(args[0], (list, tuple)):
            messages = args[0]
            model = args[1] if len(args) > 1 else kwargs.get("model")
        else:
            messages = args[1] if len(args) > 1 else kwargs.get("messages")
            model = args[3] if len(args) > 3 else kwargs.get("model")
        t0 = time.perf_counter()
        acc: dict[str, Any] = {"content": [], "reasoning": [], "tool_calls": [], "usage": {}}
        if trace_enabled():
            trace_event(
                "llm_request",
                messages=truncate_messages(messages),
                model=model,
                max_tokens=kwargs.get("max_tokens"),
                role=role,
                task_id=task_id,
                request_id=request_id,
            )
        completed = False
        err_text: str | None = None
        try:
            async for item in fn(*args, **kwargs):
                if isinstance(item, tuple) and len(item) >= 2 and item[0] in acc:
                    if item[0] in ("content", "reasoning"):
                        acc[item[0]].append(item[1])   
                    elif item[0] == "text":
                        acc["content"] = [item[1]]     
                    else:
                        acc[item[0]] = item[1]         
                yield item
            completed = True
        except Exception as e:
            
            
            
            err_text = _trunc(e, 200)
            raise
        finally:
            
            
            
            
            
            elapsed_ms = (time.perf_counter() - t0) * 1000
            
            from backend.metrics import record_llm_latency
            record_llm_latency(elapsed_ms)
            # 阶段 9 修复：原为 `if not trace_enabled(): return` —— finally 中的
            # return 会吞掉在途异常（LLM 流式 4xx/网络错误被静默替换为正常空流
            # 结束，子会话侧表现为「执行失败（无详细原因）」）。改为在各分支
            # 正向判断 trace 开关，异常照常向消费方传播。
            if trace_enabled() and err_text is not None:
                trace_event(
                    "llm_error",
                    error=err_text,
                    model=model,
                    role=role,
                    elapsed_ms=elapsed_ms,
                    task_id=task_id,
                    request_id=request_id,
                )
            elif trace_enabled() and completed:
                trace_event(
                    "llm_response",
                    content=_trunc("".join(acc["content"] or []), 200),
                    reasoning=_trunc("".join(acc["reasoning"] or []), 100),
                    tool_calls=acc.get("tool_calls") or [],
                    usage=acc.get("usage") or {},
                    model=model,
                    role=role,
                    elapsed_ms=elapsed_ms,
                    task_id=task_id,
                    request_id=request_id,
                )
            elif trace_enabled():
                trace_event(
                    "llm_truncated",
                    reason="consumer_stopped",
                    partial_content=_trunc("".join(acc["content"] or []), 200),
                    model=model,
                    role=role,
                    elapsed_ms=elapsed_ms,
                    task_id=task_id,
                    request_id=request_id,
                )

    return agen_wrapper if inspect.isasyncgenfunction(fn) else wrapper
