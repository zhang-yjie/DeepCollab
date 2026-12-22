# -*- coding: utf-8 -*-
"""子会话上下文护栏自测：空响应重试、失败留痕、水位告警、到线强制交卷。

纯机械单测 / FakeLLM，0 真实 LLM 调用。水位基准 llm.max_input_tokens=10000，
故告警线 10000、收尾线 20000（默认比例 0.75/0.9，均不低于 10000 下限）。
"""

import asyncio
import json
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


_CFG = {
    "permission_mode": "ask",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
    "llm": {"max_input_tokens": 10000},
    "guards": {"subtask_timeout_s": 300},
}

_CONTRACT_WITH_FINDINGS = (
    '输出恰好一个 JSON：{"status": "completed|partial|failed|blocked", '
    '"evidence": ["命令与关键输出"], "findings": [{"fact": "结论", "evidence": "证据"}]}'
)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class ScriptedLLM:
    """按脚本逐次产出事件的假 LLM；每次调用记录收到的 messages 快照。"""

    def __init__(self, script):
        self._script = list(script)
        self.calls = 0
        self.seen_messages = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.seen_messages.append([dict(m) for m in messages])
        idx = min(self.calls, len(self._script) - 1)
        self.calls += 1
        for item in self._script[idx]:
            yield item
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _cfg(**guard_overrides):
    cfg = json.loads(json.dumps(_CFG))
    cfg["guards"].update(guard_overrides)
    return cfg


def _env(cfg, llm, tmp_path, monkeypatch):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm, memory=MemoryManager(data_dir=str(tmp_path)),
        config=cfg, parent_conv_id="main", workspace=str(tmp_path),
    )
    return ws


def _run(llm, cfg, tmp_path, monkeypatch, *, output_contract="", contract_keys=None,
         initial_messages=None):
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(cfg, llm, tmp_path, monkeypatch)

    async def _inner():
        return await SubtaskTool()._stream_subtask(
            conv_id="conv_guard", task_id="task_guard",
            system_prompt="你是执行者。", goal="执行任务",
            model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="none", max_tokens=1024, tools=None,
            output_contract=output_contract,
            contract_keys=list(contract_keys or []),
            initial_messages=initial_messages,
        )

    result, usage, events, reasoning, extension, end_reason = asyncio.run(_inner())
    return {
        "ws": ws, "result": result, "usage": usage, "events": events,
        "reasoning": reasoning, "extension": extension, "end_reason": end_reason,
    }


def _bulk_initial(chars: int):
    return [
        {"role": "system", "content": "你是执行者。"},
        {"role": "user", "content": "x" * chars},
    ]


def _content_texts(msgs):
    return [str(m.get("content") or "") for m in msgs]


def test_empty_response_retried_then_completes(tmp_path, monkeypatch):
    """首轮空响应（无正文无工具调用）→ 注入重试提示并重跑本轮，第二轮正常收尾。"""
    from backend.tools.subtask_tool import _EMPTY_RESPONSE_RETRY_PROMPT

    llm = ScriptedLLM([[], [("text", "任务结果摘要")]])
    out = _run(llm, _cfg(), tmp_path, monkeypatch)

    assert out["result"] == "任务结果摘要"
    assert out["end_reason"] == ""
    assert out["extension"] is None
    assert llm.calls == 2
    assert any(_EMPTY_RESPONSE_RETRY_PROMPT in text
               for text in _content_texts(llm.seen_messages[1]))


def test_empty_response_retry_exhausted_records_reason(tmp_path, monkeypatch):
    """重试次数用尽仍为空：返回失败并如实留痕（含重试次数），不再落兜底文案。"""
    llm = ScriptedLLM([[]])
    out = _run(llm, _cfg(), tmp_path, monkeypatch)

    assert out["result"] == ""
    assert "模型空响应" in out["end_reason"]
    assert "已重试 1 次仍为空" in out["end_reason"]
    assert llm.calls == 2


def test_empty_response_retry_disabled_toolresult_message(tmp_path, monkeypatch):
    """guards.subtask_empty_response_retry=0 时首轮空响应即失败，ToolResult 带真实原因。"""
    from backend.tools.subtask_tool import SubtaskTool

    llm = ScriptedLLM([[]])
    _env(_cfg(subtask_empty_response_retry=0), llm, tmp_path, monkeypatch)
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))

    assert not r.success
    assert llm.calls == 1
    assert "模型空响应" in r.message
    assert "执行失败（无详细原因）" not in r.message


def test_context_warn_injects_prompt_once(tmp_path, monkeypatch):
    """上下文超过告警水位：注入一次收尾提示、发一次水位事件，循环继续正常执行。"""
    from backend.tools.subtask_tool import _context_watermarks, _estimate_msgs_tokens

    cfg = _cfg()
    warn_at, seal_at = _context_watermarks(cfg)
    msgs = _bulk_initial(44000)
    assert warn_at <= _estimate_msgs_tokens(msgs) < seal_at

    llm = ScriptedLLM([
        [("tool_calls", [{
            "id": "c1", "type": "function",
            "function": {"name": "file_read",
                         "arguments": json.dumps({"path": "not_exist.txt"})},
        }])],
        [("text", "任务结果摘要")],
    ])
    out = _run(llm, cfg, tmp_path, monkeypatch, initial_messages=msgs)

    assert out["result"] == "任务结果摘要"
    assert out["end_reason"] == ""
    assert out["extension"] is None
    warns = [p for p in out["ws"].sent if p.get("type") == "subtask_context_warn"]
    assert len(warns) == 1
    assert warns[0]["seal_at"] == seal_at
    injected = [t for t in _content_texts(llm.seen_messages[-1]) if "已达收尾线" in t]
    assert len(injected) == 1


def test_context_seal_forces_structured_turnin(tmp_path, monkeypatch):
    """上下文超过收尾线：立即强制交卷，契约满足时直接返回契约 JSON（不再调工具）。"""
    from backend.tools.subtask_tool import _context_watermarks, _estimate_msgs_tokens

    cfg = _cfg()
    _warn_at, seal_at = _context_watermarks(cfg)
    msgs = _bulk_initial(84000)
    assert _estimate_msgs_tokens(msgs) >= seal_at

    payload = json.dumps({
        "status": "completed", "summary": "水位收尾结论",
        "evidence": ["cmd exit 0"],
        "findings": [{"fact": "f", "evidence": "e"}],
    }, ensure_ascii=False)
    llm = ScriptedLLM([[("text", payload)]])
    out = _run(llm, cfg, tmp_path, monkeypatch,
               output_contract=_CONTRACT_WITH_FINDINGS,
               contract_keys=["evidence", "findings"],
               initial_messages=msgs)

    assert out["extension"] is None
    assert out["end_reason"] == ""
    assert '"status": "completed"' in out["result"]
    assert llm.calls == 1
    assert "【上下文水位预算已用尽】" in _content_texts(llm.seen_messages[0])[-1]


def test_context_seal_falls_back_to_extension(tmp_path, monkeypatch):
    """上下文超过收尾线但无输出契约：回退延期申请，主模型仍可带 resume 续跑。"""
    from backend.tools.subtask_tool import _context_watermarks, _estimate_msgs_tokens

    cfg = _cfg()
    _warn_at, seal_at = _context_watermarks(cfg)
    msgs = _bulk_initial(84000)
    assert _estimate_msgs_tokens(msgs) >= seal_at

    llm = ScriptedLLM([[("text", '{"status": "running", "progress": "已读3个文件", '
                                  '"reason": "需要更多时间", "estimate_s": 120}')]])
    out = _run(llm, cfg, tmp_path, monkeypatch, initial_messages=msgs)

    assert out["result"] == ""
    assert out["extension"] is not None
    assert out["extension"]["status"] == "running"
    assert llm.calls == 1
    assert "你被分配的上下文水位预算已用完" in _content_texts(llm.seen_messages[0])[-1]
    assert [p for p in out["ws"].sent if p.get("type") == "subtask_extension"]


def test_context_watermark_ratios_and_defaults():
    """水位阈值函数：按 guards 比例计算、保证 seal_at > warn_at、配置缺失回退内置默认。"""
    from backend.tools.subtask_tool import (
        _CONTEXT_INPUT_DEFAULT, _CONTEXT_SEAL_RATIO_DEFAULT, _CONTEXT_WARN_RATIO_DEFAULT,
        _CONTEXT_WATERMARK_MIN_TOKENS, _context_watermarks,
    )

    # 显式配置比例生效
    cfg = {
        "llm": {"max_input_tokens": 200000},
        "guards": {"subtask_context_warn_ratio": 0.5, "subtask_context_seal_ratio": 0.8},
    }
    warn_at, seal_at = _context_watermarks(cfg)
    assert warn_at == 100000
    assert seal_at == 160000
    assert seal_at > warn_at

    # guards 缺该键 → 回退内置默认比例（基准仍取 llm.max_input_tokens）
    d_warn, d_seal = _context_watermarks({"llm": {"max_input_tokens": 200000}})
    assert d_warn == max(_CONTEXT_WATERMARK_MIN_TOKENS,
                         int(200000 * _CONTEXT_WARN_RATIO_DEFAULT))
    assert d_seal == max(_CONTEXT_WATERMARK_MIN_TOKENS,
                         int(200000 * _CONTEXT_SEAL_RATIO_DEFAULT))
    assert d_seal > d_warn

    # 配置整体缺失 → 回退内置基准与内置比例
    n_warn, n_seal = _context_watermarks(None)
    assert n_warn == max(_CONTEXT_WATERMARK_MIN_TOKENS,
                         int(_CONTEXT_INPUT_DEFAULT * _CONTEXT_WARN_RATIO_DEFAULT))
    assert n_seal == max(_CONTEXT_WATERMARK_MIN_TOKENS,
                         int(_CONTEXT_INPUT_DEFAULT * _CONTEXT_SEAL_RATIO_DEFAULT))
    assert n_seal > n_warn

    # 非法比例（seal <= warn）→ 强制 seal_at > warn_at
    bad = {
        "llm": {"max_input_tokens": 200000},
        "guards": {"subtask_context_warn_ratio": 0.9, "subtask_context_seal_ratio": 0.1},
    }
    b_warn, b_seal = _context_watermarks(bad)
    assert b_seal > b_warn
    assert b_seal == b_warn + _CONTEXT_WATERMARK_MIN_TOKENS

    # 越界/非法比例值 → 回退内置默认（不炸、不产负数水位）
    oob = {
        "llm": {"max_input_tokens": 200000},
        "guards": {"subtask_context_warn_ratio": "x", "subtask_context_seal_ratio": 2.0},
    }
    o_warn, o_seal = _context_watermarks(oob)
    assert o_warn == int(200000 * _CONTEXT_WARN_RATIO_DEFAULT)
    assert o_seal == int(200000 * _CONTEXT_SEAL_RATIO_DEFAULT)
    assert o_seal > o_warn


def test_exhausted_by_flows_into_budget_prompts(tmp_path, monkeypatch):
    """预算耗尽交卷提示词按 exhausted_by 真实原因显示（时间/轮数/上下文水位）。"""
    from backend.tools.subtask_tool import SubtaskTool

    def _last_prompt(llm):
        return str(llm.seen_messages[-1][-1].get("content") or "")

    _msgs = [{"role": "system", "content": "你是执行者。"}]

    # 缺省 = 时间预算
    llm_t = ScriptedLLM([[("text", '{"status": "running", "progress": "p", '
                                   '"reason": "r", "estimate_s": 30}')]])
    ws_t = _env(_cfg(), llm_t, tmp_path, monkeypatch)
    ext_t = asyncio.run(SubtaskTool()._finalize_on_budget_exhausted(
        "conv_t", "task_t", _msgs, llm_t, ws_t,
        "m", "k", "http://x", "chat_completions", "deepseek", "none", 30.0))
    assert ext_t["status"] == "running"
    assert "你被分配的时间预算已用完" in _last_prompt(llm_t)

    # 轮数耗尽
    llm_r = ScriptedLLM([[("text", '{"status": "running", "progress": "p", '
                                   '"reason": "r", "estimate_s": 30}')]])
    ws_r = _env(_cfg(), llm_r, tmp_path, monkeypatch)
    asyncio.run(SubtaskTool()._finalize_on_budget_exhausted(
        "conv_r", "task_r", _msgs, llm_r, ws_r,
        "m", "k", "http://x", "chat_completions", "deepseek", "none", 30.0,
        exhausted_by="轮数"))
    assert "你被分配的轮数预算已用完" in _last_prompt(llm_r)
    assert "时间预算已用完" not in _last_prompt(llm_r)

    # 上下文水位（结构化交卷路径）
    sealed_payload = json.dumps({
        "status": "partial", "summary": "s", "evidence": ["cmd exit 0"],
        "findings": [{"fact": "f", "evidence": "e"}],
    }, ensure_ascii=False)
    llm_c = ScriptedLLM([[("text", sealed_payload)]])
    ws_c = _env(_cfg(), llm_c, tmp_path, monkeypatch)
    sealed = asyncio.run(SubtaskTool()._summarize_on_budget_exhausted(
        "conv_c", "task_c", _msgs, llm_c, ws_c,
        "m", "k", "http://x", "chat_completions", "deepseek", "none", 30.0,
        output_contract=_CONTRACT_WITH_FINDINGS,
        contract_keys=("evidence", "findings"),
        exhausted_by="上下文水位"))
    assert sealed
    assert "【上下文水位预算已用尽】" in _last_prompt(llm_c)
    assert "时间预算已用尽" not in _last_prompt(llm_c)
