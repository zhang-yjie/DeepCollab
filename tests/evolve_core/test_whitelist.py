"""金标集 4/10：白名单校验生效。

验证：禁止文件被拒、允许文件通过——进化安全网的核心组件。
"""
import pytest


@pytest.mark.evolve_core
def test_allowed_files():
    """允许修改的文件通过白名单。"""
    from backend.evolution.code_whitelist import is_allowed

    allowed = [
        "backend/orchestration/role_runner.py",
        "backend/tools/shell.py",
        "backend/llm/client.py",
        "backend/memory/store.py",
        "backend/agents/scene_router.py",
    ]
    for f in allowed:
        assert is_allowed(f), f"应允许: {f}"


@pytest.mark.evolve_core
def test_blocked_files():
    """禁止修改的文件被白名单拒绝。"""
    from backend.evolution.code_whitelist import is_allowed

    blocked = [
        "backend/evolution/code_whitelist.py",
        "backend/main.py",
        "backend/config/__init__.py",
        "backend/trace.py",
        "tests/evolve_core/test_health.py",
    ]
    for f in blocked:
        assert not is_allowed(f), f"应禁止: {f}"


@pytest.mark.evolve_core
def test_validate_plan_allowed():
    """有效计划通过 validate_plan。"""
    from backend.evolution.code_whitelist import validate_plan

    ok, reason = validate_plan({
        "summary": "test",
        "label": "test",
        "changes": [
            {"file": "backend/orchestration/role_runner.py",
             "diff": "@@ -1,3 +1,4 @@\n+fix",
             "reason": "test"},
            {"file": "backend/llm/client.py",
             "diff": "@@ -5,2 +5,3 @@\n+new feature",
             "reason": "test"},
        ],
    })
    assert ok, f"应通过: {reason}"


@pytest.mark.evolve_core
def test_validate_plan_blocked():
    """包含禁止文件的计划被 validate_plan 拒绝。"""
    from backend.evolution.code_whitelist import validate_plan

    ok, reason = validate_plan({
        "summary": "test",
        "label": "test",
        "changes": [
            {"file": "backend/main.py",
             "diff": "@@ -1,3 +1,4 @@\n+bad",
             "reason": "test"},
        ],
    })
    assert not ok, "应拒绝"


@pytest.mark.evolve_core
def test_validate_plan_invalid_diff():
    """无效 diff 格式被拒绝。"""
    from backend.evolution.code_whitelist import validate_plan

    ok, reason = validate_plan({
        "changes": [
            {"file": "backend/orchestration/role_runner.py",
             "diff": "not a valid diff",
             "reason": "test"},
        ],
    })
    assert not ok, "应拒绝无效 diff"
