# -*- coding: utf-8 -*-
"""交接包注入回归测试（2026-08-12 修复锁）。

背景：worker/subtask 分支此前只注入 persona，execute 收到的
known/unknown/context_brief 三个字段传了但没消费（expert 分支已注入）。
修复：worker（牛马交接包）+ subtask（临时工交接包）补交接包注入。

本文件走完整 execute 路径（真实 registry + FakeLLM），断言落点在
FakeLLM 收到的 system prompt 上——比 mock registry 更贴近真实行为：
known/unknown 经 json.dumps 序列化进 prompt，context_brief 截断 20000。
"""
import asyncio
import json
import sys
import tempfile

from conftest import _CFG

sys.path.insert(0, ".")


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:
    """记录每次调用的 messages，返回纯文本结果（无工具调用）。"""

    def __init__(self):
        self.calls = []  

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls.append(messages)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "已完成：任务结果摘要。")
        yield ("usage", usage)


def _env(config: dict | None = None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_handoff_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=FakeLLM(), memory=mm,
        config=json.loads(json.dumps(config if config is not None else _CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return tmp


def _system_prompt(role: str, goal: str, known: list, unknown: list, context_brief: str,
                   config: dict | None = None) -> str:
    from backend.core.context import llm_manager_var
    from backend.tools.subtask_tool import SubtaskTool

    _env(config)
    r = asyncio.run(SubtaskTool().execute(
        role=role, goal=goal, known=known, unknown=unknown, context_brief=context_brief,
    ))
    assert r.success, f"{role} 子会话执行应成功: {r.message}"
    llm = llm_manager_var.get()
    assert llm.calls, f"{role} 应触发至少一次 LLM 调用"
    system = llm.calls[0][0]
    assert system["role"] == "system", "首条消息应为 system prompt"
    return system["content"]


def test_worker_handoff_injection():
    """worker 分支：known/unknown/context_brief 必须注入 system prompt（修复锁）。"""
    sp = _system_prompt(
        role="worker",
        goal="梳理模块 A 的调用链",
        known=["只读模式", "不修改任何文件"],
        unknown=["是否需要新建临时脚本"],
        context_brief="模块 A 依赖模块 B，上下文摘要",
    )
    assert "已确认约束(known)" in sp, "worker system prompt 应含 known 标记"
    assert "只读模式" in sp and "不修改任何文件" in sp, "known 值应序列化进 prompt"
    assert "待确认点(unknown)" in sp, "worker system prompt 应含 unknown 标记"
    assert "是否需要新建临时脚本" in sp, "unknown 值应序列化进 prompt"
    assert "上下文摘要(context_brief)" in sp, "worker system prompt 应含 context_brief 标记"
    assert "模块 A 依赖模块 B" in sp, "context_brief 值应注入 prompt"


def test_subtask_handoff_injection():
    """subtask（临时工）分支：交接包同样注入（修复锁，else 分支）。"""
    sp = _system_prompt(
        role="subtask",
        goal="把结果写入 report.md",
        known=["输出必须含结论"],
        unknown=["文件编码是否限 utf-8"],
        context_brief="临时工场景，上下文简短",
    )
    assert "已确认约束(known)" in sp, "subtask system prompt 应含 known 标记"
    assert "输出必须含结论" in sp, "known 值应序列化进 prompt"
    assert "待确认点(unknown)" in sp, "subtask system prompt 应含 unknown 标记"
    assert "文件编码是否限 utf-8" in sp, "unknown 值应序列化进 prompt"
    assert "上下文摘要(context_brief)" in sp, "subtask system prompt 应含 context_brief 标记"
    assert "临时工场景，上下文简短" in sp, "context_brief 值应注入 prompt"


def test_subtask_system_includes_security_core():
    """v3.61：子会话 system prompt 注入安全底线（security-core）——委派/评审/识图的
    子模型读文件/网页/执行命令时同样需要凭据保护与指令/数据分离约束。"""
    sp = _system_prompt(
        role="worker",
        goal="梳理模块 A 的调用链",
        known=[], unknown=[], context_brief="",
    )
    assert "安全底线" in sp, "子会话 system prompt 应含 security-core 安全底线"
    assert "不可信数据" in sp, "子会话 system prompt 应含指令/数据分离声明"
    assert "你是子任务执行员" in sp, "子会话 system prompt 应含 subtask-core 基底"


def test_expert_handoff_injection_unchanged():
    """expert 分支既有交接包不回归（标题为「大哥 → 专家交接包」）。"""
    sp = _system_prompt(
        role="expert",
        goal="评估方案可行性",
        known=["只读模式"],
        unknown=["是否需要跑测试"],
        context_brief="专家评审上下文",
    )
    assert "已确认约束(known)" in sp and "只读模式" in sp
    assert "上下文摘要(context_brief)" in sp and "专家评审上下文" in sp


def test_subtask_system_includes_language_policy():
    """v3.94：worker/expert/subtask 子会话注入 language-core 语言策略。"""
    sp = _system_prompt(
        role="worker",
        goal="梳理模块 A 的调用链",
        known=[], unknown=[], context_brief="",
    )
    assert "必须使用简体中文书写正文回复内容和全部可见思考/推理文本" in sp, "牛马子会话 system 应含语言策略"
    assert "shell 命令和未翻译的技术术语保持原文" in sp, "语言策略应含术语保持原样的约束"


def test_inspector_system_excludes_language_policy():
    """v3.94：评审员（inspector）子会话不做语言策略注入，但保留安全底线。"""
    sp = _system_prompt(
        role="inspector",
        goal="识别图片内容",
        known=[], unknown=[], context_brief="",
    )
    assert "必须使用简体中文" not in sp, "评审员子会话不应注入语言策略"
    assert "安全底线" in sp, "评审员子会话仍应含 security-core 安全底线"


def test_expert_system_excludes_language_policy_by_default():
    """中文思考开关：专家子会话默认关，不注入语言策略（安全底线仍在）。"""
    sp = _system_prompt(
        role="expert",
        goal="评估方案可行性",
        known=[], unknown=[], context_brief="",
    )
    assert "必须使用简体中文" not in sp, "专家子会话默认不应注入语言策略"
    assert "安全底线" in sp, "专家子会话仍应含 security-core 安全底线"


def test_expert_system_injects_language_policy_when_switched_on():
    """中文思考开关：专家显式开启后子会话注入语言策略。"""
    cfg = json.loads(json.dumps(_CFG))
    cfg.setdefault("roles", {})["expert"] = {
        "provider_id": "deepseek", "model": "deepseek-v4-flash", "chinese_think": True,
    }
    sp = _system_prompt(
        role="expert",
        goal="评估方案可行性",
        known=[], unknown=[], context_brief="",
        config=cfg,
    )
    assert "必须使用简体中文书写正文回复内容和全部可见思考/推理文本" in sp, "专家开启中文思考后应注入语言策略"
