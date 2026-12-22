# -*- coding: utf-8 -*-
"""v3.92 验收：空转守卫结果感知 + 命中宽限轮；子会话收尾轮契约容错。

事故背景（2026-09-10 会话「优化」msg 4275，task=418d0d3e6150）：
1. 空转守卫只数「相同 tool+args 次数」、不看结果是否变化——长任务续跑（每次结果
   都在变）被误判为空转，第 3 次 resume 被拦死；
2. 守卫命中即无工具收尾，模型没有换策略的机会；
3. 收尾轮 max_tokens=1024 把「已完成」的交卷 JSON 截断 → 判 running → 主模型
   反复续跑，直到撞上空转守卫。
4. 收尾轮改分段契约（首行单行 JSON 状态头 + `---RESULT---` 正文段）：状态在前、
   正文在后，截断只丢正文尾部；正文段不经 JSON 转义，长结论不再被逃逸字符拖垮。
5. 交卷轮门控按契约形状收窄：声明契约不含 status 键（read_large_file / batch_run /
   plan_review 等）时不再发起补交轮（此前模型按契约交卷 → 原文永远判不出 status →
   每单白烧一次带全量上下文的 LLM 调用）；提示词与 max_tokens 同步对齐声明契约与
   guards.subtask_contract_max_tokens。
6. 交卷轮补交输出按声明契约校验：调用方经 contract_keys 声明必需键，补交输出缺任一
   必需键或 status 不在 completed/partial/failed/blocked 内即回退原文——此前只校验
   「status 非空」，无效补交（如 {"status":"completed"} 存根）会覆盖原始输出，
   下游随即判 invalid_output_contract，原文仅供 raw_result 旁证却已丢失。
"""

import asyncio
import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from conftest import _CFG, make_env
from backend.tools.base import Tool, ToolResult


def _cfg(guards=None):
    cfg = json.loads(json.dumps(_CFG))
    cfg["permission_mode"] = "auto"
    if guards:
        cfg.setdefault("guards", {}).update(guards)
    return cfg


def _seed_probe(workspace, text):
    with open(os.path.join(workspace, "probe.txt"), "w", encoding="utf-8") as f:
        f.write(text)


class _RepeatReadLLM:
    """反复发起同一个 file_read('probe.txt') 调用；可切换目标或指定收尾轮。"""

    def __init__(self, workspace, finish_after=None, switch_after=None):
        self.workspace = workspace
        self.finish_after = finish_after
        self.switch_after = switch_after
        self.seen = []
        self.tool_counts = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        self.seen.append(list(messages))
        self.tool_counts.append(len(tools or []))
        if not tools:
            yield ("text", "（收尾）")
            yield ("usage", usage)
            return
        n_tool = sum(1 for m in messages if m.get("role") == "tool")
        if self.finish_after is not None and n_tool >= self.finish_after:
            yield ("text", "（收尾）")
            yield ("usage", usage)
            return
        path = "probe.txt"
        if self.switch_after is not None and n_tool >= self.switch_after:
            path = "probe2.txt"
        yield ("text", "")
        yield ("tool_calls", [{
            "id": "tc-%d" % n_tool,
            "type": "function",
            "function": {"name": "file_read", "arguments": json.dumps({"path": path})},
        }])
        yield ("usage", usage)


async def _run_turn(tmp, msg, llm, cfg=None):
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm, st, ws = make_env(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=cfg or _cfg(),
        conv_id=conv_id, user_message=msg, workspace=tmp,
    )
    for _ in range(14):
        await step(state, ctx, st)
        if state.abort_reason or state.gate:
            break
        if any(e.get("type") == "done" for e in ws.sent):
            break
    return state, ws, conv_id


def _guard_stats(llm):
    """返回 (首次命中时已执行的工具结果条数, 守卫回注的独立条数)。"""
    first = None
    ids = set()
    for batch in llm.seen:
        tools = [m for m in batch if m.get("role") == "tool"]
        guard = [m for m in tools if "检测到重复调用" in (m.get("content") or "")]
        for m in guard:
            ids.add(m.get("tool_call_id"))
        if guard and first is None:
            first = len(tools) - len(guard)
    return first, len(ids)


def _executed(ws, name="file_read"):
    return sum(
        1 for e in ws.sent
        if e.get("type") == "tool_event" and e.get("name") == name and e.get("status") == "done"
    )


def _grace_injected(llm):
    return any(
        "立刻换策略" in (m.get("content") or "")
        for batch in llm.seen for m in batch if m.get("role") == "user"
    )


class _ResumeProbeTool(Tool):
    """测试用只读探针工具：接受 resume 参数，记录被调用次数。"""

    name = "resume_probe"
    description = "测试用续跑探针"
    parameters = {
        "type": "object",
        "properties": {"resume": {"type": "object"}},
    }
    permissions = {"read"}

    def __init__(self):
        self.calls = 0

    async def execute(self, resume=None, **kwargs):
        self.calls += 1
        return ToolResult(success=True, message="继续推进", data={"round": self.calls})


class _ResumeCallLLM:
    """反复发起同一个续跑调用（args.resume 固定），第 6 次调用后收尾。"""

    def __init__(self):
        self.seen = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        self.seen.append(list(messages))
        n_tool = sum(1 for m in messages if m.get("role") == "tool")
        if not tools or n_tool >= 6:
            yield ("text", "（收尾）")
            yield ("usage", usage)
            return
        yield ("text", "")
        yield ("tool_calls", [{
            "id": "tc-%d" % n_tool,
            "type": "function",
            "function": {
                "name": _ResumeProbeTool.name,
                "arguments": json.dumps({"resume": {
                    "conv_id": "9f3822d9-c4b4-4276-a378-d3039acff3bd",
                    "task_id": "418d0d3e6150",
                }}),
            },
        }])
        yield ("usage", usage)


def test_repeat_guard_cap_alignment():
    """续跑调用上限与 guards.subtask_resume_max 对齐；其余调用维持 max_repeat_tool_calls。"""
    from backend.orchestration.role_runner import _repeat_guard_cap

    guards = {"max_repeat_tool_calls": 3, "subtask_resume_max": 5}
    resume_args = {"cases": [], "resume": {"conv_id": "c", "task_id": "t"}}
    assert _repeat_guard_cap("debug_test", resume_args, guards) == 5
    assert _repeat_guard_cap("debug_test", {"cases": []}, guards) == 3
    assert _repeat_guard_cap("grep", {"pattern": "foo"}, guards) == 3
    assert _repeat_guard_cap("debug_test", {"resume": {}}, guards) == 3
    assert _repeat_guard_cap("debug_test", {"resume": None}, guards) == 3
    assert _repeat_guard_cap("debug_test", resume_args, {}) == 5
    assert _repeat_guard_cap("debug_test", resume_args, {"subtask_resume_max": 2}) == 3


def test_repeat_guard_resume_calls_aligned_with_resume_max(monkeypatch):
    """续跑调用同一 tool+args 连续 5 次不被拦截，第 6 次才拦截（不再第 3 次误杀）。"""
    from backend.tools import tool_registry

    tool = _ResumeProbeTool()
    monkeypatch.setitem(tool_registry._tools, _ResumeProbeTool.name, tool)

    tmp = tempfile.mkdtemp(prefix="dc_v392_resume_")
    llm = _ResumeCallLLM()
    state, ws, _ = asyncio.run(_run_turn(tmp, "续跑任务", llm))

    assert tool.calls == 5, "续跑调用不应在第 3 次被空转守卫拦住（上限应达 5）"
    assert _guard_stats(llm)[1] == 1, "第 6 次续跑仍被上限拦截（守卫保留牙齿）"
    assert any(e.get("type") == "done" for e in ws.sent)


def test_repeat_guard_blocks_identical_results():
    """同一 tool+args 连续调用 → 第 3 次被拦截（此前仅执行 2 次），既有契约不回归。"""
    tmp = tempfile.mkdtemp(prefix="dc_v392_guard_")
    _seed_probe(tmp, "same")
    llm = _RepeatReadLLM(tmp)
    state, ws, _ = asyncio.run(_run_turn(tmp, "读取探针", llm))

    first, hits = _guard_stats(llm)
    assert first == 2, "首次命中时应有且仅有 2 次已执行的工具结果"
    assert hits >= 1
    assert any(e.get("type") == "done" for e in ws.sent)


def test_repeat_guard_grace_allows_strategy_change():
    """守卫命中后放行一轮换策略工具轮：该轮改用其他参数的工具调用可正常执行。"""
    tmp = tempfile.mkdtemp(prefix="dc_v392_grace_")
    _seed_probe(tmp, "same")
    with open(os.path.join(tmp, "probe2.txt"), "w", encoding="utf-8") as f:
        f.write("second-target")
    llm = _RepeatReadLLM(tmp, switch_after=3, finish_after=4)
    state, ws, _ = asyncio.run(_run_turn(tmp, "读取探针", llm))

    assert _grace_injected(llm), "守卫命中后应注入换策略提示"
    assert _guard_stats(llm)[1] == 1, "换策略成功不应再次命中守卫"
    assert _executed(ws) == 3, "换策略轮的工具调用应正常执行（2 次重复 + 1 次换策略）"
    assert any(e.get("type") == "done" for e in ws.sent)


def test_repeat_guard_second_hit_closes_without_tools():
    """宽限轮用完后再次命中 → 无工具收尾轮结束本轮（不无限放行）。"""
    tmp = tempfile.mkdtemp(prefix="dc_v392_grace2_")
    _seed_probe(tmp, "same")
    llm = _RepeatReadLLM(tmp)
    state, ws, _ = asyncio.run(_run_turn(tmp, "读取探针", llm))

    assert _guard_stats(llm)[1] == 2, "一次宽限后应最多两次守卫回注"
    assert _executed(ws) == 4, "宽限轮内仍受同一计数约束（2 + 2）"
    assert llm.tool_counts[-1] == 0, "收尾轮应无工具可用"
    assert any(e.get("type") == "done" for e in ws.sent)


def test_contract_max_tokens_default_and_config():
    from backend.tools.subtask_tool import _contract_max_tokens

    assert _contract_max_tokens(None) == 8192
    assert _contract_max_tokens({}) == 8192
    assert _contract_max_tokens({"guards": {}}) == 8192
    assert _contract_max_tokens({"guards": {"subtask_contract_max_tokens": 4096}}) == 4096
    assert _contract_max_tokens({"guards": {"subtask_contract_max_tokens": 1}}) == 256


def test_salvage_truncated_completed_keeps_result():
    from backend.tools.subtask_tool import _salvage_contract_payload

    text = ('{"status": "completed", "result": "用例 3/4/5 全部通过：'
            'vitest 2 文件 5 用例通过，tsc 退出码 0')
    data = _salvage_contract_payload(text)
    assert data["status"] == "completed"
    assert "tsc 退出码 0" in data["result"]


def test_salvage_truncated_running_extracts_reason():
    from backend.tools.subtask_tool import _salvage_contract_payload

    text = ('{"status": "running", "progress": "已跑通 2/5 用例", '
            '"reason": "第 3 个用例仍在调试", "estimate_s": 240')
    data = _salvage_contract_payload(text)
    assert data["status"] == "running"
    assert data["progress"] == "已跑通 2/5 用例"
    assert data["reason"] == "第 3 个用例仍在调试"
    assert data["estimate_s"] == 240


def test_salvage_without_status_returns_none():
    from backend.tools.subtask_tool import _salvage_contract_payload

    assert _salvage_contract_payload("") is None
    assert _salvage_contract_payload("抱歉，我无法给出结论") is None
    assert _salvage_contract_payload('{"progress": "x"}') is None


class _Ws:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class _FinalizeLLM:
    """首轮返回工具调用进入工具循环；收尾轮（tools=[]）返回给定文本。"""

    def __init__(self, finalize_text, delay=0.0):
        self.finalize_text = finalize_text
        self.delay = delay
        self.calls = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        self.calls.append({
            "tools": len(tools or []),
            "max_tokens": kwargs.get("max_tokens"),
            "json_mode": bool(kwargs.get("json_mode")),
        })
        if self.delay:
            await asyncio.sleep(self.delay)
        if not tools:
            yield ("content", self.finalize_text)
            yield ("usage", usage)
            return
        if len(self.calls) == 1:
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "call_1",
                "type": "function",
                "function": {"name": "file_read", "arguments": "{\"path\": \"not_exist.txt\"}"},
            }])
            yield ("usage", usage)
            return
        yield ("text", "任务结果摘要")
        yield ("usage", usage)


def _env(cfg, llm):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_v392_ext_")
    mm = MemoryManager(data_dir=tmp)
    ws = _Ws()
    set_request_context(
        ws=ws, llm_manager=llm, memory=mm, config=cfg,
        parent_conv_id="main", workspace=tmp,
    )
    return ws, tmp


def _run_subtask(cfg, llm):
    from backend.tools.subtask_tool import SubtaskTool

    _env(cfg, llm)
    return asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务", timeout_s=0.02))


@pytest.mark.parametrize("configured,expected", [(None, 8192), (4096, 4096)])
def test_finalize_round_uses_configured_max_tokens(configured, expected):
    guards = {} if configured is None else {"subtask_contract_max_tokens": configured}
    llm = _FinalizeLLM('{"status": "completed"}\n---RESULT---\nok', delay=0.05)
    _run_subtask(_cfg(guards), llm)

    finalize = [c for c in llm.calls if not c["tools"]]
    assert finalize, "预算耗尽应触发无工具收尾轮"
    assert finalize[-1]["max_tokens"] == expected
    assert finalize[-1]["json_mode"] is False, \
        "分段契约收尾轮不得开 json_mode（单 JSON 约束与自由正文段互斥）"


def test_finalize_truncated_completed_is_not_running_fallback():
    """已完成但交卷 JSON 被截断 → 仍判 completed 并回传已产出正文（不再降级 running）。"""
    llm = _FinalizeLLM(
        '{"status": "completed", "result": "用例 3/4/5 全部通过：vitest 5 passed，tsc 退出码 0',
        delay=0.05,
    )
    r = _run_subtask(_cfg(), llm)

    assert r.success is True
    assert r.data.get("status") != "extension_request"
    assert "tsc 退出码 0" in (r.data.get("result") or "")


def test_finalize_truncated_running_reports_real_reason():
    """截断的延期 JSON → 抢救出真实 progress/reason，而不是「未返回有效状态报告」。"""
    llm = _FinalizeLLM(
        '{"status": "running", "progress": "已跑通 2/5 用例", "reason": "第 3 个用例仍在调试',
        delay=0.05,
    )
    r = _run_subtask(_cfg(), llm)

    assert r.success is False
    assert r.data["status"] == "extension_request"
    assert r.data["extension_status"] == "running"
    assert r.data["extension_reason"] == "第 3 个用例仍在调试"
    assert "未返回有效状态报告" not in r.message


def test_finalize_invalid_json_keeps_running_fallback():
    """完全非法 JSON（无 status 字段）→ 保持既有 running 兜底，不误报完工。"""
    llm = _FinalizeLLM("抱歉，我还没做完", delay=0.05)
    r = _run_subtask(_cfg(), llm)

    assert r.success is False
    assert r.data["status"] == "extension_request"
    assert r.data["extension_status"] == "running"
    assert "未返回有效状态报告" in r.message


def test_parse_segmented_contract_completed_keeps_body():
    """分段契约：首行状态头 + 正文段 → completed，正文完整且不带状态头/分隔符。"""
    from backend.tools.subtask_tool import _parse_budget_contract

    body = ('结论：\n{\n  "files": ["a.py"],\n  "ok": true\n}\n'
            '引用原话 "全部通过"，行尾无转义')
    data = _parse_budget_contract('{"status": "completed"}\n---RESULT---\n' + body)

    assert data["status"] == "completed"
    assert data["result"].strip() == body.strip()
    assert "---RESULT---" not in data["result"]
    assert '"status"' not in data["result"]

    alt = _parse_budget_contract('{"status": "completed"}\nRESULT: 简版结论：全部通过')
    assert alt["result"] == "简版结论：全部通过"


def test_parse_segmented_contract_truncated_head_keeps_status():
    """状态头行被截断（正文段完好）→ 仍判 completed 并取回正文段。"""
    from backend.tools.subtask_tool import _parse_budget_contract

    text = ('{"status": "completed", "reason": "轮数预算已到\n'
            "---RESULT---\n用例 3/4/5 全部通过：vitest 5 passed，tsc 退出码 0")
    data = _parse_budget_contract(text)

    assert data["status"] == "completed"
    assert "tsc 退出码 0" in data["result"]


def test_parse_segmented_contract_running_head_fields():
    """running 头部的 progress/reason/estimate_s 正常解析，正文段不影响延期判定。"""
    from backend.tools.subtask_tool import _parse_budget_contract

    text = ('{"status": "running", "progress": "已跑通 2/5 用例", '
            '"reason": "第 3 个用例仍在调试", "estimate_s": 240}\n'
            "后续说明文字（未完工不输出正文段）")
    data = _parse_budget_contract(text)

    assert data["status"] == "running"
    assert data["progress"] == "已跑通 2/5 用例"
    assert data["reason"] == "第 3 个用例仍在调试"
    assert data["estimate_s"] == 240


def test_parse_plain_narration_still_returns_none():
    """无状态头的叙述文本 → None（调用方保持 running 兜底，不误报完工）。"""
    from backend.tools.subtask_tool import _parse_budget_contract

    assert _parse_budget_contract("") is None
    assert _parse_budget_contract("抱歉，我还没做完，请再给我一些时间") is None
    assert _parse_budget_contract('{"progress": "x"}') is None


def test_parse_legacy_single_json_unchanged():
    """旧式单 JSON（result 字段）解析行为不回归。"""
    from backend.tools.subtask_tool import _parse_budget_contract

    data = _parse_budget_contract('{"status": "completed", "result": "用例全部通过：tsc 退出码 0"}')

    assert data["status"] == "completed"
    assert data["result"] == "用例全部通过：tsc 退出码 0"


def test_finalize_segmented_completed_merges_body_into_result():
    """端到端：预算耗尽 + 分段契约完工 → 正文并入最终 result，success=True。"""
    llm = _FinalizeLLM(
        '{"status": "completed"}\n---RESULT---\n用例 3/4/5 全部通过：vitest 5 passed，tsc 退出码 0',
        delay=0.05,
    )
    r = _run_subtask(_cfg(), llm)

    assert r.success is True
    assert r.data.get("status") != "extension_request"
    assert "tsc 退出码 0" in (r.data.get("result") or "")


def test_finalize_segmented_truncated_head_keeps_completed():
    """端到端：状态头被截断但正文段完好 → 仍按完工回传，不再降级 running。"""
    llm = _FinalizeLLM(
        '{"status": "completed", "reason": "轮数预算已到\n---RESULT---\n改动 3 文件，回归全绿',
        delay=0.05,
    )
    r = _run_subtask(_cfg(), llm)

    assert r.success is True
    assert "回归全绿" in (r.data.get("result") or "")


def test_finalize_segmented_running_reports_extension():
    """端到端：分段契约 running → extension_request 且 reason 为模型申报的真实原因。"""
    llm = _FinalizeLLM(
        '{"status": "running", "progress": "已跑通 2/5 用例", '
        '"reason": "第 3 个用例仍在调试", "estimate_s": 300}',
        delay=0.05,
    )
    r = _run_subtask(_cfg(), llm)

    assert r.success is False
    assert r.data["status"] == "extension_request"
    assert r.data["extension_status"] == "running"
    assert r.data["extension_reason"] == "第 3 个用例仍在调试"
    assert r.data["estimate_s"] == 300


def _turnin_args(**overrides):
    base = dict(
        conv_id="conv_turnin",
        task_id="task_turnin",
        current_msgs=[],
        llm_manager=None,
        ws=None,
        model="m",
        api_key="k",
        base_url="b",
        api_format="chat_completions",
        provider_id="p",
        reasoning_effort="none",
        full_response="普通叙述文本",
        output_contract="",
        end_reason=None,
        contract_keys=(),
    )
    base.update(overrides)
    return base


def _contract_text(name, fallback):
    from backend.tools.semantic_tasks import _contract_or

    return _contract_or(name, fallback)


def test_contract_status_family_boundary():
    """契约族分界：仅 debug-test / explore / task-envelope 含 status 键（内置与注册表一致）。"""
    from backend.tools import semantic_tasks as st
    from backend.tools.subtask_tool import _contract_requires_status

    no_status = {
        "batch-run": st._CONTRACT_BATCH_RUN,
        "read-large-file": st._CONTRACT_READ_LARGE_FILE,
        "batch-fetch": st._CONTRACT_BATCH_FETCH,
        "install": st._CONTRACT_INSTALL_PACKAGE,
        "download": st._CONTRACT_DOWNLOAD_FILE,
        "plan-review": st._CONTRACT_PLAN_REVIEW,
        "deliverable-audit": st._CONTRACT_DELIVERABLE_AUDIT,
    }
    for name, text in no_status.items():
        assert _contract_requires_status(text) is False, name
        assert _contract_requires_status(_contract_text(name, text)) is False, name

    with_status = {
        "debug-test": st._CONTRACT_DEBUG_TEST,
        "explore": st._CONTRACT_EXPLORE,
        "task-envelope": st._CONTRACT_TASK_ENVELOPE,
    }
    for name, text in with_status.items():
        assert _contract_requires_status(text) is True, name
        assert _contract_requires_status(_contract_text(name, text)) is True, name

    assert _contract_requires_status("") is False


def test_turnin_round_skipped_for_status_less_contract(monkeypatch):
    """read_large_file 无 status 契约：原文已按契约输出 → 不再触发补交轮。"""
    from backend.tools import semantic_tasks as st
    from backend.tools.subtask_tool import SubtaskTool

    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(kwargs)
        return '{"status": "completed", "result": "不应被调用"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    raw = ('{"overview": "索引", "pages": [{"page": 1, "start_line": 1, '
           '"end_line": 40, "summary": "片段"}], "read_guide": "1-40"}')
    contract = st._contract_or("read-large-file", st._CONTRACT_READ_LARGE_FILE)
    r = asyncio.run(SubtaskTool()._maybe_turnin_contract(
        **_turnin_args(full_response=raw, output_contract=contract)
    ))

    assert r == raw
    assert calls == [], "无 status 契约不得触发补交轮 LLM 调用"


def test_turnin_round_runs_for_status_contract(monkeypatch):
    """debug-test 契约：补交轮触发、以契约文本替换原文，提示词按契约字段回传。"""
    from backend.tools import semantic_tasks as st
    from backend.tools.subtask_tool import SubtaskTool

    captured = {}

    async def fake_contract_round(self, conv_id, task_id, current_msgs, llm_manager, ws,
                                  model, api_key, base_url, api_format, provider_id,
                                  reasoning_effort, prompt, max_tokens=None, json_mode=None):
        captured["prompt"] = prompt
        captured["max_tokens"] = max_tokens
        captured["json_mode"] = json_mode
        return ('{"status": "completed", "summary": "全部通过", '
                '"cases": [{"id": "1", "description": "d1", "passed": true, '
                '"evidence": "pytest 退出码 0"}], '
                '"changed_files": [], "evidence": [], "errors": []}')

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    contract = st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST)
    r = asyncio.run(SubtaskTool()._maybe_turnin_contract(
        **_turnin_args(output_contract=contract,
                       contract_keys=st._CONTRACT_KEYS["debug_test"])
    ))

    assert r.startswith('{"status"')
    assert "输出契约" in captured["prompt"]
    assert "status 必须如实填写" not in captured["prompt"], \
        "提示词不得无条件要求契约之外的字段"
    assert "必须包含字段：status、summary、cases" in captured["prompt"]
    assert captured["max_tokens"] == 8192
    assert captured["json_mode"] is True


def test_turnin_stub_without_contract_keys_keeps_original(monkeypatch):
    """补交输出只有 status（缺 cases 等必需键）→ 原文不被覆盖（下游必拒的补交不替换原文）。"""
    from backend.tools import semantic_tasks as st
    from backend.tools.subtask_tool import SubtaskTool

    async def fake_contract_round(self, *args, **kwargs):
        return '{"status": "completed"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    contract = st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST)
    raw = "跑完 pytest 5 passed，改动 3 文件（未按契约结构化交卷）"
    r = asyncio.run(SubtaskTool()._maybe_turnin_contract(
        **_turnin_args(full_response=raw, output_contract=contract,
                       contract_keys=st._CONTRACT_KEYS["debug_test"])
    ))

    assert r == raw


def test_turnin_round_max_tokens_follows_config(monkeypatch):
    """交卷轮 max_tokens 与预算收尾轮同源：guards.subtask_contract_max_tokens 生效。"""
    from backend.core.context import config_var
    from backend.tools import semantic_tasks as st
    from backend.tools.subtask_tool import SubtaskTool

    seen = []

    async def fake_contract_round(self, *args, **kwargs):
        seen.append(kwargs.get("max_tokens"))
        return ""

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    contract = st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST)
    token = config_var.set(_cfg({"subtask_contract_max_tokens": 4096}))
    try:
        r = asyncio.run(SubtaskTool()._maybe_turnin_contract(
            **_turnin_args(output_contract=contract,
                           contract_keys=st._CONTRACT_KEYS["debug_test"])
        ))
    finally:
        config_var.reset(token)

    assert r == "普通叙述文本", "补交轮空输出 → 回退原文"
    assert seen == [4096, 4096], "空输出不是截断，重试不抬 max_tokens（只按同一预算再问一次）"
