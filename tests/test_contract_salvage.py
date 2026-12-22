# -*- coding: utf-8 -*-
"""v3.94 契约 JSON 语法抢救（_extract_contract）与 raw_result 头尾截断 单测。

覆盖：
1. 破损形态逐个抢救：字符串内裸双引号、裸控制符、整体反斜杠转义、尾随逗号、
   缺闭合括号、缺外层花括号；
2. 本机落库的两条真实失败样本（subtasks/*.jsonl 末轮输出）完整恢复；
3. 正文夹带示例 JSON 时取契约对象而非示例；
4. 纯文本无契约不被误判成功；
5. 严格合法 JSON 仍走严格路径（埋点 ok=True / repaired=False），别名归一化不算严格；
6. 完成条件不放松：status=completed 但 evidence 为空 → invalid_completion_evidence；
7. raw_result 超长时头尾均在（含中略标记），未超长时原样返回。

纯机械，0 真实 LLM 调用与网络访问；真实样本文件缺失时该用例跳过。
"""

import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.tools.base import ToolResult
from backend.tools.semantic_tasks import (
    _clip_head_tail,
    _extract_contract,
    _extract_contract_safe,
    _task_tool_result,
)

_KEYS = ("status", "summary", "evidence", "errors")
_SAMPLES = {
    "8accbd7e2032": "中文摘要里夹未转义 ASCII 双引号",
    "5308b150a6e4": "JSON 尾部多余引号",
}


def _trace_events(monkeypatch):
    events = []

    def _fake(event, **fields):
        events.append({"event": event, **fields})

    import backend.trace

    monkeypatch.setattr(backend.trace, "trace_event", _fake, raising=False)
    return events


def _last_assistant(path):
    got = ""
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("role") == "assistant" and (rec.get("content") or "").strip():
                got = rec["content"]
    return got


def _sample_text(task_id):
    path = os.path.join(_ROOT, "backend", "data", "subtasks", f"{task_id}.jsonl")
    if not os.path.isfile(path):
        pytest.skip(f"本机样本缺失：{path}")
    text = _last_assistant(path)
    if not text:
        pytest.skip(f"样本无 assistant 输出：{path}")
    return text


def test_strict_json_keeps_strict_path(monkeypatch):
    """合法契约 JSON 走严格路径：ok=True 且不标 repaired。"""
    events = _trace_events(monkeypatch)
    good = ('{"status": "completed", "summary": "核对完成", '
            '"evidence": ["a.py:12"], "errors": []}')
    data = _extract_contract("inspect_code", good)
    assert data and data["status"] == "completed"
    assert data["evidence"] == ["a.py:12"]
    hits = [e for e in events if e.get("event") == "semantic_contract"]
    assert hits and hits[-1]["ok"] is True and hits[-1]["repaired"] is False


def test_bare_quote_inside_string(monkeypatch):
    """字符串值内未转义双引号（本机样本同源破损）→ 抢救成功且值完整。"""
    events = _trace_events(monkeypatch)
    broken = ('{"status": "completed", "summary": "仅"工具轮配对压缩"缺专属测试", '
              '"evidence": ["a.py:12"], "errors": []}')
    data = _extract_contract("inspect_code", broken)
    assert data and data["status"] == "completed"
    assert data["summary"] == '仅"工具轮配对压缩"缺专属测试'
    hits = [e for e in events if e.get("event") == "semantic_contract"]
    assert hits and hits[-1]["ok"] is False and hits[-1]["repaired"] is True


def test_bare_newline_inside_string():
    """字符串值内裸真实换行（非法控制符）→ 抢救成功。"""
    broken = ('{"status": "completed", "summary": "第一行\n第二行", '
              '"evidence": ["x"], "errors": []}')
    with pytest.raises(Exception):
        json.loads(broken)
    data = _extract_contract("inspect_code", broken)
    assert data and "第一行" in data["summary"] and "第二行" in data["summary"]


def test_whole_json_backslash_escaped():
    """整体被再转义一遍（\\" 字面）→ 折叠后抢救成功。"""
    broken = ('{\\"status\\": \\"completed\\", \\"summary\\": \\"ok\\", '
              '\\"evidence\\": [\\"e1\\"], \\"errors\\": []}')
    data = _extract_contract("inspect_code", broken)
    assert data and data["status"] == "completed" and data["evidence"] == ["e1"]


def test_trailing_comma():
    broken = ('{"status": "completed", "summary": "s", '
              '"evidence": ["e1",], "errors": [],}')
    data = _extract_contract("inspect_code", broken)
    assert data and data["status"] == "completed" and data["evidence"] == ["e1"]


def test_missing_closing_brace():
    """被 max_tokens 截断，少一个闭合花括号 → 补全后抢救成功。"""
    broken = ('{"status": "completed", "summary": "s", '
              '"evidence": ["e1"], "errors": []')
    data = _extract_contract("inspect_code", broken)
    assert data and data["status"] == "completed"


def test_missing_leading_brace():
    """首花括号被吞 → 补左花括号后抢救成功。"""
    broken = ('"status": "completed", "summary": "s", '
              '"evidence": ["e1"], "errors": []}')
    data = _extract_contract("inspect_code", broken)
    assert data and data["status"] == "completed"


def test_example_json_before_contract():
    """正文夹带示例 JSON（缺必需键）时取尾部契约对象，不误判失败。"""
    text = ('分析：契约形如 {"status": "completed", "summary": "..."}，'
            '举证如下：\n'
            '{"status": "completed", "summary": "核对完成", "evidence": ["b.py:3"], "errors": []}')
    data = _extract_contract("inspect_code", text)
    assert data and data["summary"] == "核对完成" and data["evidence"] == ["b.py:3"]


def test_plain_text_not_misjudged_as_success():
    """纯文本无契约 → 提取 None，safe 版给 partial 信封 + 原文兜底。"""
    text = "任务执行完成，但回传不是 JSON：任务1 成功，任务2 失败（超时）"
    assert _extract_contract("inspect_code", text) is None
    env = _extract_contract_safe("inspect_code", text)
    assert env and env["status"] == "partial"
    assert env["contract_invalid"] is True
    assert env["errors"] == ["invalid_output_contract"]
    assert text in env["raw_result"]
    assert _extract_contract_safe("inspect_code", "") is None


def test_alias_keys_not_counted_as_strict(monkeypatch):
    """别名键（state/proof）归一化命中，但埋点 ok 仍为 False（严格口径不变）。"""
    events = _trace_events(monkeypatch)
    alias = ('{"state": "completed", "summary": "ok", '
             '"proof": ["e1"], "errors": []}')
    data = _extract_contract("inspect_code", alias)
    assert data and data["status"] == "completed"
    hits = [e for e in events if e.get("event") == "semantic_contract"]
    assert hits and hits[-1]["ok"] is False


@pytest.mark.parametrize("task_id", sorted(_SAMPLES))
def test_real_sample_repaired(monkeypatch, task_id):
    """本机两条真实失败样本：抢救后 status=completed、errors 空、evidence 非空。"""
    events = _trace_events(monkeypatch)
    text = _sample_text(task_id)
    assert _extract_contract_safe("inspect_code", text) is not None
    data = _extract_contract("inspect_code", text)
    assert data, f"{task_id}（{_SAMPLES[task_id]}）应被抢救成功"
    assert data["status"] == "completed"
    assert data["errors"] == []
    assert data["evidence"]
    hits = [e for e in events if e.get("event") == "semantic_contract"]
    assert hits and hits[-1]["repaired"] is True


def test_completion_condition_not_relaxed():
    """抢救只修语法：status=completed 但 evidence 为空 → 仍判完成条件不满足。"""
    broken = '{"status": "completed", "summary": "s", "evidence": [], "errors": []}'
    result = ToolResult(success=True, message="x", data={"result": broken})
    out = _task_tool_result("inspect_code", "inspector", result)
    assert out.success is False
    assert "未满足完成条件" in out.message
    assert out.data["errors"] == ["invalid_completion_evidence"]


def test_clip_head_tail_keeps_both_ends():
    text = "A" * 15000
    out = _clip_head_tail(text)
    assert len(out) < len(text)
    assert out.startswith("A" * 6000)
    assert out.endswith("A" * 2000)
    assert "中略" in out
    assert _clip_head_tail("短原文") == "短原文"
    assert _clip_head_tail(None) == ""


def test_safe_raw_result_clips_long_text():
    text = "B" * 15000
    env = _extract_contract_safe("inspect_code", text)
    assert env and env["status"] == "partial"
    assert len(env["raw_result"]) < 8300
    assert "中略" in env["raw_result"]
    assert env["raw_result"].startswith("B" * 100)
    assert env["raw_result"].endswith("B" * 100)
    assert len(env["summary"]) == 200
