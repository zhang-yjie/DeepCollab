"""v3.87 回归：时间格式化与按时间检索（since/until）。

覆盖：
- core/timefmt：当前时间标签、消息时间戳、本地时间边界解析（整日语义 / 非法输入）；
- fsm._history_messages：无 created_at 的历史消息不补时间戳；
- store.search_messages：时间过滤（FTS 与 LIKE 两条路径）+ 纯时窗检索 + created_at 返回；
- search_history 工具：since/until 参数、输出 time 字段、非法参数报错。

纯机械 / 临时数据目录，0 真实 API 调用。
"""

import asyncio
import re
import tempfile

from backend.core.timefmt import local_text, now_line, parse_local_bound, stamp, to_local
from backend.memory.store import MemoryManager
from backend.tools import tool_registry

def _mk():
    tmp = tempfile.mkdtemp(prefix="dc_time_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    return mm, conv_id


def _add_at(mm, conv_id, role, content, iso, msg_type="normal", speaker=""):
    mid = mm.add_message(conv_id, role, content, msg_type=msg_type, speaker=speaker)
    mm.conn.execute("UPDATE messages SET created_at = ? WHERE id = ?", (iso, mid))
    mm.conn.commit()
    return mid


def test_now_line_has_date_weekday_and_offset():
    line = now_line()
    assert line.startswith("[当前时间 ")
    assert line.endswith("]")
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", line)
    assert any(w in line for w in ("周一", "周二", "周三", "周四", "周五", "周六", "周日"))
    assert "UTC" in line


def test_stamp_skips_empty_and_formats_local_time():
    assert stamp("") == ""
    assert stamp(None) == ""
    assert stamp("not-a-time") == ""
    dt = to_local("2026-08-26T13:30:00+00:00")
    assert stamp("2026-08-26T13:30:00+00:00") == f"[{dt.strftime('%Y-%m-%d %H:%M')}]"
    assert stamp("2026-08-26T13:30:00+00:00", with_weekday=True).startswith(
        f"[{dt.strftime('%Y-%m-%d %H:%M')} ")
    assert local_text("2026-08-26T13:30:00+00:00") == dt.strftime("%Y-%m-%d %H:%M")


def test_parse_local_bound_whole_day_semantics():
    start = parse_local_bound("2026-08-25")
    end = parse_local_bound("2026-08-25", is_end=True)
    assert start and end
    assert start[1] == "2026-08-25 00:00:00"
    assert end[1] == "2026-08-25 23:59:59"
    assert to_local(start[0]).strftime("%Y-%m-%d %H:%M:%S") == "2026-08-25 00:00:00"
    assert to_local(end[0]).strftime("%Y-%m-%d %H:%M:%S") == "2026-08-25 23:59:59"
    exact = parse_local_bound("2026-08-25 09:30")
    assert exact and exact[1] == "2026-08-25 09:30:00"
    assert parse_local_bound("09:30") is None
    assert parse_local_bound("2026-08-25/pick") is None


def test_parse_local_bound_rejects_invalid():
    assert parse_local_bound("昨天") is None
    assert parse_local_bound("") is None
    assert parse_local_bound("2026-13-45") is None
    assert parse_local_bound("2026-08-25 25:00") is None


def test_history_without_created_at_adds_no_stamp():
    from backend.orchestration.fsm import FsmContext, _history_messages

    class _Fake:
        def get_recent_messages(self, conv_id, tail=40):
            return [{"id": 1, "role": "user", "content": "无时间行", "msg_type": "normal",
                     "speaker": "user"}]

    ctx = FsmContext(websocket=None, memory=_Fake(), llm_manager=None, config={},
                     conv_id="c1", user_message="")
    out = _history_messages(None, ctx)
    assert out[0]["content"] == "无时间行"


def _seed_two_days(mm, conv_id):
    _add_at(mm, conv_id, "user", "缓存方案 A", "2026-08-20T02:00:00+00:00")
    _add_at(mm, conv_id, "assistant", "缓存方案 B", "2026-08-26T02:00:00+00:00")
    since, since_txt = parse_local_bound("2026-08-26")
    until, until_txt = parse_local_bound("2026-08-26", is_end=True)
    return since, until, since_txt, until_txt


def test_search_messages_time_range_filters_hits():
    mm, conv_id = _mk()
    since, until, _, _ = _seed_two_days(mm, conv_id)
    hits = mm.search_messages(conv_id, "缓存", since=since, until=until)
    assert [h["content"] for h in hits] == ["缓存方案 B"]
    assert hits[0]["created_at"].startswith("2026-08-26")
    assert len(mm.search_messages(conv_id, "缓存")) == 2


def test_search_messages_like_fallback_time_range():
    mm, conv_id = _mk()
    mm._fts_ok = False
    since, until, _, _ = _seed_two_days(mm, conv_id)
    hits = mm.search_messages(conv_id, "缓存", since=since, until=until)
    assert [h["content"] for h in hits] == ["缓存方案 B"]
    assert hits[0]["created_at"].startswith("2026-08-26")


def test_search_messages_window_only_without_keyword():
    mm, conv_id = _mk()
    since, until, _, _ = _seed_two_days(mm, conv_id)
    window = mm.search_messages(conv_id, "", since=since, until=until)
    assert [h["content"] for h in window] == ["缓存方案 B"]
    assert mm.search_messages(conv_id, "", since=None, until=None) == []
    assert mm.search_messages(conv_id, "") == []


def test_search_messages_summary_row_respects_time_range():
    mm, conv_id = _mk()
    _add_at(mm, conv_id, "system", "【历史摘要】早期约定：ruff", "2026-08-20T02:00:00+00:00",
            msg_type="summary")
    since, until, _, _ = _seed_two_days(mm, conv_id)
    assert [h["msg_type"] for h in mm.search_messages(conv_id, "ruff", since=since, until=until)] == []
    assert [h["msg_type"] for h in mm.search_messages(conv_id, "ruff")] == ["summary"]


def test_tool_time_range_and_time_field():
    mm, conv_id = _mk()
    _add_at(mm, conv_id, "user", "昨天讨论的缓存问题", "2026-08-25T02:00:00+00:00")
    _add_at(mm, conv_id, "user", "今天讨论的缓存问题", "2026-08-26T02:00:00+00:00")
    tool = tool_registry.get("search_history")
    r = asyncio.run(tool.execute(keyword="缓存", since="2026-08-26",
                                __memory__=mm, __conv_id__=conv_id))
    assert r.success
    assert [h["content"] for h in r.data] == ["今天讨论的缓存问题"]
    assert r.data[0]["time"] == local_text("2026-08-26T02:00:00+00:00", with_weekday=True)
    assert "时间范围" in r.message


def test_tool_window_only_search():
    mm, conv_id = _mk()
    _add_at(mm, conv_id, "user", "昨天讨论的缓存问题", "2026-08-25T02:00:00+00:00")
    _add_at(mm, conv_id, "user", "今天讨论的缓存问题", "2026-08-26T02:00:00+00:00")
    tool = tool_registry.get("search_history")
    r = asyncio.run(tool.execute(since="2026-08-25", until="2026-08-25",
                                __memory__=mm, __conv_id__=conv_id))
    assert r.success
    assert [h["content"] for h in r.data] == ["昨天讨论的缓存问题"]


def test_tool_rejects_bad_time_argument_and_missing_keyword():
    mm, conv_id = _mk()
    tool = tool_registry.get("search_history")
    bad = asyncio.run(tool.execute(keyword="缓存", since="昨天",
                                  __memory__=mm, __conv_id__=conv_id))
    assert not bad.success and "当前" in bad.message
    empty = asyncio.run(tool.execute(__memory__=mm, __conv_id__=conv_id))
    assert not empty.success and "关键字" in empty.message


def test_tool_msg_id_includes_local_time():
    mm, conv_id = _mk()
    mid = _add_at(mm, conv_id, "user", "直查内容", "2026-08-26T02:00:00+00:00")
    tool = tool_registry.get("search_history")
    r = asyncio.run(tool.execute(msg_id=mid, __memory__=mm, __conv_id__=conv_id))
    assert r.success
    assert r.data[0]["time"] == local_text("2026-08-26T02:00:00+00:00", with_weekday=True)


def test_tool_schema_declares_time_params():
    tool = tool_registry.get("search_history")
    props = tool.parameters["properties"]
    assert "since" in props and "until" in props
    assert tool.parameters.get("required") == []
