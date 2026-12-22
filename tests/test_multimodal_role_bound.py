"""角色级多模态绑定回归（2026-09-26 / 2026-09-30 用户拍板：多模态只跟角色开关绑定）。

背景：协作面板按会话把角色换到别的模型后，旧判定改用「被覆盖模型的 capabilities.vision」
标注，把角色自己勾选的 multimodal=True 静默否决——图既没发给模型，也没走识图兜底，
用户看到「图片无法识别」。现行规则：模型条目上不再登记 vision 标注，
roles[role].multimodal 显式 True 为唯一权威（勾选即把图直接发给该角色当前绑定的模型，
不做能力校验）；未勾选 / 显式 False / 角色未配置一律按不支持处理；会话级覆盖只改
provider_id/model，不参与本判定。

纯机械 / fake memory，0 真实 API 调用。
"""

import os
import sys

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from backend.core import context as ctxmod
from backend.orchestration.fsm import FsmContext, build_messages
from backend.orchestration.handlers.analyze import entry_guard, role_has_vision
from backend.orchestration.state import PipelineState

_IMG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"


def _cfg(main_switch=None):
    role = {"provider_id": "p-text", "model": "text-model"}
    if main_switch is not None:
        role["multimodal"] = main_switch
    return {
        "roles": {"main": role},
        "providers": [
            {"id": "p-text", "api_key": "k", "base_url": "http://x",
             "models": [{"name": "text-model", "capabilities": {"vision": False}}]},
            {"id": "p-vision", "api_key": "k", "base_url": "http://x",
             "models": [{"name": "vision-model", "capabilities": {"vision": True}}]},
            {"id": "p-plain", "api_key": "k", "base_url": "http://x",
             "models": [{"name": "plain-model"}]},
        ],
    }


class _FakeMemory:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.reads = 0

    def get_role_overrides(self, conv_id):
        self.reads += 1
        return self.overrides

    def get_recent_messages(self, conv_id, tail=40):
        return []

    def get_reading_notes(self, conv_id):
        return []

    def get_doc_cache(self, conv_id):
        return []

    def get_expertise(self, conv_id):
        return []

    def get_conversation(self, conv_id):
        return None

    def get_project_by_conversation(self, conv_id):
        return None

    def get_active_memory_items(self, project_id, limit=8):
        return []


@pytest.fixture(autouse=True)
def _clean_request_ctx():
    ctxmod.role_overrides_cache_var.set(None)
    ctxmod.memory_var.set(None)
    ctxmod.parent_conv_id_var.set(None)
    yield
    ctxmod.role_overrides_cache_var.set(None)
    ctxmod.memory_var.set(None)
    ctxmod.parent_conv_id_var.set(None)


def _ctx(cfg, memory, **over):
    base = dict(
        websocket=object(),
        memory=memory,
        llm_manager=object(),
        config=cfg,
        conv_id="conv-1",
        user_message="根据截图改 UI",
    )
    base.update(over)
    return FsmContext(**base)


def _last_user_msg(cfg, memory, **over):
    ctx = _ctx(cfg, memory, **over)
    msgs = build_messages(PipelineState(conv_id="conv-1"), ctx, role="main", persona="host")
    return [m for m in msgs if m.get("role") == "user"][-1]


def test_role_switch_on_ignores_text_model_override():
    cfg = _cfg(True)
    ctxmod.role_overrides_cache_var.set(None)
    try:
        ctxmod.role_overrides_cache_var.set({"main": {"provider_id": "p-text", "model": "text-model"}})
        assert role_has_vision(cfg, "main") is True
    finally:
        ctxmod.role_overrides_cache_var.set(None)


def test_entry_guard_does_not_force_split_when_role_switch_on():
    cfg = _cfg(True)
    ok, reason = entry_guard("根据截图改 UI", [_IMG], [], cfg, role="main")
    assert ok is False and reason == ""


def test_build_messages_keeps_images_when_role_switch_on():
    user = _last_user_msg(_cfg(True), _FakeMemory(), images=[_IMG])
    assert user.get("images") == [_IMG]
    assert "识图结果" not in user["content"]
    assert "未能识别" not in user["content"]


def test_role_switch_off_not_flipped_by_vision_model_override():
    cfg = _cfg(False)
    ctxmod.role_overrides_cache_var.set(None)
    try:
        ctxmod.role_overrides_cache_var.set({"main": {"provider_id": "p-vision", "model": "vision-model"}})
        assert role_has_vision(cfg, "main") is False
        user = _last_user_msg(cfg, _FakeMemory(), images=[_IMG], image_desc="聊天界面截图")
        assert "images" not in user
        assert "识图结果" in user["content"]
    finally:
        ctxmod.role_overrides_cache_var.set(None)


def test_unset_switch_is_unsupported_regardless_of_model_mark():
    cfg = _cfg(None)
    assert role_has_vision(cfg, "main") is False
    cfg["providers"][1]["models"][0]["capabilities"] = {"vision": True}
    assert role_has_vision(cfg, "main") is False
    ok, reason = entry_guard("根据截图改 UI", [_IMG], [], cfg, role="main")
    assert ok is True and "不支持多模态" in reason
    user = _last_user_msg(cfg, _FakeMemory(), images=[_IMG], image_desc="聊天界面截图")
    assert "images" not in user
    assert "识图结果" in user["content"]
