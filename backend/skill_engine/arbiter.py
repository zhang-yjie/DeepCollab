"""skill_engine/arbiter.py — 顶层控制权仲裁（§5：显式激活，未激活走 Solo）。"""

from __future__ import annotations

import time
import uuid
from typing import Optional

from backend.skill_engine.definition import SkillDefinition
from backend.skill_engine.engine import SkillInstance
from backend.skill_engine.errors import SkillAlreadyActiveError
from backend.skill_engine.repository import SkillRepository


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


class SkillArbiter:
    """按会话仲裁技能激活：无激活实例 → 保持 Solo；激活冲突显式报错，不隐式中止。"""

    def __init__(self, repository: SkillRepository) -> None:
        self.repo = repository

    def active_instance(self, conversation_id: str) -> Optional[SkillInstance]:
        return self.repo.get_active_by_conv(conversation_id)

    def route(self, conversation_id: str) -> str:
        """路由判定："solo"（无技能控制）| "skill"（存在活跃/挂起实例）。"""
        return "skill" if self.active_instance(conversation_id) is not None else "solo"

    def activate(self, conversation_id: str, definition: SkillDefinition,
                 slots: Optional[dict] = None) -> SkillInstance:
        """创建并激活实例（initial 状态）；存在活跃实例时抛冲突错误。"""
        active = self.active_instance(conversation_id)
        if active is not None:
            raise SkillAlreadyActiveError(active.instance_id, active.skill_id, active.state)
        now = _now()
        instance = SkillInstance(
            instance_id=uuid.uuid4().hex,
            conversation_id=conversation_id,
            skill_id=definition.skill_id,
            definition_version=definition.definition_version,
            state=definition.initial,
            slots=dict(slots or {}),
            revision=1,
            status="active",
            created_at=now,
            updated_at=now,
        )
        self.repo.insert_instance(instance, event={
            "event_id": uuid.uuid4().hex,
            "instance_id": instance.instance_id,
            "conversation_id": conversation_id,
            "from_state": "",
            "to_state": definition.initial,
            "guard_result": "activated",
            "payload_summary": f"skill_start {definition.skill_id}",
            "ts": now,
        })
        return instance

    def release(self, conversation_id: str, reason: str = "") -> bool:
        """释放控制权：未终态实例置 suspended（可恢复），已终态保持。"""
        active = self.active_instance(conversation_id)
        if active is None:
            return False
        now = _now()
        if active.status == "transition_pending":
            # §16.1 空闲安全点：两阶段确认未决时不得打断（不释放，不回退）
            return False
        if active.status in ("done", "aborted"):
            return False
        active.status = "suspended"
        active.updated_at = now
        self.repo.save_instance(active, expected_revision=active.revision, event={
            "event_id": uuid.uuid4().hex,
            "instance_id": active.instance_id,
            "conversation_id": conversation_id,
            "from_state": active.state,
            "to_state": active.state,
            "guard_result": "released",
            "payload_summary": reason,
            "ts": now,
        })
        return True
