# -*- coding: utf-8 -*-
"""项目事实格式化工具（记忆系统设计阶段 D）。

将记忆项（memory_items 的行 dict）格式化为跨会话项目事实注入文本，
供 fsm 层在组装 system 注入段时调用。

本模块不做条数截断：调用方应传 get_active_memory_items(limit=8) 的结果
（截断由调用方的 limit 参数控制），format_project_facts 只负责逐条
格式化并按换行拼接。
"""

import time


def format_project_facts(items: list[dict]) -> str:
    """把记忆项列表格式化为项目事实文本，每项一行。

    单行格式：[项目事实|kind={kind}|来源 {source_type}:{source_id}|{YYYY-MM-DD}] {content}

    - created_at 为秒级时间戳，用 time.strftime('%Y-%m-%d', time.localtime(created_at))
      格式化；缺失或非法（非数值）时日期显示 '未知'。
    - kind / source_type / source_id 缺失时显示 '未知'。
    - 多行用 '\\n' 连接；items 为空返回空字符串。

    调用方应传 get_active_memory_items(limit=8) 的结果（截断由 limit 控制）。
    """
    lines = []
    for item in items:
        kind = str(item.get("kind") or "未知")
        src_type = str(item.get("source_type") or "未知")
        src_id = str(item.get("source_id") or "未知")
        content = str(item.get("content") or "")
        lines.append(
            "[项目事实|kind={kind}|来源 {src_type}:{src_id}|{date}] {content}".format(
                kind=kind,
                src_type=src_type,
                src_id=src_id,
                date=_format_date(item.get("created_at")),
                content=content,
            )
        )
    return "\n".join(lines)


def _format_date(created_at) -> str:
    """秒级时间戳 → YYYY-MM-DD；缺失或非法返回 '未知'。"""
    if created_at is None:
        return "未知"
    try:
        ts = int(created_at)
    except (TypeError, ValueError):
        return "未知"
    try:
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return "未知"
