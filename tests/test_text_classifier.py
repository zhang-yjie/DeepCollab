"""test_text_classifier.py — 14 号 §3.1 重构先手：TextIntentClassifier（解释器）。

- golden：与 fsm 薄委托逐条输入→输出一致（行为锁定，逻辑迁移不改判定）；
- 词表配置化：register_words 覆盖内置词表；
- 规则表达式注册：register_rule 新增判定，classify 按序评估；
- 统一入口 classify 与 ports.TextIntentClassifier 端口匹配。
"""

import asyncio  # noqa: F401  （保持与既有测试文件风格一致，端口断言在下方）

from backend.orchestration.fsm import (
    _is_confirm,
)
from backend.orchestration.text_classifier import (
    TextIntentClassifier, TextVerdict, classifier as default_classifier,
)
from backend.orchestration import ports




def test_golden_confirm_matches_fsm_delegate():
    """confirm 判定：新实现与 fsm 薄委托输出逐条一致。"""
    cases = [
        
        ("可以再优化一下", False),      
        ("不要执行这个方案", False),    
        ("先别开始", False),            
        ("不确认", False),
        ("这个方案有问题", False),      
        ("我不确认这个计划", False),    
        ("随便说点什么", False),        
        ("确认，开始执行", True),
        ("好的，可以", True),
        ("确认", True),
        ("可以", True),
        ("同意，就这样", True),
        ("开始吧", True),
        ("好的，开始执行", True),
        ("不是要你改，就这样执行", True),  
        ("不能再等了，开始吧", False),     
        ("", False),
        ("   ", False),
    ]
    c = TextIntentClassifier()
    for msg, expected in cases:
        assert c.is_confirm(msg) is expected, f"is_confirm({msg!r})"
        assert _is_confirm(msg) is expected, f"fsm._is_confirm({msg!r})"




def test_register_words_overrides_builtin():
    c = TextIntentClassifier()
    c.register_words(confirm=["okay"], negative_confirm=("不要",),
                     modify_action=("重来",), confirm_start=("上",))
    
    assert c.is_confirm("确认") is False
    assert c.is_confirm("okay") is True
    assert c.is_confirm("不要 okay") is False  
    assert c.is_confirm("可以重来") is False   




def test_register_rule_and_classify_order():
    c = TextIntentClassifier()

    def custom_rule(text, ctx):
        if "自定义" in (text or ""):
            return "custom_value"
        return None

    c.register_rule("custom_kind", custom_rule)
    
    v = c.classify("给我来个自定义需求")
    assert v is not None and v.kind == "custom_kind" and v.value == "custom_value"
    
    v2 = c.classify("确认")
    assert v2 is not None and v2.kind == "confirm"
    
    assert c.classify("随便聊聊天气") is None


def test_classifier_matches_text_intent_classifier_port():
    """实现 13 号 ports.TextIntentClassifier 端口（结构类型兼容）。"""
    assert isinstance(default_classifier, ports.TextIntentClassifier)
    assert isinstance(TextIntentClassifier(), ports.TextIntentClassifier)


def test_verdict_dataclass_fields():
    v = TextVerdict("confirm", True, "is_confirm")
    assert v.kind == "confirm" and v.value is True and v.reason == "is_confirm"
