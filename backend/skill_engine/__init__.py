"""backend/skill_engine — 通用声明式状态机 Skill 引擎（阶段 5）。

设计文档：docs/skill-state-machine-design.md；docs/collaboration-workflow-state-machine-skill-design.md §18 阶段 5
"""

from backend.skill_engine.definition import (  # noqa: F401
    GUARD_OPS,
    SkillDefinition,
    StateDef,
    TransitionDef,
    load_definition_from_json,
    make_normal_skill,
    parse_definition,
)
from backend.skill_engine.engine import (  # noqa: F401
    SkillInstance,
    check_transition,
    evaluate_guard,
    legal_transition,
)
from backend.skill_engine.errors import (  # noqa: F401
    DefinitionInvalidError,
    DuplicateEventError,
    GuardFailedError,
    InstanceNotFoundError,
    NotStateMachineError,
    PendingConfirmationError,
    RevisionConflictError,
    SkillAlreadyActiveError,
    SkillEngineError,
    SkillNotFoundError,
    TransitionIllegalError,
)
from backend.skill_engine.registry import SkillRegistry  # noqa: F401
from backend.skill_engine.repository import SkillRepository, ensure_schema  # noqa: F401
from backend.skill_engine.arbiter import SkillArbiter  # noqa: F401
from backend.skill_engine.runtime import SkillRuntime  # noqa: F401
