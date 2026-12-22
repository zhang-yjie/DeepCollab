# -*- coding: utf-8 -*-
"""上下文硬预算工具（记忆系统设计阶段 A 的预算闭环组件）。

独立模块：先于记忆分层/压缩逻辑落地"总预算 - 输出预留 - 安全余量"的
机械预算核算。token 估算口径与 backend/memory/store.py 的 _estimate_tokens
一致（UTF-8 字节 / 4），供阶段 A 后续压缩触发与熔断判定复用。
"""

import logging

logger = logging.getLogger(__name__)


def estimate_tokens(text: str) -> int:
    """token 粗估：UTF-8 字节数 // 4（与 store.py 的 _estimate_tokens 同一密度口径）。"""
    return len(text.encode("utf-8")) // 4


def estimate_messages_tokens(messages: list[dict]) -> int:
    """对消息列表逐条估算：role、content、name（如有）分别求和；缺 content 按空串。"""
    total = 0
    for msg in messages:
        total += estimate_tokens(str(msg.get("role", "")))
        total += estimate_tokens(str(msg.get("content", "")))
        if msg.get("name") is not None:
            total += estimate_tokens(str(msg["name"]))
    return total


class ContextBudgetManager:
    """上下文硬预算管理器：从 cfg 的 context 段读取预算参数并核算可用记忆预算。"""

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        context = cfg.get("context") or {}
        self.hard_budget_enabled = bool(context.get("hard_budget_enabled", True))
        self.max_context_tokens = int(context.get("max_context_tokens", 600000))
        self.output_reserve_ratio = float(context.get("output_reserve_ratio", 0.2))
        self.safety_margin_ratio = float(context.get("safety_margin_ratio", 0.1))

    @property
    def enabled(self) -> bool:
        """硬预算开关是否开启。"""
        return self.hard_budget_enabled

    def hard_limit(self) -> int:
        """硬上限（总预算）；provider_limit 未知时不参与 min，直接返回 max_context_tokens。"""
        return self.max_context_tokens

    def reserve(self) -> int:
        """输出预留 + 安全余量：round(硬上限 × (output_reserve_ratio + safety_margin_ratio))。"""
        return round(self.hard_limit() * (self.output_reserve_ratio + self.safety_margin_ratio))

    def memory_budget(self) -> int:
        """记忆可用净预算 = 硬上限 - 预留。"""
        return self.hard_limit() - self.reserve()

    def check(self, messages: list[dict], layer_tokens: dict[str, int] | None = None) -> dict:
        """检查当前消息量是否超出记忆净预算，返回结构化结果。"""
        total_est = estimate_messages_tokens(messages)
        budget = self.memory_budget()
        return {
            "enabled": self.enabled,
            "total_est": total_est,
            "budget": budget,
            "over": total_est > budget,
            "layer_tokens": layer_tokens or {},
        }


def _pop_oldest_pair(msgs: list[dict]) -> bool:
    """删除最旧的一对 user+assistant（保持对话完整性）；找不到可删对返回 False。

    索引从 1 起扫（避开索引 0 的 system 主提示），且只删到 len-2 为止
    （最后一条用户消息永不被删）。
    """
    for i in range(1, len(msgs) - 2):
        if msgs[i].get("role") == "user" and msgs[i + 1].get("role") == "assistant":
            del msgs[i:i + 2]
            return True
    return False


def enforce_budget(messages: list[dict], manager: ContextBudgetManager) -> list[dict]:
    """组装后统一裁剪：超限按降级顺序裁剪，未超限原样返回。

    降级顺序：
    1) 从尾部向前删除 role=system 的辅助注入消息（保留索引 0 的 system 主提示），
       每删一条重新估算；
    2) 仍超限则从历史中删除最旧的 user/assistant 对（保留最近至少 5 对），
       每删一对重新估算；
    最后一条用户消息（列表最后一个元素）在任何情况下不删除；仍超限返回当前
    裁剪结果并记录 logger.warning（含估算/预算值）。
    """
    if not manager.enabled:
        return messages
    if not manager.check(messages)["over"]:
        return messages
    result = list(messages)
    # 第一步：删辅助 system 注入（保留索引 0 主提示）
    while manager.check(result)["over"]:
        victim = None
        for i in range(len(result) - 1, 0, -1):
            if result[i].get("role") == "system":
                victim = i
                break
        if victim is None:
            break
        del result[victim]
    # 第二步：删最旧 user/assistant 对，保留最近至少 5 对
    while manager.check(result)["over"]:
        pairs = sum(
            1 for i in range(1, len(result) - 1)
            if result[i].get("role") == "user" and result[i + 1].get("role") == "assistant"
        )
        if pairs <= 5 or not _pop_oldest_pair(result):
            break
    if manager.check(result)["over"]:
        final = manager.check(result)
        logger.warning(
            "budget: 组装后裁剪仍超限 total_est=%s budget=%s",
            final["total_est"],
            final["budget"],
        )
    return result
