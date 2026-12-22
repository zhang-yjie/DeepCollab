"""skill_engine/consultation.py — 通用咨询子流程记录模型（v1 §7）。

咨询是顶层 Skill 内部的子流程：caller_active → consultation_pending →
consultation_answered → caller_resumed。不创建新顶层 Skill，不调用 release()，
不切换 Solo。状态流转与幂等由 Runtime/Repository 机械执行。
"""

from __future__ import annotations

import time
import calendar
from dataclasses import dataclass
from typing import Any, Optional


CONSULTATION_STATUSES = frozenset(
    {"pending", "answered", "failed", "timeout", "cancelled"})


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


@dataclass
class ConsultationRecord:
    consultation_id: str
    instance_id: str
    conversation_id: str
    skill_id: str
    caller_state: str = ""
    caller_role: str = ""
    answer_role: str = ""
    question: str = ""
    answer: str = ""
    status: str = "pending"
    revision: int = 1
    timeout_seconds: int = 0
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "consultation_id": self.consultation_id,
            "instance_id": self.instance_id,
            "conversation_id": self.conversation_id,
            "skill_id": self.skill_id,
            "caller_state": self.caller_state,
            "caller_role": self.caller_role,
            "answer_role": self.answer_role,
            "question": self.question,
            "answer": self.answer,
            "status": self.status,
            "revision": self.revision,
            "timeout_seconds": self.timeout_seconds,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> "ConsultationRecord":
        return cls(
            consultation_id=str(row["consultation_id"]),
            instance_id=str(row["instance_id"]),
            conversation_id=str(row["conversation_id"]),
            skill_id=str(row["skill_id"]),
            caller_state=str(row["caller_state"] or ""),
            caller_role=str(row["caller_role"] or ""),
            answer_role=str(row["answer_role"] or ""),
            question=str(row["question"] or ""),
            answer=str(row["answer"] or ""),
            status=str(row["status"] or "pending"),
            revision=int(row["revision"] or 1),
            timeout_seconds=int(row["timeout_seconds"] or 0),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )

    def is_expired(self, now_ts: Optional[float] = None) -> bool:
        """pending 且超出 timeout_seconds 判定超时（timeout_seconds=0 永不超时）。"""
        if self.status != "pending" or self.timeout_seconds <= 0:
            return False
        try:
            created = calendar.timegm(time.strptime(self.created_at, "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, TypeError):
            return False
        now = time.time() if now_ts is None else now_ts
        return now >= created + self.timeout_seconds
