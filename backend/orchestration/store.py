"""orchestration/store.py — pipeline_state 表 CRUD（§9.1），复用 MemoryManager.conn。

与 deep-agent 版差异：表结构按设计说明书 §9.1 精简（mode/gate/need_split/plan_list
等替换旧 20+ 列），保留「增量补列迁移」机制供后续迭代（stage_*/review_* 已预置）。
"""

import asyncio
import json
import sqlite3
import threading
import time
from typing import Optional

from backend.orchestration.state import PipelineState


_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS pipeline_state (
    conv_id        TEXT PRIMARY KEY,
    mode           TEXT,
    gate           TEXT,
    confirm_kind   TEXT NOT NULL DEFAULT 'plan',
    need_split     INTEGER NOT NULL DEFAULT 0,
    plan_list      TEXT NOT NULL DEFAULT '[]',
    requirement    TEXT NOT NULL DEFAULT '',
    test_list      TEXT NOT NULL DEFAULT '[]',
    test_results   TEXT NOT NULL DEFAULT '[]',
    test_loop_count INTEGER NOT NULL DEFAULT 0,
    requirement_confirm TEXT,
    plan_review_verdicts TEXT NOT NULL DEFAULT '[]',
    deliver_review_verdict TEXT,
    review_counter TEXT NOT NULL DEFAULT '{}',
    supplement_reviews TEXT NOT NULL DEFAULT '{}',
    deliverables   TEXT NOT NULL DEFAULT '[]',
    active_role    TEXT NOT NULL DEFAULT 'main',
    role_locked    INTEGER NOT NULL DEFAULT 0,
    collaborators  TEXT NOT NULL DEFAULT '["main"]',
    cost_by_role   TEXT NOT NULL DEFAULT '{}',
    cost_total     REAL NOT NULL DEFAULT 0.0,
    cost_budget    REAL,
    tokens_by_role TEXT NOT NULL DEFAULT '{}',
    cost_budget_source TEXT,
    budget_overridden INTEGER NOT NULL DEFAULT 0,
    budget_notice_sent INTEGER NOT NULL DEFAULT 0,
    cache_hit_total INTEGER NOT NULL DEFAULT 0,
    cache_miss_total INTEGER NOT NULL DEFAULT 0,
    anchor_stats   TEXT NOT NULL DEFAULT '{}',
    idempotency_map TEXT NOT NULL DEFAULT '{}',
    started_at     INTEGER NOT NULL DEFAULT 0,
    stop_requested INTEGER NOT NULL DEFAULT 0,
    stop_reason    TEXT,
    abort_reason   TEXT,
    last_handoff   TEXT NOT NULL DEFAULT '',
    turn_done      INTEGER NOT NULL DEFAULT 0,
    requirement_confirmed INTEGER NOT NULL DEFAULT 0,
    intent_deliverable TEXT NOT NULL DEFAULT 'answer',
    intent_complexity TEXT NOT NULL DEFAULT 'hard',
    intent_risk     TEXT NOT NULL DEFAULT 'low',
    intent_scale    TEXT NOT NULL DEFAULT 'small',
    intent_confidence REAL NOT NULL DEFAULT 0.5,
    intent_source   TEXT NOT NULL DEFAULT 'rule',
    intent_locked   TEXT,
    intent_history  TEXT NOT NULL DEFAULT '[]',
    intent_scene    TEXT NOT NULL DEFAULT '',
    shape_id        TEXT NOT NULL DEFAULT '',
    orchestration_intent TEXT,
    flow_key        TEXT NOT NULL DEFAULT '',
    stage_index     INTEGER NOT NULL DEFAULT 0,
    updated_at     INTEGER NOT NULL DEFAULT 0
);
"""

_INSERT_SQL = """
INSERT OR REPLACE INTO pipeline_state (
    conv_id, mode, gate, confirm_kind, need_split, plan_list, requirement,
    test_list, test_results, test_loop_count, requirement_confirm,
    plan_review_verdicts, deliver_review_verdict, review_counter, deliverables,
    active_role, role_locked, collaborators, cost_by_role, cost_total, cost_budget,
    tokens_by_role, cost_budget_source, budget_overridden, budget_notice_sent,
    cache_hit_total, cache_miss_total,
    anchor_stats, idempotency_map, started_at, stop_requested, stop_reason,
    abort_reason, last_handoff, turn_done, requirement_confirmed, updated_at
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?);
"""


class PipelineStore:
    """PipelineState 持久化层，挂 MemoryManager.conn 同一 SQLite。"""

    def __init__(self, conn: sqlite3.Connection, conn_lock=None):
        self.conn = conn
        self._lock = conn_lock if conn_lock is not None else threading.RLock()
        
        
        
        
        
        self._conv_locks: dict[str, asyncio.Lock] = {}
        self._ensure_table()

    def get_conv_lock(self, conv_id: str) -> asyncio.Lock:
        """取该会话的 per-conv 锁（不存在则创建）。

        锁字典访问无 await 点，asyncio 单线程协作式调度下原子；
        锁以 conv_id 为键、与 ws 连接无关（同一 conv 多连接共享同一锁）。
        """
        lock = self._conv_locks.get(conv_id)
        if lock is None:
            lock = asyncio.Lock()
            self._conv_locks[conv_id] = lock
        return lock

    def _ensure_table(self):
        self.conn.execute(_CREATE_TABLE_SQL)
        self._migrate_columns()
        self.conn.commit()

    def _migrate_columns(self):
        """后续迭代新增列时在此增量补列（CREATE TABLE IF NOT EXISTS 对旧表不生效）。"""
        self.conn.row_factory = sqlite3.Row
        existing = {r["name"] for r in self.conn.execute("PRAGMA table_info(pipeline_state)")}
        _ADD = {
            "gate": "TEXT",
            "confirm_kind": "TEXT NOT NULL DEFAULT 'plan'",
            "need_split": "INTEGER NOT NULL DEFAULT 0",
            "requirement": "TEXT NOT NULL DEFAULT ''",
            "test_list": "TEXT NOT NULL DEFAULT '[]'",
            "test_results": "TEXT NOT NULL DEFAULT '[]'",
            "test_loop_count": "INTEGER NOT NULL DEFAULT 0",
            "requirement_confirm": "TEXT",
            "plan_review_verdicts": "TEXT NOT NULL DEFAULT '[]'",
            "deliver_review_verdict": "TEXT",
            "review_counter": "TEXT NOT NULL DEFAULT '{}'",
            "supplement_reviews": "TEXT NOT NULL DEFAULT '{}'",
            "deliverables": "TEXT NOT NULL DEFAULT '[]'",
            "active_role": "TEXT NOT NULL DEFAULT 'main'",
            "role_locked": "INTEGER NOT NULL DEFAULT 0",
            "collaborators": "TEXT NOT NULL DEFAULT '[\"main\"]'",
            "cost_by_role": "TEXT NOT NULL DEFAULT '{}'",
            "tokens_by_role": "TEXT NOT NULL DEFAULT '{}'",
            "cost_budget_source": "TEXT",
            "budget_overridden": "INTEGER NOT NULL DEFAULT 0",
            "budget_notice_sent": "INTEGER NOT NULL DEFAULT 0",
            "cache_hit_total": "INTEGER NOT NULL DEFAULT 0",
            "cache_miss_total": "INTEGER NOT NULL DEFAULT 0",
            "anchor_stats": "TEXT NOT NULL DEFAULT '{}'",
            "idempotency_map": "TEXT NOT NULL DEFAULT '{}'",
            "abort_reason": "TEXT",
            "last_handoff": "TEXT NOT NULL DEFAULT ''",
            "turn_done": "INTEGER NOT NULL DEFAULT 0",  
            "requirement_confirmed": "INTEGER NOT NULL DEFAULT 0",  
            "intent_deliverable": "TEXT NOT NULL DEFAULT 'answer'",   
            "intent_complexity": "TEXT NOT NULL DEFAULT 'hard'",
            "intent_risk": "TEXT NOT NULL DEFAULT 'low'",
            "intent_scale": "TEXT NOT NULL DEFAULT 'small'",
            "intent_confidence": "REAL NOT NULL DEFAULT 0.5",
            "intent_source": "TEXT NOT NULL DEFAULT 'rule'",
            "intent_locked": "TEXT",
            "intent_history": "TEXT NOT NULL DEFAULT '[]'",
            "intent_scene": "TEXT NOT NULL DEFAULT ''",
            "shape_id": "TEXT NOT NULL DEFAULT ''",
            "orchestration_intent": "TEXT",
            "flow_key": "TEXT NOT NULL DEFAULT ''",
            "stage_index": "INTEGER NOT NULL DEFAULT 0",
        }
        for col, ddl in _ADD.items():
            if col not in existing:
                self.conn.execute(f"ALTER TABLE pipeline_state ADD COLUMN {col} {ddl}")

    

    def save(self, state: PipelineState) -> None:
        """保存 PipelineState（INSERT OR REPLACE）。每次状态变化后调用。"""
        row = state.to_row()
        now = int(time.time())
        with self._lock:
            self.conn.execute(_INSERT_SQL, row + (now,))
            self.conn.commit()

    def load(self, conv_id: str) -> Optional[PipelineState]:
        """加载指定会话的 PipelineState，不存在返回 None。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM pipeline_state WHERE conv_id = ?", (conv_id,)
            ).fetchone()
        if row is None:
            return None
        return PipelineState.from_row(row)

    def drop_conv_lock(self, conv_id: str) -> None:
        """清理该会话的 per-conv 锁（会话删除时调用，防长期运行锁泄漏）。

        与 delete() 共用；真实删除入口 MemoryManager.delete_conversation 经
        on_conversation_deleted 钩子（main.py startup 注册）调用本方法。
        """
        self._conv_locks.pop(conv_id, None)

    def delete(self, conv_id: str) -> None:
        """删除指定会话的 pipeline_state（同步清理 per-conv 锁，防锁泄漏）。"""
        with self._lock:
            self.conn.execute("DELETE FROM pipeline_state WHERE conv_id = ?", (conv_id,))
            self.conn.commit()
        self.drop_conv_lock(conv_id)

    def exists(self, conv_id: str) -> bool:
        """检查是否存在该会话的 pipeline_state。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM pipeline_state WHERE conv_id = ?", (conv_id,)
            ).fetchone()
        return row is not None

    def update_field(self, conv_id: str, field: str, value) -> None:
        """原子更新单个字段（用于 stop_requested / stop_reason / cost_budget 等外部写入）。

        field 会拼进 SQL 列名，白名单防止调用方传错列名时静默构造非法 SQL。
        M-opt B4：cost_budget 入白名单——set_budget 走原子 UPDATE，
        不受 chat 主循环 INSERT OR REPLACE(save) 覆盖（同源竞态处置方案 a）。
        """
        if field not in {"stop_requested", "stop_reason", "cost_budget"}:
            raise ValueError(f"field 不在白名单: {field!r}")
        if field == "stop_requested":
            value = 1 if value else 0
        with self._lock:
            self.conn.execute(
                f"UPDATE pipeline_state SET {field} = ?, updated_at = ? WHERE conv_id = ?",
                (value, int(time.time()), conv_id),
            )
            self.conn.commit()
