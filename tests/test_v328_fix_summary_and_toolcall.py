





import asyncio
import tempfile

from backend.memory.store import MemoryManager
from backend.orchestration.role_runner import _is_unexecuted_toolcall_xml


def _mk_mm():
    tmp = tempfile.mkdtemp(prefix="dc_v328_")
    return MemoryManager(data_dir=tmp), tmp


def _seed(mm, conv_id, turns: int):
    for i in range(turns):
        mm.add_message(conv_id, "user", f"用户需求{i}", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"回答{i}", msg_type="normal", source="direct", speaker="main")




def test_fold_summary_input_injects_user_quotes():
    """reset_fold（keep_recent=2）时，被折叠区间的 user 原话必须进摘要输入——
    即使 user 消息本身全部留在 kept（P1），「需求演变史」也要有真实用户素材。"""
    mm, _ = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 3)  

    rows = mm.conn.execute(
        "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
        "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
        (conv_id,),
    ).fetchall()
    msgs = [
        {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
        for r in rows
    ]
    kept, fold = mm._partition_fold(msgs, keep_recent=2)
    assert fold, "3 轮 keep_recent=2 应有折叠区"

    summary_input, old_summaries = mm._fold_summary_input(fold, kept, msgs, {})
    joined = "\n".join(m["content"] for m in summary_input)
    
    assert "用户需求0" in joined, f"折叠区间的 user 原话应注入摘要输入，实际: {joined!r}"
    
    assert old_summaries == []
    
    assert any(m["role"] == "user" for m in kept)


def test_fold_summary_input_no_duplicate_quote_for_kept_user():
    """keep 区（最近轮）的 user 原话不重复注入——只注入 fold 时间范围内的。"""
    mm, _ = _mk_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 4)
    rows = mm.conn.execute(
        "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
        "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
        (conv_id,),
    ).fetchall()
    msgs = [
        {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
        for r in rows
    ]
    kept, fold = mm._partition_fold(msgs, keep_recent=2)
    summary_input, _ = mm._fold_summary_input(fold, kept, msgs, {})
    quotes = [m["content"] for m in summary_input if m["role"] == "user"]
    
    assert "用户需求3" not in quotes
    assert all(q.startswith("用户需求") for q in quotes)




def test_toolcall_xml_detected():
    """结构化 tool_calls 缺失时，XML 正文判定为工具调用泄漏。"""
    xml = '<tool_calls>\n<invoke name="apply_patch">\n<parameter name="patch" string="true">*** Update File: src/a.ts</parameter>\n</invoke>\n</tool_calls>'
    assert _is_unexecuted_toolcall_xml(xml) is True


def test_toolcall_xml_fullwidth_pollution_detected():
    """2026-08 实测事故形态：XML 标签字母被替换为全角竖线 U+FF5C（<｜｜ool｜｜alls>）——
    归一化后仍必须判定为泄漏。"""
    polluted = "<｜｜ool｜｜alls>\n<｜｜nvo｜｜ke name=\"apply_patch\">\n<｜｜ara｜｜e｜｜er name=\"patch\">x</｜｜ara｜｜e｜｜er>\n</｜｜nvo｜｜ke>\n</｜｜ool｜｜alls>"
    assert _is_unexecuted_toolcall_xml(polluted) is True


def test_toolcall_xml_leak_after_text_detected():
    """v3.29（2026-08-09 复现）：模型先输出正常文本、末尾附 <tool_calls> XML——
    整段不以 '<' 开头（v3.28 原判定漏网），直接落库导致会话戛然而止、无结论/交付物。
    任意位置出现 <tool_calls> 标签必须判定为泄漏。"""
    leak = (
        "功能全部正常，只剩一个显示瑕疵：`-w` 格式串里的 `\\n` 在批处理里被吃了反斜杠，"
        "输出末尾多个 `n`。修掉它，然后完整测试两条重试路径：\n\n"
        '<tool_calls>\n<invoke name="apply_patch">\n<parameter name="newString" string="true">x</parameter>\n'
        '<parameter name="oldString" string="true">y</parameter>\n<parameter name="path" string="true">a.bat</parameter>\n'
        "</invoke>\n</tool_calls>"
    )
    assert _is_unexecuted_toolcall_xml(leak) is True


def test_toolcall_xml_leak_after_text_fullwidth_detected():
    """v3.29：文本 + 尾部全角污染 XML 同样拦截（归一化后按 <tool_calls> 定位）。"""
    leak = "先说结论：\n<｜｜ool｜｜alls>\n<｜｜nvo｜｜ke name=\"edit\">\n</｜｜nvo｜｜ke>\n</｜｜ool｜｜alls>"
    assert _is_unexecuted_toolcall_xml(leak) is True


def test_toolcall_xml_false_positives():
    """正常回复不误伤：普通文本、代码示例（< 开头但非工具调用 XML）。"""
    assert _is_unexecuted_toolcall_xml("普通回复内容") is False
    assert _is_unexecuted_toolcall_xml("<div>HTML 示例</div>") is False
    assert _is_unexecuted_toolcall_xml("") is False
    assert _is_unexecuted_toolcall_xml("   ") is False
    
    
    assert _is_unexecuted_toolcall_xml('<invoke name="apply_patch">x</invoke>') is True
    
    assert _is_unexecuted_toolcall_xml(None) is False




def test_dsml_toolcalls_detected():
    """<~DSML~tool_calls> 包裹形态 → 泄漏判定。"""
    dsml = ('<~DSML~tool_calls>\n<~DSML~invoke name="grep">\n'
            '<~DSML~parameter name="path" string="true">src</~DSML~parameter>\n'
            '</~DSML~invoke>\n</~DSML~tool_calls>')
    assert _is_unexecuted_toolcall_xml(dsml) is True


def test_dsml_toolcalls_after_text_detected():
    """文本 + 尾部 DSML（联调实测形态：模型思考耗尽后的异常输出）→ 拦截。"""
    leak = "让我读取相关文件继续分析。\n<~DSML~tool_calls>\n<~DSML~invoke name=\"file_read\">\n<~DSML~parameter name=\"path\" string=\"true\">x.go</~DSML~parameter>\n</~DSML~invoke>\n</~DSML~tool_calls>"
    assert _is_unexecuted_toolcall_xml(leak) is True


def test_dsml_invoke_alone_detected():
    """<~DSML~invoke>（无 tool_calls 包裹）同为未执行工具调用 → 拦截。"""
    assert _is_unexecuted_toolcall_xml('<~DSML~invoke name="grep">x</~DSML~invoke>') is True


def test_dsml_false_positives():
    """正常文本不误伤（~dsml~ 前缀 + invoke/tool_calls 才判定）。"""
    assert _is_unexecuted_toolcall_xml("DSML 是一种标记语言，本文档介绍其语法") is False
    assert _is_unexecuted_toolcall_xml("工具调用如下：tool_calls 字段") is False




def test_sanitize_keeps_body_drops_xml():
    """正文 + 泄漏 XML → 保留正文、丢弃 XML 块。"""
    from backend.orchestration.role_runner import _sanitize_unexecuted_toolcall
    leak = "调查完成。\n<~DSML~tool_calls>\n<~DSML~invoke name=\"grep\">x</~DSML~invoke>\n</~DSML~tool_calls>"
    assert _sanitize_unexecuted_toolcall(leak) == "调查完成。"


def test_sanitize_fullwidth_angle_variant():
    """全角尖括号变体（判定归一化算泄漏）→ 净化同样能定位截断点（review should-fix）。"""
    from backend.orchestration.role_runner import _sanitize_unexecuted_toolcall
    leak = "结论如下：\n＜tool_calls＞\n＜invoke name=\"edit\"＞x＜/invoke＞\n＜/tool_calls＞"
    assert _sanitize_unexecuted_toolcall(leak) == "结论如下："


def test_sanitize_fullwidth_polluted_dsml():
    """全角竖线污染 DSML（<｜｜DSML｜｜tool_calls>）→ 净化定位截断。"""
    from backend.orchestration.role_runner import _sanitize_unexecuted_toolcall
    leak = "先看这里：\n<\uff5c\uff5cDSML\uff5c\uff5ctool_calls>\n<\uff5c\uff5cDSML\uff5c\uff5cinvoke name=\"file_read\">x"
    assert _sanitize_unexecuted_toolcall(leak) == "先看这里："


def test_detect_actual_fullwidth_dsml_tool_marker():
    from backend.orchestration.role_runner import _is_unexecuted_toolcall_xml

    assert _is_unexecuted_toolcall_xml("<｜｜DSML｜｜tool_calls>") is True


def test_sanitize_pure_xml_returns_empty():
    """纯 XML 无正文 → 返回空（调用方回退 fallback 提示）。"""
    from backend.orchestration.role_runner import _sanitize_unexecuted_toolcall
    assert _sanitize_unexecuted_toolcall("<~DSML~tool_calls>x</~DSML~tool_calls>") == ""
    assert _sanitize_unexecuted_toolcall("") == ""
    assert _sanitize_unexecuted_toolcall("正常文本") == "正常文本"


def test_dsml_many_spaces_boundary():
    """空白限界（review nit，2026-08-10）：16 空格内命中，17+ 空格不判（有意权衡）。"""
    from backend.orchestration.role_runner import _sanitize_unexecuted_toolcall
    assert _is_unexecuted_toolcall_xml("<~DSML~" + " " * 16 + "tool_calls>") is True
    assert _is_unexecuted_toolcall_xml("<~DSML~" + " " * 17 + "tool_calls>") is False
    
    assert _sanitize_unexecuted_toolcall("正文\n<~DSML~" + " " * 16 + "tool_calls>x") == "正文"
    assert _sanitize_unexecuted_toolcall("正文\n<~DSML~" + " " * 17 + "tool_calls>x") == "正文\n<~DSML~" + " " * 17 + "tool_calls>x"
