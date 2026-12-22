"""skill_engine/errors.py — 通用 Skill 引擎错误类型。"""

from __future__ import annotations


class SkillEngineError(Exception):
    """基类。"""


class DefinitionInvalidError(SkillEngineError):
    """Skill 定义结构校验失败。"""


class SkillNotFoundError(SkillEngineError):
    """注册表查无此 skill_id。"""


class SkillDisabledError(SkillEngineError):
    """技能已被用户禁用（仅阻止新激活，不影响已激活实例）。"""


class NotStateMachineError(SkillEngineError):
    """普通方法型 Skill 不创建持久化状态机实例（§3.2）。"""


class TransitionIllegalError(SkillEngineError):
    """非法边：目标状态不在允许转移列表。"""


class GuardFailedError(SkillEngineError):
    """guard 机械求值不满足。"""


class RevisionConflictError(SkillEngineError):
    """乐观锁冲突：expected_revision 与当前不符。"""


class DuplicateEventError(SkillEngineError):
    """event_id 重复（幂等键冲突）。"""


class InstanceNotFoundError(SkillEngineError):
    """实例不存在。"""


class SkillAlreadyActiveError(SkillEngineError):
    """会话已有活跃/挂起技能实例（激活冲突，不隐式中止）。"""

    def __init__(self, instance_id: str, skill_id: str, state: str, message: str = "") -> None:
        self.instance_id = instance_id
        self.skill_id = skill_id
        self.state = state
        super().__init__(message or f"已存在活跃技能 {skill_id}（实例 {instance_id}，状态 {state}）")


class PendingConfirmationError(SkillEngineError):
    """存在未决两阶段确认，拒绝新的转移请求。"""
