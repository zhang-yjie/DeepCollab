# -*- coding: utf-8 -*-
import asyncio
import datetime as dt
import re
from types import SimpleNamespace

from backend.orchestration.fsm import FsmContext, _history_messages, build_messages
from backend.tools import MAIN_TOOLSET, tool_registry

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class FakeMemory:
    def __init__(self, rows):
        self.rows = rows

    def get_recent_messages(self, conv_id, tail=40):
        return list(self.rows)


def _ctx(rows):
    return FsmContext(websocket=None, memory=FakeMemory(rows), llm_manager=None,
                      config={}, conv_id="c1")


def _stub_fsm_injects(monkeypatch):
    from backend.orchestration import fsm

    for name in ("_inject_doc_front", "_inject_reading_notes", "_inject_memory_notes",
                 "_inject_source_index_hint", "_inject_platform_env_guide",
                 "_inject_apply_patch_reference"):
        monkeypatch.setattr(fsm, name, lambda *a, **k: "")


def test_tool_registered_readonly_and_visible_to_main():
    tool = tool_registry.get("get_current_time")
    assert tool is not None
    assert "get_current_time" in MAIN_TOOLSET
    assert tool.permissions == {"read"}
    from backend.tools.base import strip_tool_prefix

    names = [strip_tool_prefix(s["function"]["name"]) for s in tool_registry.list_openai_schemas()]
    assert "get_current_time" in names


def test_execute_returns_current_local_date_time_weekday_offset():
    result = asyncio.run(tool_registry.get("get_current_time").execute())
    today = dt.datetime.now().astimezone()
    assert result.success
    assert result.data["date"] == today.strftime("%Y-%m-%d")
    assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", result.data["time"])
    assert result.data["weekday"] == WEEKDAYS[today.weekday()]
    assert re.fullmatch(r"UTC[+-]\d{2}:\d{2}", result.data["utc_offset"])
    assert result.message == f"当前本地时间 {result.data['text']}"
    assert result.data["date"] in result.data["text"]


def test_current_user_message_carries_no_time_tag(monkeypatch):
    _stub_fsm_injects(monkeypatch)
    ctx = _ctx([])
    ctx.user_message = "帮我总结今天的工作"
    msgs = build_messages(SimpleNamespace(plan_list=[], gate=None), ctx,
                          role="main", persona="host", solo=True)
    user_msgs = [m for m in msgs if m.get("role") == "user"]
    assert user_msgs[-1]["content"] == "帮我总结今天的工作"
    assert "<sys_msg>" not in user_msgs[-1]["content"]
    assert "<time>" not in user_msgs[-1]["content"]


def test_history_message_carries_no_time_tag():
    row = {"id": 1, "role": "user", "content": "昨天的进度到哪了", "msg_type": "normal",
           "speaker": "user", "created_at": "2026-11-12T02:00:00+00:00"}
    content = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")[0]["content"]
    assert content == "昨天的进度到哪了"
    assert "<sys_msg>" not in content
    assert "2026-11-12" not in content
