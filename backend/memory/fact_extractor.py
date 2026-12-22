# -*- coding: utf-8 -*-
"""LLM 事实提取器（事实记录闭环生产端，记忆系统设计 §5.3 落地）。

与 make_llm_summarizer 同构：压缩后台调用跟随牛马（worker）当前配置的模型
（resolve_role_credentials_live 调用时解析；牛马失败自动回退临时工 subtask
重试一次），把压缩折叠的消息原文转为
结构化候选事实 JSON 数组，供 MemoryManager._extract_fact_candidates 落
pending 行（用户确认后才注入上下文）。

候选字段：subject（标题）、content（事实句）、kind（白名单）、
scope（project/global）、importance（0~1）。解析失败 → 空列表（降级不阻塞压缩）。
"""

import json
import re

from backend.memory.llm_call import role_credentials, stream_text_with_role_fallback

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)
_ARRAY_RE = re.compile(r"\[\s*\{.*?\}\s*\]", re.S)

_FACT_KINDS = ("convention", "preference", "constraint", "fact")

_PROMPT = """你是一个长期事实提取器。只提取「很少改变、跨任务仍然成立」的用户信息与用户明确指定的长期规则，
输出 JSON 数组，不要输出任何多余文字与 Markdown。

每条格式：{"subject": "<标题≤30字>", "content": "<单条事实句，≤120字>", "kind": "convention|preference|constraint|fact", "scope": "project", "importance": 0.5}

准入判据（两条都满足才提取，否则丢弃）：
- 半年后仍然成立：属于用户的固有信息或长期约定，不是本次任务的内容；
- 与具体任务无关：换个项目、换个需求依然适用。

只提取这两类：
- 用户自身的稳定信息：姓名、称呼、所在城市、职业身份、长期使用的语言与沟通习惯；
- 用户明确指定的长期规则：禁止或必须做的事、固定的工作方式、固定的目录与运行环境、长期技术约束。

明确不提取（即使对话中反复出现）：
- 本次需求、目标、方案、取舍、进度、待办与下一步计划；
- 排查过程、报错、根因、临时结论与推测；
- 排查中提到的代码位置、函数名、行号、一次性数字与临时配置；
- 只在本次任务内成立的决策；
- assistant 的结论与建议：只从 user 消息提取，其他角色消息仅作上下文。

其他要求：
- scope 一律固定 "project"：提取的事实默认归属当前项目，不自行判断是否全局——是否全局由用户确认时决定；
- 绝不虚构；没有满足准入判据的内容输出 []
- 最多输出 5 条，按长期性降序，宁缺毋滥"""


def _valid_candidate(d) -> bool:
    """候选字段校验：content 非空 + kind 白名单。scope 不作为丢弃条件——
    提取器统一输出 project，落库端（_extract_fact_candidates）对非法/缺失 scope 兜底 project。
    """
    if not isinstance(d, dict):
        return False
    content = str(d.get("content") or "").strip()
    if not content:
        return False
    kind = str(d.get("kind") or "").strip()
    if kind not in _FACT_KINDS:
        return False
    return True


def parse_candidates(text: str) -> list[dict]:
    """LLM 输出文本 → 候选 dict 列表。依次尝试：直接 JSON、代码块包裹、数组片段正则。"""
    if not text or not text.strip():
        return []
    candidate = text.strip()
    m = _FENCE_RE.search(candidate)
    if m:
        candidate = m.group(1).strip()
    try:
        data = json.loads(candidate)
        if isinstance(data, list):
            return [d for d in data if _valid_candidate(d)]
    except (ValueError, TypeError):
        pass
    m = _ARRAY_RE.search(text)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, list):
                return [d for d in data if _valid_candidate(d)]
        except (ValueError, TypeError):
            pass
    return []


def make_llm_fact_extractor(llm_manager, config: dict | None = None):
    """构造异步提取回调 `async (msgs: list[dict]) -> list[dict]`。

    凭证跟随牛马（worker）：每次调用时经 resolve_role_credentials_live 解析
    （config_var 最新配置热生效 > 会话级 worker 覆盖 > 全局 roles.worker >
    回退 roles.main > 顶层特设配置最高优先）。
    调用失败（异常或 stream_error 事件）自动回退临时工（subtask）凭证重试一次
    （llm_call.stream_text_with_role_fallback）；仍失败异常上抛由调用方
    （_extract_fact_candidates）兜底为 []。
    """
    def _resolve_credentials(role: str = "worker") -> tuple[str, str, str, str, str, int]:
        return role_credentials(config, role)

    async def extract(msgs: list[dict]) -> list[dict]:
        parts = []
        for m in msgs or []:
            content = (m.get("content") or "").strip()
            if not content:
                continue
            parts.append(f"【{m.get('role', '')}】\n{content}")
        if not parts:
            return []
        messages = [
            {"role": "system", "content": _PROMPT},
            {"role": "user", "content": "\n\n".join(parts)},
        ]
        primary = _resolve_credentials("worker")
        fb_model, fb_key, fb_url, fb_fmt, fb_pid, _ = _resolve_credentials("subtask")
        text = await stream_text_with_role_fallback(
            llm_manager, messages, primary[5], primary[:5],
            (fb_model, fb_key, fb_url, fb_fmt, fb_pid),
        )
        return parse_candidates(text)

    return extract
