"""side_chat 侧边咨询：messages 组装 / 草稿快照 / 流式增量 / 只读工具循环 / 错误回推。

覆盖用例：
1. build_messages 首条 system（含只读/不编造/未核实约束）、次条含锚点的主会话快照、其后为侧边历史
2. 会话不存在或侧边历史为空 → 回推 side_chat_error 且不抛异常
3. 主会话流式生成中（draft_registry 有草稿）→ build_snapshot 含草稿内容
4. 流式期间推理/正文按 kind 推送 side_chat_delta，结束回推 side_chat_done（正文完整、含模型与锚点）
5. stream_error 上抛 LLMStreamError；正文为空先注入提示重试，仍为空回推明确兜底提示
6. 输出上限取配置 llm.max_tokens，缺失或非法时用兜底值
7. 工具清单只含白名单只读工具（不含 apply_patch/command/debug_test/plan 等）
8. 工具轮执行白名单工具、结果以 tool_result 包裹回填，收尾轮正文推送 side_chat_done
9. 白名单外工具调用被拒绝，原工具不执行
10. 工具轮数达上限后收尾轮以空工具列表强制收尾
11. 工具执行期间 contextvars 已绑定 workspace 与会话 id
12. web_search 跟随「DeepSeek 网页搜索」开关：关闭时不在工具列表、调用被拒；开启时正常执行
13. 咨询窗口「工具」开关：缺省或 False 时不装配工具并追加未开启说明，硬发 tool_calls 一律被拒；True 时按白名单装配
14. 收尾轮请求不带工具、追加「工具轮次已用尽」提示，该轮请求的工具一律不执行
15. 收尾轮正文为空时用上一轮正文兜底，不因收尾轮只思考而丢失回答
16. 用户中途停止（任务被取消）时不回推 side_chat_done，任务以取消结束
17. 上下文压缩阈值取 llm.max_input_tokens 的 80%，缺失/非法回退默认
18. 咨询自积累内容超阈值后自动压缩到 2000 token 以内，主对话快照原样保留、当前提问保留
19. 摘要不可用时降级压缩（丢弃旧内容并显式标注），仍不超 2000 token
"""

import asyncio
import json
import os

from backend.orchestration import draft_registry
from backend.orchestration.side_chat import (
    SIDE_CHAT_COMPACT_DEFAULT_INPUT,
    SIDE_CHAT_COMPACT_RATIO,
    SIDE_CHAT_COMPACT_TARGET_TOKENS,
    SIDE_CHAT_EMPTY_NOTE,
    SIDE_CHAT_EMPTY_RETRY,
    SIDE_CHAT_EMPTY_RETRY_PROMPT,
    SIDE_CHAT_FALLBACK_MAX_TOKENS,
    SIDE_CHAT_TOOL_NAMES,
    SIDE_CHAT_TOOL_ROUNDS,
    SIDE_CHAT_TRUNCATED_NOTE,
    SIDE_CHAT_TRUNCATED_RETRY_PROMPT,
    SNAPSHOT_ACK,
    accumulated_tokens,
    build_messages,
    build_side_chat_tools,
    build_snapshot,
    build_system_prompt,
    compact_threshold,
    exceeds_compact_threshold,
    handle_side_chat,
    resolve_max_tokens,
    run_side_chat,
    stream_side_chat,
)
from backend.tools import tool_registry
from backend.tools.base import Tool, ToolResult


class FakeMemory:
    """最小 memory 假对象：只提供 side_chat 读取用到的接口。"""

    def __init__(self, messages=None):
        self._messages = list(messages or [])
        self.calls = []

    def get_messages(self, conv_id):
        self.calls.append(conv_id)
        return [dict(m) for m in self._messages]

    def get_role_overrides(self, conv_id):
        return {}


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:
    """最小 llm_manager 假对象：按轮次产出事件序列（每次调用消费一轮，用尽后返回空）。"""

    def __init__(self, rounds):
        self.rounds = [list(events) for events in rounds]
        self.calls = []

    async def stream_chat_with_tools(self, **kwargs):
        self.calls.append(kwargs)
        events = self.rounds.pop(0) if self.rounds else []
        for evt in events:
            yield evt


class StubReadTool(Tool):
    """白名单内只读假工具：记录入参，返回固定结果（避免测试依赖真实文件系统）。"""

    name = "glob"
    description = "测试用只读假工具"
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return ToolResult(success=True, message="假工具结果", data={"hits": ["a.py"]})


class StubWebSearchTool(Tool):
    """web_search 假工具：只在开关开启时允许被调用。"""

    name = "web_search"
    description = "测试用搜索假工具"
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}}

    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return ToolResult(success=True, message="搜索结果：示例站点")


def tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def tool_messages(llm_call: dict) -> list[dict]:
    return [m for m in llm_call["messages"] if m.get("role") == "tool"]


def delta_events(ws):
    return [p for p in ws.sent if p["type"] == "side_chat_delta"]


def stored_messages():
    return [
        {"id": 3, "role": "user", "speaker": "", "content": "主会话问题"},
        {"id": 4, "role": "main", "speaker": "main", "content": "主会话回答"},
        {"id": 5, "role": "main", "speaker": "main", "content": "   "},
    ]


def test_build_messages_order_and_constraints():
    memory = FakeMemory(stored_messages())
    snapshot, anchor_id = build_snapshot(memory, "c1")
    assert anchor_id == 5
    assert "截至消息 #5" in snapshot
    assert "主会话回答" in snapshot

    system_prompt = build_system_prompt()
    for keyword in ("只读", "不得编造", "未核实"):
        assert keyword in system_prompt, f"system prompt 缺少约束句：{keyword}"

    history = [{"role": "user", "content": "侧边问题"}]
    messages = build_messages(history, system_prompt, snapshot)

    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == system_prompt
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == snapshot
    assert "截至消息 #" in messages[1]["content"]
    assert messages[2] == {"role": "assistant", "content": SNAPSHOT_ACK}
    assert messages[3:] == history


def test_snapshot_includes_streaming_draft():
    conv_id = "conv-draft"
    memory = FakeMemory([])
    before = build_snapshot(memory, conv_id)[0]
    assert "正文草稿内容" not in before

    draft_registry.register(conv_id, lambda: ("正文草稿内容", "思考草稿内容"))
    try:
        snapshot, anchor_id = build_snapshot(memory, conv_id)
        assert snapshot.strip()
        assert "正文草稿内容" in snapshot
        assert "正文生成中" in snapshot
        assert "思考草稿内容" in snapshot
        assert anchor_id == 0

        messages = build_messages([], build_system_prompt(), snapshot)
        assert "正文草稿内容" in messages[1]["content"]
    finally:
        draft_registry.unregister(conv_id)

    assert draft_registry.get_entry(conv_id) is None
    assert "正文草稿内容" not in build_snapshot(memory, conv_id)[0]


def test_error_when_history_empty():
    ws = FakeWebSocket()
    msg = {"conversation_id": "c1", "req_id": "req-empty", "messages": []}
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(stored_messages()), object()))
    assert len(ws.sent) == 1
    payload = ws.sent[-1]
    assert payload["type"] == "side_chat_error"
    assert payload["conversation_id"] == "c1"
    assert payload["req_id"] == "req-empty"
    assert payload["content"]


def test_error_when_conversation_missing():
    ws = FakeWebSocket()
    msg = {"req_id": "req-noconv", "messages": [{"role": "user", "content": "问题"}]}
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), object()))
    assert len(ws.sent) == 1
    assert ws.sent[-1]["type"] == "side_chat_error"


def test_error_when_conversation_unknown_and_stream_fails(monkeypatch):
    ws = FakeWebSocket()

    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([[("stream_error", "会话不存在")]])
    msg = {
        "conversation_id": "conv-missing",
        "req_id": "req-missing",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}))
    assert len(ws.sent) == 1
    payload = ws.sent[-1]
    assert payload["type"] == "side_chat_error"
    assert payload["conversation_id"] == "conv-missing"


def test_stream_side_chat_pushes_reasoning_and_content_deltas():
    ws = FakeWebSocket()
    thinking = "思" * 300
    answer = "答" * 300
    llm = FakeLLM([[
        ("reasoning_start", None),
        ("reasoning", thinking),
        ("reasoning_end", None),
        ("content", answer),
        ("text", answer),
        ("usage", {}),
    ]])
    text, reasoning, tool_calls = asyncio.run(stream_side_chat(
        ws, "c1", "req-1", llm, [{"role": "user", "content": "问题"}], 4096,
        ("m1", "k", "u", "chat_completions", ""),
    ))
    assert text == answer
    assert reasoning == thinking
    assert tool_calls == []
    deltas = delta_events(ws)
    assert [p["kind"] for p in deltas] == ["reasoning", "content"]
    assert "".join(p["delta"] for p in deltas if p["kind"] == "reasoning") == thinking
    assert "".join(p["delta"] for p in deltas if p["kind"] == "content") == answer
    assert all(p["req_id"] == "req-1" and p["conversation_id"] == "c1" for p in deltas)
    assert llm.calls[0]["max_tokens"] == 4096


def test_stream_side_chat_raises_on_stream_error():
    from backend.memory.llm_call import LLMStreamError

    ws = FakeWebSocket()
    llm = FakeLLM([[("content", "半句"), ("stream_error", "连接中断")]])
    try:
        asyncio.run(stream_side_chat(
            ws, "c1", "req-2", llm, [], 1024, ("m", "k", "u", "chat_completions", ""),
        ))
    except LLMStreamError as exc:
        assert "连接中断" in str(exc)
    else:
        raise AssertionError("stream_error 应上抛 LLMStreamError")
    assert "".join(p["delta"] for p in delta_events(ws)) == "半句"


def test_handle_side_chat_pushes_delta_then_done(monkeypatch):
    ws = FakeWebSocket()
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([[("reasoning", "想法"), ("content", "答案"), ("text", "答案")]])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-3",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(stored_messages()), llm, {"llm": {"max_tokens": 4096}}))
    assert [p["type"] for p in ws.sent] == ["side_chat_delta", "side_chat_delta", "side_chat_done"]
    assert [p["kind"] for p in delta_events(ws)] == ["reasoning", "content"]
    done = ws.sent[-1]
    assert done["content"] == "答案"
    assert done["model"] == "m1"
    assert done["role"] == "main"
    assert done["anchor_msg_id"] == 5
    assert done["reasoning_chars"] == 2
    assert llm.calls[0]["max_tokens"] == 4096


def test_handle_side_chat_gives_note_when_body_still_empty(monkeypatch):
    ws = FakeWebSocket()
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([[("reasoning", "只有思考没有正文")]])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-4",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}))
    assert [p["type"] for p in ws.sent] == ["side_chat_delta", "side_chat_done"]
    assert len(llm.calls) == 1 + SIDE_CHAT_EMPTY_RETRY
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == SIDE_CHAT_EMPTY_NOTE
    assert llm.calls[1]["messages"][-1] == {
        "role": "system", "content": SIDE_CHAT_EMPTY_RETRY_PROMPT}


def test_handle_side_chat_retry_recovers_from_pure_thinking(monkeypatch):
    ws = FakeWebSocket()
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([
        [("reasoning", "只有思考没有正文")],
        [("content", "重试后的答案")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-4-retry",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}))
    assert len(llm.calls) == 2
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "重试后的答案"


def test_handle_side_chat_retries_when_truncated_empty(monkeypatch):
    ws = FakeWebSocket()
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([
        [("reasoning", "很长很长的思考"), ("finish_reason", "length")],
        [("content", "压缩后的结论")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-truncated",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}))
    assert len(llm.calls) == 2
    assert llm.calls[1]["messages"][-1] == {
        "role": "system", "content": SIDE_CHAT_TRUNCATED_RETRY_PROMPT}
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "压缩后的结论"


def test_handle_side_chat_gives_truncated_note(monkeypatch):
    ws = FakeWebSocket()
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")
    llm = FakeLLM([[("reasoning", "思考"), ("truncated", True)]] * (1 + SIDE_CHAT_EMPTY_RETRY))
    msg = {
        "conversation_id": "c1",
        "req_id": "req-truncated-note",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}))
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == SIDE_CHAT_TRUNCATED_NOTE


def test_resolve_max_tokens_reads_config_with_fallback():
    assert resolve_max_tokens({"llm": {"max_tokens": 4096}}) == 4096
    assert resolve_max_tokens({}) == SIDE_CHAT_FALLBACK_MAX_TOKENS
    assert resolve_max_tokens(None) == SIDE_CHAT_FALLBACK_MAX_TOKENS
    assert resolve_max_tokens({"llm": {"max_tokens": "abc"}}) == SIDE_CHAT_FALLBACK_MAX_TOKENS
    assert resolve_max_tokens({"llm": {"max_tokens": -5}}) == SIDE_CHAT_FALLBACK_MAX_TOKENS


def test_run_side_chat_swallows_exception(monkeypatch):
    from backend.orchestration.side_chat import run_side_chat

    async def boom(*args, **kwargs):
        raise RuntimeError("组装失败")

    monkeypatch.setattr("backend.orchestration.side_chat.handle_side_chat", boom)
    asyncio.run(run_side_chat(None, {"conversation_id": "c9"}, None, None))


def patch_creds(monkeypatch):
    monkeypatch.setattr(
        "backend.orchestration.side_chat.resolve_creds",
        lambda *args, **kwargs: ("m1", "k", "u", "chat_completions", ""),
    )
    monkeypatch.setattr("backend.orchestration.side_chat.build_system_prompt", lambda: "系统提示")


def test_build_side_chat_tools_only_whitelist():
    from backend.tools.base import strip_tool_prefix

    names = [strip_tool_prefix(schema["function"]["name"]) for schema in build_side_chat_tools()]
    assert names
    assert set(names) <= set(SIDE_CHAT_TOOL_NAMES)
    for banned in (
        "apply_patch", "command", "debug_test", "install_package", "download_file",
        "subtask", "batch_subtasks", "explore", "plan", "step_done", "cleanup_temp",
        "image_generate", "vision_analyze", "skill_start", "experience_draft",
    ):
        assert banned not in names, f"侧边咨询不应装配工具：{banned}"


def test_web_search_tools_follow_deepseek_switch():
    from backend.tools.base import strip_tool_prefix

    off = [strip_tool_prefix(schema["function"]["name"]) for schema in build_side_chat_tools({})]
    on = [strip_tool_prefix(schema["function"]["name"]) for schema in build_side_chat_tools(
        {"web_search": {"deepseek_enabled": True}})]
    assert "web_search" not in off
    assert "web_fetch" in off
    assert "web_search" in on
    assert set(on) - {"web_search"} == set(off)


def test_web_search_call_rejected_when_switch_off(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubWebSearchTool()
    monkeypatch.setitem(tool_registry._tools, "web_search", stub)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_web_off", "web_search", {"query": "最新版本"})])],
        [("content", "网页搜索未开启，无法核实最新版本")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-web-off",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert stub.calls == []
    from backend.tools.base import strip_tool_prefix

    assert "web_search" not in [strip_tool_prefix(s["function"]["name"])
                                for s in llm.calls[0]["tools"]]
    content = tool_messages(llm.calls[1])[0]["content"]
    assert "未开启" in content
    assert ws.sent[-1]["type"] == "side_chat_done"


def test_web_search_call_executes_when_switch_on(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubWebSearchTool()
    monkeypatch.setitem(tool_registry._tools, "web_search", stub)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_web_on", "web_search", {"query": "最新版本"})])],
        [("content", "查到结果")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-web-on",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    cfg = {"web_search": {"deepseek_enabled": True, "deepseek_api_key": "sk-test"}}
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, cfg, workspace="C:\\side-chat-ws"))
    assert stub.calls and stub.calls[0]["query"] == "最新版本"
    assert stub.calls[0]["__config__"]["web_search"]["deepseek_enabled"] is True
    from backend.tools.base import strip_tool_prefix

    assert "web_search" in [strip_tool_prefix(s["function"]["name"])
                            for s in llm.calls[0]["tools"]]
    assert "搜索结果" in tool_messages(llm.calls[1])[0]["content"]
    assert ws.sent[-1]["content"] == "查到结果"


def test_tool_round_executes_tool_and_feeds_result(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("content", "我先查一下"), ("tool_calls", [tool_call("call_1", "glob", {"pattern": "*.py"})])],
        [("content", "答案是 a.py"), ("text", "答案是 a.py")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-tool",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(
        ws, msg, FakeMemory(stored_messages()), llm, {}, workspace="C:\\side-chat-ws",
    ))
    assert len(llm.calls) == 2
    assert stub.calls and stub.calls[0]["pattern"] == "*.py"
    assert stub.calls[0]["__conv_id__"] == "c1"
    tool_msgs = tool_messages(llm.calls[1])
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_call_id"] == "call_1"
    assert "<tool_result>" in tool_msgs[0]["content"]
    assert "假工具结果" in tool_msgs[0]["content"]
    assert llm.calls[0]["tools"] and llm.calls[1]["tools"]
    done = ws.sent[-1]
    assert done["type"] == "side_chat_done"
    assert done["content"] == "答案是 a.py"
    assert [p["kind"] for p in delta_events(ws)] == ["content", "content"]


def test_tool_outside_whitelist_is_rejected(monkeypatch):
    patch_creds(monkeypatch)
    executed = []

    class CommandStub(Tool):
        name = "command"

        async def execute(self, **kwargs):
            executed.append(kwargs)
            return ToolResult(success=True, message="不应被调用")

    monkeypatch.setitem(tool_registry._tools, "command", CommandStub())
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_cmd", "command", {"command": "dir"})])],
        [("content", "我无法执行命令，但可以读文件")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-denied",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert executed == []
    tool_msgs = tool_messages(llm.calls[1])
    assert len(tool_msgs) == 1
    assert "只读工具" in tool_msgs[0]["content"]
    assert "success" in tool_msgs[0]["content"]
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "我无法执行命令，但可以读文件"


def test_tool_loop_capped_at_max_rounds(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    rounds = [
        [("tool_calls", [tool_call(f"call_{i}", "glob", {"pattern": str(i)})])]
        for i in range(SIDE_CHAT_TOOL_ROUNDS)
    ]
    rounds.append([("content", "收尾答案")])
    llm = FakeLLM(rounds)
    ws = FakeWebSocket()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-cap",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert len(llm.calls) == SIDE_CHAT_TOOL_ROUNDS + 1
    assert all(call["tools"] for call in llm.calls[:-1])
    assert llm.calls[-1]["tools"] == []
    assert len(stub.calls) == SIDE_CHAT_TOOL_ROUNDS
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "收尾答案"


def test_final_round_disables_tools_and_ignores_tool_calls(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    rounds = [
        [("tool_calls", [tool_call(f"call_{i}", "glob", {"pattern": str(i)})])]
        for i in range(SIDE_CHAT_TOOL_ROUNDS)
    ]
    rounds.append([
        ("content", "收尾答案"),
        ("tool_calls", [tool_call("call_final", "glob", {"pattern": "final"})]),
    ])
    llm = FakeLLM(rounds)
    ws = FakeWebSocket()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-final",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert len(llm.calls) == SIDE_CHAT_TOOL_ROUNDS + 1
    assert all(call["tools"] for call in llm.calls[:-1])
    assert llm.calls[-1]["tools"] == []
    assert "工具轮次已用尽" in llm.calls[-1]["messages"][-1]["content"]
    assert len(stub.calls) == SIDE_CHAT_TOOL_ROUNDS
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "收尾答案"


def test_final_round_falls_back_to_previous_text(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    rounds = [
        [
            ("content", f"中间结论{i}"),
            ("tool_calls", [tool_call(f"call_{i}", "glob", {"pattern": str(i)})]),
        ]
        for i in range(SIDE_CHAT_TOOL_ROUNDS)
    ]
    rounds.append([("tool_calls", [tool_call("call_final", "glob", {"pattern": "final"})])])
    llm = FakeLLM(rounds)
    ws = FakeWebSocket()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-final-fallback",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert llm.calls[-1]["tools"] == []
    assert len(stub.calls) == SIDE_CHAT_TOOL_ROUNDS
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == f"中间结论{SIDE_CHAT_TOOL_ROUNDS - 1}"


def test_final_round_retries_when_body_empty(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    rounds = [
        [("tool_calls", [tool_call(f"call_{i}", "glob", {"pattern": str(i)})])]
        for i in range(SIDE_CHAT_TOOL_ROUNDS)
    ]
    rounds.append([("reasoning", "收尾轮只有思考")])
    rounds.append([("content", "重试后的收尾答案")])
    llm = FakeLLM(rounds)
    ws = FakeWebSocket()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-final-empty",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert len(llm.calls) == SIDE_CHAT_TOOL_ROUNDS + 2
    assert llm.calls[-1]["tools"] == []
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "重试后的收尾答案"


def test_final_round_gives_note_when_body_still_empty(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    rounds = [
        [("tool_calls", [tool_call(f"call_{i}", "glob", {"pattern": str(i)})])]
        for i in range(SIDE_CHAT_TOOL_ROUNDS)
    ]
    rounds.extend([[("reasoning", "收尾轮只有思考")]] * (1 + SIDE_CHAT_EMPTY_RETRY))
    llm = FakeLLM(rounds)
    ws = FakeWebSocket()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-final-empty-note",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert len(llm.calls) == SIDE_CHAT_TOOL_ROUNDS + 1 + SIDE_CHAT_EMPTY_RETRY
    assert llm.calls[-1]["tools"] == []
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == SIDE_CHAT_EMPTY_NOTE


def test_tool_execution_binds_contextvars(monkeypatch):
    from backend.core.context import parent_conv_id_var, workspace_var

    seen = {}

    class CtxTool(Tool):
        name = "glob"

        async def execute(self, **kwargs):
            seen["conv"] = parent_conv_id_var.get()
            seen["workspace"] = workspace_var.get()
            return ToolResult(success=True, message="ok")

    patch_creds(monkeypatch)
    monkeypatch.setitem(tool_registry._tools, "glob", CtxTool())
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_ctx", "glob", {})])],
        [("content", "完成")],
    ])
    workspace = os.path.join(os.getcwd(), "data")
    msg = {
        "conversation_id": "c1",
        "req_id": "req-ctx",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    try:
        asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace=workspace))
    finally:
        workspace_var.set(None)
        parent_conv_id_var.set(None)
    assert seen["conv"] == "c1"
    assert seen["workspace"] == os.path.abspath(workspace)


def test_tools_off_by_default_when_flag_missing(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    ws = FakeWebSocket()
    llm = FakeLLM([[("content", "据我所知，没有工具可用")]])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-default-off",
        "messages": [{"role": "user", "content": "问题"}],
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert llm.calls[0]["tools"] == []
    assert "未开启工具" in llm.calls[0]["messages"][0]["content"]
    assert stub.calls == []
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "据我所知，没有工具可用"


def test_tools_on_gets_whitelist_without_off_note(monkeypatch):
    patch_creds(monkeypatch)
    ws = FakeWebSocket()
    llm = FakeLLM([[("content", "回答")]])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-default-on",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    from backend.tools.base import strip_tool_prefix

    names = [strip_tool_prefix(schema["function"]["name"]) for schema in llm.calls[0]["tools"]]
    assert names
    assert set(names) <= set(SIDE_CHAT_TOOL_NAMES)
    assert "web_search" not in names
    assert "未开启工具" not in llm.calls[0]["messages"][0]["content"]


def test_tools_off_rejects_tool_calls(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_off", "glob", {"pattern": "*.py"})])],
        [("content", "只能基于已有信息回答")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-off-reject",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": False,
    }
    asyncio.run(handle_side_chat(ws, msg, FakeMemory(), llm, {}, workspace="C:\\side-chat-ws"))
    assert stub.calls == []
    assert llm.calls[0]["tools"] == []
    tool_msgs = tool_messages(llm.calls[1])
    assert len(tool_msgs) == 1
    assert "未开启工具" in tool_msgs[0]["content"]
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "只能基于已有信息回答"


class HangingLLM:
    """首轮吐一段正文后挂起，模拟用户中途停止。"""

    def __init__(self):
        self.started = asyncio.Event()

    async def stream_chat_with_tools(self, **kwargs):
        yield ("content", "部分结论")
        self.started.set()
        await asyncio.sleep(3600)


def test_run_side_chat_stops_without_done_event(monkeypatch):
    patch_creds(monkeypatch)
    ws = FakeWebSocket()
    llm = HangingLLM()
    msg = {
        "conversation_id": "c1",
        "req_id": "req-stop",
        "messages": [{"role": "user", "content": "问题"}],
    }

    async def scenario():
        task = asyncio.create_task(run_side_chat(ws, msg, FakeMemory(), llm, {}))
        await asyncio.wait_for(llm.started.wait(), timeout=5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return task

    task = asyncio.run(scenario())
    assert task.cancelled()
    assert [p["type"] for p in ws.sent if p["type"] != "side_chat_delta"] == []


def test_compact_threshold_uses_eighty_percent_of_max_input_tokens():
    default_threshold = int(SIDE_CHAT_COMPACT_DEFAULT_INPUT * SIDE_CHAT_COMPACT_RATIO)
    assert compact_threshold({}) == default_threshold
    assert compact_threshold(None) == default_threshold
    assert compact_threshold({"llm": {"max_input_tokens": 10000}}) == 8000
    assert compact_threshold({"llm": {"max_input_tokens": "abc"}}) == default_threshold
    assert compact_threshold({"llm": {"max_input_tokens": 0}}) == default_threshold
    assert compact_threshold({"llm": {"max_input_tokens": 200}}) == 1000


def test_exceeds_compact_threshold_skips_prefix_and_small_context():
    small = [{"role": "user", "content": "问题"}]
    assert exceeds_compact_threshold(small, 0, 1000) is False
    assert exceeds_compact_threshold(small, 1, 1000) is False
    big = [{"role": "system", "content": "提示"}, {"role": "user", "content": "字" * 4000}]
    assert exceeds_compact_threshold(big, 1, 1000) is True
    assert exceeds_compact_threshold(big, 2, 1000) is False


class StubHugeTool(Tool):
    """返回超大结果的只读假工具：用于触发上下文压缩。"""

    name = "file_read"
    description = "测试用超大结果工具"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return ToolResult(success=True, message="超大工具结果" * 2000)


def compact_message(messages):
    for message in messages[3:]:
        if message.get("role") == "system" and "较早咨询记录已压缩" in str(message.get("content")):
            return message
    return None


def test_compacts_accumulated_context_when_threshold_reached(monkeypatch):
    patch_creds(monkeypatch)
    huge = StubHugeTool()
    monkeypatch.setitem(tool_registry._tools, "file_read", huge)
    summarize_calls = []

    async def fake_summary(dropped, llm_manager, config):
        summarize_calls.append(list(dropped))
        return "摘要：" + "要点" * 5000

    monkeypatch.setattr("backend.orchestration.side_chat._summarize_dropped", fake_summary)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_big", "file_read", {"path": "a.py"})])],
        [("content", "结论")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-compact",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    cfg = {"llm": {"max_input_tokens": 2000}}
    asyncio.run(handle_side_chat(
        ws, msg, FakeMemory(stored_messages()), llm, cfg, workspace="C:\\side-chat-ws",
    ))
    assert summarize_calls
    dropped = summarize_calls[0]
    assert any(m.get("role") == "tool" for m in dropped)
    second = llm.calls[1]["messages"]
    assert second[0]["role"] == "system"
    assert second[1]["content"].startswith("以下是主对话内容")
    assert "主会话回答" in second[1]["content"]
    assert second[2] == {"role": "assistant", "content": SNAPSHOT_ACK}
    note = compact_message(second)
    assert note is not None
    assert "主对话上下文未受影响" in note["content"]
    assert second[-1] == {"role": "user", "content": "问题"}
    assert accumulated_tokens(second, 3) <= SIDE_CHAT_COMPACT_TARGET_TOKENS
    assert ws.sent[-1]["type"] == "side_chat_done"
    assert ws.sent[-1]["content"] == "结论"


def test_compact_degrades_when_summary_unavailable(monkeypatch):
    patch_creds(monkeypatch)
    huge = StubHugeTool()
    monkeypatch.setitem(tool_registry._tools, "file_read", huge)

    async def no_summary(dropped, llm_manager, config):
        return ""

    monkeypatch.setattr("backend.orchestration.side_chat._summarize_dropped", no_summary)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_big", "file_read", {"path": "a.py"})])],
        [("content", "降级结论")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-compact-degrade",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(
        ws, msg, FakeMemory(stored_messages()), llm,
        {"llm": {"max_input_tokens": 2000}}, workspace="C:\\side-chat-ws",
    ))
    second = llm.calls[1]["messages"]
    note = compact_message(second)
    assert note is not None
    assert "已丢弃" in note["content"]
    assert second[-1] == {"role": "user", "content": "问题"}
    assert accumulated_tokens(second, 3) <= SIDE_CHAT_COMPACT_TARGET_TOKENS
    assert ws.sent[-1]["content"] == "降级结论"


def test_skips_compact_below_threshold(monkeypatch):
    patch_creds(monkeypatch)
    stub = StubReadTool()
    monkeypatch.setitem(tool_registry._tools, "glob", stub)

    async def fake_summary(dropped, llm_manager, config):
        raise AssertionError("未达阈值不应触发压缩")

    monkeypatch.setattr("backend.orchestration.side_chat._summarize_dropped", fake_summary)
    ws = FakeWebSocket()
    llm = FakeLLM([
        [("tool_calls", [tool_call("call_small", "glob", {"pattern": "*.py"})])],
        [("content", "结论")],
    ])
    msg = {
        "conversation_id": "c1",
        "req_id": "req-no-compact",
        "messages": [{"role": "user", "content": "问题"}],
        "tools": True,
    }
    asyncio.run(handle_side_chat(
        ws, msg, FakeMemory(stored_messages()), llm, {}, workspace="C:\\side-chat-ws",
    ))
    second = llm.calls[1]["messages"]
    assert compact_message(second) is None
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user", "assistant", "tool"]
    assert ws.sent[-1]["content"] == "结论"
