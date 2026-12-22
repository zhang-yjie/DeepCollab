# -*- coding: utf-8 -*-
"""推理档位（reasoning_effort）链路测试：输入框工具栏 → chat 消息 → FsmContext → role_runner → LLM 参数。

覆盖（v3.25）：
- `llm/client.py:_build_reasoning_kwargs` 翻译：deepseek 系 none/low/high/max → thinking 参数；
  非 deepseek 系静默不生效（避免兼容端点 400）；空/非法档位 → 不干预（{}）。
- fsm solo 链路：`FsmContext.reasoning_effort`（来自 chat 消息字段）透传到 LLM 调用 kwargs；
  空档位 → 既有语义 `ctx.reasoning_effort or "high"` = 全局默认 high。
"""
import asyncio
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "upgrade_to_collab_ctx_chars": 20000,
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
        "subtask_timeout_s": 60,
        "subtask_max_tool_iters": 15,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}





def test_kwargs_deepseek_efforts():
    from backend.llm.client import _build_reasoning_kwargs

    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "none") == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "low") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "high") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "max") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}}


def test_kwargs_empty_or_invalid_noop():
    """'' / None / 非法档位 → 空 dict（不干预，保持 provider 默认）。"""
    from backend.llm.client import _build_reasoning_kwargs

    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "") == {}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", None) == {}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "ultra") == {}


def test_kwargs_non_deepseek_silent():
    """非 deepseek 系模型（GLM/Kimi 等）：档位静默不生效（§12#1，避免未知参数 400）；
    responses 端点透传原生 reasoning.effort。"""
    from backend.llm.client import _build_reasoning_kwargs

    assert _build_reasoning_kwargs("chat_completions", "glm-4.5", "max") == {}
    assert _build_reasoning_kwargs("responses", "some-responses-model", "high") == {
        "reasoning": {"effort": "high"}}





def _custom_providers(key="thinking_level", options=("low", "high", "max"), default="high"):
    return [{
        "id": "glm-custom",
        "api_format": "chat_completions",
        "models": [
            {"name": "glm-5.2", "reasoning": {"key": key, "options": list(options), "default": default}},
            {"name": "plain-model"},
        ],
    }]


def test_kwargs_custom_reasoning_config():
    """模型自定义推理档位入参：按 key 走 extra_body；显式档位在 options 内 → 发该值；
    未选/空 → 发 default。"""
    from backend.llm.client import _build_reasoning_kwargs

    provs = _custom_providers()
    
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "glm-custom", provs) == {
        "extra_body": {"thinking_level": "high"}}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "max", "glm-custom", provs) == {
        "extra_body": {"thinking_level": "max"}}
    
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "", "glm-custom", provs) == {
        "extra_body": {"thinking_level": "high"}}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", None, "glm-custom", provs) == {
        "extra_body": {"thinking_level": "high"}}
    
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "none", "glm-custom", provs) == {
        "extra_body": {"thinking_level": "high"}}


def test_kwargs_custom_reasoning_not_leak():
    """自定义推理档位入参只对配置了 reasoning 的模型生效：同 provider 其他模型 /
    未配置 provider 的模型走内置规则（零回归）。"""
    from backend.llm.client import _build_reasoning_kwargs

    provs = _custom_providers()
    
    assert _build_reasoning_kwargs("chat_completions", "plain-model", "high", "glm-custom", provs) == {}
    
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", "glm-custom") == {}
    
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "high") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}}


def test_kwargs_custom_reasoning_dotted_key_nested():
    """v3.72：自定义 key 含句点 → 嵌套对象发送（"reasoning.effort" → {"reasoning": {"effort": ...}}），
    与 Responses 原生语义一致；无句点 key 仍发扁平字段。"""
    from backend.llm.client import _build_reasoning_kwargs, _nested_reasoning_key

    assert _nested_reasoning_key("reasoning.effort", "high") == {"reasoning": {"effort": "high"}}
    assert _nested_reasoning_key("a.b.c", "x") == {"a": {"b": {"c": "x"}}}
    assert _nested_reasoning_key("effort", "high") == {"effort": "high"}

    provs = [{
        "id": "proxy", "api_format": "chat_completions",
        "models": [
            {"name": "gpt-x", "reasoning": {"key": "reasoning.effort", "options": ["low", "high"], "default": "high"}},
            {"name": "gpt-y", "reasoning": {"key": "effort", "options": ["low", "high"], "default": "high"}},
        ],
    }]
    assert _build_reasoning_kwargs("chat_completions", "gpt-x", "high", "proxy", provs) == {
        "extra_body": {"reasoning": {"effort": "high"}}}
    assert _build_reasoning_kwargs("chat_completions", "gpt-x", "", "proxy", provs) == {
        "extra_body": {"reasoning": {"effort": "high"}}}
    assert _build_reasoning_kwargs("chat_completions", "gpt-y", "high", "proxy", provs) == {
        "extra_body": {"effort": "high"}}


def test_reasoning_effort_supported_custom():
    """自定义推理档位入参的模型：档位支持判定为 True（options 内/未选 default 都会发参数）。"""
    from backend.llm.client import reasoning_effort_supported

    provs = _custom_providers()
    assert reasoning_effort_supported("glm-custom", "glm-5.2", "high", "chat_completions", provs)
    assert reasoning_effort_supported("glm-custom", "glm-5.2", "", "chat_completions", provs)
    assert reasoning_effort_supported("glm-custom", "glm-5.2", "max", "chat_completions", provs)
    
    assert not reasoning_effort_supported("glm-custom", "plain-model", "high", "chat_completions", provs)





class FakeEffortLLM:
    """记录每次 stream 调用的 kwargs（reasoning_effort/max_tokens 等），返回单轮完成文本。"""

    def __init__(self):
        self.calls = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls.append(kwargs)
        yield ("text", "任务完成，这是结果。")
        yield ("usage", {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10})


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _run_solo_turn(tmp, msg, llm, effort, cfg=None):
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")

    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=llm,
        config=cfg or _CFG,
        conv_id=conv_id,
        user_message=msg,
        workspace=tmp,
        reasoning_effort=effort,  
    )
    asyncio.run(step(state, ctx, st))
    return llm.calls


def test_solo_effort_max_reaches_llm():
    """前端选「最高」→ chat 消息 reasoning_effort='max' → FsmContext → LLM kwargs='max'。"""
    tmp = tempfile.mkdtemp(prefix="dc_effort_max_")
    llm = FakeEffortLLM()
    calls = _run_solo_turn(tmp, "请帮我总结一下这个目录", llm, "max")
    assert calls, "solo 模式应发生 LLM 调用"
    assert any(c.get("reasoning_effort") == "max" for c in calls), f"档位 max 应透传: {calls}"


def test_solo_effort_none_reaches_llm():
    """「关闭思考」→ 'none' 透传（llm 端翻译为 thinking disabled）。"""
    tmp = tempfile.mkdtemp(prefix="dc_effort_none_")
    llm = FakeEffortLLM()
    calls = _run_solo_turn(tmp, "直接回答", llm, "none")
    assert calls
    assert any(c.get("reasoning_effort") == "none" for c in calls), f"档位 none 应透传: {calls}"


def test_solo_effort_default_high():
    """未选档位（''）→ 既有语义 ctx.reasoning_effort or "high" = 全局默认 high（零回归）。"""
    tmp = tempfile.mkdtemp(prefix="dc_effort_default_")
    llm = FakeEffortLLM()
    calls = _run_solo_turn(tmp, "直接回答", llm, "")
    assert calls
    assert any(c.get("reasoning_effort") == "high" for c in calls), f"空档位应回落 high: {calls}"





def _opencode_cfg():
    import copy

    cfg = copy.deepcopy(_CFG)
    cfg["roles"]["main"] = {"provider_id": "opencode-go", "model": "mimo-v2.5"}
    cfg["providers"].append({
        "id": "opencode-go", "api_key": "sk-go",
        "base_url": "https://opencode.ai/zen/go/v1", "api_format": "chat_completions",
    })
    return cfg


def test_kwargs_opencode_go_policy():
    """opencode-go 通道：按 opencode 源码 variants() 规则直传顶层 reasoning_effort；
    档位不在模型允许集 → 不干预（{}）。2026-08 实测网关三模型全档位 200。"""
    from backend.llm.client import _build_reasoning_kwargs

    go = "opencode-go"
    
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "high", go) == {"reasoning_effort": "high"}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "low", go) == {"reasoning_effort": "low"}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "none", go) == {"reasoning_effort": "none"}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "max", go) == {}
    
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "high", go) == {"reasoning_effort": "high"}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "max", go) == {"reasoning_effort": "max"}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "low", go) == {}
    assert _build_reasoning_kwargs("chat_completions", "glm-5.2", "none", go) == {}
    
    assert _build_reasoning_kwargs("chat_completions", "north-mini-code-free", "none", go) == {"reasoning_effort": "none"}
    assert _build_reasoning_kwargs("chat_completions", "north-mini-code-free", "high", go) == {"reasoning_effort": "high"}
    assert _build_reasoning_kwargs("chat_completions", "north-mini-code-free", "low", go) == {}
    
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "max", go) == {"reasoning_effort": "max"}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "none", go) == {"reasoning_effort": "none"}


def test_kwargs_opencode_go_does_not_leak():
    """opencode-go 规则只对 provider_id=opencode-go 生效：官方 deepseek 仍走 thinking 分支；
    其他供应商 + 非 deepseek 模型仍静默（零回归）。"""
    from backend.llm.client import _build_reasoning_kwargs

    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "high") == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}}
    assert _build_reasoning_kwargs("chat_completions", "deepseek-v4-flash", "none") == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert _build_reasoning_kwargs("chat_completions", "mimo-v2.5", "high") == {}
    assert _build_reasoning_kwargs("responses", "mimo-v2.5", "high", "opencode-go") == {
        "reasoning": {"effort": "high"}}


def test_reasoning_effort_supported():
    """§14.7 告警判定：真实会传思考参数的组合为 True（fsm/subtask_tool 共用）。"""
    from backend.llm.client import reasoning_effort_supported

    assert reasoning_effort_supported("deepseek", "deepseek-v4-flash", "high")
    assert reasoning_effort_supported("opencode-go", "mimo-v2.5", "high")
    assert reasoning_effort_supported("opencode-go", "glm-5.2", "max")
    assert not reasoning_effort_supported("opencode-go", "glm-5.2", "low")    
    assert not reasoning_effort_supported("opencode-go", "mimo-v2.5", "max")  
    assert not reasoning_effort_supported("deepseek", "glm-4.5", "high")      


def test_build_role_context_role_config_effort():
    """设置面板角色行档位接入运行时：roles[role].reasoning_effort 在会话级为空时生效；
    会话级（输入框）覆盖角色配置；都未设 → 默认 high。"""
    import copy

    from backend.orchestration.fsm import FsmContext, build_role_context

    cfg = copy.deepcopy(_CFG)
    cfg["roles"]["main"]["reasoning_effort"] = "low"
    ctx = FsmContext(websocket=None, memory=None, llm_manager=None, config=cfg, conv_id="x", user_message="")
    rc = build_role_context("main", ctx, effort="")
    assert rc.reasoning_effort == "low", f"角色配置档位应生效: {rc.reasoning_effort}"
    rc2 = build_role_context("main", ctx, effort="max")
    assert rc2.reasoning_effort == "max", "会话级档位应覆盖角色配置"
    del cfg["roles"]["main"]["reasoning_effort"]
    rc3 = build_role_context("main", ctx, effort="")
    assert rc3.reasoning_effort == "high", "都未设 → 默认 high（零回归）"


def test_build_role_context_opencode_go():
    """opencode-go 角色：RoleContext 携带 provider_id（档位翻译按 provider 区分）。"""
    from backend.orchestration.fsm import FsmContext, build_role_context

    cfg = _opencode_cfg()
    ctx = FsmContext(websocket=None, memory=None, llm_manager=None, config=cfg, conv_id="x", user_message="")
    rc = build_role_context("main", ctx, effort="high")
    assert rc.provider_id == "opencode-go"
    assert rc.model == "mimo-v2.5"
    assert rc.reasoning_effort == "high"


def test_solo_opencode_go_provider_reaches_llm():
    """opencode-go 角色 solo 链路：provider_id + reasoning_effort 均透传到 LLM kwargs。"""
    tmp = tempfile.mkdtemp(prefix="dc_effort_go_")
    llm = FakeEffortLLM()
    calls = _run_solo_turn(tmp, "直接回答", llm, "high", cfg=_opencode_cfg())
    assert calls
    assert any(
        c.get("provider_id") == "opencode-go" and c.get("reasoning_effort") == "high"
        for c in calls
    ), f"opencode-go 角色应透传 provider_id+档位: {calls}"
