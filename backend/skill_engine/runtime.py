"""skill_engine/runtime.py — SkillRuntime：注册/引擎/存储/仲裁/发布的统一入口。

v1 §7 咨询子流程：create/answer/cancel/expire。咨询是顶层 Skill 内部子流程，
不创建新顶层 Skill，不调用 release()，不切换 Solo；回答幂等（同一 consultation_id
只写一份）；caller 终态时回答仅记录不恢复（instance_terminal）。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Optional

from backend.skill_engine.arbiter import SkillArbiter
from backend.skill_engine.consultation import ConsultationRecord
from backend.skill_engine.definition import SkillDefinition
from backend.skill_engine.engine import SkillInstance, check_transition
from backend.skill_engine.errors import (
    InstanceNotFoundError,
    NotStateMachineError,
    RevisionConflictError,
    SkillDisabledError,
    SkillNotFoundError,
)
from backend.skill_engine.roles import resolve_stage
from backend.skill_engine.registry import SkillRegistry
from backend.skill_engine.repository import SkillRepository


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


class SkillRuntime:
    """通用技能运行时：start / transition / confirm / abort / status。

    纯状态推进在 SkillEngine（本模块无协作业务分支）；持久化与事件
    由 SkillRepository 单事务完成；每次状态变化经 publisher 发
    skill_state_emitted 事件。
    """

    def __init__(self, registry: SkillRegistry, repository: SkillRepository,
                 arbiter: SkillArbiter, publisher: Optional[Callable[[dict], None]] = None,
                 manage_lock: Optional[Any] = None,
                 is_disabled: Optional[Callable[[str], bool]] = None) -> None:
        self.registry = registry
        self.repository = repository
        self.arbiter = arbiter
        self.publisher = publisher
        self.manage_lock = manage_lock
        self._is_disabled = is_disabled

    # ---------------------------------------------------------------- start

    def start(self, conversation_id: str, skill_id: str,
              slots: Optional[dict] = None) -> SkillInstance:
        """激活技能：禁用拦截 → 管理锁内检查+激活（与删除/状态变更互斥）。"""
        if self._is_disabled is not None and self._is_disabled(skill_id):
            raise SkillDisabledError(
                f"技能 {skill_id} 已被禁用（设置-技能页签可重新启用）")
        if self.manage_lock is not None:
            with self.manage_lock:
                return self._start_locked(conversation_id, skill_id, slots)
        return self._start_locked(conversation_id, skill_id, slots)

    def _start_locked(self, conversation_id: str, skill_id: str,
                      slots: Optional[dict] = None) -> SkillInstance:
        definition = self.registry.get(skill_id)
        if definition is None:
            raise SkillNotFoundError(
                f"未知技能 {skill_id}，已注册: {sorted(d.skill_id for d in self.registry.list())}")
        if definition.kind != "state_machine" and not definition.turn_handler:
            raise NotStateMachineError(
                f"普通 Skill {skill_id}（无 turn_handler，仅 SKILL.md 方法注入）"
                f"不创建实例")
        instance = self.arbiter.activate(conversation_id, definition, slots or {})
        self._emit(instance, definition, "skill_activated", instance.state)
        return instance

    # ---------------------------------------------------------------- transition

    def transition(self, instance_id: str, event_id: str, to: str,
                   payload: Optional[dict] = None,
                   expected_revision: Optional[int] = None,
                   facts: Optional[dict] = None,
                   user_decision: Any = None,
                   turns: Optional[int] = None,
                   confirmation_approved: bool = False) -> dict:
        """处理一次转移请求（§六：幂等 → 乐观锁 → 合法边 → guard → risky 两阶段）。"""
        existing = self.repository.get_event(event_id)
        if existing is not None:
            return {"ok": True, "duplicated": True, "state": existing.get("to_state"),
                    "guard_result": existing.get("guard_result")}
        instance = self.repository.get_instance(instance_id)
        if instance is None:
            raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        if expected_revision is not None and instance.revision != expected_revision:
            self._audit(instance, f"{event_id}#revconflict", instance.state, instance.state,
                        f"reject: revision 冲突（期望 {expected_revision}，实际 {instance.revision}）",
                        payload)
            return {"ok": False, "error": "revision_conflict",
                    "current_revision": instance.revision, "state": instance.state}
        definition = self.registry.get(instance.skill_id)
        if definition is None:
            return {"ok": False, "error": "definition_missing",
                    "reason": f"实例定义 v{instance.definition_version} 缺失",
                    "state": instance.state}
        if definition.definition_version != instance.definition_version:
            return {"ok": False, "error": "definition_version_mismatch",
                    "reason": (f"实例绑定 v{instance.definition_version}，"
                               f"当前定义 v{definition.definition_version}（不热切换）"),
                    "state": instance.state}
        if instance.status == "transition_pending":
            if not confirmation_approved:
                pending = instance.pending_transition or {}
                return {"ok": False, "error": "confirmation_required",
                        "confirmation_required": True, "state": instance.state,
                        "to": pending.get("to"),
                        "pending_event_id": pending.get("event_id")}
        ctx = self._build_ctx(instance, payload or {}, facts, user_decision,
                              turns, confirmation_approved)
        ok, reason, tdef = check_transition(definition, instance, to, ctx)
        if not ok:
            state = instance.state
            self._audit(instance, f"{event_id}#reject", state, to, f"reject: {reason}", payload)
            err = "illegal_transition" if "非法边" in reason else "guard_failed"
            return {"ok": False, "error": err, "reason": reason, "state": state}
        if tdef.risky and not confirmation_approved:
            now = _now()
            candidate = SkillInstance(
                instance_id=instance.instance_id,
                conversation_id=instance.conversation_id,
                skill_id=instance.skill_id,
                definition_version=instance.definition_version,
                state=instance.state,
                slots=dict(instance.slots),
                revision=instance.revision + 1,
                last_event_id=event_id,
                status="transition_pending",
                turns=instance.turns,
                pending_transition={"to": to, "payload": payload or {},
                                    "facts": facts or {}, "user_decision": user_decision,
                                    "event_id": event_id},
                created_at=instance.created_at,
                updated_at=now,
            )
            self.repository.save_instance(candidate, expected_revision=instance.revision, event={
                "event_id": event_id, "instance_id": instance.instance_id,
                "conversation_id": instance.conversation_id,
                "from_state": instance.state, "to_state": to,
                "guard_result": "pending_confirmation", "payload_summary": self._summ(payload),
                "ts": now})
            self._emit(candidate, definition, "skill_confirmation_required", to)
            return {"ok": False, "confirmation_required": True, "state": instance.state,
                    "revision": candidate.revision, "to": to}
        return self._apply(instance, definition, event_id, to, payload, ctx)

    def confirm(self, instance_id: str, event_id: str, decision: str) -> dict:
        """两阶段确认回复（approved / rejected），仅对 transition_pending 生效。"""
        instance = self.repository.get_instance(instance_id)
        if instance is None:
            raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        if instance.status != "transition_pending" or instance.pending_transition is None:
            return {"ok": False, "error": "no_pending_confirmation", "state": instance.state}
        pending = instance.pending_transition
        definition = self.registry.get(instance.skill_id)
        if definition is None:
            return {"ok": False, "error": "definition_missing", "state": instance.state}
        if definition.definition_version != instance.definition_version:
            return {"ok": False, "error": "definition_version_mismatch",
                    "reason": (f"实例绑定 v{instance.definition_version}，"
                               f"当前定义 v{definition.definition_version}（不热切换）"),
                    "state": instance.state}
        if decision != "approved":
            now = _now()
            candidate = SkillInstance(
                instance_id=instance.instance_id,
                conversation_id=instance.conversation_id,
                skill_id=instance.skill_id,
                definition_version=instance.definition_version,
                state=instance.state,
                slots=dict(instance.slots),
                revision=instance.revision + 1,
                last_event_id=event_id,
                status="active",
                turns=instance.turns,
                created_at=instance.created_at,
                updated_at=now,
            )
            self.repository.save_instance(candidate, expected_revision=instance.revision, event={
                "event_id": event_id, "instance_id": instance.instance_id,
                "conversation_id": instance.conversation_id,
                "from_state": instance.state, "to_state": instance.state,
                "guard_result": "confirmation_rejected", "payload_summary": "rejected",
                "ts": now})
            self._emit(candidate, definition, "skill_confirmation_rejected", instance.state)
            return {"ok": True, "state": instance.state, "decision": "rejected"}
        ctx = self._build_ctx(instance, pending.get("payload") or {},
                              pending.get("facts") or {}, pending.get("user_decision"),
                              None, True)
        ok, reason, _ = check_transition(definition, instance, pending["to"], ctx)
        if not ok:
            return {"ok": False, "error": "guard_failed", "reason": reason,
                    "state": instance.state}
        return self._apply(instance, definition, event_id, pending["to"],
                           pending.get("payload"), ctx)

    def abort(self, instance_id: str, event_id: str, reason: str = "") -> dict:
        """中止技能实例（记录原因；终态实例拒绝）。"""
        instance = self.repository.get_instance(instance_id)
        if instance is None:
            raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        if instance.status in ("done", "aborted"):
            return {"ok": False, "error": "already_terminal", "state": instance.state}
        now = _now()
        candidate = SkillInstance(
            instance_id=instance.instance_id,
            conversation_id=instance.conversation_id,
            skill_id=instance.skill_id,
            definition_version=instance.definition_version,
            state=instance.state,
            slots=dict(instance.slots),
            revision=instance.revision + 1,
            last_event_id=event_id,
            status="aborted",
            turns=instance.turns,
            created_at=instance.created_at,
            updated_at=now,
        )
        self.repository.save_instance(candidate, expected_revision=instance.revision, event={
            "event_id": event_id, "instance_id": instance.instance_id,
            "conversation_id": instance.conversation_id,
            "from_state": instance.state, "to_state": instance.state,
            "guard_result": "aborted", "payload_summary": reason[:200], "ts": now})
        definition = self.registry.get(instance.skill_id)
        if definition is not None:
            self._emit(candidate, definition, "skill_aborted", instance.state)
        return {"ok": True, "state": instance.state, "status": "aborted"}

    # ------------------------------------------------------------ consultation (v1 §7)

    def create_consultation(self, instance_id: str, event_id: str, question: str,
                            answer_role: str = "", caller_role: str = "") -> dict:
        """创建咨询：声明/角色/待决冲突校验通过后持久化 pending 记录并审计。"""
        instance = self.repository.get_instance(instance_id)
        if instance is None:
            raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        if instance.status in ("done", "aborted"):
            return {"ok": False, "error": "instance_terminal", "state": instance.state}
        if instance.status == "transition_pending":
            return {"ok": False, "error": "confirmation_pending", "state": instance.state}
        definition = self.registry.get(instance.skill_id)
        if definition is None:
            return {"ok": False, "error": "definition_missing", "state": instance.state}
        if definition.definition_version != instance.definition_version:
            return {"ok": False, "error": "definition_version_mismatch",
                    "state": instance.state}
        cons = definition.consultation
        if cons is None or not cons.enabled:
            return {"ok": False, "error": "consultation_disabled", "state": instance.state}
        resolved = resolve_stage(definition, instance.state)
        caller = str(caller_role or "").strip() or resolved.role
        if definition.roles and caller not in definition.roles:
            return {"ok": False, "error": "caller_role_undeclared",
                    "caller_role": caller, "state": instance.state}
        if cons.allowed_roles and caller not in cons.allowed_roles:
            return {"ok": False, "error": "caller_not_allowed", "caller_role": caller}
        answer = str(answer_role or "").strip() or cons.answer_role
        if not answer:
            return {"ok": False, "error": "answer_role_missing", "state": instance.state}
        if cons.allowed_roles and answer not in cons.allowed_roles:
            return {"ok": False, "error": "answer_role_not_allowed", "answer_role": answer}
        q = str(question or "").strip()
        if not q or len(q) > 4000:
            return {"ok": False, "error": "question_invalid", "state": instance.state}
        existing = self.repository.get_consultation(str(event_id))
        if existing is not None:
            return {"ok": True, "duplicated": True, **existing.to_dict()}
        if self.repository.get_pending_by_instance(instance_id) is not None:
            return {"ok": False, "error": "consultation_pending_exists",
                    "state": instance.state}
        now = _now()
        record = ConsultationRecord(
            consultation_id=str(event_id),  # 幂等键：consultation_id = event_id
            instance_id=instance.instance_id,
            conversation_id=instance.conversation_id,
            skill_id=instance.skill_id,
            caller_state=instance.state,
            caller_role=caller,
            answer_role=answer,
            question=q,
            status="pending",
            revision=1,
            timeout_seconds=int(cons.timeout_seconds or 0),
            created_at=now,
            updated_at=now,
        )
        try:
            self.repository.insert_consultation(record)
        except Exception:
            existing = self.repository.get_consultation(record.consultation_id)
            if existing is not None:
                return {"ok": True, "duplicated": True, **existing.to_dict()}
            raise
        self._audit(instance, f"{event_id}#consultation", instance.state, instance.state,
                    f"consultation_created answer_role={answer}", {"question": q[:200]})
        return {"ok": True, **record.to_dict()}

    def answer_consultation(self, consultation_id: str, event_id: str, answer: str,
                            answer_role: str = "") -> dict:
        """回答咨询：幂等（重复回答返回同一份）；caller 终态只记录不恢复。"""
        record = self.repository.get_consultation(consultation_id)
        if record is None:
            return {"ok": False, "error": "consultation_not_found"}
        if record.status == "answered":
            return {"ok": True, "duplicated": True, **record.to_dict()}
        if record.status != "pending":
            return {"ok": False, "error": "consultation_closed", "status": record.status}
        role = str(answer_role or "").strip() or record.answer_role
        if role != record.answer_role:
            return {"ok": False, "error": "answer_role_mismatch",
                    "expected": record.answer_role, "actual": role}
        ans = str(answer or "").strip()
        if not ans or len(ans) > 8000:
            return {"ok": False, "error": "answer_invalid"}
        instance = self.repository.get_instance(record.instance_id)
        resumed = True
        resume_reason = ""
        if instance is None:
            resumed, resume_reason = False, "instance_missing"
        elif instance.status in ("done", "aborted"):
            resumed, resume_reason = False, "instance_terminal"
        now = _now()
        record.answer = ans
        record.status = "answered"
        record.revision += 1
        record.updated_at = now
        try:
            self.repository.save_consultation(record, expected_revision=record.revision - 1)
        except RevisionConflictError:
            return {"ok": False, "error": "revision_conflict",
                    "consultation_id": record.consultation_id}
        try:
            self.repository.insert_event({
                "event_id": f"{event_id}#consultation",
                "instance_id": record.instance_id,
                "conversation_id": record.conversation_id,
                "from_state": record.caller_state, "to_state": record.caller_state,
                "guard_result": f"consultation_answered resumed={resumed}",
                "payload_summary": ans[:200], "ts": now})
        except Exception:
            pass
        out = {"ok": True, "resumed": resumed, **record.to_dict()}
        if resume_reason:
            out["reason"] = resume_reason
        return out

    def cancel_consultation(self, consultation_id: str, event_id: str,
                            reason: str = "") -> dict:
        """取消咨询：仅取消咨询本身，不取消顶层 Skill（§7）。"""
        record = self.repository.get_consultation(consultation_id)
        if record is None:
            return {"ok": False, "error": "consultation_not_found"}
        if record.status != "pending":
            return {"ok": False, "error": "consultation_not_pending",
                    "status": record.status}
        record.status = "cancelled"
        record.revision += 1
        record.updated_at = _now()
        try:
            self.repository.save_consultation(record, expected_revision=record.revision - 1)
        except RevisionConflictError:
            return {"ok": False, "error": "revision_conflict",
                    "consultation_id": record.consultation_id}
        try:
            self.repository.insert_event({
                "event_id": f"{event_id}#consultation",
                "instance_id": record.instance_id,
                "conversation_id": record.conversation_id,
                "from_state": record.caller_state, "to_state": record.caller_state,
                "guard_result": "consultation_cancelled",
                "payload_summary": str(reason or "")[:200], "ts": record.updated_at})
        except Exception:
            pass
        return {"ok": True, **record.to_dict()}

    def expire_consultations(self, conversation_id: str = "",
                             now_ts: Optional[float] = None) -> list[dict]:
        """超时扫描（§7）：pending 且超时 → timeout 状态 + 审计；返回被超时的记录。"""
        expired: list[dict] = []
        for record in self.repository.list_pending(conversation_id):
            if not record.is_expired(now_ts):
                continue
            record.status = "timeout"
            record.revision += 1
            record.updated_at = _now()
            try:
                self.repository.save_consultation(record,
                                                  expected_revision=record.revision - 1)
            except RevisionConflictError:
                continue
            try:
                self.repository.insert_event({
                    "event_id": f"timeout-{record.consultation_id}",
                    "instance_id": record.instance_id,
                    "conversation_id": record.conversation_id,
                    "from_state": record.caller_state, "to_state": record.caller_state,
                    "guard_result": "consultation_timeout",
                    "payload_summary": "", "ts": record.updated_at})
            except Exception:
                pass
            expired.append(record.to_dict())
        return expired

    def status(self, conversation_id: str) -> dict:
        """只读快照：当前实例 + 定义 + 合法转移列表（前端/工具消费）。"""
        instance = self.arbiter.active_instance(conversation_id)
        if instance is None:
            return {"active": False, "conversation_id": conversation_id}
        definition = self.registry.get(instance.skill_id)
        allowed = []
        if definition is not None:
            sd = definition.states.get(instance.state)
            if sd is not None:
                allowed = [{"to": t.to} for t in sd.transitions]
        return {
            "active": True,
            "conversation_id": conversation_id,
            "skill": {"id": instance.skill_id, "name": definition.name if definition else ""},
            "instance_id": instance.instance_id,
            "state": instance.state,
            "status": instance.status,
            "slots": instance.slots,
            "revision": instance.revision,
            "turns": instance.turns,
            "transitions": allowed,
            "pending": instance.pending_transition,
        }

    # ---------------------------------------------------------------- slots

    def update_slots(self, instance_id: str, slots: dict) -> SkillInstance:
        """更新实例槽位（不动状态、不递增 revision；manage_lock 内 CAS 保存）。

        用途：协作技能激活后把新建 run_id 绑定进槽位（规划桥）。revision 不变，
        与转移乐观锁互不干扰；CAS 冲突（并发转移落库）时重读重试一次。
        """
        if self.manage_lock is not None:
            with self.manage_lock:
                return self._update_slots_locked(instance_id, slots)
        return self._update_slots_locked(instance_id, slots)

    def _update_slots_locked(self, instance_id: str, slots: dict) -> SkillInstance:
        inst = self.repository.get_instance(instance_id)
        if inst is None:
            raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        now = _now()
        for _attempt in range(2):
            candidate = SkillInstance(
                instance_id=inst.instance_id,
                conversation_id=inst.conversation_id,
                skill_id=inst.skill_id,
                definition_version=inst.definition_version,
                state=inst.state,
                slots=dict(slots),
                revision=inst.revision,
                last_event_id=inst.last_event_id,
                status=inst.status,
                turns=inst.turns,
                pending_transition=inst.pending_transition,
                created_at=inst.created_at,
                updated_at=now,
            )
            try:
                self.repository.save_instance(candidate, expected_revision=inst.revision,
                                              event={
                    "event_id": uuid.uuid4().hex,
                    "instance_id": inst.instance_id,
                    "conversation_id": inst.conversation_id,
                    "from_state": inst.state, "to_state": inst.state,
                    "guard_result": "slots_updated",
                    "payload_summary": self._summ({"slots": dict(slots)}), "ts": now})
                return candidate
            except RevisionConflictError:
                inst = self.repository.get_instance(instance_id)
                if inst is None:
                    raise InstanceNotFoundError(f"实例 {instance_id} 不存在")
        raise RevisionConflictError(f"实例 {instance_id} 槽位更新连续冲突")

    # ---------------------------------------------------------------- internals

    def _apply(self, instance: SkillInstance, definition: SkillDefinition, event_id: str,
               to: str, payload: Optional[dict], ctx: dict) -> dict:
        """已通过校验的转移落库（单事务：实例 + 事件）。"""
        now = _now()
        final = definition.states[to].final
        status = "aborted" if to == "aborted" else ("done" if final else "active")
        candidate = SkillInstance(
            instance_id=instance.instance_id,
            conversation_id=instance.conversation_id,
            skill_id=instance.skill_id,
            definition_version=instance.definition_version,
            state=to,
            slots=dict(instance.slots),
            revision=instance.revision + 1,
            last_event_id=event_id,
            status=status,
            turns=instance.turns + 1,
            created_at=instance.created_at,
            updated_at=now,
        )
        self.repository.save_instance(candidate, expected_revision=instance.revision, event={
            "event_id": event_id, "instance_id": instance.instance_id,
            "conversation_id": instance.conversation_id,
            "from_state": instance.state, "to_state": to,
            "guard_result": "accepted", "payload_summary": self._summ(payload), "ts": now})
        self._emit(candidate, definition, "skill_transitioned", to)
        return {"ok": True, "state": to, "status": status, "revision": candidate.revision}

    def _audit(self, instance: SkillInstance, event_id: str, from_state: str,
               to_state: str, result: str, payload: Optional[dict]) -> None:
        try:
            self.repository.insert_event({
                "event_id": event_id, "instance_id": instance.instance_id,
                "conversation_id": instance.conversation_id,
                "from_state": from_state, "to_state": to_state,
                "guard_result": result, "payload_summary": self._summ(payload),
                "ts": _now()})
        except Exception:
            pass

    @staticmethod
    def _build_ctx(instance: SkillInstance, payload: dict, facts: Optional[dict],
                   user_decision: Any, turns: Optional[int],
                   confirmation_approved: bool) -> dict:
        ctx: dict = dict(instance.slots)
        if facts:
            ctx.update(facts)
        ctx["turns"] = instance.turns if turns is None else turns
        if user_decision is not None:
            ctx["user_decision"] = user_decision
        if confirmation_approved:
            ctx["confirmation_approved"] = True
        tr = payload.get("tool_result")
        if tr is not None:
            ctx["tool_result"] = tr
        return ctx

    @staticmethod
    def _summ(payload: Optional[dict]) -> str:
        if not payload:
            return ""
        try:
            import json
            return json.dumps(payload, ensure_ascii=False)[:500]
        except Exception:
            return str(payload)[:500]

    def _emit(self, instance: SkillInstance, definition: SkillDefinition,
              event_type: str, state: str) -> None:
        if self.publisher is None:
            return
        allowed = []
        sd = definition.states.get(state)
        if sd is not None and not sd.final:
            allowed = [t.to for t in sd.transitions]
        self.publisher({
            "type": "skill_state_emitted",
            "event": event_type,
            "conversation_id": instance.conversation_id,
            "skill": {"id": definition.skill_id, "name": definition.name},
            "instance_id": instance.instance_id,
            "revision": instance.revision,
            "state": state,
            "status": instance.status,
            "slots": instance.slots,
            "turns": instance.turns,
            "transitions": allowed,
        })
