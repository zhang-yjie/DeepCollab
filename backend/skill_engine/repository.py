"""skill_engine/repository.py — skill_instances + skill_events + skill_consultations
持久化（§4.3 + v1 §7/§8，SQLite；单事务写路径）。"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Optional

from backend.skill_engine.engine import SkillInstance
from backend.skill_engine.consultation import ConsultationRecord
from backend.skill_engine.errors import DuplicateEventError, InstanceNotFoundError, RevisionConflictError


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_instances (
            instance_id      TEXT PRIMARY KEY,
            conversation_id  TEXT NOT NULL,
            skill_id         TEXT NOT NULL,
            definition_version TEXT NOT NULL,
            state            TEXT NOT NULL,
            slots            TEXT NOT NULL DEFAULT '{}',
            revision         INTEGER NOT NULL DEFAULT 1,
            last_event_id    TEXT NOT NULL DEFAULT '',
            status           TEXT NOT NULL,
            turns            INTEGER NOT NULL DEFAULT 0,
            pending_transition TEXT,
            created_at       TEXT NOT NULL DEFAULT '',
            updated_at       TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_events (
            event_id      TEXT PRIMARY KEY,
            instance_id   TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            from_state    TEXT NOT NULL,
            to_state      TEXT NOT NULL,
            guard_result  TEXT NOT NULL,
            payload_summary TEXT NOT NULL DEFAULT '',
            ts            TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_skill_instances_conv ON skill_instances(conversation_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_skill_events_instance ON skill_events(instance_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_consultations (
            consultation_id  TEXT PRIMARY KEY,
            instance_id      TEXT NOT NULL,
            conversation_id  TEXT NOT NULL,
            skill_id         TEXT NOT NULL,
            caller_state     TEXT NOT NULL DEFAULT '',
            caller_role      TEXT NOT NULL DEFAULT '',
            answer_role      TEXT NOT NULL DEFAULT '',
            question         TEXT NOT NULL DEFAULT '',
            answer           TEXT NOT NULL DEFAULT '',
            status           TEXT NOT NULL DEFAULT 'pending',
            revision         INTEGER NOT NULL DEFAULT 1,
            timeout_seconds  INTEGER NOT NULL DEFAULT 0,
            created_at       TEXT NOT NULL DEFAULT '',
            updated_at       TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_skill_consultations_instance "
        "ON skill_consultations(instance_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_skill_consultations_conv_status "
        "ON skill_consultations(conversation_id, status)"
    )


class SkillRepository:
    """技能实例与事件持久化层；写路径单事务（revision 校验 + 实例更新 + 事件追加）。"""

    def __init__(self, conn: sqlite3.Connection, conn_lock=None) -> None:
        self.conn = conn
        if not hasattr(conn, "row_factory") or conn.row_factory is None:
            conn.row_factory = sqlite3.Row
        self._lock = conn_lock if conn_lock is not None else threading.RLock()

    def ensure_schema(self) -> None:
        with self._lock:
            ensure_schema(self.conn)
            self.conn.commit()

    @contextmanager
    def transaction(self) -> Any:
        with self._lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def has_event(self, event_id: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM skill_events WHERE event_id=?", (event_id,)).fetchone()
            return row is not None

    def get_event(self, event_id: str) -> Optional[dict]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_events WHERE event_id=?", (event_id,)).fetchone()
            return dict(row) if row else None

    def get_instance(self, instance_id: str) -> Optional[SkillInstance]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_instances WHERE instance_id=?", (instance_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_instance(row)

    def get_active_by_conv(self, conversation_id: str) -> Optional[SkillInstance]:
        """会话当前活跃/待确认实例（仲裁用；挂起与终态不计，释放后回 solo）。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_instances WHERE conversation_id=? "
                "AND status IN ('active', 'transition_pending') "
                "ORDER BY updated_at DESC LIMIT 1",
                (conversation_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_instance(row)

    def get_latest_by_conv(self, conversation_id: str) -> Optional[SkillInstance]:
        """会话最近一个实例（不限状态；区分「终态 done 可重激活」与「用户释放」）。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_instances WHERE conversation_id=? "
                "ORDER BY updated_at DESC LIMIT 1",
                (conversation_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_instance(row)

    def count_active_by_skill(self, skill_id: str) -> int:
        """统计技能活跃/待确认实例数（禁用与删除守卫用；挂起与终态不计）。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS c FROM skill_instances WHERE skill_id=? "
                "AND status IN ('active', 'transition_pending')",
                (skill_id,)).fetchone()
            return int(row["c"]) if row else 0

    def list_active_by_skill(self, skill_id: str) -> list[SkillInstance]:
        """列出技能全部活跃/待确认实例（跨会话；与 count_active_by_skill 同口径）。

        修改/删除被拒时回传给模型，使其能对其他会话的阻塞实例执行中止。
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM skill_instances WHERE skill_id=? "
                "AND status IN ('active', 'transition_pending') "
                "ORDER BY updated_at DESC",
                (skill_id,)).fetchall()
            return [self._row_to_instance(r) for r in rows]

    def list_events(self, instance_id: str, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM skill_events WHERE instance_id=? ORDER BY ts LIMIT ?",
                (instance_id, limit)).fetchall()
            return [dict(r) for r in rows]

    def insert_event(self, event: dict) -> None:
        """独立事件写入（审计/拒绝记录；event_id 幂等键，重复抛 DuplicateEventError）。"""
        with self.transaction() as conn:
            self._insert_event_locked(conn, event)

    # ------------------------------------------------------------ consultations

    def insert_consultation(self, record: ConsultationRecord) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO skill_consultations (
                    consultation_id, instance_id, conversation_id, skill_id,
                    caller_state, caller_role, answer_role, question, answer,
                    status, revision, timeout_seconds, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.consultation_id, record.instance_id,
                    record.conversation_id, record.skill_id,
                    record.caller_state, record.caller_role, record.answer_role,
                    record.question, record.answer, record.status,
                    record.revision, record.timeout_seconds,
                    record.created_at, record.updated_at,
                ))

    def get_consultation(self, consultation_id: str) -> Optional[ConsultationRecord]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_consultations WHERE consultation_id=?",
                (consultation_id,)).fetchone()
            return ConsultationRecord.from_row(row) if row else None

    def get_pending_by_instance(self, instance_id: str) -> Optional[ConsultationRecord]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM skill_consultations WHERE instance_id=? "
                "AND status='pending' ORDER BY created_at DESC LIMIT 1",
                (instance_id,)).fetchone()
            return ConsultationRecord.from_row(row) if row else None

    def list_pending(self, conversation_id: str = "") -> list[ConsultationRecord]:
        with self._lock:
            if conversation_id:
                rows = self.conn.execute(
                    "SELECT * FROM skill_consultations WHERE status='pending' "
                    "AND conversation_id=? ORDER BY created_at",
                    (conversation_id,)).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM skill_consultations WHERE status='pending' "
                    "ORDER BY created_at").fetchall()
            return [ConsultationRecord.from_row(r) for r in rows]

    def save_consultation(self, record: ConsultationRecord,
                          expected_revision: Optional[int] = None) -> None:
        """咨询记录更新（乐观锁）：status/answer/revision/updated_at。"""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT revision FROM skill_consultations WHERE consultation_id=?",
                (record.consultation_id,)).fetchone()
            if row is None:
                raise InstanceNotFoundError(f"咨询 {record.consultation_id} 不存在")
            if expected_revision is not None and row["revision"] != expected_revision:
                raise RevisionConflictError(
                    f"期望 revision={expected_revision}，实际 {row['revision']}")
            conn.execute(
                """
                UPDATE skill_consultations SET
                    status=?, answer=?, revision=?, updated_at=?
                WHERE consultation_id=?
                """,
                (
                    record.status, record.answer, record.revision,
                    record.updated_at, record.consultation_id,
                ))

    def save_instance(self, instance: SkillInstance,
                      expected_revision: Optional[int] = None,
                      event: Optional[dict] = None) -> None:
        """单事务写入：revision 校验 + upsert 实例 + 追加事件。"""
        with self.transaction() as conn:
            cur = conn.execute(
                "SELECT revision FROM skill_instances WHERE instance_id=?",
                (instance.instance_id,))
            row = cur.fetchone()
            if row is None:
                raise InstanceNotFoundError(f"实例 {instance.instance_id} 不存在")
            if expected_revision is not None and row["revision"] != expected_revision:
                raise RevisionConflictError(
                    f"期望 revision={expected_revision}，实际 {row['revision']}")
            conn.execute(
                """
                UPDATE skill_instances SET
                    state=?, slots=?, revision=?, last_event_id=?, status=?,
                    turns=?, pending_transition=?, updated_at=?
                WHERE instance_id=?
                """,
                (
                    instance.state,
                    json.dumps(instance.slots, ensure_ascii=False),
                    instance.revision,
                    instance.last_event_id,
                    instance.status,
                    instance.turns,
                    json.dumps(instance.pending_transition, ensure_ascii=False)
                    if instance.pending_transition is not None else None,
                    instance.updated_at,
                    instance.instance_id,
                ))
            if event is not None:
                self._insert_event_locked(conn, event)

    def insert_instance(self, instance: SkillInstance, event: Optional[dict] = None) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO skill_instances (
                    instance_id, conversation_id, skill_id, definition_version,
                    state, slots, revision, last_event_id, status, turns,
                    pending_transition, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    instance.instance_id,
                    instance.conversation_id,
                    instance.skill_id,
                    instance.definition_version,
                    instance.state,
                    json.dumps(instance.slots, ensure_ascii=False),
                    instance.revision,
                    instance.last_event_id,
                    instance.status,
                    instance.turns,
                    json.dumps(instance.pending_transition, ensure_ascii=False)
                    if instance.pending_transition is not None else None,
                    instance.created_at,
                    instance.updated_at,
                ))
            if event is not None:
                self._insert_event_locked(conn, event)

    def _insert_event_locked(self, conn: sqlite3.Connection, event: dict) -> None:
        try:
            conn.execute(
                """
                INSERT INTO skill_events (
                    event_id, instance_id, conversation_id, from_state,
                    to_state, guard_result, payload_summary, ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event.get("instance_id", ""),
                    event.get("conversation_id", ""),
                    event.get("from_state", ""),
                    event.get("to_state", ""),
                    event.get("guard_result", ""),
                    json.dumps(event.get("payload_summary") or "", ensure_ascii=False)
                    if not isinstance(event.get("payload_summary"), str)
                    else event.get("payload_summary", ""),
                    event.get("ts", ""),
                ))
        except sqlite3.IntegrityError as e:
            raise DuplicateEventError(f"event_id 重复: {event.get('event_id')}") from e

    def delete_by_conv(self, conversation_id: str) -> int:
        """级联删除会话全部技能实例与事件；返回删除的事件数。"""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT instance_id FROM skill_instances WHERE conversation_id=?",
                (conversation_id,)).fetchall()
            ids = [r["instance_id"] for r in rows]
            if not ids:
                return 0
            marks = ",".join("?" * len(ids))
            ev_count = conn.execute(
                f"SELECT COUNT(*) AS c FROM skill_events WHERE instance_id IN ({marks})",
                ids).fetchone()["c"]
            conn.execute(
                f"DELETE FROM skill_events WHERE instance_id IN ({marks})", ids)
            conn.execute(
                f"DELETE FROM skill_instances WHERE conversation_id=?", (conversation_id,))
            return int(ev_count)

    @staticmethod
    def _row_to_instance(row: sqlite3.Row) -> SkillInstance:
        return SkillInstance(
            instance_id=str(row["instance_id"]),
            conversation_id=str(row["conversation_id"]),
            skill_id=str(row["skill_id"]),
            definition_version=str(row["definition_version"]),
            state=str(row["state"]),
            slots=json.loads(row["slots"] or "{}"),
            revision=int(row["revision"]),
            last_event_id=str(row["last_event_id"] or ""),
            status=str(row["status"]),
            turns=int(row["turns"]),
            pending_transition=json.loads(row["pending_transition"])
            if row["pending_transition"] else None,
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )
