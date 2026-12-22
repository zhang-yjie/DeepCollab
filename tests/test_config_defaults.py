# -*- coding: utf-8 -*-
"""v3.72：设置面板「恢复默认」数据源 GET /api/config/defaults——返回代码内置默认
提示词（认知启发 + 内置 7 场景），不合并用户覆盖。用于「恢复默认」按钮回填表单。"""
import asyncio
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def test_config_defaults_returns_code_defaults():
    """defaults 接口返回新代码默认值（同步后的认知启发 + 7 个 .md 场景正文），且不含旧默认。"""
    import backend.main as m

    d = asyncio.run(m.api_config_defaults())
    assert "复杂需求先复述用户的要求" in d["cognitive_hints"], "认知启发默认应为新版五条"
    assert "用大白话解释，再陈列事实和证据" in d["cognitive_hints"], "五条默认应完整"
    assert "分析要客观" not in d["cognitive_hints"], "旧一行版默认不应返回"
    assert "写操作前系统会按操作危险度确认" not in d["cognitive_hints"], "旧 7 类动作默认不应返回"
    _hints = d["cognitive_hints"]
    assert _hints.index("与你推理情况矛盾时") < _hints.index("必须有据可依"), \
        "默认顺序应为「与推理矛盾先确认」在第 2 位、「回答有据可依」在第 3 位"
    assert set(d["scenes"].keys()) == {
        "programming", "writing", "office", "encyclopedia",
        "deep-learning", "brainstorming", "system-optimization",
    }, "内置 7 场景默认齐全"
    assert d["scenes"]["programming"]["system_prompt"].startswith("你是很有用的软件开发助手"), \
        "场景默认应为同步后的新正文"