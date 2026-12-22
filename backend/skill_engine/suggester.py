"""skill_engine/suggester.py — Skill 建议器（阶段 8：只建议，不激活，不切换控制权）。

设计约束（§阶段 8）：
- 系统可以建议 Skill，但不得自动激活或静默切换控制权：本模块是纯函数，
  不持有 arbiter/engine 引用、不产生任何状态迁移；调用方（如 plan 工具）
  只把建议作为数据回传，激活仍必须经用户显式指令走 arbiter.activate；
- 建议记录不含敏感正文：输入特征只保留计数与固定词表命中标签，
  reason 为模块内固定文案（仅含计数与词表标签），输出不含用户原文；
- 配置开关 skill_suggestions.enabled 默认开（suggestions_enabled 读取，缺段/缺键回退 True）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# 固定场景词表：命中标签 → 模板 Skill id（match_keywords 只返回词表标签，不回传原文）
SCENARIO_KEYWORDS: dict[str, str] = {
}

# 协作建议信号阈值：至少两个信号才建议协作（避免单信号噪音）
COLLAB_SIGNAL_THRESHOLD = 2
STEP_SIGNAL = 3
FILE_SIGNAL = 3
MINUTES_SIGNAL = 30


@dataclass(frozen=True)
class TaskFeatures:
    """任务特征（调用方提取；只含计数与词表标签，不含用户正文）。"""

    step_count: int = 0
    file_scope_count: int = 0
    estimated_minutes: int = 0
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillSuggestion:
    """建议数据（skill_id + 固定文案 reason + 置信度；不含用户内容）。"""

    skill_id: str
    reason: str
    confidence: float

    def to_dict(self) -> dict:
        return {"skill_id": self.skill_id, "reason": self.reason,
                "confidence": round(self.confidence, 2)}


def match_keywords(text: str) -> tuple[str, ...]:
    """扫描文本命中固定场景词表，只返回词表标签（绝不回传原文片段）。"""
    if not text:
        return ()
    return tuple(kw for kw in SCENARIO_KEYWORDS if kw in text)


def suggestions_enabled(cfg: Any) -> bool:
    """读 config 的 skill_suggestions.enabled；缺段/缺键/非法回退 True（默认开）。"""
    if not isinstance(cfg, dict):
        return True
    seg = cfg.get("skill_suggestions")
    if not isinstance(seg, dict):
        return True
    return bool(seg.get("enabled", True))


def suggest_skills(features: TaskFeatures, *, enabled: bool = True,
                   active_skill_id: str = "") -> list[SkillSuggestion]:
    """纯函数建议：开关关闭或已有激活技能时返回空（不干扰顶层控制权）。"""
    if not enabled or active_skill_id:
        return []
    signals: list[str] = []
    if features.step_count >= STEP_SIGNAL:
        signals.append(f"steps={features.step_count}")
    if features.file_scope_count >= FILE_SIGNAL:
        signals.append(f"files={features.file_scope_count}")
    if features.estimated_minutes >= MINUTES_SIGNAL:
        signals.append(f"minutes={features.estimated_minutes}")
    out: dict[str, SkillSuggestion] = {}
    if len(signals) >= COLLAB_SIGNAL_THRESHOLD:
        out["collaboration-workflow"] = SkillSuggestion(
            "collaboration-workflow",
            "任务命中多信号（" + "、".join(signals) + "），建议协作工作流承接"
            "（仅建议，需用户显式激活）",
            min(0.9, 0.5 + 0.1 * len(signals)),
        )
    for kw in features.keywords:
        tpl = SCENARIO_KEYWORDS.get(kw)
        if not tpl:
            continue
        sug = SkillSuggestion(
            tpl, f"任务特征命中场景词表（{kw}），建议模板承接（仅建议，需用户显式激活）",
            0.5)
        old = out.get(tpl)
        if old is None or old.confidence < sug.confidence:
            out[tpl] = sug
    return list(out.values())
