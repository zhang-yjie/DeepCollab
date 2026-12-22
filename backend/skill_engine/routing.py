"""skill_engine/routing.py — 聊天轮次前置仲裁（失败关闭，不阻断 Solo）。

resolve_chat_turn（v1 §5）：路由 + 触发词激活。有活跃实例直接进入 skill 模式；
无实例时对用户消息做触发词完全相等匹配，唯一命中经 activate_by_trigger 激活
（与 skill_start 同一写路径）；无命中/冲突/禁用/异常一律 solo 失败关闭。
route_chat_turn 保留为只读兼容入口（不激活）。

普通技能（kind=normal，无状态机）不建实例、不走状态机，命中触发词时返回
inline_skill_id + inline_request（DSH 手势语义）：本轮把 SKILL.md 正文直接注入
上下文，剥掉触发词前缀后按手册执行，避免前缀被当普通文本导致模型自行发挥。
"""

from __future__ import annotations

import re
from typing import Any, Optional


def strip_trigger_prefix(message: str, trigger: str) -> str:
    """剥掉消息开头的技能触发词，返回用户真正的需求文本。

    前端 `/` 菜单插入的是「触发词 + 空格」，触发词本身不是需求内容；
    剥净后交给模型的是干净请求。触发词后无内容时返回空串（调用方按
    「按手册开始执行」处理）。触发词含空格或出现兼容字符导致前缀无法
    精确对齐时退化为返回原文，绝不丢用户内容。
    """
    from backend.skill_engine.definition import normalize_trigger

    raw = str(message or "").strip()
    nt = normalize_trigger(trigger)
    if not raw or not nt:
        return raw
    nt_words = nt.split()
    head = list(re.finditer(r"\S+", raw))[:len(nt_words)]
    if len(head) == len(nt_words) and [
            normalize_trigger(m.group(0)) for m in head
    ] == nt_words:
        return raw[head[-1].end():].strip()
    return raw


def route_chat_turn(conv_id: str, service: Any = None) -> dict:
    """聊天轮次路由判定：

    - 无激活技能实例 → {"mode": "solo"}（与未接入时完全一致）；
    - 有激活/挂起实例 → {"mode": "skill", skill_id/instance_id/state}；
    - 服务未初始化、注册表失败、运行时异常 → 一律 {"mode": "solo"} 失败关闭，
      绝不因 Skill 故障影响普通请求。
    """
    try:
        if service is None:
            from backend.skill_engine.service import get_skill_service
            service = get_skill_service()
        route = service.runtime.arbiter.route(conv_id)
        if route != "skill":
            return {"mode": "solo"}
        active = service.runtime.arbiter.active_instance(conv_id)
        return {
            "mode": "skill",
            "skill_id": active.skill_id if active else "",
            "instance_id": active.instance_id if active else "",
            "state": active.state if active else "",
        }
    except Exception:
        return {"mode": "solo", "fallback": "skill_service_unavailable"}


def resolve_chat_turn(conv_id: str, message: str = "",
                      service: Any = None) -> dict:
    """聊天轮次路由 + 触发词激活（§5）。返回 mode/skill_id/instance_id/state/
    activated_by_trigger/turn_handler/pending_consultation。

    普通技能命中时 mode 仍为 solo，另带 inline_skill_id / trigger /
    inline_request 三个字段供主流程注入手册正文（不建实例、不改控制权）。
    """
    try:
        if service is None:
            from backend.skill_engine.service import get_skill_service

            service = get_skill_service()
        active = service.runtime.arbiter.active_instance(conv_id)
        if active is not None:
            definition = service.registry.get(active.skill_id)
            pending = ""
            try:
                rec = service.active_consultation(active.instance_id)
                pending = str(rec.get("consultation_id") or "") if rec else ""
            except AttributeError:
                pending = ""
            return {"mode": "skill",
                    "skill_id": active.skill_id,
                    "instance_id": active.instance_id,
                    "state": active.state,
                    "activated_by_trigger": False,
                    "turn_handler": definition.turn_handler if definition else "",
                    "pending_consultation": pending}
        act = service.activate_by_trigger(conv_id, message or "")
        if not act.get("activated"):
            reason = act.get("reason", "no_match")
            if reason == "normal_skill" and act.get("skill_id"):
                return {"mode": "solo", "reason": "normal_skill",
                        "inline_skill_id": act["skill_id"],
                        "trigger": act.get("trigger", ""),
                        "inline_request": strip_trigger_prefix(
                            message or "", act.get("trigger", ""))}
            return {"mode": "solo", "reason": reason}
        definition = service.registry.get(act["skill_id"])
        return {"mode": "skill",
                "skill_id": act["skill_id"],
                "instance_id": act["instance_id"],
                "state": act["state"],
                "activated_by_trigger": True,
                "trigger": act.get("trigger", ""),
                "turn_handler": definition.turn_handler if definition else "",
                "pending_consultation": ""}
    except Exception:
        return {"mode": "solo", "fallback": "skill_service_unavailable"}
