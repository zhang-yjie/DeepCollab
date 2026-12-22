# -*- coding: utf-8 -*-
"""scripts/bench_long_chain.py — 差距 6（评审记录 02 §四-6①）：单会话最长链压测基准。

模拟单会话最长链（50 step × 25 tool iters 护栏上限）的耗时/token/事件数，
验证容量边界（部署边界文档 §2）并产出基准报告。

设计：
- FakeLLM：每轮固定输出一个只读工具调用（grep，0 副作用、幂等），
  达到 tool iters 上限（max_tool_iters=25）后输出文本收尾；
- 驱动：main.py chat_fsm 同款循环（step 循环，break 条件一致）；
- 采集：总耗时 / LLM 调用数 / tool 调用数 / 事件数 / token 估算（usage 累加）；
- 无真实 LLM 调用（离线、零成本）——测的是编排层与 SQLite/trace 开销，
  真实 LLM 场景在其基础上加模型延迟即可估算。

用法：python scripts/bench_long_chain.py [steps] [tool_iters]
     默认 steps=50, tool_iters=25（护栏上限，最长链）
输出：终端汇总 + backend/data/bench_report.json
"""
import asyncio
import json
import os
import sys
import tempfile
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25},
    "checkpoint": {"enabled": True, "auto_resume": False, "max_age_hours": 24, "journal_max_bytes": 1048576},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
    "trace_enabled": False,
}


class BenchLLM:
    """每轮输出 grep 工具调用，直到 tool 结果达到 tool_iters 上限后文本收尾。

    usage 模拟真实 token 量级（输入随工具结果累积增长，贴近真实长链）。
    """

    def __init__(self, tool_iters: int = 25):
        self.tool_iters = tool_iters
        self.calls = 0
        self.tool_calls_issued = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        n_tool = sum(1 for m in messages if m.get("role") == "tool")
        
        prompt = 2000 + n_tool * 120
        usage = {"prompt_tokens": prompt, "completion_tokens": 50,
                 "total_tokens": prompt + 50}
        if n_tool < self.tool_iters:
            self.tool_calls_issued += 1
            yield ("text", "")
            yield ("tool_calls", [{
                "id": f"tc-{self.calls}",
                "function": {"name": "grep",
                             "arguments": json.dumps({"pattern": "bench", "path": "."})},
            }])
        else:
            yield ("text", "压测完成：已达工具迭代上限，输出结论。")
        yield ("usage", usage)


class _Ws:
    def __init__(self):
        self.sent = []

    async def send_json(self, p):
        self.sent.append(p)

    async def receive_json(self):
        await asyncio.Event().wait()


async def run_bench(steps: int, tool_iters: int) -> dict:
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_bench_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = _Ws()
    llm = BenchLLM(tool_iters=tool_iters)

    t0 = time.perf_counter()
    total_events = 0
    for step_no in range(steps):
        msg = f"压测第 {step_no + 1} 轮：请持续完成长链任务"
        mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")
        ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
                         conv_id=conv_id, user_message=msg, workspace=tmp)
        for _ in range(60):
            await step(state, ctx, st)
            if state.abort_reason or state.gate or not state.mode:
                break
        total_events += len(ws.sent)
        ws.sent.clear()
        if state.abort_reason:
            break
    elapsed = time.perf_counter() - t0

    tokens = sum(state.tokens_by_role.values())
    return {
        "steps": step_no + 1,
        "tool_iters_per_turn": tool_iters,
        "llm_calls": llm.calls,
        "tool_calls_issued": llm.tool_calls_issued,
        "events_total": total_events,
        "elapsed_s": round(elapsed, 2),
        "tokens_total": tokens,
        "mode_end": state.mode,
        "abort": state.abort_reason,
        "ms_per_step": round(elapsed / (step_no + 1) * 1000, 1),
        "tokens_per_step": tokens // (step_no + 1) if step_no + 1 else 0,
    }


def main():
    steps = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    tool_iters = int(sys.argv[2]) if len(sys.argv) > 2 else 25
    print(f"压测：{steps} step × {tool_iters} tool iters（护栏上限）")
    report = asyncio.run(run_bench(steps, tool_iters))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    out = os.path.join(BACKEND_ROOT, "backend", "data", "bench_report.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"报告已写入: {out}")
    
    if report["abort"]:
        print("⚠ 压测中断（abort）——请检查护栏配置")
    elif report["steps"] < steps:
        print(f"⚠ 未跑满 {steps} step（实际 {report['steps']}）")
    else:
        print("✅ 最长链压测完成（无 abort、无提前退出）")


if __name__ == "__main__":
    main()
