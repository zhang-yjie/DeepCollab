# -*- coding: utf-8 -*-
import asyncio
from types import SimpleNamespace

from backend.orchestration import tool_anchors
from backend.orchestration.fsm import FsmContext, _history_messages
from backend.tools import MAIN_TOOLSET, tool_registry


class FakeMemory:
    def __init__(self, rows, data_dir):
        self.rows = rows
        self.data_dir = data_dir

    def get_recent_messages(self, conv_id, tail=40):
        return list(self.rows)


def _ctx(rows, data_dir, conv_id="c1"):
    return FsmContext(websocket=None, memory=FakeMemory(rows, data_dir),
                      llm_manager=None, config={}, conv_id=conv_id)


def _anchor(anchor="T1", name="file_read", result="R", args=None, success=True):
    return {"anchor": anchor, "name": name, "args": args or {"path": "a.py"},
            "success": success, "result": result}


def test_store_keeps_only_latest_turn(tmp_path):
    dd = str(tmp_path)
    assert tool_anchors.store_turn_anchors(dd, "c1", 101, [_anchor(result="R1")]) is True
    payload = tool_anchors.load_turn_anchors(dd, "c1")
    assert payload["msg_id"] == 101
    assert payload["anchors"][0]["anchor"] == "T1"
    assert payload["anchors"][0]["size"] == 2

    assert tool_anchors.store_turn_anchors(dd, "c1", 102, [_anchor(result="R2")]) is True
    payload = tool_anchors.load_turn_anchors(dd, "c1")
    assert payload["msg_id"] == 102
    assert len(payload["anchors"]) == 1
    assert payload["anchors"][0]["result"] == "R2"


def test_store_clears_stale_file_without_anchors_or_msg_id(tmp_path):
    dd = str(tmp_path)
    tool_anchors.store_turn_anchors(dd, "c1", 1, [_anchor()])
    assert tool_anchors.load_turn_anchors(dd, "c1") is not None

    assert tool_anchors.store_turn_anchors(dd, "c1", 2, []) is False
    assert tool_anchors.load_turn_anchors(dd, "c1") is None

    tool_anchors.store_turn_anchors(dd, "c1", 3, [_anchor()])
    assert tool_anchors.store_turn_anchors(dd, "c1", None, [_anchor()]) is False
    assert tool_anchors.load_turn_anchors(dd, "c1") is None


def test_format_anchor_block_lists_anchors():
    block = tool_anchors.format_anchor_block({"anchors": [
        {"anchor": "T1", "name": "file_read", "args": {"path": "a.py"}, "success": True, "size": 12},
        {"anchor": "T2", "name": "command", "args": {"command": "pytest"}, "success": False, "size": 3},
    ]})
    assert "[T1] file_read" in block and "成功" in block
    assert "[T2] command" in block and "失败" in block
    assert "get_tool_result" in block


def test_history_appends_anchor_block_to_last_assistant(tmp_path):
    dd = str(tmp_path)
    rows = [
        {"id": 1, "role": "user", "content": "帮我看看 a.py"},
        {"id": 2, "role": "assistant", "content": "看完了，有 3 处问题", "speaker": "main",
         "msg_type": "normal"},
    ]
    tool_anchors.store_turn_anchors(dd, "c1", 2, [_anchor()])
    msgs = _history_messages(SimpleNamespace(), _ctx(rows, dd), viewer_role="main")
    asst = [m for m in msgs if m["role"] == "assistant"]
    assert len(asst) == 1
    assert asst[0]["content"].startswith("看完了，有 3 处问题")
    assert "【上一轮工具调用锚点】" in asst[0]["content"]
    assert "[T1] file_read" in asst[0]["content"]


def test_history_skips_anchor_when_msg_id_stale(tmp_path):
    dd = str(tmp_path)
    rows = [
        {"id": 1, "role": "user", "content": "u1"},
        {"id": 2, "role": "assistant", "content": "a1", "speaker": "main"},
        {"id": 3, "role": "user", "content": "u2"},
        {"id": 4, "role": "assistant", "content": "a2", "speaker": "main"},
    ]
    tool_anchors.store_turn_anchors(dd, "c1", 2, [_anchor()])
    msgs = _history_messages(SimpleNamespace(), _ctx(rows, dd), viewer_role="main")
    asst = [m for m in msgs if m["role"] == "assistant"]
    assert all("【上一轮工具调用锚点】" not in m["content"] for m in asst)


def test_get_tool_result_tool_registered_readonly():
    tool = tool_registry.get("get_tool_result")
    assert tool is not None
    assert "get_tool_result" in MAIN_TOOLSET
    assert tool.permissions == {"read"}
    assert tool.idempotent is True


def test_get_tool_result_paging(tmp_path):
    dd = str(tmp_path)
    big = "0123456789" * 30
    tool_anchors.store_turn_anchors(dd, "c1", 7, [_anchor(result=big)])
    tool = tool_registry.get("get_tool_result")
    mem = FakeMemory([], dd)
    r1 = asyncio.run(tool.execute(__conv_id__="c1", __memory__=mem, anchor="T1", limit=100))
    assert r1.success
    assert r1.data["content"] == big[:100]
    assert r1.data["has_more"] is True
    assert r1.data["next_offset"] == 100
    assert r1.data["total_chars"] == 300
    r2 = asyncio.run(tool.execute(__conv_id__="c1", __memory__=mem, anchor="t1",
                                  offset=100, limit=250))
    assert r2.success
    assert r2.data["content"] == big[100:]
    assert r2.data["has_more"] is False
    assert r2.data["next_offset"] == 300


def test_get_tool_result_failure_messages(tmp_path):
    dd = str(tmp_path)
    tool = tool_registry.get("get_tool_result")
    mem = FakeMemory([], dd)
    r = asyncio.run(tool.execute(__conv_id__="c1", __memory__=mem, anchor="T1"))
    assert not r.success and "没有可回查" in r.message

    tool_anchors.store_turn_anchors(dd, "c1", 1, [_anchor(result="abc")])
    r = asyncio.run(tool.execute(__conv_id__="c1", __memory__=mem, anchor="T9"))
    assert not r.success and "T9" in r.message and "T1" in r.message

    r = asyncio.run(tool.execute(__conv_id__="c1", __memory__=mem, anchor="T1", offset=99))
    assert not r.success


def test_anchor_record_carries_raw_result_json():
    from backend.orchestration.role_runner import _anchor_record
    from backend.tools.base import ToolResult

    rec = _anchor_record(3, "grep", {"pattern": "x"},
                         ToolResult(success=True, message="ok", data={"n": 1}))
    assert rec["anchor"] == "T3"
    assert rec["name"] == "grep"
    assert rec["success"] is True
    assert rec["args"] == {"pattern": "x"}
    assert '"n": 1' in rec["result"]
