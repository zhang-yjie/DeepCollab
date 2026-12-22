"""v3.90 补交契约轮（_maybe_turnin_contract）自测。

用例：
- t1 补交轮成功：_contract_round 返回「含声明必需键 + status 合法」的契约 JSON 时
  _maybe_turnin_contract 返回该契约文本
- t2 补交轮失败：_contract_round 返回非法/空文本时回退原始 full_response
  且记录 info 日志（回退为设计内纯增益路径，不产生 warning 告警噪音）
- t3 不触发：output_contract 为空或原始输出已是合法 status JSON 时不调用
  _contract_round（计数 mock）
- t4 无 status 契约不触发：output_contract 不含 status 键（read_large_file /
  batch_run 等契约族）时不调用 _contract_round，原文原样返回
- t5 缺必需键不替换：补交输出只有 status、缺声明必需键（cases）时回退原文，
  不得用无效补交覆盖原文（v3.92 覆盖原文事故的回归用例）
- t6 status 非法不替换：补交 status 不在 completed/partial/failed/blocked 内
  （如 running）时回退原文
- t7 未声明必需键不触发：status 契约但 contract_keys 为空 → fail-closed，
  不调用 _contract_round，原文原样返回
- t8 只交契约对象：交卷文本中契约对象之前还有别的 JSON（推理中间产物）时，
  返回的只是按必需键定位到的契约对象
- t9 别名键留痕：补交把 summary/status 写成 message/result 等别名键 → 回退原文，
  日志如实记录 actual_keys 与 missing（v3.92 方案 A：只留痕、不改判据）
- t10 截断留痕：补交 JSON 花括号未闭合（max_tokens 截断）→ 回退原文，
  日志记 reason=truncated_json 与 unbalanced=True
- t11 空输出留痕：补交轮返回空文本 → 回退原文，日志记 reason=empty_output
- t12 非法 status 留痕：补交 status 不在合法集合内 → 回退原文，
  日志记 reason=invalid_status 与全部实际键名
"""

from __future__ import annotations

import asyncio
import json
import logging

from backend.tools.subtask_tool import SubtaskTool


_STATUS_CONTRACT = (
    '输出恰好一个 JSON：{"status": "completed|partial|failed|blocked", "summary": "结果摘要"}'
)

_NO_STATUS_CONTRACT = (
    '输出恰好一个 JSON：{"results": [{"task": "原任务", "success": true, "message": "摘要"}]}'
)


def _run(coro):
    return asyncio.run(coro)


def _args(**overrides):
    base = dict(
        conv_id="conv_T1",
        task_id="task_T1",
        current_msgs=[],
        llm_manager=None,
        ws=None,
        model="m",
        api_key="k",
        base_url="b",
        api_format="chat_completions",
        provider_id="p",
        reasoning_effort="none",
        full_response="非契约的普通输出文本",
        output_contract=_STATUS_CONTRACT,
        end_reason=None,
        contract_keys=("status", "summary"),
    )
    base.update(overrides)
    return base


def test_t1_turnin_success_returns_replaced_text(monkeypatch):
    """t1：_contract_round 返回含必需键的合法 status JSON → 返回替换文本。"""
    tool = SubtaskTool()

    async def fake_contract_round(self, conv_id, task_id, current_msgs, llm_manager,
                                  ws, model, api_key, base_url, api_format,
                                  provider_id, reasoning_effort, prompt,
                                  max_tokens=1024, json_mode=None):
        return '{"status": "completed", "summary": "交卷成功"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    result = _run(tool._maybe_turnin_contract(**_args()))
    data = json.loads(result)
    assert data["status"] == "completed" and data["summary"] == "交卷成功"
    assert data["original_result"] == _args()["full_response"], "补交时须保留原始输出"
    assert result != _args()["full_response"]


def test_t2_turnin_failure_falls_back_with_warning(caplog, monkeypatch):
    """t2：_contract_round 返回非法/空文本 → 回退原始 full_response 且记录 info（无 warning）。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, conv_id, task_id, current_msgs, llm_manager,
                                  ws, model, api_key, base_url, api_format,
                                  provider_id, reasoning_effort, prompt,
                                  max_tokens=1024, json_mode=None):
        return "非法文本 not-a-json"

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args()))
    assert result == original
    assert any("turnin contract round failed" in r.message
               and "task_T1" in r.message and "conv_T1" in r.message
               for r in caplog.records)
    assert not any(r.levelno >= logging.WARNING
                   and "turnin contract round failed" in r.message
                   for r in caplog.records)


def test_t3_no_turnin_when_skipped(monkeypatch):
    """t3：output_contract 为空 / 原始输出已是合法 status JSON → 不调用 _contract_round。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return '{"status": "completed", "result": "不应被调用"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    # output_contract 为空
    r1 = _run(tool._maybe_turnin_contract(**_args(output_contract="")))
    assert r1 == _args()["full_response"]
    # 原始输出已满足声明契约（含全部声明必需键 + status 合法）
    valid = '{"status": "completed", "summary": "已是契约"}'
    r2 = _run(tool._maybe_turnin_contract(**_args(full_response=valid)))
    assert r2 == valid
    # 空白原始输出同样不触发
    r3 = _run(tool._maybe_turnin_contract(**_args(full_response="   ")))
    assert r3 == "   "
    assert calls == []


def test_t13_status_only_original_triggers_turnin(monkeypatch):
    """t13：原文只有 status、缺声明必需键（summary）→ 触发补交轮（v3.95 反向偏差修复）。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return '{"status": "completed", "summary": "补齐后的契约"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    r = _run(tool._maybe_turnin_contract(
        **_args(full_response='{"status": "completed", "result": "缺 summary 的半成品"}')
    ))

    data = json.loads(r)
    assert data["status"] == "completed" and data["summary"] == "补齐后的契约"
    assert calls == [1]


def test_t4_no_turnin_for_status_less_contract(monkeypatch):
    """t4：声明契约不含 status 键（read_large_file 等）→ 不调用 _contract_round，原文原样返回。"""
    tool = SubtaskTool()
    calls = []
    raw = '{"overview": "索引", "pages": [], "read_guide": "1-40"}'

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return '{"status": "completed", "result": "不应被调用"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    r = _run(tool._maybe_turnin_contract(
        **_args(output_contract=_NO_STATUS_CONTRACT, full_response=raw)
    ))
    assert r == raw
    assert calls == []


def test_t5_missing_required_key_keeps_original(caplog, monkeypatch):
    """t5：补交输出缺声明必需键（cases）→ 回退原文并记 info，原文不被覆盖。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, *args, **kwargs):
        return '{"status": "completed", "summary": "只报了状态，没给用例表"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(
            **_args(contract_keys=("status", "summary", "cases"))
        ))

    assert result == original
    assert any("turnin contract round failed" in r.message and "cases" in r.message
               for r in caplog.records)
    assert not any("replaced original text" in r.message for r in caplog.records)


def test_t6_illegal_status_keeps_original(monkeypatch):
    """t6：补交 status 不在 completed/partial/failed/blocked 内 → 回退原文。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    for bad in ('{"status": "running", "summary": "还在跑"}',
                '{"status": "ok", "summary": "自认成功"}'):
        async def fake_contract_round(self, *args, **kwargs):
            return bad

        monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
        assert _run(tool._maybe_turnin_contract(**_args())) == original


def test_t7_no_keys_declared_skips_round(caplog, monkeypatch):
    """t7：status 契约但调用方未声明 contract_keys → fail-closed，不触发补交轮。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return '{"status": "completed", "summary": "不应被调用"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args(contract_keys=())))

    assert result == _args()["full_response"]
    assert calls == []
    assert any("turnin contract skipped" in r.message for r in caplog.records)


def test_t8_returns_contract_object_only(monkeypatch):
    """t8：交卷文本含推理 JSON + 契约 JSON → 只返回按必需键定位到的契约对象。"""
    tool = SubtaskTool()

    async def fake_contract_round(self, *args, **kwargs):
        return '{"note": "先想想"}\n{"status": "completed", "summary": "最终结论"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    result = _run(tool._maybe_turnin_contract(**_args()))

    data = json.loads(result)
    assert data["status"] == "completed" and data["summary"] == "最终结论"
    assert "note" not in result


def _reject_records(caplog):
    return [r.message for r in caplog.records if "turnin contract rejected" in r.message]


def test_t9_alias_keys_rejected_with_keys_logged(caplog, monkeypatch):
    """t9：别名键补交（result/message/proof）→ 回退原文，日志留下实际键名与缺失键。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, *args, **kwargs):
        return '{"result": "completed", "message": "全部通过", "proof": []}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args()))

    diag = _reject_records(caplog)
    assert result == original
    assert diag, "拒收必须留下诊断日志"
    assert "reason=missing_keys" in diag[0]
    assert "actual_keys=message/proof/result" in diag[0]
    assert "missing=status/summary" in diag[0]
    assert "task_T1" in diag[0] and "conv_T1" in diag[0]


def test_t10_truncated_json_rejected_with_reason(caplog, monkeypatch):
    """t10：补交 JSON 花括号未闭合（截断）→ 回退原文，日志记 truncated_json。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, *args, **kwargs):
        return '{"status": "completed", "summary": "改动 3 文件、5 用例通过，证据见'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args()))

    diag = _reject_records(caplog)
    assert result == original
    assert diag and "reason=truncated_json" in diag[0]
    assert "unbalanced=True" in diag[0]
    assert "actual_keys=-" in diag[0]


def test_t11_empty_output_rejected_with_reason(caplog, monkeypatch):
    """t11：补交轮空输出 → 回退原文，日志记 reason=empty_output、text_len=0。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, *args, **kwargs):
        return ""

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args()))

    diag = _reject_records(caplog)
    assert result == original
    assert diag and "reason=empty_output" in diag[0]
    assert "text_len=0" in diag[0]


def test_t12_invalid_status_rejected_with_keys(caplog, monkeypatch):
    """t12：status 非法（running）→ 回退原文，日志记 invalid_status 与全部实际键名。"""
    tool = SubtaskTool()
    original = _args()["full_response"]

    async def fake_contract_round(self, *args, **kwargs):
        return '{"status": "running", "summary": "还在跑"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        result = _run(tool._maybe_turnin_contract(**_args()))

    diag = _reject_records(caplog)
    assert result == original
    assert diag and "reason=invalid_status" in diag[0]
    assert "actual_keys=status/summary" in diag[0]
