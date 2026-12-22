"""backend/orchestration/text_classifier.py — 文本意图分类器（14 号 §3.1 重构先手）。

解释器模式：把 fsm.py 散落文本判定收敛为单一入口——
- `_is_confirm`（fsm.py:2056-2134，M-opt B3 两层规则 + 兜底修改）
（2026-08-10：预算降档判定 _is_degrade 已随档位预算移除；
 2026-08-17：修改意图判定 revision_intent 已整体删除——深度折叠仅手动触发，
 摘要统一带「以最后用户对话为准」提醒，不做词表判定）

设计：
- 词表配置化：内置词表为模块级常量，`register_words()` 可整体覆盖（config 驱动扩展）；
- 规则表达式注册：`register_rule()` 注册附加判定（name/kind/函数），`classify()` 按注册
  顺序执行——新增判定 = 注册一行，零改核心（13 号 A2 精神）；
- 实现 ports.TextIntentClassifier 端口（`classify(text, ctx) -> TextVerdict | None`）。

**行为锁定红线**：三判定逻辑从 fsm.py 原样迁移（0 LLM、纯字符串/正则、位置限定反例
逐条保留）；fsm.py 保留薄委托函数（签名与调用点不变），既有测试矩阵即 golden。
"""

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger("orchestration.text_classifier")




@dataclass
class TextVerdict:
    """一次文本判定的统一结果。kind ∈ confirm/revision/自定义规则名。"""
    kind: str
    value: Any
    reason: str = ""





CONFIRM_WORDS = ("确认", "同意", "可以", "好的", "没问题", "ok", "okay", "yes", "批准", "就这样", "开始", "执行", "继续")

NEGATIVE_CONFIRM_WORDS = ("不确认", "不同意", "不可以", "否决", "先别", "不要执行", "别开始")

MODIFY_ACTION_WORDS = ("再改", "优化一下", "调整一下", "有问题", "不对", "重出")

CONFIRM_START_WORDS = ("开始", "执行", "就这样", "开工")




class TextRule:
    """一条可注册文本判定规则：kind + 匹配函数（返回判定值或 None）。"""

    def __init__(self, kind: str, matcher: Callable[[str, Any], Any]) -> None:
        self.kind = kind
        self.matcher = matcher


class TextIntentClassifier:
    """文本意图分类器（解释器模式，实现 ports.TextIntentClassifier）。

    内置判定（is_confirm）与注册规则共用 `classify()` 入口；词表经
    `register_words()` 覆盖（全局生效）。
    """

    def __init__(self) -> None:
        self._rules: list[TextRule] = []
        
        
        self._confirm_words = CONFIRM_WORDS
        self._negative_confirm_words = NEGATIVE_CONFIRM_WORDS
        self._modify_action_words = MODIFY_ACTION_WORDS
        self._confirm_start_words = CONFIRM_START_WORDS

    

    def register_words(self, *, confirm=None, negative_confirm=None,
                       modify_action=None, confirm_start=None) -> None:
        """覆盖本实例词表（None = 保持现状）。revision 词表走 config，不在此列。"""
        if confirm is not None:
            self._confirm_words = tuple(str(w) for w in confirm)
        if negative_confirm is not None:
            self._negative_confirm_words = tuple(str(w) for w in negative_confirm)
        if modify_action is not None:
            self._modify_action_words = tuple(str(w) for w in modify_action)
        if confirm_start is not None:
            self._confirm_start_words = tuple(str(w) for w in confirm_start)

    

    def register_rule(self, kind: str, matcher: Callable[[str, Any], Any]) -> None:
        """注册附加判定规则（在 classify 内置判定之后按注册顺序评估）。

        matcher(text, ctx) -> 判定值（非 None = 命中）或 None。
        """
        self._rules.append(TextRule(kind, matcher))

    

    def is_confirm(self, msg: str) -> bool:
        """用户 gate 响应判定：确认 or 修改（两层规则 + 兜底修改）。

        规则（按序）：
        1. 显式否定确认式（句首 / 紧邻确认词，非全句任意位置）→ 修改；
        2. 修改动作词（句首 / 紧邻确认词之后）→ 修改（动作词优先级 > 确认词子串，
           如「可以再优化一下」含「可以」仍判修改）；
        3. 整句 ≈ 确认词，或 确认词 +（分隔）+（确认词 | 开始/执行/就这样/开工）→ 确认；
        4. 兜底判修改（最安全，不擅自开工）。

        位置限定反例规避：
        - 「不能再等了，开始吧」：句首「不能」不在否定词表、无确认词开头 → 兜底修改
          （保守不擅自开工，文档认可方向）；
        - 「不是要你改，就这样执行」：「改」在句中不紧邻确认词 → 不命中规则 2 →
          规则 3「就这样执行」→ 确认。
        """
        m = (msg or "").strip().lower()
        if not m:
            return False

        
        if m.startswith(self._negative_confirm_words):
            return False
        for cw in self._confirm_words:
            idx = m.find(cw)
            if idx >= 0:
                rest = m[idx + len(cw):].lstrip(" ，,、:：")
                if rest.startswith(self._negative_confirm_words):
                    return False

        
        if m.startswith(self._modify_action_words):
            return False
        for cw in self._confirm_words:
            idx = m.find(cw)
            if idx >= 0 and any(w in m[idx + len(cw):] for w in self._modify_action_words):
                return False

        
        if m in self._confirm_words:
            return True
        for cw in self._confirm_words:
            if m.startswith(cw):
                rest = m[len(cw):].lstrip(" ，,、:：")
                if not rest or rest in self._confirm_words:
                    return True
                if rest.startswith(self._confirm_start_words):
                    return True
                if rest and all(c in "吧呀啊了！。.~～" for c in rest):
                    return True
        
        
        
        
        for sw in ("就这样", "开工"):
            idx = m.find(sw)
            if idx >= 0:
                prefix = m[max(0, idx - 4):idx]
                if not any(n in prefix for n in ("不", "别", "否")):
                    return True

        
        return False

    

    def classify(self, text: str, ctx: Any = None) -> Optional[TextVerdict]:
        """解释器主入口：内置判定（is_confirm）+ 注册规则按序评估，首个命中即返回。

        ctx 可选：携带自定义规则所需的上下文。
        """
        if self.is_confirm(text):
            return TextVerdict("confirm", True, "is_confirm")
        for rule in self._rules:
            value = rule.matcher(text, ctx)
            if value is not None:
                return TextVerdict(rule.kind, value, f"rule:{rule.kind}")
        return None



classifier = TextIntentClassifier()
