# -*- coding: utf-8 -*-
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from backend.core.injected_blocks import INJECTED_BLOCK_SPECS, strip_injected_blocks  # noqa: E402
from backend.memory.store import MemoryManager  # noqa: E402


def test_strip_closed_block_keeps_body():
    assert strip_injected_blocks("<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n现在是十点。") == "现在是十点。"


def test_strip_inline_block():
    assert strip_injected_blocks("上文\n<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n结论") == "上文\n结论"


def test_strip_open_block_tail():
    assert strip_injected_blocks("当前时间大概是 <sys_msg><time>2026-10-29") == "当前时间大概是 "


def test_strip_line_marks():
    assert strip_injected_blocks("【协作角色「砖家」发言（非你所说）】\n结论A") == "结论A"
    assert strip_injected_blocks("【历史消息：用户当时对「砖家」说（非你所说，仅供背景参考）】\n结论B") == "结论B"


def test_fenced_code_kept():
    text = "示例：\n```\n<sys_msg><time>x</time></sys_msg>\n```\n正文"
    assert strip_injected_blocks(text) == text
    assert strip_injected_blocks("格式是 `<sys_msg>`") == "格式是 `<sys_msg>`"


def test_plain_text_untouched():
    assert strip_injected_blocks("普通正文") == "普通正文"
    assert strip_injected_blocks("示例 <template> 不受影响") == "示例 <template> 不受影响"
    assert strip_injected_blocks("") == ""


def test_specs_cover_three_kinds():
    keys = {s["key"] for s in INJECTED_BLOCK_SPECS}
    assert {"time", "collab-speaker", "history-addressee"} <= keys


def test_store_add_message_strips_assistant(tmp_path):
    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()["id"]
    mm.add_message(conv, "assistant", "<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n回答正文", speaker="main")
    rows = mm.get_messages(conv)
    assert rows[-1]["content"] == "回答正文"


def test_store_add_message_keeps_user(tmp_path):
    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()["id"]
    raw = "<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n这个标签是什么意思"
    mm.add_message(conv, "user", raw)
    rows = mm.get_messages(conv)
    assert rows[-1]["content"] == raw


def test_store_draft_and_finalize_strip(tmp_path):
    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()["id"]
    mid = mm.upsert_draft_message(conv, "<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n草稿正文")
    assert mm.get_messages(conv)[0]["content"] == "草稿正文"
    assert mm.finalize_draft_message(mid, "<sys_msg><time>2026-10-29 11:00</time></sys_msg>\n最终正文", msg_type="normal")
    assert mm.get_messages(conv)[0]["content"] == "最终正文"
