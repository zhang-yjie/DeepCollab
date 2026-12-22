"""迭代 21（详细设计 16 §4）：后端源码进化——代码白名单配置 + 校验。

设计原则（硬约束 2.4 分级保护）：
- 允许修改：orchestration/, tools/, agents/, llm/, memory/, prompts/
- 硬禁止：evolution/（自己不能改自己）、main.py、config/、trace.py、tests/evolve_core/

函数签名：
- is_allowed(file_path) → bool：单文件白名单校验
- validate_plan(plan) → tuple[bool, str]：整体代码修改计划校验
- allowed_roots() → list[str]：返回允许的模块根路径列表（供前端展示）
"""

import logging
import os
import re

logger = logging.getLogger(__name__)


_ALLOWED_ROOTS = [
    "backend/orchestration",
    "backend/tools",
    "backend/agents",
    "backend/llm",
    "backend/memory",
    "backend/prompts",
]


_BLOCKED_PATHS = {
    "backend/evolution",       
    "backend/main.py",         
    "backend/config",          
    "backend/trace.py",         
    "tests/evolve_core",       
}


_ALLOWED_EXTENSIONS = {".py", ".md"}


def _project_root() -> str:
    """项目根目录绝对路径（本文件位于 backend/evolution/code_whitelist.py，
    向上三层：evolution/ → backend/ → 项目根）。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def allowed_roots() -> list[str]:
    """返回允许修改的模块根路径列表。"""
    return list(_ALLOWED_ROOTS)


def is_allowed(file_path: str) -> bool:
    """单文件白名单校验：目标必须落在允许目录内且不在禁止名单中。

    file_path 支持绝对路径和项目相对路径；返回 True 表示允许修改。
    """
    root = _project_root()

    
    try:
        abs_path = os.path.realpath(os.path.join(root, file_path)) if not os.path.isabs(file_path) else os.path.realpath(file_path)
    except Exception:
        return False

    
    if not abs_path.startswith(root + os.sep) and abs_path != root:
        return False

    rel = os.path.relpath(abs_path, root).replace("\\", "/")

    
    for blocked in _BLOCKED_PATHS:
        blocked_norm = blocked.replace("\\", "/")
        if rel == blocked_norm or rel.startswith(blocked_norm + "/"):
            return False

    
    for allowed in _ALLOWED_ROOTS:
        allowed_norm = allowed.replace("\\", "/")
        if rel.startswith(allowed_norm + "/") or rel == allowed_norm:
            
            ext = os.path.splitext(rel)[1].lower()
            if ext in _ALLOWED_EXTENSIONS:
                return True

    return False


def validate_plan(plan: dict) -> tuple[bool, str]:
    """整体代码修改计划校验。

    参数 plan 格式（前端 POST /api/evolve/apply）：
    {
        "summary": "...",
        "label": "...",
        "changes": [
            {"file": "backend/orchestration/role_runner.py", "diff": "...", "reason": "..."},
            ...
        ]
    }

    返回 (ok, reason)：
    - ok=True：全部通过
    - ok=False：reason 描述第一个被拒原因
    """
    changes = plan.get("changes") if isinstance(plan, dict) else None
    if not changes or not isinstance(changes, list):
        return False, "缺少 changes 字段或格式错误"

    if len(changes) == 0:
        return False, "changes 为空"

    if len(changes) > 5:
        return False, f"单次修改文件数超限：{len(changes)} > 5（改动局部化原则 §3.6）"

    seen = set()
    for i, ch in enumerate(changes):
        if not isinstance(ch, dict):
            return False, f"changes[{i}] 格式错误"

        f = str(ch.get("file") or "").strip()
        if not f:
            return False, f"changes[{i}].file 为空"

        
        if f in seen:
            return False, f"changes[{i}].file='{f}' 重复出现"
        seen.add(f)

        
        root = _project_root()
        abs_path = os.path.join(root, f)
        if not os.path.exists(abs_path):
            return False, f"文件不存在: {f}（可能为 AI 幻觉）"

        
        diff = str(ch.get("diff") or "").strip()
        if not diff:
            return False, f"changes[{i}].diff 为空"

        
        if not is_allowed(f):
            return False, f"白名单拒绝: {f}（禁止修改或不在允许范围内）"

        
        if not _is_valid_diff(diff):
            return False, f"changes[{i}] diff 格式无效（缺少 unified diff 头部 @@）: {f}"

    
    for ch in changes:
        f = str(ch.get("file") or "")
        diff = str(ch.get("diff") or "")
        if _introduces_circular_dep(f, diff):
            return False, f"循环依赖风险: {f} 的 diff 引入了对上层模块的 import（§3.6 原则 2）"

    return True, "ok"


def _is_valid_diff(diff: str) -> bool:
    """检查 diff 是否包含 unified diff 的基本结构标记（至少一个 @@ 行）。"""
    return bool(re.search(r'^@@\s+-\d+.*@@', diff, re.MULTILINE))


def _introduces_circular_dep(file_path: str, diff: str) -> bool:
    """检查 diff 中新增的 import 是否引入了对上层模块的循环依赖。

    上层模块定义（不允许被依赖）：
    - evolution/（硬禁止，已在 is_allowed 拦截）
    - 同层 or 更高层：orchestration/ 不可依赖 agents/ 等

    规则（§3.6 原则 2）：依赖方向单向
    orchestration/ → tools/ → llm/memory/ → config/trace.py
    """
    rel = file_path.replace("\\", "/")

    
    added_imports = re.findall(r'^\+\s*(?:from\s+(\S+)\s+import|import\s+(\S+))', diff, re.MULTILINE)

    for from_mod, direct_mod in added_imports:
        mod = from_mod or direct_mod
        mod = mod.strip().replace(".", "/")

        
        if rel.startswith("backend/orchestration/") and mod.startswith("backend/agents/"):
            return True
        
        
        if rel.startswith("backend/tools/") and mod.startswith("backend/orchestration/"):
            return True
        
        if rel.startswith("backend/llm/") and mod.startswith("backend/orchestration/"):
            return True
        if rel.startswith("backend/memory/") and mod.startswith("backend/orchestration/"):
            return True

    return False
