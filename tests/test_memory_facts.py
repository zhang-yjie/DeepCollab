# -*- coding: utf-8 -*-
"""format_project_facts 测试（记忆系统设计阶段 D 项目事实注入）。"""
import re

from backend.memory.facts import format_project_facts


def test_full_fields_two_items():
    """2 条完整字段：输出含 content、来源 user:message:123、日期形如 YYYY-MM-DD。"""
    items = [
        {
            "kind": "convention",
            "subject": "测试命令",
            "content": "使用 pytest tests/ 跑测试",
            "source_type": "user",
            "source_id": "message:123",
            "created_at": 1700000000,
        },
        {
            "kind": "decision",
            "subject": "技术选型",
            "content": "后端用 Python",
            "source_type": "assistant",
            "source_id": "message:456",
            "created_at": 1700003600,
        },
    ]
    out = format_project_facts(items)
    assert "使用 pytest tests/ 跑测试" in out
    assert "后端用 Python" in out
    assert "来源 user:message:123" in out
    assert re.search(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", out)
    assert out.count("\n") == 1  # 两条 → 两行


def test_empty_items():
    """空列表返回空字符串。"""
    assert format_project_facts([]) == ""


def test_missing_fields_fallback():
    """缺失字段不抛异常且输出含 '未知' 兜底。"""
    out = format_project_facts([{"content": "没有元数据的事实"}])
    assert "没有元数据的事实" in out
    assert "未知" in out
