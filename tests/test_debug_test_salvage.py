# -*- coding: utf-8 -*-
"""debug_test 回传抢救（方案 B）：交卷格式残缺、但 cases 结论可逐条核对时按已通过处理。

拒绝边界同批覆盖：纯文本结论、子会话自陈未完成、证据缺失、用例不全、
passed 为字符串 false、errors 非空。
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


_TASK_CASES = ["读取 1MB 文件不超时且返回完整内容", "并发调用不串数据"]


def _fake_subtask_raw(raw_text):
    from backend.tools.base import ToolResult

    async def _fake_execute(self, **kwargs):
        return ToolResult(
            success=True, message="ok",
            data={"result": raw_text, "task_id": "t1", "ref": "t1"},
        )

    return _fake_execute


def _run(monkeypatch, raw_text, task_cases=None, *, step_id=None, tmp_path=None):
    from backend.core.context import fsm_state_var
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr(
        "backend.tools.subtask_tool.SubtaskTool.execute", _fake_subtask_raw(raw_text))
    tok = None
    if tmp_path is not None:
        monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
        state = SimpleNamespace(
            conv_id="c1",
            plan_list=[{"id": 1, "step": "实现", "tests": ["t1"], "done": False}],
        )
        tok = fsm_state_var.set(state)
    try:
        kwargs = {
            "cases": task_cases or _TASK_CASES,
            "scope": ["app/src"],
            "method": ["跑测试"],
        }
        if step_id is not None:
            kwargs["step_id"] = step_id
        return asyncio.run(DebugTestTool().execute(**kwargs))
    finally:
        if tok is not None:
            fsm_state_var.reset(tok)


def _cases_json(case_ids=("1", "2"), **overrides):
    data = {
        "cases": [
            {
                "id": cid, "description": f"desc-{cid}", "passed": True,
                "evidence": f"pytest -k {cid} 退出码 0",
            }
            for cid in case_ids
        ],
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_salvage_missing_status_registers(monkeypatch, tmp_path):
    raw = "调试过程说明：先跑 pytest 再复跑，最终结论见下。\n\n" + _cases_json()
    result = _run(monkeypatch, raw, step_id=1, tmp_path=tmp_path)
    assert result.success, result.message
    assert result.data["contract_salvaged"] is True
    assert result.data["status"] == "completed"
    assert result.data["step_ids"] == [1]
    assert result.data["pending_verification"] is True
    assert "格式问题不计入验收" in result.message


def test_salvage_broken_json_recovered(monkeypatch):
    raw = (
        "结论如下：\n```json\n"
        '{"cases": [{"id": "1", "description": "读取", "passed": true, '
        '"evidence": "pytest tests/test_x.py 退出码 0"}, '
        '{"id": "2", "description": "并发", "passed": true, '
        '"evidence": "pytest -n 4 退出码 0"},],}\n```'
    )
    result = _run(monkeypatch, raw)
    assert result.success, result.message
    assert result.data["contract_salvaged"] is True


def test_salvage_nested_result_string(monkeypatch):
    outer = json.dumps({"result": _cases_json()}, ensure_ascii=False)
    result = _run(monkeypatch, outer)
    assert result.success, result.message
    assert result.data["contract_salvaged"] is True


def test_pure_text_still_invalid(monkeypatch):
    raw = "用例 1 通过、用例 2 通过，pytest 退出码 0"
    result = _run(monkeypatch, raw)
    assert not result.success
    assert result.data["contract_invalid"] is True
    assert "重跑整批" in result.message


def test_self_declared_partial_not_salvaged(monkeypatch):
    result = _run(monkeypatch, _cases_json(status="partial"))
    assert not result.success


def test_self_declared_failed_not_salvaged(monkeypatch):
    result = _run(monkeypatch, _cases_json(status="failed"))
    assert not result.success


def test_missing_evidence_rejected(monkeypatch):
    data = {"cases": [
        {"id": "1", "passed": True, "evidence": "pytest 退出码 0"},
        {"id": "2", "passed": True, "evidence": ""},
    ]}
    result = _run(monkeypatch, json.dumps(data, ensure_ascii=False))
    assert not result.success


def test_failed_case_not_salvaged(monkeypatch):
    data = {"cases": [
        {"id": "1", "passed": True, "evidence": "pytest 退出码 0"},
        {"id": "2", "passed": False, "evidence": "pytest -k 2 退出码 1"},
    ]}
    result = _run(monkeypatch, json.dumps(data, ensure_ascii=False))
    assert not result.success
    assert result.data.get("contract_salvaged") is None


def test_incomplete_cases_rejected(monkeypatch):
    result = _run(monkeypatch, _cases_json(case_ids=("1",)))
    assert not result.success


def test_string_false_passed_rejected(monkeypatch):
    from backend.tools.semantic_tasks import _case_passed

    assert _case_passed("false") is False
    assert _case_passed(True) is True
    assert _case_passed(1) is True
    data = {"cases": [
        {"id": "1", "passed": "true", "evidence": "pytest 退出码 0"},
        {"id": "2", "passed": "false", "evidence": "pytest 退出码 0"},
    ]}
    result = _run(monkeypatch, json.dumps(data, ensure_ascii=False))
    assert not result.success


def test_errors_nonempty_rejected(monkeypatch):
    result = _run(monkeypatch, _cases_json(errors=["存在 flaky 用例"]))
    assert not result.success
