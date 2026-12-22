# -*- coding: utf-8 -*-
"""v3.27/v3.28 判档与识图兜底组合场景测试（2026-08-08 事故回归）。

覆盖：
1. 判档（v3.28 起）：_ask_step_count 步骤数询问已移除（实测 max_tokens=512 思考模式
   吃满 → 空 content → 恒回退 solo）；v3.63：判档机制（planner_gate）已随模式机制退役删除
2. build_messages 识图文本拼装：
   - 角色未开多模态 + ctx.image_desc → user content 含「识图结果」，不挂 images
     （此前 images 直发 DeepSeek 报 400，事故根因）
   - 角色未开多模态 + 无 image_desc → 明确提示「图片未能识别，请询问用户」
   - 角色开启多模态 → images 字段保留（正常多模态通道）
3. entry_guard：1 张图 + 角色未开多模态 → 强制分步（需求确认流程兜底）

纯机械 / fake LLM，0 真实 API 调用。
"""

import os
import sys

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from backend.orchestration.fsm import FsmContext, build_messages
from backend.orchestration.handlers.analyze import entry_guard, role_has_vision
from backend.orchestration.state import PipelineState

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {"max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [
        {
            "id": "deepseek",
            "api_key": "sk-test",
            "base_url": "https://api.deepseek.com/v1",
            "api_format": "chat_completions",
            "models": [
                {"name": "deepseek-v4-flash", "capabilities": {"tool_calling": True}},
            ],
        },
    ],
}

_IMG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"


class _FakeLLM:
    def __init__(self, text: str = "", exc: Exception | None = None):
        self.text = text
        self.exc = exc
        self.calls = []

    async def chat_completion(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.text


def _ctx(llm, **over):
    base = dict(
        websocket=object(),
        memory=object(),
        llm_manager=llm,
        config=_CFG,
        conv_id="c1",
        user_message="根据截图修改聊天展示区 UI",
    )
    base.update(over)
    return FsmContext(**base)




def test_build_messages_no_vision_injects_image_desc():
    """主模型无 vision + 识图成功：content 拼回识图结果，不挂 images（避免 400）。"""
    state = PipelineState(conv_id="c1")
    ctx = _ctx(_FakeLLM(), images=[_IMG], image_desc="截图内容：聊天界面，左侧消息列表，右侧输入框")
    msgs = build_messages(state, ctx, role="main", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert "识图结果" in user["content"]
    assert "截图内容：聊天界面" in user["content"]
    assert "images" not in user  


def test_build_messages_no_vision_without_desc_prompts_ask():
    """主模型无 vision + 识图缺失：明确告知图片不可见 → 按「描述与实况不符先确认」询问。"""
    state = PipelineState(conv_id="c1")
    ctx = _ctx(_FakeLLM(), images=[_IMG], image_desc="")
    msgs = build_messages(state, ctx, role="main", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert "图片未能识别" in user["content"]
    assert "询问图片内容" in user["content"]


def test_build_messages_vision_keeps_images():
    """角色开启多模态：images 字段保留（正常多模态通道，不走识图兜底）。"""
    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "k", "base_url": "http://x",
        "models": [{"name": "glm-5.2", "capabilities": {"tool_calling": True}}],
    }]
    state = PipelineState(conv_id="c1")
    ctx = _ctx(_FakeLLM(), config=cfg, images=[_IMG])
    msgs = build_messages(state, ctx, role="main", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert user.get("images") == [_IMG]
    assert "识图结果" not in user["content"]




def test_entry_guard_single_image_no_vision_force_split():
    """v3.27 回归：1 张图 + 主模型无 vision → 强制分步（需求确认流程兜底）。"""
    ok, reason = entry_guard("根据截图改 UI", [_IMG], [], _CFG)
    assert ok is True
    assert "不支持多模态" in reason


def test_role_has_vision_reads_role_switch_only():
    assert role_has_vision(_CFG) is False
    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "k", "base_url": "http://x",
        "models": [{"name": "glm-5.2"}],
    }]
    assert role_has_vision(cfg) is True
    assert role_has_vision(None) is False

    cfg["roles"]["main"]["multimodal"] = False
    assert role_has_vision(cfg) is False




def test_build_messages_vision_model_keeps_images():
    """角色开启多模态 → 图片直接挂 user_msg（不拼识图文本）。"""
    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "k", "base_url": "http://x",
        "models": [{"name": "glm-5.2"}],
    }]
    state = PipelineState(conv_id="c1")
    ctx = _ctx(_FakeLLM(), config=cfg, images=[_IMG])
    msgs = build_messages(state, ctx, role="main", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert user.get("images") == [_IMG]
    assert "识图结果" not in user["content"]


def test_build_messages_role_multimodal_switch():
    """v3.87：角色级开关——main 关（走识图文本）+ expert 开（直接挂图）。"""
    cfg = dict(_CFG)
    cfg["roles"] = {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "multimodal": False},
        "expert": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True},
    }
    cfg["providers"] = [
        {
            "id": "deepseek", "api_key": "k", "base_url": "http://x", "api_format": "chat_completions",
            "models": [{"name": "deepseek-v4-flash", "capabilities": {"vision": True}}],
        },
        {
            "id": "glm", "api_key": "k", "base_url": "http://x", "api_format": "chat_completions",
            "models": [{"name": "glm-5.2", "capabilities": {"vision": False}}],
        },
    ]
    state = PipelineState(conv_id="c1")
    ctx = _ctx(_FakeLLM(), config=cfg, images=[_IMG], image_desc="截图内容：界面布局")

    msgs = build_messages(state, ctx, role="main", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert "识图结果" in user["content"]
    assert "images" not in user

    msgs = build_messages(state, ctx, role="expert", persona="host")
    user = [m for m in msgs if m.get("role") == "user"][-1]
    assert user.get("images") == [_IMG]
    assert "识图结果" not in user["content"]
