"""tests/test_tool_result_truncation.py — 工具结果截断（v3.86，对齐 codex output-truncation）。

覆盖：
- 批量列表（results/items 等）逐项截断：小项完整保留、大项单独截断、省略项计数标注；
- 非批量结果回退挖中间，顶部带 Warning 标注（original token count / total lines）；
- 预算参数化：max_tokens 与 config.guards.tool_result_token_limit。
"""

from backend.orchestration.role_runner import (
    _tool_result_limit,
    _truncate_tool_result,
)


def test_batch_results_per_item_truncation_keeps_small_items():
    """批量 results 逐项截断：小项完整保留、大项截断、省略项带 label 标注。"""
    results = [
        {"task": "任务1", "success": True, "message": "ok"},
        {"task": "任务2", "success": True, "message": "ok"},
        {"task": "任务3(大)", "success": True, "message": "x" * 20000},
        {"task": "任务4", "success": True, "message": "ok"},
    ]
    out = _truncate_tool_result(
        {"success": True, "message": "完成", "data": {"results": results}},
        max_tokens=200,
    )
    assert out.startswith("<tool_result>\n") and out.count("</tool_result>") == 1
    assert "Warning: truncated output" in out
    assert "任务1" in out and "任务2" in out
    assert '"truncated": true' in out
    assert "被省略" in out
    assert "任务4" in out


def test_non_batch_result_falls_back_to_middle_truncation():
    """非批量结果回退挖中间，顶部带 Warning 标注。"""
    out = _truncate_tool_result({"data": "y" * 30000}, max_tokens=100)
    assert out.startswith("<tool_result>\n") and out.count("</tool_result>") == 1
    assert "Warning: truncated output" in out
    assert "original token count" in out
    assert "total output lines" in out
    assert "工具结果已截断" in out


def test_max_tokens_param_respected():
    """max_tokens 参数生效：小预算也触发截断。"""
    out = _truncate_tool_result(
        {"data": {"results": [{"task": "t", "message": "m" * 500}]}},
        max_tokens=10,
    )
    assert "Warning: truncated output" in out


def test_batch_truncation_strictly_within_budget():
    """批量逐项截断输出严格不超过预算（含截断外壳、_omitted 标注与 Warning 头）。"""
    from backend.orchestration.role_runner import _estimate_tokens

    results = [
        {"task": f"任务{i}", "success": True, "message": "x" * 200} for i in range(40)
    ]
    out = _truncate_tool_result(
        {"success": True, "message": "完成", "data": {"results": results}},
        max_tokens=150,
    )
    body = out[len("<tool_result>\n"):-len("\n</tool_result>")]
    assert _estimate_tokens(body) <= 150


def test_tool_result_limit_from_config():
    """_tool_result_limit 从 config.guards.tool_result_token_limit 读取。"""
    assert _tool_result_limit(None) == 4000
    assert _tool_result_limit({"guards": {"tool_result_token_limit": 8000}}) == 8000
    assert _tool_result_limit({"guards": {"tool_result_token_limit": "bad"}}) == 4000
    assert _tool_result_limit({"guards": {}}) == 4000
