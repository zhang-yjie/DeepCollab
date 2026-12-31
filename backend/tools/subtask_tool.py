"""tools/subtask_tool.py — 委派子会话执行器（Deep Collab 迭代 2 改造版）。

与 deep-agent 版差异（§6.2：五角色共用一套委派通道，差异只在 role profile）：
- SubtaskTool 增加 `role` 参数：expert / worker / subtask / inspector 共用同一执行器，
  按 role profile 决定模型/思考档位/max_tokens/工具集/persona/产出模板（§2.2）；
- 凭证解析不再依赖 backend.resolver，改用 config.roles + providers 内联解析；
- 保留：300s 整体超时（§6.3 subtask_timeout_s 可配）、command fail-closed（§12#25）、
  工具结果 head+tail 截断、子会话独立（§5.2 隔离）、只读白名单命令放行。

迭代 3（M2 后半）：worker/inspector profile 接入同一委派通道（§6.2 三角色共用），
嵌套深度护栏（§12#17：子会话内 depth+1；worker/inspector 可再委派 1 层且只能委派
临时工；临时工/专家为终端）——工具层 worker/inspector 暴露 delegate 锚点，
expert/subtask 不暴露；subtask_max_tool_iters 从 config.guards 读取（§9.2）。

v3.85（用户拍板）：超时护栏下沉到子会话单工具层——单个工具卡死 → 该工具
返回超时失败（子会话模型拿到错误可换策略继续），不再整体 300s 超时作废全部产出。
整体 subtask_timeout_s 保留为最后兜底。
"""

import asyncio
import copy as _copy
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from typing import Optional
from contextvars import ContextVar

from backend.orchestration.emit import emit

from backend.tools.base import Tool, ToolResult, strip_tool_prefix
from backend.core.prompt_registry import get_registry, role_chinese_think_enabled
from backend.core.context import (
    ws_var, llm_manager_var, memory_var, config_var,
    parent_conv_id_var, project_id_var, workspace_var,
    reasoning_effort_var, cancel_event_var, subtask_task_id_var,
)
from backend.trace import trace_enabled

logger = logging.getLogger(__name__)


def _is_retryable_stream_error(e: Exception) -> bool:
    """网络传输类错误（httpx/httpx2 ReadError/ReadTimeout/RemoteProtocolError 等）→ 可安全重试。

    2026-08-18 实测：opencode.ai 网关流式响应中途断连抛 httpx.ReadError，评审类
    子会话产出因此丢失。判定统一走 backend.llm.client.is_stream_interrupt（httpx /
    httpx2 / httpcore / httpcore2 四族 + openai 包装类）——openai SDK 3.x 改用 httpx2
    后裸抛的读超时同样命中，不再漏判。
    """
    try:
        from backend.llm.client import is_stream_interrupt

        return is_stream_interrupt(e)
    except Exception:
        return (type(e).__module__ or "").startswith("httpcore")


def _extract_json_obj(text: str, require_keys: tuple = ()) -> dict | None:
    """从文本中提取第一个可解析的 JSON 对象（代码块/括号配对容错）。

    阶段 9：require_keys 非空时按契约键定位——跳过缺少任一键的对象继续
    扫描（容忍「分析文字 + JSON」混合输出，真实 LLM 常在交卷 JSON 前
    附带推理文字，首个 {...} 未必是交卷对象）。
    """
    if not text:
        return None
    candidates: list[str] = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text):
        candidates.append(m.group(1).strip())
    depth = 0
    start = -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    candidates.append(text[start:i + 1])
                    start = -1
    for cand in candidates:
        try:
            data = json.loads(cand)
        except Exception:
            continue
        if isinstance(data, dict):
            if not require_keys or all(k in data for k in require_keys):
                return data
    return None


_CONTRACT_STATUS_VALUES = ("completed", "running", "blocked")
_CONTRACT_STATUS_RE = re.compile(r'"status"\s*:\s*"?(completed|running|blocked)"?')
_CONTRACT_RESULT_DELIM_RE = re.compile(
    r"(?im)^[ \t]*(?:-{2,}[ \t]*RESULT[ \t]*-{2,}|={2,}[ \t]*RESULT[ \t]*={2,}"
    r"|RESULT[ \t]*[:：])[ \t]*"
)


def _contract_result_body(text: str) -> str:
    """分段契约正文段：`---RESULT---` 分隔行之后的内容（无分隔行返回空串）。"""
    m = _CONTRACT_RESULT_DELIM_RE.search(text or "")
    return (text or "")[m.end():].strip() if m else ""


_CONTRACT_STATUS_KEY_RE = re.compile(r'"status"\s*:')


_TURNIN_STATUS_VALUES = ("completed", "partial", "failed", "blocked")

_TURNIN_MAX_ATTEMPTS = 2
_TURNIN_RETRY_MIN_REMAINING = 60.0
_TURNIN_MAX_TOKENS_CAP = 32768
_SUBTASK_HARD_TIMEOUT_GRACE = 120.0
_SUBTASK_TURNIN_BUDGET_S = 180.0
_SUBTASK_SEGMENT_RATIO = 0.7
_ORIGINAL_RESULT_LIMIT = 8000

_EMPTY_RESPONSE_RETRY_DEFAULT = 1
_CONTEXT_INPUT_DEFAULT = 600_000
_CONTEXT_WARN_RATIO_DEFAULT = 0.75
_CONTEXT_SEAL_RATIO_DEFAULT = 0.9
_CONTEXT_WATERMARK_MIN_TOKENS = 10_000

_EMPTY_RESPONSE_RETRY_PROMPT = (
    "【系统提示】你上一轮的回复是空的：既没有正文，也没有工具调用"
    "（上游流式响应异常，该轮未执行任何动作）。请立刻重新输出本轮内容："
    "要么直接给出正文，要么通过结构化 tool_calls 调用工具，不要输出空回复。"
)


def _empty_response_retry_limit(config: dict | None = None) -> int:
    """空响应重试次数上限（guards.subtask_empty_response_retry，默认 1）。"""
    try:
        v = int(((config or {}).get("guards") or {}).get(
            "subtask_empty_response_retry", _EMPTY_RESPONSE_RETRY_DEFAULT))
    except (TypeError, ValueError):
        v = _EMPTY_RESPONSE_RETRY_DEFAULT
    return max(0, v)


def _context_watermarks(config: dict | None = None) -> tuple[int, int]:
    """子会话上下文水位 (warn_at, seal_at)：基准 llm.max_input_tokens（与单次输入熔断同源）。

    warn 水位注入一次收尾提示，seal 水位直接强制交卷——子会话消息只增不减，
    没有摘要压缩兜底，只能靠水位感知提前收手，避免长任务撑到上游报上下文超限时
    把已查明的结论一起丢掉。
    """
    try:
        max_input = int(((config or {}).get("llm") or {}).get("max_input_tokens")
                        or _CONTEXT_INPUT_DEFAULT)
    except (TypeError, ValueError):
        max_input = _CONTEXT_INPUT_DEFAULT
    if max_input <= 0:
        max_input = _CONTEXT_INPUT_DEFAULT
    guards = (config or {}).get("guards") or {}

    def _ratio(key: str, default: float) -> float:
        try:
            v = float(guards.get(key) or default)
        except (TypeError, ValueError):
            v = default
        return v if 0 < v < 1 else default

    warn_at = max(_CONTEXT_WATERMARK_MIN_TOKENS, int(max_input * _ratio(
        "subtask_context_warn_ratio", _CONTEXT_WARN_RATIO_DEFAULT)))
    seal_at = max(_CONTEXT_WATERMARK_MIN_TOKENS, int(max_input * _ratio(
        "subtask_context_seal_ratio", _CONTEXT_SEAL_RATIO_DEFAULT)))
    if seal_at <= warn_at:
        seal_at = warn_at + _CONTEXT_WATERMARK_MIN_TOKENS
    return warn_at, seal_at


def _estimate_msgs_tokens(msgs: list) -> int:
    """子会话消息列表 token 估算（含工具调用参数），用于上下文水位判断。"""
    from backend.memory.store import _estimate_tokens

    total = 0
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        total += _estimate_tokens(
            str(m.get("content") or "") + "\n" + str(m.get("reasoning_content") or ""))
        for tc in m.get("tool_calls") or []:
            try:
                total += _estimate_tokens(json.dumps(tc, ensure_ascii=False))
            except Exception:
                pass
    return total


def _context_warn_prompt(est_tokens: int, warn_at: int, seal_at: int) -> str:
    """上下文水位收尾提示（注入模型，不改变工具可用性）。"""
    pct = int(est_tokens * 100 / seal_at) if seal_at else 0
    return (
        f"【系统提示】本次子会话上下文已达收尾线的 {pct}%"
        f"（估算 {est_tokens} tokens，告警线 {warn_at}，收尾线 {seal_at}）："
        "请立即收敛，不要展开新的探索；把已获得的结论尽快整理为最终交付内容，"
        "确有必要时只做最少量的补充工具调用。越线后系统会强制结束工具调用并要求你直接交卷。"
    )


_FINALIZE_ROUND_NOTE = (
    "\n\n## 交卷轮（本轮无工具）\n"
    "本轮工具已被系统禁用：不要尝试调用任何工具、不要解释你在做什么，直接基于你已经获得的"
    "全部工具结果与阅读内容，按下方「输出契约」交卷。"
)


def _turnin_retry_remaining(deadline_s: float) -> float | None:
    if not deadline_s or deadline_s <= 0:
        return None
    return deadline_s - time.monotonic()


def _turnin_retry_prompt(diag: dict, need: tuple) -> str:
    lines = [
        "【上一次交卷无效，请重新交卷】",
        f"无效原因：{diag.get('reason') or 'unknown'}；",
        f"必需字段：{'、'.join(need)}；",
        f"缺少的必需字段：{'、'.join(diag.get('missing') or ()) or '无'}；",
        f"你上次实际输出的字段：{'、'.join(diag.get('keys') or ()) or '无（未解析出 JSON 对象）'}。",
    ]
    if diag.get("reason") == "truncated_json":
        lines.append(
            "上次输出被长度上限截断（JSON 未闭合）：这次先按顺序把必需字段全部写完，"
            "list 字段（cases/evidence 等）先写，长文本（summary 等）压到最短，"
            "不要输出任何解释性文字。"
        )
    elif diag.get("reason") == "empty_output":
        lines.append("这次必须直接输出内容，不要输出空响应。")
    elif diag.get("reason") in (
        "case_evidence_missing", "status_cases_conflict", "status_errors_conflict",
    ):
        lines.append(
            "上次交卷的 status 与 cases/errors 明细不一致："
            + (diag.get("detail") or "")
            + "。这次二选一：①把每个 passed=true 的用例补上真实证据（命令+退出码或关键输出）；"
            "②如实把 status 改成 partial 并在 errors 里写明未通过项。"
            "status=completed 仅当全部用例 passed=true 且 errors 为空；不得编造通过证据。"
        )
    else:
        lines.append(
            "这次必须输出恰好一个 JSON 对象（不要 markdown 代码块、不要任何其他文本），"
            "字段名与系统提示「输出契约」逐字一致，不得使用同义别名"
            "（如 message/proof/result 代替 summary/evidence/status）。"
        )
    lines.append("不得把计划或尝试当作完成；证据与产物路径必须是真实存在且可核查的。")
    return "\n".join(lines)


def _turnin_case_gaps(data: dict) -> tuple:
    """cases 明细缺陷（与下游 debug_test 判据同口径）：passed=true 缺证据的用例标识。"""
    cases = data.get("cases") if isinstance(data, dict) else None
    if cases is None:
        return ()
    if not isinstance(cases, list) or not cases:
        return ("cases",)
    gaps = []
    for i, c in enumerate(cases):
        if not isinstance(c, dict):
            gaps.append(f"#{i + 1}")
            continue
        if bool(c.get("passed")) and not str(c.get("evidence") or "").strip():
            gaps.append(str(c.get("id") or f"#{i + 1}"))
    return tuple(gaps)


def _turnin_deep_reject(data: dict) -> dict:
    """交卷深层判据（v3.96）：把下游（semantic_tasks 各语义工具）必判负的缺陷提前拦在补交轮。

    只拦「格式/证据/一致性」缺陷，不拦模型如实报告的未完成状态（partial/failed/blocked
    一律放行）——否则等于逼模型谎报通过。判据：
    - status=completed 但 errors 非空 → 下游 errors_present；
    - status=completed 但存在 passed=false 的用例 → 下游 case_not_passed_or_no_evidence；
    - status=completed 但 cases 为空/非列表，或 passed=true 的用例缺 evidence →
      下游 _matched_case_ids 同口径判负。
    合格返回 {}；不合格返回 diag 增量（reason/detail/case_gaps）。
    """
    if not isinstance(data, dict):
        return {}
    status = str(data.get("status") or "").strip().lower()
    if status != "completed":
        return {}
    errors = data.get("errors") or []
    if errors:
        return {
            "reason": "status_errors_conflict",
            "detail": f"status=completed 但 errors 非空（{len(errors)} 项）",
            "case_gaps": tuple(str(e)[:60] for e in errors[:5]),
        }
    cases = data.get("cases")
    if isinstance(cases, list):
        failed = [
            str(c.get("id") or f"#{i + 1}")
            for i, c in enumerate(cases)
            if isinstance(c, dict) and not bool(c.get("passed"))
        ]
        if failed:
            return {
                "reason": "status_cases_conflict",
                "detail": f"status=completed 但用例 {'、'.join(failed[:8])} 未通过",
                "case_gaps": tuple(failed[:8]),
            }
    gaps = _turnin_case_gaps(data)
    if gaps:
        detail = (
            "cases 缺失或为空"
            if gaps == ("cases",)
            else f"passed=true 的用例缺 evidence：{'、'.join(gaps[:8])}"
        )
        return {
            "reason": "case_evidence_missing",
            "detail": detail,
            "case_gaps": tuple(gaps[:8]),
        }
    return {}


def _clip_original_result(text: str, limit: int = _ORIGINAL_RESULT_LIMIT) -> str:
    """原文兜底截断：超限时头 75% + 中略标记 + 尾 25%（与 semantic_tasks 同口径）。"""
    s = text or ""
    if len(s) <= limit:
        return s
    head = int(limit * 0.75)
    return f"{s[:head]}\n...[中略 {len(s) - limit} 字符]...\n{s[-(limit - head):]}"


def _attach_original_result(turnin_json: str, original: str) -> str:
    """补交输出替换原文时保留原文（v3.96 方案 D）。

    补交轮接受判据只查 status + 声明必需键，而下游判据更严（cases 证据/一致性）——
    补交被采纳、下游仍判负时，循环阶段那份完整结论已不在 result 里（raw_result 只在
    契约解析失败路径挂），主模型失去可读原文。此处把原文挂到补交契约对象的
    original_result 字段：下游 _extract_first_json_obj 仍取补交对象（首个含全键的对象，
    配平失败时还有整段兜底候选），契约提取与判据不受影响，主模型可据此复核。
    """
    if not (original or "").strip():
        return turnin_json
    try:
        data = json.loads(turnin_json)
    except Exception:
        return turnin_json
    if not isinstance(data, dict):
        return turnin_json
    if str(data.get("original_result") or "").strip():
        return turnin_json
    data["original_result"] = _clip_original_result(original)
    return json.dumps(data, ensure_ascii=False)


def _turnin_reject_diag(text: str, need: tuple) -> dict:
    """交卷轮拒收诊断（v3.92 方案 A）：只用于留痕，不参与接受判据。

    reason 取值 empty_output / no_json / truncated_json / missing_keys /
    invalid_status；keys 为补交文本里实际出现的 JSON 键（严格提取失败后回退
    宽松提取，优先含 status 的对象）——别名键（message/proof/error）由此在
    日志里现形，供事后按证据决定是否放宽；unbalanced 为花括号不配对（疑似
    max_tokens 截断）。
    """
    body = text or ""
    if not body.strip():
        return {"reason": "empty_output", "keys": (), "missing": tuple(need),
                "unbalanced": False}
    unbalanced = body.count("{") != body.count("}")
    strict = _extract_json_obj(body, require_keys=need)
    if isinstance(strict, dict):
        _st = strict.get("status")
        ok = isinstance(_st, str) and _st.strip() in _TURNIN_STATUS_VALUES
        return {
            "reason": "" if ok else "invalid_status",
            "keys": tuple(sorted(map(str, strict))),
            "missing": (),
            "unbalanced": unbalanced,
        }
    raw = _extract_json_obj(body, require_keys=("status",)) or _extract_json_obj(body)
    if not isinstance(raw, dict):
        return {
            "reason": "truncated_json" if unbalanced else "no_json",
            "keys": (),
            "missing": tuple(need),
            "unbalanced": unbalanced,
        }
    return {
        "reason": "missing_keys",
        "keys": tuple(sorted(map(str, raw))),
        "missing": tuple(k for k in need if k not in raw),
        "unbalanced": unbalanced,
    }


def _contract_requires_status(output_contract: str) -> bool:
    """声明契约是否要求 status 字段：契约文本含 JSON 键 "status" → True。

    补交契约轮（_turnin_contract_round）的提示词与判定都以 status 为轴，对
    read_large_file / batch_run / batch_fetch / install / download / plan_review
    等无 status 键的契约族不适用：模型按契约交卷时原文永远判不出 status，
    补交轮只会白烧一次带全量上下文的 LLM 调用（生产日志实测 73 次），
    故调用方据此跳过。
    """
    return bool(_CONTRACT_STATUS_KEY_RE.search(output_contract or ""))


def _turnin_budget_s(config: dict | None = None) -> float:
    try:
        v = float(((config or {}).get("guards") or {}).get(
            "subtask_turnin_budget_s", _SUBTASK_TURNIN_BUDGET_S))
    except (TypeError, ValueError):
        v = _SUBTASK_TURNIN_BUDGET_S
    return max(60.0, min(v, 900.0))


def _segment_ratio(config: dict | None = None) -> float:
    try:
        v = float(((config or {}).get("guards") or {}).get(
            "subtask_segment_ratio", _SUBTASK_SEGMENT_RATIO))
    except (TypeError, ValueError):
        v = _SUBTASK_SEGMENT_RATIO
    if v <= 0:
        return 0.0
    return min(v, 0.9)


def _hard_timeout_s(budget_s: float, config: dict | None = None) -> float:
    try:
        base = max(0.0, float(budget_s))
    except (TypeError, ValueError):
        base = 0.0
    return base + _SUBTASK_HARD_TIMEOUT_GRACE + _turnin_budget_s(config)


def _segment_turnin_applicable(output_contract: str, contract_keys) -> bool:
    oc = output_contract or ""
    keys = tuple(str(k).strip() for k in (contract_keys or ()) if str(k).strip())
    return (
        bool(keys)
        and _contract_requires_status(oc)
        and '"findings"' in oc
        and '"cases"' not in oc
    )


def _turnin_quota_short(deadline_s: float) -> bool:
    if not deadline_s or deadline_s <= 0:
        return False
    return (deadline_s - time.monotonic()) < _TURNIN_RETRY_MIN_REMAINING


def _contract_max_tokens(config: dict | None = None) -> int:
    """预算收尾轮 max_tokens：guards.subtask_contract_max_tokens，默认 8192。

    固定 1024 曾把「已完成 + 长结论」的收尾 JSON 截成非法 JSON，子会话被判 running，
    主模型据此反复续跑（2026-09-10 会话「优化」msg 4275）。交卷轮
    （_turnin_contract_round）与预算收尾轮共用本函数，可经 config 调整。
    """
    try:
        v = int(((config or {}).get("guards") or {}).get("subtask_contract_max_tokens") or 8192)
    except (TypeError, ValueError):
        v = 8192
    return max(256, v)


def _json_string_field(text: str, field: str) -> str:
    """取（可能被截断的）JSON 文本中字符串字段的值，未找到返回空串。

    完整闭合 → 标准 json.loads 解码转义；未闭合（收尾轮 max_tokens 截断）→ 去掉
    尾部残缺转义与引号后按最小转义规则还原，保证模型已产出的正文不丢。
    """
    m = re.search(rf'"{re.escape(field)}"\s*:\s*"', text or "")
    if not m:
        return ""
    tail = text[m.end():]
    cut = 0
    while True:
        idx = tail.find('"', cut)
        if idx < 0:
            break
        bs = 0
        j = idx - 1
        while j >= 0 and tail[j] == "\\":
            bs += 1
            j -= 1
        if bs % 2 == 0:
            try:
                return json.loads('"' + tail[:idx] + '"')
            except Exception:
                break
        cut = idx + 1
    try:
        return json.loads('"' + tail + '"')
    except Exception:
        pass
    t = re.sub(r"\\+$", "", tail.rstrip()).rstrip('"')
    for esc, rep in (("\\n", "\n"), ("\\r", "\r"), ("\\t", "\t"), ('\\"', '"'), ("\\\\", "\\")):
        t = t.replace(esc, rep)
    return t.strip()


def _salvage_contract_payload(text: str) -> dict | None:
    """收尾轮容错提取：status 字段可辨时按真实状态抢救出已产出内容。

    覆盖两种输出形态：
    - 分段契约：首行短状态头 + `---RESULT---` 正文段——正文优先按分隔行整段取，
      不经 JSON 转义，正文里的引号/换行/花括号都不会破坏状态判定；
    - 旧式单 JSON：完整闭合按 json.loads 取 result，截断则按最小转义规则还原。
    子会话可能已在预算内完成全部工作、只是交卷文本被截断——此时一律降级为
    running 会让主模型误判「没干完」而反复续跑。completed 判定不因截断丢失；
    无 status 字段返回 None（调用方保持既有兜底路径）。
    """
    if not text:
        return None
    m = _CONTRACT_STATUS_RE.search(text)
    if not m:
        return None
    status = m.group(1)
    tail = text[m.end():]
    if status == "completed":
        result = (_contract_result_body(text)
                  or _json_string_field(tail, "result")
                  or _json_string_field(text, "result"))
        if not result:
            result = tail.strip().lstrip(",").strip() or text.strip()
        return {"status": "completed", "result": result}
    data = {
        "status": status,
        "progress": _json_string_field(tail, "progress"),
        "reason": _json_string_field(tail, "reason"),
        "estimate_s": 0,
    }
    em = re.search(r'"estimate_s"\s*:\s*"?(\d+)"?', tail)
    if em:
        data["estimate_s"] = int(em.group(1))
    return data


def _parse_budget_contract(text: str) -> dict | None:
    """预算收尾轮输出解析：分段契约正文段优先于单 JSON 扫描。

    分段契约（状态头 + `---RESULT---` 正文）下 `_extract_json_obj` 只会扫到首行
    状态头对象、把正文段丢掉，故先按分隔行取正文；无分隔行时保持旧式单 JSON
    路径（完整闭合优先、截断容错兜底）。
    """
    if not text:
        return None
    if _contract_result_body(text):
        data = _salvage_contract_payload(text)
        if data:
            return data
    data = _extract_json_obj(text)
    if isinstance(data, dict) and data.get("status") in _CONTRACT_STATUS_VALUES:
        return data
    return _salvage_contract_payload(text)


def _contract_json_candidates(text: str) -> list:
    out: list[str] = []
    src = text or ""
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", src):
        out.append(m.group(1).strip())
    depth = 0
    start = -1
    for i, ch in enumerate(src):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    out.append(src[start:i + 1])
                    start = -1
    return out


def _pick_status_json(text: str) -> dict | None:
    for cand in _contract_json_candidates(text or ""):
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if (
            isinstance(obj, dict)
            and str(obj.get("status") or "").strip().lower() in _TURNIN_STATUS_VALUES
        ):
            return obj
    return None


def _seal_summary_finalized(text: str, require_keys: tuple = (),
                            requires_findings: bool = False) -> dict | None:
    """预算耗尽总结轮的产出封包：按声明必需键定位契约对象并做最小一致性修复。

    修复项（fail-closed，绝不编造内容）：
    - evidence/errors/findings/open_questions/artifacts/changed_files/cases 非列表 → 包成单项列表；
    - status=completed 但 evidence 为空或 errors 非空 → 降级为 partial（下游按 completed
      会整单判 invalid_completion，反而把信息丢掉）；
    - requires_findings（契约声明 findings 字段）时，completed 必须带非空 findings → 否则降级 partial。
    取不到含全部必需键的合法 status 对象返回 None（调用方回退既有延期申请路径）。
    """
    keys = tuple(dict.fromkeys(
        ("status",) + tuple(str(k).strip() for k in (require_keys or ()) if str(k).strip())
    ))
    data = None
    for cand in _contract_json_candidates(text or ""):
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if isinstance(obj, dict) and all(k in obj for k in keys):
            data = obj
            break
    if not isinstance(data, dict):
        return None
    status = str(data.get("status") or "").strip().lower()
    if status not in _TURNIN_STATUS_VALUES:
        return None
    data["status"] = status
    data["summary"] = str(data.get("summary") or "")
    for field in ("evidence", "errors", "findings", "open_questions",
                  "artifacts", "changed_files", "cases"):
        value = data.get(field)
        if value is None:
            continue
        if not isinstance(value, list):
            data[field] = [value]
    if status == "completed":
        settled = bool(data.get("evidence")) and not data.get("errors")
        if requires_findings and not data.get("findings"):
            settled = False
        if not settled:
            data["status"] = "partial"
    return json.dumps(data, ensure_ascii=False)


_STATE_SCHEMA_VERSION = 2


def _resume_max_from_config(config: dict | None = None) -> int:
    try:
        v = int(((config or {}).get("guards") or {}).get("subtask_resume_max", 5))
    except (TypeError, ValueError):
        v = 5
    return max(0, v)


def _turnin_resume_extension(sealed: str, resume_count: int, exhausted_by: str,
                             budget_s: float) -> dict | None:
    if not (sealed or "").strip():
        return None
    data = _pick_status_json(sealed) or _extract_json_obj(sealed)
    if not isinstance(data, dict):
        return None
    status = str(data.get("status") or "").strip().lower()
    if status not in ("partial", "failed", "blocked"):
        return None
    if int(resume_count or 0) >= _resume_max_from_config((_ctx() or {}).get("config")):
        return None
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    pending = [str(e).strip() for e in errors if str(e).strip()][:3]
    summary = str(data.get("summary") or "").strip()
    reason = f"{exhausted_by}收尾交卷，状态 {status}"
    if pending:
        reason += "；未完成项：" + "；".join(pending)
    elif summary:
        reason += "；" + summary[:120]
    try:
        estimate = max(120, int(float(budget_s or 0) / 2))
    except (TypeError, ValueError):
        estimate = 120
    return {
        "status": status,
        "progress": summary[:400],
        "reason": reason[:400],
        "estimate_s": estimate,
    }


_STATE_LOCK_GUARD = threading.Lock()
_STATE_LOCKS: dict = {}


def _state_lock_for(task_id: str) -> asyncio.Lock:
    """进程内 per-task asyncio.Lock（写盘原子性，§验收设计 v2）。"""
    with _STATE_LOCK_GUARD:
        lock = _STATE_LOCKS.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            _STATE_LOCKS[task_id] = lock
        return lock


def _atomic_write_json(path: str, payload: dict) -> None:
    """同目录 tmp + flush + fsync + os.replace 原子写（Windows 亦可用）。"""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def _read_subtask_state(task_id: str) -> tuple[dict | None, str]:
    """读取 state.json；返回 (state, err)。err 为空 = 成功。

    - 文件不存在 → (None, "missing")；
    - JSON 损坏/非法 → (None, "state_corrupt")；
    - schema_version 缺省视为 v1（仅支持 extension 续跑的旧语义）；>2 视为损坏。
    """
    from backend.config import get_data_dir

    path = os.path.join(get_data_dir(), "subtasks", f"{task_id}.state.json")
    if not os.path.isfile(path):
        return None, "missing"
    try:
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        return None, "state_corrupt"
    if not isinstance(state, dict):
        return None, "state_corrupt"
    ver = state.get("schema_version", 1)
    try:
        ver = int(ver)
    except (TypeError, ValueError):
        return None, "state_corrupt"
    if ver < 1 or ver > _STATE_SCHEMA_VERSION:
        return None, "state_corrupt"
    state["schema_version"] = ver
    return state, ""


def _persist_subtask_state(task_id: str, messages: list, iter_n: int,
                           **extra) -> str | None:
    """把子会话 LLM 消息快照写盘（subtasks/<task_id>.state.json），供 resume 续跑恢复。

    schema v2：显式 schema_version/status/resumable/resume_count/revision/original_request；
    revision 单调递增（低 revision 禁止覆盖高 revision）；原子写（tmp+fsync+os.replace）。
    同步无锁版本（供测试与简单场景）；_stream_subtask/execute 内使用带 per-task
    asyncio.Lock 的 _persist_subtask_state_async。
    """
    try:
        from backend.config import get_data_dir

        d = os.path.join(get_data_dir(), "subtasks")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{task_id}.state.json")
        revision = int(extra.pop("revision", None) or 1)
        _prev = None
        try:
            with open(path, "r", encoding="utf-8") as f:
                _prev = json.load(f)
        except Exception:
            _prev = None
        if isinstance(_prev, dict):
            try:
                _prev_rev = int(_prev.get("revision") or 0)
            except (TypeError, ValueError):
                _prev_rev = 0
            revision = max(revision, _prev_rev + 1)
        payload = {
            "schema_version": _STATE_SCHEMA_VERSION,
            "task_id": task_id,
            "messages": messages,
            "iter": iter_n,
            "status": "running",
            "resumable": True,
            "resume_count": 0,
            "revision": revision,
            "updated_at": time.time(),
        }
        payload.update(extra)
        _atomic_write_json(path, payload)
        return path
    except Exception as e:
        logger.warning("subtask persist state failed: task=%s err=%s", task_id, e)
        return None


async def _persist_subtask_state_async(task_id: str, conv_id: str, messages: list,
                                       iter_n: int, *, status: str = "running",
                                       resumable: bool = True, resume_count: int = 0,
                                       original_request: dict | None = None,
                                       reason: str = "") -> tuple[str | None, dict]:
    """带 per-task asyncio.Lock 的 v2 原子写；返回 (path, meta)。

    meta 含 errors=["checkpoint_persist_failed"] 时表示落盘失败——调用方必须把
    结果标记为 resumable=false，不得谎称可恢复（评审补遗 #1/§3.2）。
    """
    async with _state_lock_for(task_id):
        try:
            from backend.config import get_data_dir

            d = os.path.join(get_data_dir(), "subtasks")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, f"{task_id}.state.json")
            revision = 1
            try:
                with open(path, "r", encoding="utf-8") as f:
                    _prev = json.load(f)
                if isinstance(_prev, dict):
                    try:
                        revision = int(_prev.get("revision") or 0) + 1
                    except (TypeError, ValueError):
                        revision = 1
            except Exception:
                revision = 1
            payload = {
                "schema_version": _STATE_SCHEMA_VERSION,
                "task_id": task_id,
                "conv_id": conv_id,
                "messages": messages,
                "iter": iter_n,
                "status": status,
                "resumable": bool(resumable),
                "resume_count": int(resume_count),
                "revision": revision,
                "updated_at": time.time(),
            }
            if original_request is not None:
                payload["original_request"] = original_request
            if reason:
                payload["reason"] = reason
            _atomic_write_json(path, payload)
            return path, {"persisted": True, "revision": revision}
        except Exception as e:
            logger.warning("subtask persist state async failed: task=%s err=%s", task_id, e)
            return None, {"persisted": False, "errors": ["checkpoint_persist_failed"], "error": str(e)}


async def _mark_terminal_state_async(task_id: str, conv_id: str, *, status: str,
                                     resumable: bool, resume_count: int = 0,
                                     original_request: dict | None = None,
                                     reason: str = "") -> tuple[str | None, dict]:
    """终态标记：在 per-task 锁内读最新检查点并更新 status/resumable（revision 递增）。

    供执行结束/失败/延期等终态返回前调用——不依赖调用方持有 current_msgs
    （_stream_subtask 已每轮落盘，此处只需翻转终态）。
    """
    async with _state_lock_for(task_id):
        try:
            from backend.config import get_data_dir

            d = os.path.join(get_data_dir(), "subtasks")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, f"{task_id}.state.json")
            _cur = None
            try:
                with open(path, "r", encoding="utf-8") as f:
                    _cur = json.load(f)
            except Exception:
                _cur = None
            revision = 1
            if isinstance(_cur, dict):
                try:
                    revision = int(_cur.get("revision") or 0) + 1
                except (TypeError, ValueError):
                    revision = 1
            payload = {
                "schema_version": _STATE_SCHEMA_VERSION,
                "task_id": task_id,
                "conv_id": conv_id,
                "messages": (_cur or {}).get("messages") or [],
                "iter": (_cur or {}).get("iter") or 0,
                "status": status,
                "resumable": bool(resumable),
                "resume_count": int(resume_count),
                "revision": revision,
                "updated_at": time.time(),
            }
            if original_request is not None:
                payload["original_request"] = original_request
            if reason:
                payload["reason"] = reason
            _atomic_write_json(path, payload)
            return path, {"persisted": True, "revision": revision}
        except Exception as e:
            logger.warning("subtask mark terminal state failed: task=%s err=%s", task_id, e)
            return None, {"persisted": False, "errors": ["checkpoint_persist_failed"], "error": str(e)}


async def _claim_subtask_resume(task_id: str, conv_id: str, *,
                                resume_max: int, requested: dict | None = None) -> tuple[dict | None, str]:
    """在 per-task 锁内校验并原子 claim 恢复任务，避免两个 resume 同时起跑。"""
    async with _state_lock_for(task_id):
        state, err = _read_subtask_state(task_id)
        if state is None:
            return None, err
        messages = state.get("messages") or []
        if not isinstance(messages, list) or not messages:
            return None, "state_empty"
        version = int(state.get("schema_version", 1))
        if version == 2:
            saved_conv_id = str(state.get("conv_id") or "")
            if saved_conv_id and saved_conv_id != conv_id:
                return None, "resume_identity_mismatch"
            status = str(state.get("status") or "")
            if status == "running":
                return None, "task_in_progress"
            if status == "completed" or not bool(state.get("resumable", True)):
                return None, "task_not_resumable"
            original = state.get("original_request")
            if isinstance(original, dict) and isinstance(requested, dict):
                saved_tool = str(original.get("tool_name") or "")
                requested_tool = str(requested.get("tool_name") or "")
                if saved_tool and requested_tool and saved_tool != requested_tool:
                    return None, "resume_identity_mismatch"
                for key in ("cases", "scope", "method", "step_ids"):
                    if key in requested and requested.get(key) != original.get(key):
                        return None, f"resume_request_changed:{key}"
            try:
                resume_count = int(state.get("resume_count") or 0)
            except (TypeError, ValueError):
                resume_count = 0
        else:
            resume_count = sum(
                1 for message in messages
                if isinstance(message, dict) and _RESUME_MARKER in str(message.get("content") or "")
            )
        if resume_count >= resume_max:
            return None, "resume_limit_reached"
        claimed = dict(state)
        claimed.update({
            "schema_version": _STATE_SCHEMA_VERSION,
            "task_id": task_id,
            "conv_id": conv_id,
            "status": "running",
            "resumable": True,
            "resume_count": resume_count + 1,
            "revision": int(state.get("revision") or 0) + 1,
            "updated_at": time.time(),
        })
        try:
            from backend.config import get_data_dir

            path = os.path.join(get_data_dir(), "subtasks", f"{task_id}.state.json")
            _atomic_write_json(path, claimed)
        except Exception as e:
            logger.warning("subtask resume claim failed: task=%s err=%s", task_id, e)
            return None, "checkpoint_persist_failed"
        return claimed, ""


async def _safe_send(ws, payload: dict) -> bool:
    """向主会话 WebSocket 发送事件；连接已断开/发送失败返回 False（不抛异常）。

    v3.33：统一注入 parent_conv_id（主会话 id）——subtask 事件的 conv_id 是子会话
    id，前端据此把子任务卡片写入主会话消息流（此前写进子会话，主会话看不到
    「子任务活动」，2026-08-09 实测）。
    """
    if ws is None:
        return False
    try:
        if "parent_conv_id" not in payload:
            _p = parent_conv_id_var.get()
            if _p:
                payload["parent_conv_id"] = _p
        await emit(ws, payload)
        return True
    except Exception:
        return False



_SUBTASK_TOOL_NAMES = [
    "file_read", "apply_patch", "file_list", "file_tree",
    "glob", "grep", "command", "web_fetch", "web_search",
]



_DELEGATE_ROLES = ("expert", "worker", "subtask", "inspector", "main")

_SUBTASK_MAX_TOOL_ITERS = 15


_RESUME_MARKER = "主模型已批准延期申请"
_RESUME_NOTE = (
    f"（{_RESUME_MARKER}，同意继续执行）请从当前进度继续完成剩余任务，最终仍按输出契约输出结果。"
)


_SUBTASK_TOOL_TIMEOUTS = {
    # command 不走此表：内部双超时（总时长/静默）自行判定，外层仅兜底（见 _run_subtask 内 name == "command" 分支）
    "web_fetch": 60,
    "file_read": 60,
    "file_list": 30,
    "file_tree": 30,
    "glob": 30,
    "grep": 60,
    "apply_patch": 60,
}
_DEFAULT_SUBTASK_TOOL_TIMEOUT = 60


async def _call_tool_with_timeout(tool, name: str, args: dict, timeout_s: int, **kw) -> ToolResult:
    """子会话单工具调用超时护栏（v3.85）。

    单工具卡死 → 返回超时失败 ToolResult 写回消息流，子会话模型可换策略继续；
    不取消整个子会话。command 由调用方先封顶 timeout_s（模型传大值无效）。
    """
    try:
        return await asyncio.wait_for(tool.execute(**args, **kw), timeout=timeout_s)
    except asyncio.TimeoutError:
        return ToolResult(
            success=False,
            message=f"工具执行超时（>{timeout_s}s）: {name}，已中断该次调用；请换更轻量的方式重试（如缩小范围/改参数）",
        )
    except Exception as e:
        return ToolResult(success=False, message=f"工具执行异常: {e}")


_PS_CMDLET_TOOL = {
    "get-childitem": "file_list / file_tree",
    "get-content": "file_read",
    "get-item": "file_list",
    "select-string": "grep",
    "test-path": "file_list / glob",
    "get-location": "cd（无参数显示当前目录）",
}
_PS_CMDLET_RE = re.compile(r"^(get|select|where|sort|format|out|measure|test|write)-[a-z]+$")


def _command_reject_message(cmd_text: str) -> str:
    """构造子会话 command 被拒时的提示文案（fail-closed，§12#25）。"""
    base = "拒绝执行（fail-closed）：子会话禁止执行非只读命令（需要用户批准的命令不开放给委派子会话）"
    tokens = (cmd_text or "").strip().split()
    if not tokens:
        return base + "；请改用 file_read / apply_patch 等文件工具完成任务"
    name = os.path.basename(tokens[0].strip().strip("\"'")).lower()
    if name in _PS_CMDLET_TOOL:
        return (
            f"{base}；且 {name} 是 PowerShell cmdlet，在 command 工具（Windows 下为 cmd.exe）中不可用。"
            f"请改用等价专用工具：{name} → {_PS_CMDLET_TOOL[name]}"
        )
    if _PS_CMDLET_RE.match(name):
        return (
            f"{base}；且 {name} 是 PowerShell cmdlet，在 command 工具（Windows 下为 cmd.exe）中不可用。"
            f"请改用专用工具：列目录用 file_list/file_tree，读文件用 file_read，搜索用 grep"
        )
    return base + "；请改用 file_read / apply_patch 等文件工具完成任务"


def _ctx():
    return {
        "ws": ws_var.get(),
        "llm_manager": llm_manager_var.get(),
        "memory": memory_var.get(),
        "config": config_var.get(),
        "parent_conv_id": parent_conv_id_var.get(),
        "project_id": project_id_var.get(),
        "workspace": workspace_var.get() or "",
        "reasoning_effort": reasoning_effort_var.get() or "",
    }
subtask_write_scope_var: ContextVar = ContextVar("subtask_write_scope", default=None)
subtask_tool_whitelist_var: ContextVar = ContextVar("subtask_tool_whitelist", default=None)
subtask_finalize_prompt_var: ContextVar = ContextVar("subtask_finalize_prompt", default="")


_PATCH_OP_TARGET_RE = re.compile(
    r"^\s*\*\*\*\s*(?:Add File|Update File|Replace|Delete File)\s*:\s*(.+?)\s*$",
    re.MULTILINE,
)
_CMD_REDIRECT_RE = re.compile(
    r'(?:^|[\s"])(>>?)\s*((?:"[^"]*")|(?:[^\s"\'<>|&;]+))'
)


def _norm_scope_path(path: str, workspace: str) -> str:
    """统一到工作区绝对路径并做平台归一化（Windows 大小写/分隔符）。"""
    p = str(path or "").strip()
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(workspace or os.getcwd(), p)
    return os.path.normcase(os.path.abspath(p))


def _scope_allows(target: str, scope_entries: list, workspace: str) -> bool:
    """target 是否在 scope 内：条目为文件时精确匹配；为目录（或尚不存在）时
    允许其子路径；尚不存在的条目同时允许精确匹配（拟新建该文件）。"""
    t = _norm_scope_path(target, workspace)
    if not t:
        return False
    for entry in scope_entries:
        e = _norm_scope_path(entry, workspace)
        if not e:
            continue
        if t == e:
            return True
        if os.path.isdir(e) and t.startswith(e + os.sep):
            return True
        if not os.path.exists(e) and t.startswith(e + os.sep):
            return True
    return False


def _patch_op_targets(patch_text: str) -> list:
    """从 apply_patch 补丁文本提取全部操作目标路径（Add/Update/Replace/Delete File）。"""
    out = []
    for m in _PATCH_OP_TARGET_RE.finditer(patch_text or ""):
        p = m.group(1).strip().strip("\"'")
        if p:
            out.append(p)
    return out


def _command_redirect_targets(cmd_text: str) -> list:
    """提取命令输出重定向目标（保守：只收含路径特征的 token，过滤比较符噪声）。"""
    out = []
    for m in _CMD_REDIRECT_RE.finditer(cmd_text or ""):
        p = m.group(2).strip().strip("\"'")
        if not p or "(" in p or ")" in p:
            continue
        if not any(ch in p for ch in (".", "\\", "/")):
            continue
        out.append(p)
    return out


_TOOL_SUMMARY_KEYS = {
    "file_read": ("path", "start_line", "end_line"),
    "read_large_file": ("path",),
    "grep": ("pattern", "path", "include"),
    "glob": ("pattern", "path"),
    "command": ("command",),
    "apply_patch": ("patch",),
    "download_file": ("url", "dest"),
    "install_package": ("package",),
    "explore": ("goal", "scope"),
    "debug_test": ("check_mode", "cases"),
    "plan_review": ("plan",),
    "search_history": ("keyword",),
    "search_knowledge_base": ("keyword",),
    "delegate": ("goal",),
}


def _tool_arg_summary(name: str, args: dict, limit: int = 160) -> str:
    """工具参数一行摘要（心跳/进度面板展示用）：键值拼接、压单行、超长截断。"""
    if not isinstance(args, dict) or not args:
        return ""
    keys = _TOOL_SUMMARY_KEYS.get(str(name))
    if not keys:
        keys = tuple(k for k in args if not str(k).startswith("__"))[:3]
    parts = []
    for k in keys:
        if k not in args:
            continue
        v = args.get(k)
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v[:4])
        elif isinstance(v, dict):
            v = json.dumps(v, ensure_ascii=False)
        s = " ".join(str(v or "").split())
        if not s:
            continue
        parts.append(f"{k}={s}")
    text = " ".join(parts)
    if len(text) > limit:
        text = text[: max(1, limit - 1)] + "…"
    return text


_INLINE_CODE_RE = re.compile(
    r"\b(?:python|python3|py|node|nodejs|perl|ruby|php)\b[^|;&<>]{0,40}?\s(?:-c|-e|--eval)\b",
    re.IGNORECASE,
)
_INLINE_OPEN_WRITE_RE = re.compile(
    r"""open\s*\(\s*(['"])(?P<p>.+?)\1\s*,\s*(['"])(?P<mode>[^'"]*)\3"""
)
_INLINE_PATH_METHOD_RE = re.compile(
    r"""(?:pathlib\.)?Path\s*\(\s*(['"])(?P<p>.+?)\1\s*\)\s*\.\s*(?P<meth>"""
    r"""write_text|write_bytes|write|mkdir|rmdir|unlink|touch|rename|replace)\b"""
)
_INLINE_PATH_RENAME_RE = re.compile(
    r"""Path\s*\(\s*(['"])(?P<p>.+?)\1\s*\)\s*\.\s*(?:rename|replace)\s*\(\s*(['"])(?P<b>.+?)\3"""
)
_INLINE_OS_MUTATE_RE = re.compile(
    r"""(?:os|shutil)\.(?:remove|unlink|rmdir|removedirs|makedirs|mkdir|rmtree)\s*\(\s*(['"])(?P<p>.+?)\1"""
)
_INLINE_OS_MOVE_RE = re.compile(
    r"""(?:os|shutil)\.(?:rename|replace|move)\s*\(\s*(['"])(?P<a>.+?)\1\s*,\s*(['"])(?P<b>.+?)\3"""
)
_INLINE_COPY_RE = re.compile(
    r"""shutil\.(?:copy|copy2|copyfile|copytree)\s*\(\s*(['"])(?P<a>.+?)\1\s*,\s*(['"])(?P<b>.+?)\3"""
)
_INLINE_VAR_BIND_RE = re.compile(
    r"""(\w+)\s*=\s*(?:pathlib\.)?Path\s*\(\s*(['"])(?P<p>.+?)\2"""
)
_INLINE_VAR_METHOD_RE = re.compile(
    r"""\b(?P<v>\w+)\s*\.\s*(?:write_text|write_bytes|write|mkdir|rmdir|unlink|touch|rename|replace)\s*\("""
)
_INLINE_VAR_OPEN_RE = re.compile(
    r"""open\s*\(\s*(?P<v>\w+)\s*,\s*(['"])(?P<mode>[^'"]*)\2"""
)
_INLINE_VAR_OS_RE = re.compile(
    r"""(?:os|shutil)\.(?:remove|unlink|rmdir|removedirs|makedirs|mkdir|rmtree|rename|replace|move)\s*\(\s*(?P<v>\w+)\s*[,)]"""
)


def _command_inline_write_targets(cmd_text: str) -> list:
    """提取内联解释器命令（python -c / node -e 等）中的写盘目标路径（scope 机械兜底）。

    仅覆盖字符串字面量形态：Path('P').write_text/write_bytes、p=Path('P') 之后
    p.write_text(...)、open('P','w')、os.remove/rename、shutil.move/copy 等；
    路径由变量拼接或运行时计算时无法识别。非内联解释器命令返回 []，避免把普通
    检索命令里的同形文本误判成写盘。
    """
    text = str(cmd_text or "")
    if not text or not _INLINE_CODE_RE.search(text):
        return []
    out: list = []
    for m in _INLINE_PATH_METHOD_RE.finditer(text):
        out.append(m.group("p"))
    for m in _INLINE_PATH_RENAME_RE.finditer(text):
        out.append(m.group("p"))
        out.append(m.group("b"))
    for m in _INLINE_OPEN_WRITE_RE.finditer(text):
        if any(ch in (m.group("mode") or "").lower() for ch in ("w", "a", "x", "+")):
            out.append(m.group("p"))
    for m in _INLINE_OS_MUTATE_RE.finditer(text):
        out.append(m.group("p"))
    for m in _INLINE_OS_MOVE_RE.finditer(text):
        out.append(m.group("a"))
        out.append(m.group("b"))
    for m in _INLINE_COPY_RE.finditer(text):
        out.append(m.group("b"))
    bindings: dict = {}
    for m in _INLINE_VAR_BIND_RE.finditer(text):
        bindings.setdefault(m.group(1), m.group("p"))
    if bindings:
        for m in _INLINE_VAR_METHOD_RE.finditer(text):
            _bound = bindings.get(m.group("v"))
            if _bound:
                out.append(_bound)
        for m in _INLINE_VAR_OPEN_RE.finditer(text):
            if any(ch in (m.group("mode") or "").lower() for ch in ("w", "a", "x", "+")):
                _bound = bindings.get(m.group("v"))
                if _bound:
                    out.append(_bound)
        for m in _INLINE_VAR_OS_RE.finditer(text):
            _bound = bindings.get(m.group("v"))
            if _bound:
                out.append(_bound)
    uniq: list = []
    for p in out:
        p = str(p or "").strip()
        if p and p not in uniq:
            uniq.append(p)
    return uniq


_CMD_CHAIN_SPLIT_RE = re.compile(r"&&|\|\||[&|;\r\n]")

_GIT_GLOBAL_VALUE_OPTS = (
    "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
)

_GIT_GLOBAL_FLAGS = ("--no-pager", "--paginate", "--bare", "--literal-pathspecs", "-p")


def _git_invocation_form(segment: str) -> str:
    toks = str(segment or "").split()
    if not toks:
        return ""
    _name = toks[0].strip('"').replace("\\", "/").rsplit("/", 1)[-1].rstrip(".").lower()
    if _name not in ("git", "git.exe"):
        return segment
    i = 1
    while i < len(toks):
        t = toks[i].lower()
        if t in _GIT_GLOBAL_VALUE_OPTS:
            i += 2
            continue
        if any(t.startswith(o + "=") for o in _GIT_GLOBAL_VALUE_OPTS):
            i += 1
            continue
        if t in _GIT_GLOBAL_FLAGS:
            i += 1
            continue
        break
    return " ".join(["git"] + toks[i:])


def _scope_violations(name: str, args: dict, scope: list, workspace: str) -> list:
    """本次工具调用超出 scope 的目标列表（空 = 不越界）。拦截写类工具：
    apply_patch 补丁目标、command 重定向目标与内联落盘目标、download_file 保存路径。"""
    if name == "apply_patch":
        targets = _patch_op_targets((args or {}).get("patch") or "")
    elif name == "command":
        _cmd_text = str((args or {}).get("command") or "")
        targets = _command_redirect_targets(_cmd_text)
        for _t in _command_inline_write_targets(_cmd_text):
            if _t not in targets:
                targets.append(_t)
    elif name == "download_file":
        dest = str((args or {}).get("dest") or "").strip()
        targets = [dest] if dest else []
    else:
        return []
    return [t for t in targets if not _scope_allows(t, scope, workspace)]


def _merge_resume_scope(current, original_request) -> list | None:
    """resume 时 write_scope 与原请求 scope 合并。

    current=None（未显式传 write_scope）：沿用原请求 scope（原请求也没有则 None）；
    current=[]（显式空白名单）：保持空——deny-all 不被 resume 合并吞掉；
    current 非空：与原请求 scope 求交集，交集为空回退原请求 scope。
    """
    orig_set = {str(s).strip() for s in ((original_request or {}).get("scope") or []) if str(s).strip()}
    if current is None:
        return sorted(orig_set) if orig_set else None
    if not orig_set:
        return current
    if not current:
        return []
    return [s for s in current if s in orig_set] or sorted(orig_set)


def _whitelist_rejection(name: str) -> str | None:
    """本任务工具白名单运行时拦截（schema 未注入的工具被模型幻觉调用时兜底）。

    未设置白名单（None）不拦截；设置后白名单外工具一律拒绝——双重过滤的
    第二道防线：第一道是 schema 注入层（模型看不见），本函数是执行层兜底。
    """
    wl = subtask_tool_whitelist_var.get()
    if wl is None or name in wl:
        return None
    return (
        f"工具不在本任务白名单（只读任务）：{name}，已拒绝执行。"
        f"可用工具：{'、'.join(sorted(wl))}"
    )




def _resolve_role_credentials(config: dict, role: str, overrides: dict | None = None):
    """按 config.roles[role] + providers 解析 (model, api_key, base_url, api_format, provider_id)。

    v3.72：overrides 为父会话级角色覆盖（role_overrides，协作面板按会话绑定），
    覆盖的 provider_id/model 优先于 config。
    替代 deep-agent 的 backend.resolver（Deep Collab 未移植 resolver）。
    未配置该角色时回退 subtask → main。
    """
    from backend.llm.providers import resolve_provider_credentials

    roles = (config or {}).get("roles", {}) or {}
    role_cfg = roles.get(role) or roles.get("subtask") or roles.get("main") or {}
    conv_ov = (overrides or {}).get(role) or {}
    provider_id = str(conv_ov.get("provider_id") or "").strip() or str(role_cfg.get("provider_id", "deepseek"))
    model = str(conv_ov.get("model") or "").strip() or str(role_cfg.get("model", "deepseek-v4-flash"))
    model, api_key, base_url, api_format = resolve_provider_credentials(
        (config or {}).get("providers", []),
        provider_id,
        model,
        fallback_api_key="",
        fallback_base_url="https://api.deepseek.com/v1",
        fallback_api_format="chat_completions",
    )
    return model, api_key, base_url, api_format, provider_id


def _subtask_tools_schemas(config: dict | None = None) -> list[dict]:
    """按白名单从全局工具注册表取临时工可用工具的 OpenAI schema。"""
    from backend.core.prompt_registry import substitute_role_names_deep
    from backend.tools import tool_registry
    from backend.tools.web_tools import resolve_deepseek_web_credentials
    names = list(_SUBTASK_TOOL_NAMES)
    if not resolve_deepseek_web_credentials(config)[0]:
        names = [n for n in names if n != "web_search"]
    schemas = []
    for name in names:
        t = tool_registry.get(name)
        if t:
            schemas.append(t.get_openai_schema())
    return substitute_role_names_deep(schemas, config)


def _all_tools_schemas(include_delegate: bool = False, config: dict | None = None) -> list[dict]:
    """全工具（不含递归委派类与锚点通道）——expert/worker/inspector 等角色使用（§2.1 全工具）。

    include_delegate=True：worker/inspector 子会话可见 delegate 锚点（可再委派临时工，
    §6.2/§12#17），模型自决是否委派、guard 机械限制只能委派 subtask；
    expert（终端，§12#22）与 subtask（终端）不暴露委派工具，避免
    「模型看得到 delegate 但每次被深度护栏拒绝」的无效往返。

    12 号设计 §7.2①（防重复委派）：子会话深度已达上限（DEEP_LIMIT=2）时，
    delegate 从工具集剔除——模型看不到该工具，从源头杜绝反复尝试（替代"打回"）。
    13 号设计 D5：走 tool_registry 公开 API（list_openai_schemas），不再直闯 _tools 私有成员。
    """
    from backend.tools import tool_registry
    excluded = {"subtask", "batch_subtasks", "cleanup_temp",
                "request_confirm", "request_review", "run_mechanical_tests"}
    from backend.tools.web_tools import resolve_deepseek_web_credentials
    if not resolve_deepseek_web_credentials(config)[0]:
        excluded.add("web_search")
    
    
    
    
    from backend.tools.semantic_tasks import SEMANTIC_TOOL_NAMES
    excluded |= SEMANTIC_TOOL_NAMES
    if include_delegate:
        
        from backend.orchestration.delegate import DEEP_LIMIT, delegate_depth_var
        if delegate_depth_var.get() >= DEEP_LIMIT:
            excluded.add("delegate")
    else:
        excluded.add("delegate")
    schemas = []
    for sch in tool_registry.list_openai_schemas():
        name = strip_tool_prefix(sch.get("function", {}).get("name"))
        if not name or name in excluded:  
            continue
        schemas.append(sch)
    from backend.core.prompt_registry import substitute_role_names_deep

    return substitute_role_names_deep(schemas, config)




def _persist_subtask_transcript(conv_id: str, task_id: str, memory, config: dict) -> str | None:
    """把子会话完整消息序列落盘到 <data_dir>/subtasks/<task_id>.jsonl（UTF-8）。

    供父会话 `read_subtask_result(ref)` 按字节偏移分页读取——摘要回填 ≤600 字
    不够时，大哥不必重读/重派，直接分页取完整 transcript（治「摘要不够→重读
    重派」的重复委派诱因）。失败留痕：异常静默返回 None（不影响主流程）。
    """
    try:
        from backend.config import get_data_dir

        d = os.path.join(get_data_dir(), "subtasks")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{task_id}.jsonl")
        msgs = memory.get_messages(conv_id) or []
        
        
        
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                for m in msgs:
                    f.write(json.dumps(m, ensure_ascii=False) + "\n")
        except Exception:
            os.chmod(path, 0o600)  
            raise
        return path
    except Exception as e:
        logger.warning("subtask persist transcript failed: conv=%s task=%s err=%s", conv_id, task_id, e)
        return None


class ReadSubtaskResultTool(Tool):
    """12 号设计 §7.2③：按 ref 分页读取子任务完整 transcript（仿 DS-R subagent_result）。

    摘要回填不够时使用；offset_bytes 为 UTF-8 字节偏移（默认 0），
    每页固定最大 24576 字节（与实现 page_size=24*1024 一致），
    返回 next_offset_bytes 供继续翻页。
    """

    name = "read_subtask_result"
    description = ("按 ref 分页读取子任务（subtask/delegate 委派）的完整结果 transcript。"
                   "ref 为委派返回结果中的 ref 字段；offset_bytes 为字节偏移（0 起），"
                   "每页最大 24576 字节（12 号设计 §7.2③ 上限档），返回 next_offset_bytes 供继续翻页。"
                   "摘要信息不够时用本工具补齐细节，避免重读或重派同一份工作。")
    parameters = {
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "子任务引用（委派返回的 ref）"},
            "offset_bytes": {"type": "integer", "description": "UTF-8 字节偏移，默认 0", "default": 0},
        },
        "required": ["ref"],
    }

    async def execute(self, ref: str = "", offset_bytes: int = 0, **kwargs) -> ToolResult:
        from backend.config import get_data_dir

        ref = (ref or "").strip()
        
        
        
        if not re.fullmatch(r"[0-9a-f]{12}", ref):
            return ToolResult(success=False, message=f"非法的子任务 ref: {ref!r}（须为 12 位 hex）")
        path = os.path.join(get_data_dir(), "subtasks", f"{ref}.jsonl")
        if not os.path.isfile(path):
            return ToolResult(success=False, message=f"子任务 transcript 不存在: {ref}（可能未持久化或已清理）")
        try:
            offset = max(0, int(offset_bytes or 0))
            page_size = 24 * 1024
            filesize = os.path.getsize(path)
            
            if offset >= filesize:
                return ToolResult(
                    success=True,
                    data={"ref": ref, "offset_bytes": offset,
                          "next_offset_bytes": None, "finished": True, "content": ""},
                    message="偏移已超过文件末尾（无更多内容）",
                )
            with open(path, "rb") as f:
                f.seek(offset)
                chunk = f.read(page_size)
            text = chunk.decode("utf-8", errors="replace")
            next_offset = offset + len(chunk)
            finished = next_offset >= filesize
            return ToolResult(
                success=True,
                data={
                    "ref": ref,
                    "offset_bytes": offset,
                    "next_offset_bytes": next_offset if not finished else None,
                    "finished": finished,
                    "content": text,
                },
                message=f"已读取 {len(chunk)} 字节（{'最后一页' if finished else '还有后续，可继续翻页'}）",
            )
        except Exception as e:
            return ToolResult(success=False, message=f"读取子任务 transcript 失败: {e}")





_BATCH_ROLES = ("worker", "inspector")


class BatchSubtasksTool(Tool):
    """批量并行委派（v3.36）：一次调用并行拉起多个独立子会话执行原子任务。

    - main（大哥）专用：能力图语义下批量并行是主链路发起（多任务并行/体力活分工）；
      子会话工具集不暴露本工具（_all_tools_schemas 剔除名单保留），guard 双保险；
    - 每个 goal 独立子会话（SubtaskTool.execute 并行 gather；ContextVar 为 task-local，
      子任务间互不串扰），事件复用 subtask_start/done/error（task_id 区分，前端
      子任务抽屉天然支持并行展示）；
    - 数量上限 guards.subtask_batch_max（默认 4）；role 白名单 worker/inspector；
      逐项幂等（write 工具按 tool_call_id 去重，复用既有机制）。
    """

    name = "batch_subtasks"
    description = (
        "批量并行委派：一次调用**并行**拉起多个独立子会话执行原子任务（多任务并行/体力活分工）。"
        "goals 为任务数组（每项 {goal, role?}，role 可选 worker/inspector，默认 worker）；"
        "全部任务并行执行、各自独立上下文（§5.2 隔离），结果逐项回填（每项 ≤600 字符摘要 + ref，"
        "详情可 read_subtask_result(ref) 分页读取）。适合批量文件阅读、多文件检索、并行调研等"
        "互不依赖的任务；不支持 expert（出计划是单主体决策）与 subtask（临时工只能被 worker "
        "子会话内委派，能力图 12 号 §7.1）——需要{role:subtask}请批量委派 worker 由其内部再派。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "goals": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "goal": {"type": "string", "description": "原子任务指令（动词开头，须可独立完成）"},
                        "role": {"type": "string", "enum": ["worker", "inspector"], "description": "执行角色（默认 worker）：worker={role:worker}（全工具执行）；inspector={role:inspector}（识图/校验）"},
                    },
                    "required": ["goal"],
                },
                "description": "并行任务列表（1~N 个，互不依赖；上限 guards.subtask_batch_max，默认 4）",
            },
        },
        "required": ["goals"],
    }

    async def execute(self, goals=None, **kwargs) -> ToolResult:
        from backend.orchestration.delegate import subtask_role_var

        
        if subtask_role_var.get():
            from backend.core.context import config_var as _cfg_var
            from backend.core.prompt_registry import role_display_name as _rdn

            return ToolResult(
                success=False,
                message=f"batch_subtasks 仅主链路（{_rdn('main', _cfg_var.get())}）可用，子会话内请逐个委派",
            )
        if not isinstance(goals, list) or not goals:
            return ToolResult(success=False, message="goals 必须为非空数组（[{goal, role?}, ...]）")
        from backend.core.context import config_var

        cfg = kwargs.get("__config__") or config_var.get() or {}
        try:
            max_batch = int(((cfg.get("guards") or {}).get("subtask_batch_max") or 4))
        except (TypeError, ValueError):
            max_batch = 4
        if max_batch <= 0:
            max_batch = 4
        if len(goals) > max_batch:
            return ToolResult(
                success=False,
                message=f"批量委派数量 {len(goals)} 超过上限 {max_batch}（guards.subtask_batch_max 可配），请分批",
            )
        
        items = []
        for i, g in enumerate(goals):
            if not isinstance(g, dict):
                return ToolResult(success=False, message=f"goals[{i}] 必须是对象 {{goal, role?}}")
            goal = str(g.get("goal") or "").strip()
            if not goal:
                return ToolResult(success=False, message=f"goals[{i}].goal 不能为空")
            role = str(g.get("role") or "worker").strip()
            if role not in _BATCH_ROLES:
                return ToolResult(
                    success=False,
                    message=f"goals[{i}].role={role!r} 非法（支持 worker/inspector；subtask 只能被 worker 子会话内委派，expert 不支持批量）",
                )
            items.append({"id": str(g.get("id") or i + 1), "goal": goal, "role": role})

        
        tool = SubtaskTool()

        async def _one(item: dict) -> dict:
            r = await tool.execute(role=item["role"], goal=item["goal"])
            data = r.data if isinstance(r.data, dict) else {}
            summary = str(data.get("result") or r.message or "")
            if len(summary) > 600:
                summary = summary[:600] + "…"
            return {
                "id": item["id"],
                "goal": item["goal"][:80],
                "role": item["role"],
                "success": r.success,
                "summary": summary,
                "ref": data.get("ref") or "",
                "task_id": data.get("task_id") or "",
            }

        results = await asyncio.gather(*[_one(it) for it in items], return_exceptions=True)
        out = []
        for item, res in zip(items, results):
            if isinstance(res, Exception):
                out.append({"id": item["id"], "goal": item["goal"][:80], "role": item["role"],
                            "success": False, "summary": f"执行异常: {res}", "ref": "", "task_id": ""})
            else:
                out.append(res)
        ok_n = sum(1 for x in out if x["success"])
        return ToolResult(
            success=True,
            data={"results": out, "total": len(out), "ok": ok_n, "failed": len(out) - ok_n},
            message=(
                f"批量委派 {len(out)} 个任务并行执行：{ok_n} 成功、{len(out) - ok_n} 失败"
                "（各项摘要见 results，详情可 read_subtask_result(ref) 分页读取）"
            ),
        )


class SubtaskTool(Tool):
    """委派一个独立子会话执行（§6.2 普通工具形态）。

    `role` 决定 profile（§2.2）：expert（全工具 + effort high）、
    worker（全工具含 delegate + effort low）、subtask（白名单 + 无思考）、
    inspector（全工具含 delegate，评审输入包由调用方组装）。
    嵌套深度：子会话内 delegate_depth_var+1（§12#17），guard 限制仅 worker/inspector 可再委派且只能委派 subtask。
    """

    name = "subtask"
    description = "委派一个独立子会话执行任务（{role:expert}出计划 / {role:worker}执行 / {role:inspector}评审 / {role:subtask}执行原子任务）。goal 必须是具体行动指令或明确的委派目标；{role:expert}（role=expert）会返回需求确认书 + plan_list + assumptions，其余角色返回执行结果摘要。子会话上下文独立（§5.2 隔离）。"
    parameters = {
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "enum": ["expert", "worker", "subtask", "inspector"],
                "description": "被委派角色：expert={role:expert}（出计划）；worker={role:worker}（执行子任务）；subtask={role:subtask}（执行原子任务）；inspector={role:inspector}（专业评审/校验，或图片等多模态内容识图复核）",
            },
            "goal": {
                "type": "string",
                "description": "委派目标。对 expert：任务需求说明（含已知约束）；对 subtask：动词开头的具体行动指令（如'读取 src/ 下所有 .py 文件列出函数名'），必须原子化",
            },
            "context": {"type": "string", "description": "可选的背景信息和上下文"},
            "known": {
                "type": "array", "items": {"type": "string"},
                "description": "已确认的约束（§5.1 交接包，expert 使用）",
            },
            "unknown": {
                "type": "array", "items": {"type": "string"},
                "description": "需要确认的点（§5.1 交接包，expert 使用）",
            },
        },
        "required": ["goal"],
    }

    async def _stream_subtask(self, conv_id: str, task_id: str, system_prompt: str, goal: str,
                              model: str, api_key: str, base_url: str,
                              api_format: str = "chat_completions",
                              provider_id: str = "",
                              reasoning_effort: str = "none",
                              max_tokens: int = 4096,
                              tools: Optional[list] = None,
                              budget_s: float = 0,
                              allow_commands: Optional[list] = None,
                              initial_messages: Optional[list] = None,
                              initial_response: str = "",
                              initial_events: Optional[list] = None,
                              initial_reasoning: str = "",
                              json_mode: bool = False,
                              output_contract: str = "",
                              contract_keys: Optional[list] = None,
                              progress_interval_s: float = 0,
                              resume_count: int = 0,
                              original_request: Optional[dict] = None,
                              command_timeout_cap_s: int = 0,
                              command_readonly_only: bool = False,
                              deny_commands: Optional[list] = None,
                              hb_state: Optional[dict] = None,
                              role: str = "subtask"):
        """子会话流式执行 + 工具循环（从 deep-agent 移植，effort/max_tokens/tools 参数化）。

        budget_s > 0 时启用时间预算：每轮迭代前检查，到点/轮数耗尽后注入强制收尾轮
        （_finalize_on_budget_exhausted：本轮禁用工具，子会话自判完工状态——
        completed→完工结论走正常完成路径；running→申请延期；blocked→报告问题），
        不再由调用方 wait_for 硬取消。返回 6 元组，末两位为 extension
        （None=正常完成/失败，或延期申请 dict）与 end_reason（提前结束原因，
        供调用方在 result 为空时如实回填失败原因，避免「无详细原因」误导）。
        v3.90：output_contract 非空时，正常完成路径若最终输出不是合法契约
        JSON，补一轮 json_mode 交卷收尾轮（_turnin_contract_round）强制
        结构化交卷——结构化输出与工具互斥，正常循环开不了 json_mode，只能
        结束时补问；contract_keys 为调用方声明的契约必需键，补交输出缺任一
        必需键即回退原始输出（不用无效补交降级替换原文）。
        v3.95：流式错误中断路径（已产出正文时）同样补一次交卷轮——此前只有
        「正常无工具调用收尾」一条路兜底，中断即丢契约；预算/轮数耗尽时，契约
        带 cases 的（debug_test）也改走结构化交卷（_structured_turnin_on_exhausted），
        不再只回一份延期申请。
        """
        ctx = _ctx()
        ws = ctx["ws"]
        llm_manager = ctx["llm_manager"]
        workspace = ctx["workspace"]
        memory = ctx["memory"]
        cancel_event = cancel_event_var.get() or asyncio.Event()
        _t0 = time.monotonic()
        _turnin_deadline = (
            _t0 + _hard_timeout_s(budget_s, ctx.get("config")) if budget_s > 0 else 0.0
        )

        if tools is None:
            tools = _subtask_tools_schemas(ctx.get("config"))
        
        max_iters = ((ctx.get("config") or {}).get("guards", {}) or {}).get(
            "subtask_max_tool_iters", _SUBTASK_MAX_TOOL_ITERS)
        _tool_to = _DEFAULT_SUBTASK_TOOL_TIMEOUT
        try:
            _tool_to = int(((ctx.get("config") or {}).get("guards", {}) or {}).get(
                "subtask_tool_timeout_s", _DEFAULT_SUBTASK_TOOL_TIMEOUT))
        except (TypeError, ValueError):
            _tool_to = _DEFAULT_SUBTASK_TOOL_TIMEOUT
        if _tool_to <= 0:
            _tool_to = _DEFAULT_SUBTASK_TOOL_TIMEOUT
        current_msgs = initial_messages or [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": goal},
        ]
        if hb_state is None:
            hb_state = {"iter": 0, "last_tool": "", "last_tool_status": "",
                        "current_tool": "", "current_args": "", "current_started_at": 0.0}
        checkpoint_meta = {
            "resume_count": int(resume_count),
            "original_request": original_request,
        }
        full_response = initial_response
        usage_data = None
        tool_events = list(initial_events or [])
        reasoning_total = initial_reasoning
        _end_reason = ""
        _loop_broke = False
        _ctx_warn_at, _ctx_seal_at = _context_watermarks(ctx.get("config"))
        _ctx_warned = False
        _empty_retry_limit = _empty_response_retry_limit(ctx.get("config"))
        _empty_retries = 0
        _seg_ratio = _segment_ratio(ctx.get("config"))
        _seg_applicable = _segment_turnin_applicable(
            output_contract or "", tuple(contract_keys or ()))
        _seg_fired = False

        trace_kwargs = {}
        if trace_enabled():
            trace_kwargs = {"trace_task_id": task_id, "trace_role": role or "subtask"}
        if not hasattr(llm_manager, "stream_chat_with_tools"):
            try:
                async for item_type, item_value in llm_manager.stream_chat(
                    messages=current_msgs[:-1],
                    user_message=goal,
                    model=model,
                    api_key=api_key,
                    base_url=base_url,
                    api_format=api_format,
                    provider_id=provider_id,
                    json_mode=json_mode,
                    session_id=conv_id,
                    **trace_kwargs,
                ):
                    if item_type == "content":
                        full_response += item_value
                        await _safe_send(ws, {
                            "type": "subtask_token",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "content": item_value,
                        })
                    elif item_type == "reasoning_start":
                        await _safe_send(ws, {
                            "type": "subtask_reasoning",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "reset": True,
                            "content": "",
                        })
                    elif item_type == "reasoning":
                        reasoning_total += item_value
                        await _safe_send(ws, {
                            "type": "subtask_reasoning",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "content": item_value,
                        })
                    elif item_type == "usage":
                        usage_data = item_value
            except Exception as e:
                await _safe_send(ws, {
                    "type": "subtask_error",
                    "task_id": task_id,
                    "conv_id": conv_id,
                    "error": str(e),
                })
                return "", usage_data, [], reasoning_total, None, f"LLM 流式调用异常: {e}"
            return full_response, usage_data, [], reasoning_total, None, ""

        try:
            for _iter in range(max_iters):
                hb_state["iter"] = _iter + 1
                _ctx_tokens = _estimate_msgs_tokens(current_msgs)
                if _ctx_tokens >= _ctx_seal_at:
                    logger.warning(
                        "subtask context watermark seal: task=%s conv=%s est=%d seal=%d",
                        task_id, conv_id, _ctx_tokens, _ctx_seal_at,
                    )
                    await _persist_subtask_state_async(
                        task_id, conv_id, current_msgs, _iter,
                        status="running", resumable=True,
                        resume_count=checkpoint_meta["resume_count"],
                        original_request=checkpoint_meta["original_request"],
                    )
                    sealed_summary = await self._structured_turnin_on_exhausted(
                        conv_id, task_id, current_msgs, llm_manager, ws,
                        model, api_key, base_url, api_format, provider_id,
                        reasoning_effort, elapsed_s=time.monotonic() - _t0,
                        output_contract=output_contract or "",
                        contract_keys=tuple(contract_keys or ()),
                        exhausted_by="上下文水位",
                    )
                    if sealed_summary:
                        full_response = (
                            ((full_response or "").rstrip() + "\n" + sealed_summary).strip()
                        )
                        _sealed_ext = _turnin_resume_extension(
                            sealed_summary, resume_count, "上下文水位", budget_s,
                        )
                        return (full_response, usage_data, tool_events, reasoning_total,
                                _sealed_ext, "")
                    ext = await self._finalize_on_budget_exhausted(
                        conv_id, task_id, current_msgs, llm_manager, ws,
                        model, api_key, base_url, api_format, provider_id,
                        reasoning_effort, elapsed_s=time.monotonic() - _t0,
                        exhausted_by="上下文水位",
                    )
                    if ext and ext.get("status") == "completed":
                        full_response = (full_response or "") + "\n" + (ext.get("result") or "")
                        return full_response, usage_data, tool_events, reasoning_total, None, ""
                    if not ext and not (full_response or "").strip():
                        _end_reason = f"上下文水位达收尾线（估算 {_ctx_tokens} tokens）仍无最终文本输出"
                    return (full_response or "", usage_data, tool_events, reasoning_total,
                            ext, "" if ext else _end_reason)
                if _ctx_tokens >= _ctx_warn_at and not _ctx_warned:
                    _ctx_warned = True
                    logger.warning(
                        "subtask context watermark warn: task=%s conv=%s est=%d warn=%d seal=%d",
                        task_id, conv_id, _ctx_tokens, _ctx_warn_at, _ctx_seal_at,
                    )
                    await _safe_send(ws, {
                        "type": "subtask_context_warn",
                        "task_id": task_id,
                        "conv_id": conv_id,
                        "est_tokens": _ctx_tokens,
                        "warn_at": _ctx_warn_at,
                        "seal_at": _ctx_seal_at,
                    })
                    current_msgs.append({
                        "role": "user",
                        "content": _context_warn_prompt(_ctx_tokens, _ctx_warn_at, _ctx_seal_at),
                    })
                if (
                    budget_s > 0 and not _seg_fired and _seg_ratio > 0 and _seg_applicable
                    and time.monotonic() - _t0 >= budget_s * _seg_ratio
                ):
                    _seg_fired = True
                    _seg_elapsed = time.monotonic() - _t0
                    logger.info(
                        "subtask segment turnin: task=%s conv=%s elapsed=%.1f budget=%s ratio=%.2f",
                        task_id, conv_id, _seg_elapsed, budget_s, _seg_ratio,
                    )
                    await _persist_subtask_state_async(
                        task_id, conv_id, current_msgs, _iter,
                        status="running", resumable=True,
                        resume_count=checkpoint_meta["resume_count"],
                        original_request=checkpoint_meta["original_request"],
                    )
                    sealed_summary = await self._structured_turnin_on_exhausted(
                        conv_id, task_id, current_msgs, llm_manager, ws,
                        model, api_key, base_url, api_format, provider_id,
                        reasoning_effort, elapsed_s=_seg_elapsed,
                        output_contract=output_contract or "",
                        contract_keys=tuple(contract_keys or ()),
                        segment_ratio=_seg_ratio,
                    )
                    if sealed_summary:
                        full_response = (
                            ((full_response or "").rstrip() + "\n" + sealed_summary).strip()
                        )
                        return (
                            full_response, usage_data, tool_events, reasoning_total,
                            _turnin_resume_extension(
                                sealed_summary, resume_count, "分段", budget_s),
                            "",
                        )
                if budget_s > 0 and time.monotonic() - _t0 >= budget_s:
                    await _persist_subtask_state_async(
                        task_id, conv_id, current_msgs, _iter,
                        status="running", resumable=True,
                        resume_count=checkpoint_meta["resume_count"],
                        original_request=checkpoint_meta["original_request"],
                    )
                    sealed_summary = await self._structured_turnin_on_exhausted(
                        conv_id, task_id, current_msgs, llm_manager, ws,
                        model, api_key, base_url, api_format, provider_id,
                        reasoning_effort, elapsed_s=time.monotonic() - _t0,
                        output_contract=output_contract or "",
                        contract_keys=tuple(contract_keys or ()),
                    )
                    if sealed_summary:
                        full_response = (
                            ((full_response or "").rstrip() + "\n" + sealed_summary).strip()
                        )
                        _sealed_ext = _turnin_resume_extension(
                            sealed_summary, resume_count, "时间", budget_s,
                        )
                        return (full_response, usage_data, tool_events, reasoning_total,
                                _sealed_ext, "")

                    _turnin_left = (
                        _turnin_deadline - time.monotonic() if _turnin_deadline > 0 else 0.0
                    )
                    if _turnin_quota_short(_turnin_deadline):
                        logger.warning(
                            "subtask turnin quota exhausted: task=%s conv=%s remaining=%.1fs",
                            task_id, conv_id, _turnin_left,
                        )
                        return (
                            full_response or "", usage_data, tool_events, reasoning_total,
                            {
                                "status": "running",
                                "progress": "",
                                "reason": (
                                    "时间预算已耗尽且收尾配额不足，未能完成结构化交卷"
                                    "（检查点已落盘，可带 resume 续跑）"
                                ),
                                "estimate_s": max(120, int(budget_s / 2)),
                            },
                            "",
                        )
                    ext = await self._finalize_on_budget_exhausted(
                        conv_id, task_id, current_msgs, llm_manager, ws,
                        model, api_key, base_url, api_format, provider_id,
                        reasoning_effort, elapsed_s=time.monotonic() - _t0,
                    )
                    if ext and ext.get("status") == "completed":
                        full_response = (full_response or "") + "\n" + (ext.get("result") or "")
                        return full_response, usage_data, tool_events, reasoning_total, None, ""
                    return full_response or "", usage_data, tool_events, reasoning_total, ext, ""
                if cancel_event.is_set():
                    full_response = (full_response or "") + "\n（子会话已停止）"
                    _loop_broke = True
                    _end_reason = "子会话已停止"
                    break
                text = ""
                content_acc = ""
                tool_calls = []
                reasoning_acc = ""
                stream_retried = False
                try:
                    async for item_type, item_value in llm_manager.stream_chat_with_tools(
                        messages=current_msgs,
                        tools=tools,
                        model=model,
                        api_key=api_key,
                        base_url=base_url,
                        api_format=api_format,
                        provider_id=provider_id,
                        cancel_event=cancel_event,
                        reasoning_effort=reasoning_effort,
                        max_tokens=max_tokens,
                        json_mode=json_mode,
                        session_id=conv_id,
                        **trace_kwargs,
                    ):
                        if item_type == "reasoning_start":
                            reasoning_acc = ""
                            await _safe_send(ws, {
                                "type": "subtask_reasoning",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "reset": True,
                                "content": "",
                            })
                        elif item_type == "reasoning":
                            reasoning_acc += item_value
                            reasoning_total += item_value
                            await _safe_send(ws, {
                                "type": "subtask_reasoning",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "content": item_value,
                            })
                        elif item_type == "reasoning_end":
                            pass
                        elif item_type == "content":
                            content_acc += item_value
                            full_response += item_value
                            await _safe_send(ws, {
                                "type": "subtask_token",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "content": item_value,
                            })
                        elif item_type == "text":
                            text = item_value
                        elif item_type == "tool_calls":
                            tool_calls = item_value
                        elif item_type == "usage":
                            usage_data = item_value
                except Exception as e:
                    
                    
                    
                    
                    if _is_retryable_stream_error(e) and not tool_calls and not stream_retried:
                        stream_retried = True
                        if content_acc:
                            full_response = full_response[:len(full_response) - len(content_acc)]
                        if reasoning_acc:
                            reasoning_total = reasoning_total[:len(reasoning_total) - len(reasoning_acc)]
                            await _safe_send(ws, {
                                "type": "subtask_reasoning",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "reset": True,
                                "content": "",
                            })
                        logger.warning(f"subtask stream retry: task={task_id} conv={conv_id}: {e}")
                        continue
                    logger.warning(f"subtask stream error: task={task_id} conv={conv_id}: {e}")
                    await _safe_send(ws, {
                        "type": "subtask_error",
                        "task_id": task_id,
                        "conv_id": conv_id,
                        "error": str(e)[:200],
                    })
                    _end_reason = f"LLM 流式错误提前结束: {e}"
                    if (full_response or "").strip():
                        full_response = await self._maybe_turnin_contract(
                            conv_id, task_id, current_msgs, llm_manager, ws,
                            model, api_key, base_url, api_format, provider_id,
                            reasoning_effort, full_response, output_contract, _end_reason,
                            contract_keys=tuple(contract_keys or ()),
                            deadline_s=_turnin_deadline,
                        )
                    return full_response or "", usage_data, tool_events, reasoning_total, None, _end_reason

                if not text:
                    text = content_acc

                if not tool_calls:
                    if not (text or "").strip() and not (content_acc or "").strip():
                        if _empty_retries < _empty_retry_limit:
                            _empty_retries += 1
                            logger.warning(
                                "subtask empty response retry: task=%s conv=%s iter=%d retry=%d/%d",
                                task_id, conv_id, _iter + 1, _empty_retries, _empty_retry_limit,
                            )
                            if reasoning_acc:
                                reasoning_total = reasoning_total[:len(reasoning_total) - len(reasoning_acc)]
                                await _safe_send(ws, {
                                    "type": "subtask_reasoning",
                                    "task_id": task_id,
                                    "conv_id": conv_id,
                                    "reset": True,
                                    "content": "",
                                })
                            current_msgs.append(
                                {"role": "user", "content": _EMPTY_RESPONSE_RETRY_PROMPT})
                            continue
                        _end_reason = (
                            "模型空响应（无正文无工具调用）"
                            + (f"，已重试 {_empty_retries} 次仍为空" if _empty_retries else "")
                        )
                        logger.warning(
                            "subtask empty response give up: task=%s conv=%s iter=%d retries=%d",
                            task_id, conv_id, _iter + 1, _empty_retries,
                        )
                        _loop_broke = True
                        break
                    full_response = text or full_response
                    current_msgs.append({"role": "assistant", "content": full_response})
                    await _persist_subtask_state_async(
                        task_id, conv_id, current_msgs, _iter + 1,
                        status="running", resumable=True,
                        resume_count=checkpoint_meta["resume_count"],
                        original_request=checkpoint_meta["original_request"],
                    )
                    _loop_broke = True
                    break

                
                if not reasoning_acc and reasoning_effort not in ("", "none"):
                    logger.warning(
                        f"subtask tool loop: conv={conv_id} task={task_id} 第{_iter + 1}轮 "
                        f"tool_calls 无 reasoning 事件 → 照常执行本轮工具，不掐断"
                        f"（v3.90 实测：正文+tool_calls 是工具轮常态（模型边叙述边调用），"
                        f"「有正文即以当前文本结束」会掐断未完成的工具链、丢失回传契约；"
                        f"真正收尾轮不带 tool_calls，由下方「无工具调用」分支判定）"
                    )

                assistant_msg = {
                    "role": "assistant",
                    "content": text,
                    "tool_calls": tool_calls,
                }
                if reasoning_acc:
                    assistant_msg["reasoning_content"] = reasoning_acc
                current_msgs.append(assistant_msg)
                from backend.tools import tool_registry

                
                
                
                def _sub_is_readonly(tool_obj) -> bool:
                    perms = getattr(tool_obj, "permissions", {"read"}) or {"read"}
                    return "write" not in perms and "command" not in perms

                if "idempotency_map" not in locals():
                    idempotency_map: dict = {}

                for tc in tool_calls:
                    if cancel_event.is_set():
                        break
                    func = tc.get("function") or {}
                    name = strip_tool_prefix(func.get("name", ""))
                    tc_id = tc.get("id")
                    _wl_reject = _whitelist_rejection(name)
                    if _wl_reject:
                        tool_events.append({
                            "name": name, "success": False,
                            "data": {"status": "tool_whitelist_rejected"},
                            "args": {},
                        })
                        await _safe_send(ws, {
                            "type": "subtask_tool_event",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "name": name,
                            "status": "error",
                            "tool_call_id": tc_id,
                            "message": _wl_reject[:200],
                        })
                        from backend.orchestration.role_runner import _wrap_tool_result
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": _wrap_tool_result(json.dumps({"success": False, "message": _wl_reject}, ensure_ascii=False)),
                        })
                        continue
                    _tc_tool = tool_registry.get(name)
                    
                    if tc_id and _tc_tool is not None and not _sub_is_readonly(_tc_tool) and tc_id in idempotency_map:
                        cached = idempotency_map[tc_id]
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": cached["content"],
                        })
                        tool_events.append({**cached["meta"], "args": {}, "idempotent": True})
                        await _safe_send(ws, {
                            "type": "subtask_tool_event",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "name": name,
                            "status": "done",
                            "tool_call_id": tc_id,
                            "message": "幂等命中（同 request_id 已执行，复用首次结果）",
                        })
                        continue
                    try:
                        args = json.loads(func.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    tool = tool_registry.get(name)
                    if not tool:
                        await _safe_send(ws, {
                            "type": "subtask_tool_event",
                            "task_id": task_id,
                            "conv_id": conv_id,
                            "name": name,
                            "status": "error",
                            "message": f"未知工具: {name}",
                        })
                        tool_events.append({"name": name, "success": False, "data": None, "args": {}})
                        from backend.orchestration.role_runner import _wrap_tool_result
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc.get("id"),
                            "content": _wrap_tool_result(json.dumps({"success": False, "message": f"未知工具: {name}"}, ensure_ascii=False)),
                        })
                        continue
                    
                    
                    
                    
                    
                    _scope = subtask_write_scope_var.get()
                    if _scope is not None:
                        _violations = _scope_violations(name, args, _scope, workspace)
                        if _violations:
                            _violated = "；".join(f"「{t}」" for t in _violations)
                            _msg = (
                                f"越界拦截（scope 机械校验）：{name} 的目标 {_violated} 不在允许修改范围"
                                f"（{'；'.join(_scope)}）内，本次调用已拒绝、未执行任何写入。"
                                "请只在 scope 范围内修改文件；如确需修改范围外文件，请如实上报"
                                "失败（status=failed/partial）并说明原因，由主模型决定。"
                            )
                            tool_events.append({
                                "name": name, "success": False,
                                "data": {"status": "scope_violation", "violations": _violations},
                                "args": {},
                            })
                            await _safe_send(ws, {
                                "type": "subtask_tool_event",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "name": name,
                                "status": "error",
                                "tool_call_id": tc_id,
                                "message": _msg[:200],
                            })
                            from backend.orchestration.role_runner import _wrap_tool_result
                            current_msgs.append({
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "content": _wrap_tool_result(json.dumps({"success": False, "message": _msg}, ensure_ascii=False)),
                            })
                            continue
                    if name == "command":
                        from backend.orchestration.assertion import is_readonly_command
                        from backend.core.context import is_command_auto_allowed, resolve_permission_mode, is_yolo_exempt_command
                        config = ctx["config"]
                        cmd_text = (args.get("command") or "") if isinstance(args, dict) else ""
                        from backend.core.context import subtask_authorization_var
                        granted_auth = subtask_authorization_var.get()
                        if (
                            isinstance(granted_auth, dict)
                            and granted_auth.get("approved") is True
                            and granted_auth.get("tool") == "command"
                            and str(granted_auth.get("path") or "") == str(cmd_text)
                        ):
                            _allow_hit = True
                        else:
                            _allow_hit = False
                        
                        
                        yolo = (
                            resolve_permission_mode(config) == "yolo"
                            and not is_yolo_exempt_command(cmd_text)
                            and not command_readonly_only
                        )
                        _cmd_low = str(cmd_text or "").strip().lower()
                        _allow_matched = ""
                        for _p in (allow_commands or []):
                            _p_low = str(_p or "").strip().lower()
                            if (
                                _p_low and _cmd_low.startswith(_p_low)
                                and len(_p_low) > len(_allow_matched)
                            ):
                                _allow_matched = _p_low
                        _denied_prefix = ""
                        for _seg in _CMD_CHAIN_SPLIT_RE.split(_cmd_low):
                            _seg = _seg.strip()
                            if not _seg:
                                continue
                            for _form in (_seg, _git_invocation_form(_seg)):
                                for _p in (deny_commands or []):
                                    _p_raw = str(_p or "").lstrip().lower()
                                    _p_low = _p_raw.rstrip()
                                    if (
                                        _p_low and _form.startswith(_p_raw)
                                        and len(_p_low) >= len(_allow_matched)
                                        and len(_p_low) > len(_denied_prefix)
                                    ):
                                        _denied_prefix = _p_low
                        if _allow_matched:
                            _allow_hit = True
                        if _denied_prefix:
                            _dmsg = (
                                f"命令被本任务禁止前缀拦截（{_denied_prefix}）：{cmd_text}。"
                                "本任务为只读任务：禁止写文件与破坏类命令，"
                                "禁止执行测试、构建与运行类命令；"
                                "请改用只读手段（file_read/file_list/grep 或只读命令），"
                                "或如实上报该限制。"
                            )
                            tool_events.append({
                                "name": name, "success": False,
                                "data": {"status": "denied_by_command_policy",
                                         "denied_prefix": _denied_prefix},
                                "args": {},
                            })
                            await _safe_send(ws, {
                                "type": "subtask_tool_event",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "name": name,
                                "status": "error",
                                "tool_call_id": tc.get("id"),
                                "message": _dmsg[:200],
                            })
                            from backend.orchestration.role_runner import _wrap_tool_result
                            current_msgs.append({
                                "role": "tool",
                                "tool_call_id": tc.get("id"),
                                "content": _wrap_tool_result(json.dumps(
                                    {"success": False, "message": _dmsg}, ensure_ascii=False)),
                            })
                            continue
                        if not yolo and not _allow_hit and not (
                            is_command_auto_allowed(cmd_text, config) or is_readonly_command(cmd_text, workspace)
                        ):
                            auth = {
                                "tool": "command",
                                "path": cmd_text,
                                "message": f"子会话请求执行命令：{cmd_text}。是否允许？",
                                "task_id": task_id,
                            }
                            msg = ("命令未获授权，已拒绝执行；本会话无弹窗授权通道，"
                                   "请改用只读命令或文件工具，或如实上报该限制"
                                   "（status=blocked 或 failed）")
                            tool_events.append({"name": name, "success": False, "data": {"status": "blocked", "authorization_request": auth}, "args": {"path": None}})
                            await _safe_send(ws, {
                                "type": "subtask_tool_event",
                                "task_id": task_id,
                                "conv_id": conv_id,
                                "name": name,
                                "status": "error",
                                "tool_call_id": tc.get("id"),
                                "message": msg,
                            })
                            from backend.orchestration.role_runner import _wrap_tool_result
                            current_msgs.append({
                                "role": "tool",
                                "tool_call_id": tc.get("id"),
                                "content": _wrap_tool_result(json.dumps({"success": False, "message": msg, "data": {"status": "blocked", "authorization_request": auth}}, ensure_ascii=False)),
                            })
                            continue
                    _arg_summary = _tool_arg_summary(name, args)
                    hb_state["current_tool"] = name
                    hb_state["current_args"] = _arg_summary
                    hb_state["current_started_at"] = time.time()
                    await _safe_send(ws, {
                        "type": "subtask_tool_event",
                        "task_id": task_id,
                        "conv_id": conv_id,
                        "name": name,
                        "status": "running",
                        "tool_call_id": tc.get("id"),
                        "arguments": args,
                        "arguments_summary": _arg_summary,
                    })
                    if name == "command":
                        try:
                            _cmd_to = int(args.get("timeout") or 0)
                        except (TypeError, ValueError):
                            _cmd_to = 0
                        # 内部已按「总时长/静默」双超时自行判定并杀进程树，
                        # 外层 wait_for 仅兜底：值 = 内部生效总时限 + 60s 余量
                        _guards = ((ctx["config"] or {}).get("guards") or {})
                        _cap = int(_guards.get("subtask_command_cap_s") or 1800)
                        _default_total = int(_guards.get("command_timeout_s") or 1800)
                        _caps = [_cmd_to or _default_total, _cap]
                        if command_timeout_cap_s and command_timeout_cap_s > 0:
                            _caps.append(int(command_timeout_cap_s))
                        if budget_s > 0:
                            _remaining = budget_s - (time.monotonic() - _t0)
                            if _remaining > 0:
                                _caps.append(int(_remaining))
                        effective_timeout = max(1, min(_caps))
                        args["timeout"] = effective_timeout
                        timeout_s = effective_timeout + 60
                    else:
                        timeout_s = _SUBTASK_TOOL_TIMEOUTS.get(name, _tool_to)
                    try:
                        result = await _call_tool_with_timeout(
                            tool, name, args, timeout_s,
                            __conv_id__=conv_id,
                            __workspace__=workspace,
                            __config__=ctx["config"],
                            __memory__=memory,
                        )
                    except Exception as e:
                        result = ToolResult(success=False, message=f"工具执行异常: {e}")
                    if (
                        name == "command"
                        and isinstance(granted_auth, dict)
                        and granted_auth.get("approved") is True
                    ):
                        subtask_authorization_var.set(None)
                    from backend.orchestration.role_runner import (
                        _tool_result_limit, _truncate_tool_result)
                    content_str = _truncate_tool_result(
                        result.to_dict(), _tool_result_limit(ctx["config"]))
                    current_msgs.append({
                        "role": "tool",
                        "tool_call_id": tc.get("id"),
                        "content": content_str,
                    })
                    
                    if tc_id and _tc_tool is not None and not _sub_is_readonly(_tc_tool):
                        idempotency_map[tc_id] = {
                            "content": content_str,
                            "meta": {"name": name, "success": result.success, "data": result.data},
                        }
                    event_args = {}
                    if isinstance(args, dict):
                        if args.get("path"):
                            event_args["path"] = args["path"]
                        if name == "apply_patch":
                            event_args["patch_targets"] = _patch_op_targets(str(args.get("patch") or ""))
                        elif name == "command":
                            event_args["redirect_targets"] = _command_redirect_targets(str(args.get("command") or ""))
                        elif name == "download_file":
                            event_args["dest"] = str(args.get("dest") or "")
                    tool_events.append({
                        "name": name,
                        "success": result.success,
                        "data": result.data,
                        "args": event_args,
                    })
                    status = "done" if result.success else "error"
                    hb_state["last_tool"] = name
                    hb_state["last_tool_status"] = status
                    hb_state["current_tool"] = ""
                    hb_state["current_args"] = ""
                    hb_state["current_started_at"] = 0.0
                    if result.success and name in ("apply_patch", "command", "download_file"):
                        try:
                            from backend.orchestration.verification import MutationJournal

                            _jt = list(event_args.get("patch_targets") or [])
                            _jt += list(event_args.get("redirect_targets") or [])
                            if event_args.get("dest"):
                                _jt.append(event_args["dest"])
                            if _jt:
                                MutationJournal().append(conv_id, name, _jt, workspace)
                        except Exception:
                            logger.debug("subtask journal append failed: task=%s", task_id, exc_info=True)
                    await _safe_send(ws, {
                        "type": "subtask_tool_event",
                        "task_id": task_id,
                        "conv_id": conv_id,
                        "name": name,
                        "status": status,
                        "tool_call_id": tc.get("id"),
                        "result": {
                            "success": result.success,
                            "message": (result.message or "")[:200],
                        },
                    })
                await _persist_subtask_state_async(
                    task_id, conv_id, current_msgs, _iter + 1,
                    status="running", resumable=True,
                    resume_count=checkpoint_meta["resume_count"],
                    original_request=checkpoint_meta["original_request"],
                )
        except Exception as e:
            logger.exception(f"subtask tool loop fatal: task={task_id} conv={conv_id}: {e}")
            await _safe_send(ws, {
                "type": "subtask_error",
                "task_id": task_id,
                "conv_id": conv_id,
                "error": str(e)[:200],
            })

        if not _loop_broke and not cancel_event.is_set():
            await _persist_subtask_state_async(
                task_id, conv_id, current_msgs, max_iters,
                status="running", resumable=True,
                resume_count=checkpoint_meta["resume_count"],
                original_request=checkpoint_meta["original_request"],
            )
            sealed_summary = await self._structured_turnin_on_exhausted(
                conv_id, task_id, current_msgs, llm_manager, ws,
                model, api_key, base_url, api_format, provider_id,
                reasoning_effort, elapsed_s=time.monotonic() - _t0,
                output_contract=output_contract or "",
                contract_keys=tuple(contract_keys or ()),
                exhausted_by="轮数",
            )
            ext = None
            if sealed_summary:
                full_response = (
                    ((full_response or "").rstrip() + "\n" + sealed_summary).strip()
                )
                ext = _turnin_resume_extension(
                    sealed_summary, resume_count, "轮数", budget_s,
                )
            else:
                ext = await self._finalize_on_budget_exhausted(
                    conv_id, task_id, current_msgs, llm_manager, ws,
                    model, api_key, base_url, api_format, provider_id,
                    reasoning_effort, elapsed_s=time.monotonic() - _t0,
                    exhausted_by="轮数",
                )
            if ext and ext.get("status") == "completed":
                full_response = (full_response or "") + "\n" + (ext.get("result") or "")
            elif ext:
                return full_response or "", usage_data, tool_events, reasoning_total, ext, ""
            elif not (full_response or "").strip():
                _end_reason = f"工具轮数达上限（{max_iters} 轮）仍无最终文本输出"
        if _loop_broke and not cancel_event.is_set():
            full_response = await self._maybe_turnin_contract(
                conv_id, task_id, current_msgs, llm_manager, ws,
                model, api_key, base_url, api_format, provider_id,
                reasoning_effort, full_response, output_contract, _end_reason,
                contract_keys=tuple(contract_keys or ()),
                deadline_s=_turnin_deadline,
            )
        return full_response, usage_data, tool_events, reasoning_total, None, _end_reason

    async def _heartbeat_runner(self, ws, task_id: str, conv_id: str,
                                hb_state: dict, hb_finished: asyncio.Event,
                                interval_s: float, execution_timeout_s: int,
                                t0: float, parent_conv_id: str = "") -> None:
        """机械心跳推送（§验收设计 3.1）：每 interval_s 发 subtask_progress。

        纯机械事件（started_at/iteration/last_tool/last_tool_status/elapsed_s/
        execution_timeout_s/event_seq/current_tool/current_args/current_elapsed_s），
        不调用 LLM、不中断任务、不占用执行预算。current_* 为「此刻正在执行什么」
        （工具开始执行时写入、结束后清空，为空表示模型正在生成下一步）。
        生命周期由 execute 统一管理：先 set hb_finished → cancel → await 完成 →
        落盘终态 → 发唯一终态事件（终态后不会再发 subtask_progress）。
        """
        try:
            _last = t0
            while not hb_finished.is_set():
                await asyncio.sleep(max(1.0, float(interval_s)))
                if hb_finished.is_set():
                    return
                if time.monotonic() - _last < float(interval_s):
                    continue
                _last = time.monotonic()
                _seq = int(hb_state.get("seq") or 0) + 1
                hb_state["seq"] = _seq
                _cur_started = float(hb_state.get("current_started_at") or 0.0)
                await _safe_send(ws, {
                    "type": "subtask_progress",
                    "task_id": task_id,
                    "conv_id": conv_id,
                    "started_at": time.time() - (time.monotonic() - t0),
                    "iteration": int(hb_state.get("iter") or 0),
                    "last_tool": hb_state.get("last_tool") or "",
                    "last_tool_status": hb_state.get("last_tool_status") or "",
                    "current_tool": hb_state.get("current_tool") or "",
                    "current_args": hb_state.get("current_args") or "",
                    "current_elapsed_s": (
                        round(time.time() - _cur_started, 1) if _cur_started > 0 else 0.0
                    ),
                    "elapsed_s": round(time.monotonic() - t0, 1),
                    "execution_timeout_s": int(execution_timeout_s),
                    "event_seq": _seq,
                })
        except asyncio.CancelledError:
            return

    async def _finalize_on_budget_exhausted(self, conv_id: str, task_id: str, current_msgs: list,
                                            llm_manager, ws, model: str, api_key: str, base_url: str,
                                            api_format: str, provider_id: str,
                                            reasoning_effort: str, elapsed_s: float,
                                            exhausted_by: str = "时间") -> dict:
        """预算耗尽强制收尾（时间/轮数共用）：本轮不得调用任何工具，让模型自判完工状态。

        分段契约：第 1 段首行输出单行 JSON 状态头（completed / running / blocked），
        第 2 段仅在完工时经 `---RESULT---` 分隔行承载长正文——状态在前、正文在后，
        截断只丢正文尾部，不再把「已完成 + 长结论」误判成未完工。
        - completed → 完工结论（正文按任务契约格式输出，走正常完成路径）；
        - running/blocked → 延期申请（主模型决定续跑或换思路）。
        本轮不开 json_mode：response_format=json_object 强制单 JSON 对象，与自由
        正文段互斥；固定 1024 的单 JSON 契约曾把完工交接截断成非法 JSON
        （2026-09-10 会话「优化」msg 4275），子会话被判 running、主模型反复续跑。
        """
        prompt = (
            f"【预算已耗尽】你被分配的{exhausted_by}预算已用完（已用 {int(elapsed_s)} 秒），"
            "系统强制终止工具调用——本轮不得调用任何工具（工具已被禁用）。\n"
            "这是你最后的输出机会，请按以下步骤执行：\n"
            "第一步 自检完工：对照你被分配的任务目标，判断任务是否已实际完成。"
            "注意：你可能已在预算内完成了全部工作，只是还没来得及输出最终结果——"
            "若目标已达成，这就是你的交卷机会，直接输出完工结论，不要申请延期。\n"
            "第二步 按「状态头 + 正文」两段输出（不要 markdown 代码块包裹，"
            "不要任何多余文字、不要解释你在做什么）：\n"
            "第 1 段——你输出的第一行必须是单行 JSON 状态头，字段尽量短：\n"
            '已完工：{"status": "completed"}\n'
            '未完工：{"status": "running" 或 "blocked", "progress": "已完成的工作（≤150字）", '
            '"reason": "未完工的原因（≤200字）", "estimate_s": 预计还需秒数（整数）}\n'
            "第 2 段——仅已完工时才输出：先单独一整行 ---RESULT---，其下写完整完工结论正文"
            "（按任务要求的契约格式；可长、可含换行与引号，不必 JSON 转义、不必压成一行）。\n"
            "第三步 状态语义：\n"
            "- status=running：任务仍在正常推进、只是需要更多时间——由你判断是否值得延期，"
            "值得才申请延期，不值得请改报 blocked；\n"
            "- status=blocked：遇到了无法自行解决的问题、继续执行已无意义——不要申请延期，如实报告问题。\n"
            "progress/reason/estimate_s 是给主模型做下一步决策（续跑/换思路/升级处理）的依据，"
            "请具体写明：已干了什么、卡在哪里、为什么还需要这些时间，不要空话。"
        )
        text = await self._contract_round(
            conv_id, task_id, current_msgs, llm_manager, ws,
            model, api_key, base_url, api_format, provider_id,
            reasoning_effort, prompt,
            max_tokens=_contract_max_tokens((_ctx() or {}).get("config")),
            json_mode=False,
        )
        data = _parse_budget_contract(text)
        if not data or data.get("status") not in _CONTRACT_STATUS_VALUES:
            data = {
                "status": "running",
                "progress": "",
                "reason": f"{exhausted_by}预算已到，任务未完成（子会话未返回有效状态报告，按仍在推进处理）",
                "estimate_s": 120,
            }
        if data.get("status") == "completed":
            data.setdefault("result", text)
        else:
            data.setdefault("progress", "")
            data.setdefault("reason", "")
            try:
                data["estimate_s"] = max(0, int(data.get("estimate_s") or 120))
            except (TypeError, ValueError):
                data["estimate_s"] = 120
        await _safe_send(ws, {
            "type": "subtask_extension",
            "task_id": task_id,
            "conv_id": conv_id,
            "data": data,
        })
        return data

    async def _structured_turnin_on_exhausted(self, conv_id: str, task_id: str, current_msgs: list,
                                              llm_manager, ws, model: str, api_key: str,
                                              base_url: str, api_format: str, provider_id: str,
                                              reasoning_effort: str, elapsed_s: float,
                                              output_contract: str = "",
                                              contract_keys: tuple = (),
                                              exhausted_by: str = "时间",
                                              segment_ratio: float = 0.0) -> str:
        """预算/轮数/上下文水位耗尽时的结构化交卷决策（v3.95）：契约声明 status、调用方声明了必需键、
        且契约带结构化明细表（findings 或 cases）时才走总结收尾轮；其余契约返回空串，
        调用方维持既有延期申请路径（任务信封族的 resume 续跑能力不受影响）。

        判据此前只看 "findings"，debug_test 契约（status/summary/cases）在预算耗尽时
        落到分段状态头路径，产物是延期申请文本，结构上不可能满足下游 cases 契约。
        """
        oc = output_contract or ""
        keys = tuple(str(k).strip() for k in (contract_keys or ()) if str(k).strip())
        if not keys or not _contract_requires_status(oc):
            return ""
        if '"findings"' not in oc and '"cases"' not in oc:
            return ""
        return await self._summarize_on_budget_exhausted(
            conv_id, task_id, current_msgs, llm_manager, ws,
            model, api_key, base_url, api_format, provider_id,
            reasoning_effort=reasoning_effort,
            elapsed_s=elapsed_s,
            output_contract=oc,
            contract_keys=keys,
            exhausted_by=exhausted_by,
            segment_ratio=segment_ratio,
        )

    async def _summarize_on_budget_exhausted(self, conv_id: str, task_id: str, current_msgs: list,
                                             llm_manager, ws, model: str, api_key: str,
                                             base_url: str, api_format: str, provider_id: str,
                                             reasoning_effort: str, elapsed_s: float,
                                             output_contract: str = "",
                                             contract_keys: tuple = (),
                                             exhausted_by: str = "时间",
                                             segment_ratio: float = 0.0) -> str:
        """预算耗尽「总结收尾轮」：不申请延期，直接把已获得的全部信息按契约交卷回传。

        与 _finalize_on_budget_exhausted 的差别：那一轮让子会话自判完工/申请延期，
        未完工时主模型只拿到一份延期申请（findings/open_questions 全丢）。本轮强制
        结构化交卷（json_mode + 输出契约），产物是完整契约 JSON（status=completed 或
        partial），由调用方并入 result 走正常完成路径；已查明的结论、未查明的点、
        受阻原因一并回传。产出非法或缺声明必需键时返回空串，调用方回退既有延期申请路径。
        """
        need = tuple(dict.fromkeys(
            ("status",) + tuple(str(k).strip() for k in (contract_keys or ()) if str(k).strip())
        ))
        requires_findings = bool(re.search(r'"findings"\s*:', output_contract or ""))
        requires_cases = bool(re.search(r'"cases"\s*:', output_contract or ""))
        if segment_ratio > 0:
            prompt = (
                f"【分段交卷节点】本次任务的时间预算已用掉约 {int(round(segment_ratio * 100))}%"
                f"（已用 {int(elapsed_s)} 秒）。系统在此节点暂停工具调用，要求你先交一版结论。\n"
                "本轮不得调用任何工具（工具已被禁用）：不要申请延期、不要解释你在做什么，"
                "立即基于你已经获得的全部工具结果与阅读内容，按系统提示中「输出契约」的格式交卷。\n"
                f"必须包含字段：{'、'.join(need)}，缺任何一个即视为无效交卷。\n"
                "填写要求：\n"
                "- 核心问题已经查清、结论都有可核查证据 → 填 completed；还没查完 → 填 partial，"
                "把已经查明的结论全量写入 findings 等结论字段（每条挂文件路径与行号或命令输出），"
                "未查明的点逐条写入 open_questions，未完成项写入 errors；\n"
                "- 交卷后主模型会带着你的结论决定是否原地续跑，漏写已查明结论等于永久丢失，"
                "宁可写全，不要省略；\n"
                "- 不要编造、不要把计划当结论。\n"
                "输出恰好一个 JSON（不要 markdown 代码块包裹、不要多余文字）。"
            )
        else:
            prompt = (
                f"【{exhausted_by}预算已用尽】你被分配的{exhausted_by}预算已用完（已用 {int(elapsed_s)} 秒），"
                "系统强制终止工具调用——本轮不得调用任何工具（工具已被禁用）。\n"
                "这是你最后的输出机会：不要申请延期、不要解释你在做什么，立即基于你已经获得的"
                "全部工具结果与阅读内容，按系统提示中「输出契约」的格式交卷。\n"
                f"必须包含字段：{'、'.join(need)}，缺任何一个即视为无效交卷。\n"
                "填写要求：\n"
                "- 把已经查明的结论逐条写入结构化结论字段，每条必须挂真实证据（文件路径与行号、"
                "命令及其输出）；没有证据的猜测不要写成结论；\n"
                "- 尚未查完的部分如实写入「未查明/待确认」类字段并说明原因，探索受阻的原因写入 "
                "errors；不要编造、不要把计划当结论；\n"
                "- status=completed 仅当核心问题已有带证据的结论且没有遗留错误项；只查清一部分就填 "
                "partial（已查到的内容照常回传），完全没有可用信息才填 failed。\n"
                "输出恰好一个 JSON（不要 markdown 代码块包裹、不要多余文字）。"
            )
        if requires_cases:
            prompt += (
                "\n【本次契约带 cases 用例表】cases 必须与任务给定的用例表一一对应："
                "已跑过的用例如实填 passed 与验证证据（命令+退出码或关键输出）；"
                "未跑到的用例填 passed=false 并在 errors 里写明「未见该用例结果」；"
                "不得编造通过证据，也不得只报一个总体状态而省略用例表；"
                "status=completed 仅当全部用例 passed=true 且 errors 为空，否则填 partial。"
            )

        text = await self._contract_round(
            conv_id, task_id, current_msgs, llm_manager, ws,
            model, api_key, base_url, api_format, provider_id,
            reasoning_effort, prompt,
            max_tokens=_contract_max_tokens((_ctx() or {}).get("config")),
            json_mode=True,
        )
        sealed = _seal_summary_finalized(text, require_keys=need,
                                         requires_findings=requires_findings)
        if not sealed:
            logger.info(
                "subtask budget summary finalize rejected: task=%s conv=%s text_len=%d",
                task_id, conv_id, len(text or ""),
            )
        return sealed or ""

    async def _contract_round(self, conv_id: str, task_id: str, current_msgs: list,
                              llm_manager, ws, model: str, api_key: str, base_url: str,
                              api_format: str, provider_id: str,
                              reasoning_effort: str, prompt: str,
                              max_tokens: int = 8192, json_mode: bool = True) -> str:
        """无工具结构化输出单轮（收尾轮，v3.90 抽取共享）。

        预算耗尽收尾与正常完成交卷共用：禁用工具集；json_mode=True 时
        （chat_completions 端点 → response_format=json_object）强制模型输出纯
        JSON 契约，交卷轮用此档；预算收尾轮传 json_mode=False——分段契约的
        状态头与自由正文段塞不进单个 JSON 对象。LLM 异常返回空串，由调用方
        决定兜底策略。
        """
        msgs = list(current_msgs)
        _finalize_prompt = subtask_finalize_prompt_var.get() or ""
        if (
            _finalize_prompt
            and msgs
            and isinstance(msgs[0], dict)
            and msgs[0].get("role") == "system"
        ):
            msgs[0] = {"role": "system", "content": _finalize_prompt}
        msgs = msgs + [{"role": "system", "content": prompt}]
        text = ""
        try:
            if hasattr(llm_manager, "stream_chat_with_tools"):
                async for item_type, item_value in llm_manager.stream_chat_with_tools(
                    messages=msgs,
                    tools=[],
                    model=model,
                    api_key=api_key,
                    base_url=base_url,
                    api_format=api_format,
                    provider_id=provider_id,
                    reasoning_effort=reasoning_effort,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    session_id=conv_id,
                ):
                    if item_type in ("content", "text"):
                        text += item_value
            else:
                async for item_type, item_value in llm_manager.stream_chat(
                    messages=msgs[:-1],
                    user_message=prompt,
                    model=model,
                    api_key=api_key,
                    base_url=base_url,
                    api_format=api_format,
                    provider_id=provider_id,
                    session_id=conv_id,
                ):
                    if item_type in ("content", "text"):
                        text += item_value
        except Exception as e:
            logger.warning(
                "subtask contract round LLM failed: task=%s conv=%s: %s",
                task_id, conv_id, e,
            )
            text = ""
        return text

    async def _turnin_contract_round(self, conv_id: str, task_id: str, current_msgs: list,
                                     llm_manager, ws, model: str, api_key: str, base_url: str,
                                     api_format: str, provider_id: str,
                                     reasoning_effort: str,
                                     contract_keys: tuple = (),
                                     deadline_s: float = 0.0) -> str | None:
        """正常完成后的交卷收尾轮（v3.90）：任务已结束，强制模型以 json_mode
        按输出契约交卷。只接受「含 status 且含调用方声明必需键（contract_keys）」
        的契约对象：LLM 失败、输出非法 JSON、缺任一必需键、status 不在
        completed/partial/failed/blocked 之内，一律返回 None（调用方回退原始输出，
        不用无效补交降级替换原文）。成功返回该契约对象的规范化 JSON——按
        contract_keys 定位，排除交卷文本中出现在契约对象之前的其他 JSON。
        被拒时记 info 诊断日志（reason/need/actual_keys/missing/unbalanced/
        text_len，v3.92 方案 A：只留痕、不改判据），供事后按证据定因。
        v3.95：被拒后按 _TURNIN_MAX_ATTEMPTS 再问一次，第二次把拒收原因与缺失字段
        回喂；reason=truncated_json 时把 max_tokens 抬到上限内翻倍。deadline_s > 0
        时（值为宿主硬超时的 monotonic 时刻）剩余不足 _TURNIN_RETRY_MIN_REMAINING
        秒即放弃重试——硬超时到点会把整轮产出判为超时失败，重试不得把结果赌掉。"""
        need = tuple(dict.fromkeys(
            ("status",) + tuple(str(k).strip() for k in (contract_keys or ()) if str(k).strip())
        ))
        _base_max = _contract_max_tokens((_ctx() or {}).get("config"))
        prompt = (
            "【任务已结束】你在本次子任务中的工具调用已经结束，现在请交卷。\n"
            "输出恰好一个 JSON（不要任何其他文本、不要 markdown 代码块包裹），"
            "严格按系统提示中「输出契约」的格式与字段回传最终结果"
            "（契约含 status 字段时如实填写 completed/partial/failed/blocked）；"
            f"必须包含字段：{'、'.join(need)}，缺任何一个即视为无效交卷；"
            "不得把计划或尝试当作完成；证据与产物路径必须是真实存在且可核查的。"
        )
        _max_tokens = _base_max
        for _attempt in range(1, _TURNIN_MAX_ATTEMPTS + 1):
            text = await self._contract_round(
                conv_id, task_id, current_msgs, llm_manager, ws,
                model, api_key, base_url, api_format, provider_id,
                reasoning_effort, prompt,
                max_tokens=_max_tokens,
                json_mode=True,
            )
            data = _extract_json_obj(text, require_keys=need)
            _ok = (
                isinstance(data, dict)
                and isinstance(data.get("status"), str)
                and data["status"].strip() in _TURNIN_STATUS_VALUES
            )
            _deep = _turnin_deep_reject(data) if _ok else {}
            if _ok and not _deep:
                if _attempt > 1:
                    logger.info(
                        "subtask turnin contract recovered on retry: task=%s conv=%s "
                        "attempt=%d max_tokens=%d",
                        task_id, conv_id, _attempt, _max_tokens,
                    )
                return json.dumps(data, ensure_ascii=False)
            if _ok:
                _diag = {
                    "reason": _deep["reason"],
                    "keys": tuple(sorted(map(str, data))),
                    "missing": (),
                    "unbalanced": False,
                    "detail": _deep.get("detail") or "",
                    "case_gaps": tuple(_deep.get("case_gaps") or ()),
                }
            else:
                _diag = _turnin_reject_diag(text, need)
            logger.info(
                "subtask turnin contract rejected: task=%s conv=%s attempt=%d reason=%s need=%s "
                "actual_keys=%s missing=%s unbalanced=%s text_len=%d detail=%s",
                task_id, conv_id, _attempt, _diag["reason"], "/".join(need),
                "/".join(_diag["keys"]) or "-", "/".join(_diag["missing"]) or "-",
                _diag["unbalanced"], len(text or ""), _diag.get("detail") or "-",
            )
            if _attempt >= _TURNIN_MAX_ATTEMPTS:
                break
            _remain = _turnin_retry_remaining(deadline_s)
            if _remain is not None and _remain < _TURNIN_RETRY_MIN_REMAINING:
                logger.info(
                    "subtask turnin contract retry skipped: task=%s conv=%s 剩余 %.0fs "
                    "不足 %ds，不再重试（硬超时会把整轮判为失败）",
                    task_id, conv_id, _remain, int(_TURNIN_RETRY_MIN_REMAINING),
                )
                break
            prompt = _turnin_retry_prompt(_diag, need)
            if _diag["reason"] == "truncated_json":
                _max_tokens = min(_base_max * 2, _TURNIN_MAX_TOKENS_CAP)
        return None

    async def _maybe_turnin_contract(self, conv_id: str, task_id: str, current_msgs: list,
                                     llm_manager, ws, model: str, api_key: str, base_url: str,
                                     api_format: str, provider_id: str, reasoning_effort: str,
                                     full_response: str, output_contract: str,
                                     end_reason: str, contract_keys: tuple = (),
                                     deadline_s: float = 0.0) -> str:
        """正常完成后的补交契约轮统一入口（v3.90）：output_contract 为空或原始
        输出为空白 → 原样返回（不触发 LLM 补交轮）；声明契约不含 status 键
        （read_large_file / batch_run / plan_review 等）→ 原样返回——补交轮的
        提示词与判定都以 status 为轴，对这类契约族只会白烧一次带全量上下文的
        LLM 调用；status 契约但调用方未声明必需键（contract_keys 为空）→ 原样返回
        ——无判据即无从确认补交输出会被下游接受，fail-closed 保住原文；原始输出
        已满足声明契约（含全部必需键、status 合法，且无 _turnin_deep_reject 认定的
        下游必判负缺陷）→ 原样返回并留 info（v3.95：此前只判「有无 status」，原文
        缺 cases 等必需键也被放过，下游随即判 invalid_output_contract；v3.96：原文
        status=completed 但用例缺证据或 errors 非空时下游同样判负，故此类原文也触发
        补交轮）；否则调用 _turnin_contract_round，
        仅当补交输出满足声明契约（含全部必需键 + status 合法 + 无下游必判负缺陷）才替换原文，
        缺键/status 非法/LLM 失败均记录 info（task/conv/end_reason）并回退原始
        full_response——回退是设计内纯增益路径，不构成告警级别事件。
        deadline_s 透传给 _turnin_contract_round（重试前的剩余时间守卫）。"""
        if not output_contract or not (full_response or "").strip():
            return full_response
        if not _contract_requires_status(output_contract):
            return full_response
        _need = tuple(str(k).strip() for k in (contract_keys or ()) if str(k).strip())
        if not _need:
            logger.info(
                "subtask turnin contract skipped: 调用方未声明契约必需键"
                "（无判据确认补交输出被下游接受，保留原文）: task=%s conv=%s",
                task_id, conv_id,
            )
            return full_response
        _strict_keys = tuple(dict.fromkeys(("status",) + _need))
        _parsed = _extract_json_obj(full_response, require_keys=_strict_keys)
        _parsed_deep = _turnin_deep_reject(_parsed) if isinstance(_parsed, dict) else {}
        if (
            isinstance(_parsed, dict)
            and isinstance(_parsed.get("status"), str)
            and _parsed["status"].strip() in _TURNIN_STATUS_VALUES
            and not _parsed_deep
        ):
            logger.info(
                "subtask turnin contract not needed: 原文已满足声明契约（%s）: task=%s conv=%s",
                "/".join(_strict_keys), task_id, conv_id,
            )
            return full_response
        if isinstance(_parsed, dict) and _parsed_deep:
            logger.info(
                "subtask turnin contract needed: 原文含下游必判负缺陷"
                "（reason=%s detail=%s）: task=%s conv=%s",
                _parsed_deep.get("reason"), _parsed_deep.get("detail") or "-",
                task_id, conv_id,
            )
        _turnin = await self._turnin_contract_round(
            conv_id, task_id, current_msgs, llm_manager, ws,
            model, api_key, base_url, api_format, provider_id,
            reasoning_effort, contract_keys=_need, deadline_s=deadline_s,
        )
        if _turnin:
            _turnin_kept = _attach_original_result(_turnin, full_response)
            logger.info(
                "subtask turnin contract replaced original text: task=%s conv=%s "
                "orig_len=%d turnin_len=%d keys=%s original_kept=%s",
                task_id, conv_id, len(full_response or ""), len(_turnin_kept),
                "/".join(_need), _turnin_kept != _turnin,
            )
            return _turnin_kept
        logger.info(
            "subtask turnin contract round failed: task=%s conv=%s end_reason=%s "
            "（补交输出未满足声明契约 %s，回退原始输出）",
            task_id, conv_id, end_reason or "unknown", "/".join(_need),
        )
        return full_response

    async def execute(self, role: str = "subtask", goal: str = "", context: str = "",
                      known: Optional[list] = None, unknown: Optional[list] = None,
                      output_contract: str = "",
                      contract_keys: Optional[list] = None,
                      json_mode: bool = False,
                      allow_commands: Optional[list] = None,
                      authorization: Optional[dict] = None,
                      timeout_s: int = 0,
                      progress_interval_s: int = 0,
                      execution_timeout_s: int = 0,
                      command_timeout_s: int = 0,
                      original_request: Optional[dict] = None,
                      resume: Optional[dict] = None,
                      tool_whitelist: Optional[list] = None,
                      command_readonly_only: bool = False,
                      deny_commands: Optional[list] = None,
                      write_scope: Optional[list] = None, **kwargs) -> ToolResult:
        ctx = _ctx()
        ws = ctx["ws"]
        memory = ctx["memory"]
        config = ctx["config"]
        parent_conv_id = ctx["parent_conv_id"]
        project_id = ctx["project_id"]
        llm_manager = ctx["llm_manager"]

        workspace = kwargs.get("__workspace__") or ctx["workspace"] or ""
        _ws_tok = None
        if workspace:
            _ws_tok = workspace_var.set(workspace)

        if role not in _DELEGATE_ROLES:
            if _ws_tok is not None:
                workspace_var.reset(_ws_tok)
            return ToolResult(success=False, message=f"未知委派角色: {role}（支持 {'/'.join(_DELEGATE_ROLES)}）")

        task_id = uuid.uuid4().hex[:12]
        _is_resume = False
        _resume_msgs = None
        _resume_ctx = None
        if resume is not None:
            if not isinstance(resume, dict) or not resume.get("conv_id") or not resume.get("task_id"):
                if _ws_tok is not None:
                    workspace_var.reset(_ws_tok)
                return ToolResult(
                    success=False,
                    message="resume 参数非法：须为 {conv_id, task_id}（从上次延期申请返回中取）",
                )
            _rid = str(resume["task_id"]).strip()
            if not re.fullmatch(r"[0-9a-f]{12}", _rid):
                if _ws_tok is not None:
                    workspace_var.reset(_ws_tok)
                return ToolResult(success=False, message=f"resume task_id 非法: {_rid!r}（须为 12 位 hex）")
            _cid = str(resume["conv_id"]).strip()
            if not re.fullmatch(r"[0-9a-fA-F\-]{8,64}", _cid):
                if _ws_tok is not None:
                    workspace_var.reset(_ws_tok)
                return ToolResult(success=False, message=f"resume conv_id 非法: {_cid!r}")
            _resume_max = 5
            try:
                _resume_max = int(((config or {}).get("guards", {}) or {}).get("subtask_resume_max", 5))
            except (TypeError, ValueError):
                _resume_max = 5
            _state, _claim_err = await _claim_subtask_resume(
                _rid, _cid, resume_max=_resume_max,
                requested=original_request if isinstance(original_request, dict) else None,
            )
            if _state is None:
                if _ws_tok is not None:
                    workspace_var.reset(_ws_tok)
                _messages = {
                    "missing": f"续跑状态不存在: {_rid}（state.json 未落盘，可能任务已完成或已被清理）",
                    "state_corrupt": f"续跑状态损坏: {_rid}（state_corrupt——不新建子会话冒充恢复）",
                    "state_empty": f"续跑状态为空: {_rid}",
                    "task_in_progress": f"续跑状态冲突: {_rid}（task_in_progress——该任务正在执行中，禁止并发 resume）",
                    "task_not_resumable": f"续跑状态不可恢复: {_rid}（task_not_resumable）",
                    "resume_identity_mismatch": f"续跑身份不匹配: {_rid}（conv_id/tool_name 与检查点不一致）",
                    "resume_limit_reached": f"续跑次数已达上限（{_resume_max} 次，guards.subtask_resume_max 可配），请换思路",
                    "checkpoint_persist_failed": f"续跑 claim 落盘失败: {_rid}（任务未启动）",
                }
                return ToolResult(
                    success=False,
                    message=_messages.get(_claim_err, f"续跑请求被拒绝: {_rid}（{_claim_err}）"),
                )
            _msgs = _state.get("messages") or []
            _status = str(_state.get("status_before_claim") or _state.get("status") or "")
            _state_resumable = bool(_state.get("resumable", True))
            _resume_count = int(_state.get("resume_count") or 1) - 1
            task_id = _rid
            conv_id = _cid
            _is_resume = True
            _resume_msgs = _msgs + [{"role": "user", "content": _RESUME_NOTE}]
            try:
                _rev = int(_state.get("revision") or 0) + 1
            except (TypeError, ValueError):
                _rev = 1
            _orig_req = _state.get("original_request")
            _resume_ctx = {
                "resume_count": int(_state.get("resume_count") or 1),
                "original_request": _orig_req if isinstance(_orig_req, dict) else None,
                "status": _status,
                "resumable": _state_resumable,
                "resume_reason": str(_state.get("reason") or ""),
                "revision": _rev,
            }
            logger.info("subtask resume: conv=%s task=%s（第 %d 次续跑）", conv_id, task_id, int(_state.get("resume_count") or 1))
        elif original_request:
            original_request = original_request if isinstance(original_request, dict) else None
        registry = get_registry()
        known = known or []
        unknown = unknown or []
        authorization = authorization if isinstance(authorization, dict) else None
        _auth_tok = None
        if authorization:
            from backend.core.context import subtask_authorization_var
            _auth_tok = subtask_authorization_var.set(authorization)

        if _is_resume:
            conv_id = _cid
        else:
            conv = memory.create_conversation(parent_id=parent_conv_id, project_id=project_id)
            conv_id = conv["id"]
            memory.update_title(conv_id, goal[:50])
        subtask_task_id_var.set(str(task_id or ""))

        
        
        
        
        
        
        
        
        from backend.core.context import load_role_overrides

        _conv_overrides = {}
        try:
            _conv_overrides = load_role_overrides(memory, parent_conv_id) or {}
        except Exception:
            _conv_overrides = {}
        _EFFORT_DEFAULTS = {"expert": "high", "worker": "low", "subtask": "none", "inspector": ""}
        _role_cfg = ((config or {}).get("roles") or {}).get(role) or {}
        _conv_effort = str((_conv_overrides.get(role) or {}).get("reasoning_effort") or "")
        _cfg_effort = str(_role_cfg.get("reasoning_effort") or "")
        effort = _conv_effort or _cfg_effort or _EFFORT_DEFAULTS.get(role, "")
        
        
        _llm_fuse_cfg = ((config or {}).get("llm") or {})
        try:
            _OUT_FUSE_DEFAULT = int(_llm_fuse_cfg.get("max_tokens", 100000) or 100000)
            if _OUT_FUSE_DEFAULT <= 0:
                _OUT_FUSE_DEFAULT = 100000
        except (TypeError, ValueError):
            _OUT_FUSE_DEFAULT = 100000
        if role in ("expert", "main"):
            max_tokens, tools = _OUT_FUSE_DEFAULT, _all_tools_schemas(include_delegate=False, config=config)
        elif role == "worker":
            max_tokens, tools = _OUT_FUSE_DEFAULT, _all_tools_schemas(include_delegate=True, config=config)
        elif role == "inspector":
            max_tokens, tools = _OUT_FUSE_DEFAULT, _all_tools_schemas(include_delegate=True, config=config)
        else:
            max_tokens, tools = _OUT_FUSE_DEFAULT, _subtask_tools_schemas(config)
        # v3.87：json_mode（评审类任务）——契约要求回传恰好一个 JSON，无需工具。
        # DeepSeek 官方 json_object 与 function calling 互斥，必须摘掉工具集。
        if json_mode:
            tools = []
        if kwargs.get("readonly_tools"):
            from backend.tools import tool_registry

            tools = [
                schema for schema in tools
                if (
                    (tool := tool_registry.get(schema.get("function", {}).get("name", ""))) is not None
                    and "write" not in (getattr(tool, "permissions", {"read"}) or {"read"})
                    and "command" not in (getattr(tool, "permissions", {"read"}) or {"read"})
                )
            ]
        if tool_whitelist:
            _wl_names = {str(n) for n in tool_whitelist if str(n).strip()}
            tools = [s for s in tools
                     if strip_tool_prefix(s.get("function", {}).get("name") or "") in _wl_names]
        model, api_key, base_url, api_format, provider_id = _resolve_role_credentials(config, role, _conv_overrides)
        memory.set_model(conv_id, model)
        
        from backend.llm.client import reasoning_effort_supported

        if effort and not reasoning_effort_supported(
            provider_id, model, effort, api_format,
            providers=(config or {}).get("providers"),
        ):
            logger.warning(
                "§14.7 role=%s provider=%s model=%s reasoning_effort=%r 不生效"
                "（该组合不传思考参数，见 llm/client.py _build_reasoning_kwargs），"
                "请按 opencode 源码适配或改用模型原生参数",
                role, provider_id, model, effort,
            )

        
        parts = []
        
        
        
        sec = registry.get("security-core")
        if sec:
            parts.append(sec.content)
        if role_chinese_think_enabled(config, role):
            lang = registry.get("language-core")
            if lang:
                parts.append(lang.content)
        subtask_core = registry.get("subtask-core")
        if subtask_core:
            parts.append(subtask_core.content)
        persona = registry.get_persona(role)
        if persona and persona.content.strip():
            parts.append(persona.content)
        
        
        
        brief = kwargs.get("context_brief") or ""
        handoff = (
            "\n\n## 委派任务（交接包，§5.1）\n"
            f"需求说明: {goal}\n"
            f"已确认约束(known): {json.dumps(known, ensure_ascii=False)}\n"
            f"待确认点(unknown): {json.dumps(unknown, ensure_ascii=False)}\n"
            f"上下文摘要(context_brief): {brief[:20000]}"
        )
        if authorization:
            handoff += (
                "\n\n## 主模型授权决定\n"
                "以下决定来自主模型，只有在决定明确允许时才能执行对应操作：\n"
                + json.dumps(authorization, ensure_ascii=False)
            )
        parts.append(handoff)
        system_prompt = "\n\n".join(parts)
        finalize_prompt = "\n\n".join(parts) + _FINALIZE_ROUND_NOTE
        # v3.75 方案C：权限模式告知——yolo 时子会话继承主模型权限（代码层
        # request_external_access 已短路放行，此处提示子会话模型无需请求授权、
        # 也不要产生 authorization_request），避免模型「不知道有权限」而不敢用
        # 外部路径或反复空转；非 yolo 保持受限语义（外部路径需主模型预授权）。
        from backend.core.context import resolve_permission_mode

        if resolve_permission_mode(config) == "yolo":
            system_prompt += (
                "\n\n## 权限模式：yolo（完全免确认）\n"
                "主模型处于 yolo 权限模式，你继承其全部权限：可直接访问工作区外"
                "路径（读/写/删）与执行命令，无需请求授权（危险命令黑名单仍会被拒绝）。"
            )
        from backend.core.prompt_registry import ROLE_NAME_DEFAULTS
        _role_name = (((config or {}).get("roles") or {}).get(role) or {}).get("name") or ROLE_NAME_DEFAULTS.get(role, role)
        system_prompt = system_prompt.replace("{goal}", goal).replace("{context}", context or "").replace("{role}", _role_name)
        finalize_prompt = finalize_prompt.replace("{goal}", goal).replace("{context}", context or "").replace("{role}", _role_name)
        
        
        
        from backend.core.prompt_registry import substitute_role_names

        system_prompt = substitute_role_names(system_prompt, config)
        finalize_prompt = substitute_role_names(finalize_prompt, config)
        
        
        _contract_block = ""
        if output_contract and output_contract.strip():
            _contract_block = (
                "\n\n## 输出契约（优先级最高，覆盖任何其它输出格式要求）\n"
                + output_contract.strip()
            )

        from backend.core.prompt_registry import get_platform_command_guide

        _cmd_guide = get_platform_command_guide()
        if _cmd_guide:
            system_prompt += "\n\n" + _cmd_guide

        
        
        if workspace:
            from backend.core.context import temp_dir_var
            from backend.core.env_info import build_env_block

            _parent_temp = temp_dir_var.get() or ""
            _sub_temp = (os.path.join(_parent_temp, "sub-" + str(task_id))
                         if _parent_temp and task_id else "")
            system_prompt += "\n\n" + build_env_block(workspace, temp_dir=_sub_temp)
            system_prompt += (
                "\n工具指引: 列目录用 file_list/file_tree，读文件用 file_read，搜索用 grep/glob，联网用 web_fetch。"
                "command 仅放行只读命令，非只读命令会被拒绝，请优先用上述专用工具。"
            )
            system_prompt += (
                "\n输出体积管理: 工具结果超过预算会被截断（结果顶部有 Warning: truncated output "
                "标注，你看到的是被截断的视图）。不要试图内联大段原文回传：①只回传结构化摘要与"
                "关键证据；②需要主模型看细节时，给出文件路径+行号区间供其 file_read 按需补取；"
                "③yolo 权限模式下可用 command 重定向落盘（如 `cmd > out.txt`）再分段读取。"
            )
        if _contract_block:
            system_prompt += _contract_block
            finalize_prompt += _contract_block

        if _is_resume:
            await _safe_send(ws, {
                "type": "subtask_resume",
                "task_id": task_id,
                "conv_id": conv_id,
                "role": role,
                "model": model,
            })
        else:
            memory.add_message(conv_id, "system", goal, source="subtask")
            await _safe_send(ws, {
                "type": "subtask_start",
                "task_id": task_id,
                "conv_id": conv_id,
                "title": goal[:60],
                "role": role,
                "model": model,
            })

        
        if execution_timeout_s and execution_timeout_s > 0:
            _budget = execution_timeout_s
        else:
            _budget = timeout_s if timeout_s and timeout_s > 0 else int(
                ((config or {}).get("guards", {}) or {}).get("subtask_timeout_s", 300)
            )
        if _budget <= 0:
            _budget = 300
        try:
            _progress_interval = int(progress_interval_s) if progress_interval_s else 30
        except (TypeError, ValueError):
            _progress_interval = 30
        _progress_interval = max(30, min(_progress_interval, 900))
        try:
            _cmd_to_cap = int(command_timeout_s) if command_timeout_s else 1200
        except (TypeError, ValueError):
            _cmd_to_cap = 1200
        _cmd_to_cap = max(30, min(_cmd_to_cap, int(_budget)))
        _hard_timeout = _hard_timeout_s(_budget, config)
        timeout_reason = ""
        
        
        
        from backend.orchestration.delegate import delegate_depth_var, subtask_role_var
        _scope_entries = None
        if write_scope is not None:
            _scope_entries = [str(s).strip() for s in write_scope if str(s).strip()]
        if _is_resume and _resume_ctx and _resume_ctx.get("original_request"):
            _scope_entries = _merge_resume_scope(
                _scope_entries, _resume_ctx.get("original_request"))
        _scope_tok = None
        if _scope_entries is not None:
            _scope_tok = subtask_write_scope_var.set(_scope_entries)
        _wl_tok = None
        if tool_whitelist:
            _wl_tok = subtask_tool_whitelist_var.set({str(n) for n in tool_whitelist if str(n).strip()})
        _fin_tok = subtask_finalize_prompt_var.set(finalize_prompt)
        _depth_tok = delegate_depth_var.set(delegate_depth_var.get() + 1)
        _role_tok = subtask_role_var.set(role)
        _resume_count_use = (_resume_ctx or {}).get("resume_count", 0) if _is_resume else 0
        _orig_req_use = (_resume_ctx or {}).get("original_request") if _is_resume else original_request
        _resume_max_cfg = _resume_max_from_config(config)
        _state_already_terminal = False
        _state_terminal_reason = ""
        _hb_finished = asyncio.Event()
        _hb_state = {"iter": 0, "last_tool": "", "last_tool_status": "", "seq": 0,
                     "current_tool": "", "current_args": "", "current_started_at": 0.0}
        _hb_task = None
        if _progress_interval > 0 and ws is not None:
            _hb_task = asyncio.create_task(
                self._heartbeat_runner(ws, task_id, conv_id, _hb_state, _hb_finished,
                                       _progress_interval, int(_budget),
                                       time.monotonic(),
                                       parent_conv_id=str(parent_conv_id or ""))
            )
        # v3.91：终态事件一致性护栏——记录是否已向面板发出终态事件
        # （subtask_done/timeout/error）。此前部分结束路径（预算耗尽 → 延期申请等）
        # 只发 ToolResult 回主模型、不发终态事件，前端子任务面板永久「运行中」。
        _term_sent = False
        try:
            result, usage, tool_events, reasoning, extension, end_reason = await asyncio.wait_for(
                self._stream_subtask(
                    conv_id, task_id, system_prompt, goal, model, api_key, base_url,
                    api_format, provider_id, reasoning_effort=effort, max_tokens=max_tokens, tools=tools,
                    budget_s=_budget,
                    allow_commands=allow_commands,
                    command_readonly_only=command_readonly_only,
                    deny_commands=deny_commands,
                    initial_messages=_resume_msgs,
                    json_mode=json_mode,
                    output_contract=output_contract or "",
                    contract_keys=contract_keys,
                    progress_interval_s=_progress_interval,
                    resume_count=_resume_count_use,
                    original_request=_orig_req_use,
                    command_timeout_cap_s=_cmd_to_cap,
                    hb_state=_hb_state,
                    role=role,
                ),
                timeout=_hard_timeout,
            )
        except asyncio.TimeoutError:
            logger.warning(f"subtask execute timeout: conv={conv_id} task={task_id} goal={goal[:60]}")
            timeout_reason = (
                f"子会话执行超时（{int(_hard_timeout)} 秒兜底，"
                "未返回有效结果）"
            )
            result = ""
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            tool_events = []
            reasoning = ""
            extension = None
            end_reason = timeout_reason
            _cp, _cp_err = _read_subtask_state(task_id)
            if _cp is not None and _cp.get("schema_version", 1) == 2:
                _cp_msgs = _cp.get("messages") or []
                _cp_iter = _cp.get("iter") or 0
            else:
                _cp_msgs = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": goal},
                ]
                _cp_iter = 0
            if (not _cp_msgs) and _is_resume and _resume_msgs:
                _cp_msgs = list(_resume_msgs)
            _persisted_t, _pm_t = await _persist_subtask_state_async(
                task_id, conv_id, _cp_msgs, _cp_iter,
                status="interrupted", resumable=True,
                resume_count=_resume_count_use,
                original_request=_orig_req_use,
                reason=timeout_reason,
            )
            _timeout_resumable = bool(_persisted_t)
            _state_already_terminal = True
            _state_terminal_reason = timeout_reason
            await _safe_send(ws, {
                "type": "subtask_timeout",
                "task_id": task_id,
                "conv_id": conv_id,
                "error": timeout_reason,
                "resumable": _timeout_resumable,
            })
            _term_sent = True
        except Exception as e:
            # v3.73：非超时异常（LLM API 错误/网络错误/上下文超限等）——此前
            # 异常直接向上传播，subtask_start 已发但无任何结束事件，前端子任务
            # 面板永久「运行中」。改为捕获后补发 subtask_error + 走失败收尾，
            # 不向上抛（主模型拿到失败 ToolResult 而非裸异常）。
            logger.exception(f"subtask execute error: conv={conv_id} task={task_id} goal={goal[:60]}")
            timeout_reason = f"子会话执行异常：{type(e).__name__}: {str(e)[:200]}"
            result = ""
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            tool_events = []
            reasoning = ""
            extension = None
            end_reason = timeout_reason
            _persisted_e, _pm_e = await _persist_subtask_state_async(
                task_id, conv_id, [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": goal},
                ], 0,
                status="interrupted", resumable=True,
                resume_count=_resume_count_use,
                original_request=_orig_req_use,
                reason=timeout_reason,
            )
            _timeout_resumable = bool(_persisted_e)
            _state_already_terminal = True
            _state_terminal_reason = timeout_reason
            await _safe_send(ws, {
                "type": "subtask_error",
                "task_id": task_id,
                "conv_id": conv_id,
                "error": timeout_reason,
                "resumable": _timeout_resumable,
            })
            _term_sent = True
        finally:
            delegate_depth_var.reset(_depth_tok)
            subtask_role_var.reset(_role_tok)
            if _scope_tok is not None:
                subtask_write_scope_var.reset(_scope_tok)
            if _wl_tok is not None:
                subtask_tool_whitelist_var.reset(_wl_tok)
            subtask_finalize_prompt_var.reset(_fin_tok)
            _hb_finished.set()
            if _hb_task is not None:
                _hb_task.cancel()
                try:
                    await _hb_task
                except (asyncio.CancelledError, Exception):
                    pass

        # v3.73：子会话正文 XML 泄漏净化（与主会话同口径）——子会话模型输出
        # <tool_calls>/<invoke> 等未执行工具调用文本时原样落库展示（用户侧可见
        # 脏标签），落库/回传前统一截断净化，保持与主会话兜底一致。
        if result:
            from backend.orchestration.role_runner import (
                _sanitize_unexecuted_toolcall,
                _strip_thinking_blocks,
            )

            result = _strip_thinking_blocks(_sanitize_unexecuted_toolcall(result)) or ""
            if not result:
                timeout_reason = timeout_reason or "子会话输出为未执行的工具调用文本（已净化丢弃）"
                await _safe_send(ws, {
                    "type": "subtask_error",
                    "task_id": task_id,
                    "conv_id": conv_id,
                    "error": timeout_reason,
                })
                _term_sent = True

        if result:
            memory.add_message(conv_id, "assistant", result, source="subtask", reasoning_content=reasoning)
        else:
            
            
            
            try:
                memory.add_message(
                    conv_id, "system",
                    f"[子会话未产出结果] {timeout_reason or end_reason or '执行失败（无详细原因）'}",
                    source="subtask",
                )
            except Exception:
                pass

        
        
        
        
        try:
            from backend.core.context import fsm_state_var
            from backend.orchestration.budget import record_cost

            _st = fsm_state_var.get()
            if _st is not None and usage and usage.get("total_tokens"):
                record_cost(_st, role, model, usage)
        except Exception as e:
            logger.warning("subtask execute: conv=%s 子会话成本回填失败: %s", conv_id, e)

        
        
        
        # v3.91：终态事件与 ToolResult 对齐——只要子会话返回了输出即视为成功
        # （用户规则：无论中间命令/工具报错，最后输出结果就算成功），包括
        # 预算耗尽申请延期但已有输出（progress）的场景：此前该路径不发
        # subtask_done，前端面板停在「运行中」。
        if result:
            summary = result[:200]
            await _safe_send(ws, {
                "type": "subtask_done",
                "task_id": task_id,
                "conv_id": conv_id,
                "role": role,
                "result_summary": summary,
                "usage": usage,
                "tool_events": tool_events,
            })
            _term_sent = True
        else:
            summary = ""

        fail_reason = timeout_reason or end_reason or ""
        # v3.91 兜底：无输出且尚未发过任何终态事件（如预算耗尽延期申请无产出、
        # 轮数耗尽无输出）→ 补发 subtask_error，杜绝面板永久「运行中」。
        if not result and not _term_sent:
            await _safe_send(ws, {
                "type": "subtask_error",
                "task_id": task_id,
                "conv_id": conv_id,
                "error": fail_reason or "子会话未产出结果（已结束）",
            })
            _term_sent = True
        if _ws_tok is not None:
            workspace_var.reset(_ws_tok)
        if _auth_tok is not None:
            from backend.core.context import subtask_authorization_var
            subtask_authorization_var.reset(_auth_tok)

        if extension:
            _ext_status = extension.get("status") or "running"
            _ext_reason = extension.get("reason") or "任务未在预算内完成"
            _ext_est = extension.get("estimate_s") or 0
            _persist_subtask_transcript(conv_id, task_id, memory, config)
            _term_path, _term_meta = await _mark_terminal_state_async(
                task_id, conv_id, status="extension_request",
                resumable=True,
                resume_count=_resume_count_use,
                original_request=_orig_req_use,
                reason=f"extension:{_ext_status}:{_ext_reason}"[:300],
            )
            _resumable = bool(_term_path)
            _resume_errors = _term_meta.get("errors") or []
            try:
                memory.add_message(
                    conv_id, "system",
                    f"[子会话申请延期（{_ext_status}）] {_ext_reason}",
                    source="subtask",
                )
            except Exception:
                pass
            return ToolResult(
                success=False,
                data={
                    "status": "extension_request",
                    "extension_status": _ext_status,
                    "extension_reason": _ext_reason,
                    "progress": extension.get("progress") or "",
                    "estimate_s": _ext_est,
                    "result": result or "",
                    "conv_id": conv_id,
                    "task_id": task_id,
                    "ref": task_id,
                    "model": model,
                    "role": role,
                    "tool_events": tool_events,
                    "resumable": _resumable,
                    "resume_reason": f"extension:{_ext_status}",
                    "resume_count": _resume_count_use,
                    "errors": _resume_errors,
                    "original_request": _orig_req_use,
                },
                message=(
                    f"子会话申请延期（{_ext_status}）：{_ext_reason}"
                    + (f"（预计还需 {_ext_est}s）" if _ext_est else "")
                    + ("。已回传部分结论（见 data.result）" if (result and _ext_status != "running") else "")
                    + "。批准请带 resume={conv_id, task_id} 续跑（同工具再次调用）；拒绝则按原因调整思路"
                    + ("；注意：检查点落盘失败，本次结果不可续跑" if not _resumable else "")
                ),
            )
        
        
        
        
        ref = task_id
        persist_path = _persist_subtask_transcript(conv_id, task_id, memory, config)
        
        
        persist_note = "" if persist_path else "（transcript 未落盘，read_subtask_result 不可用）"
        contract_status = ""
        if result and output_contract:
            parsed_result = _pick_status_json(result) or _extract_json_obj(result)
            if isinstance(parsed_result, dict):
                candidate_status = str(parsed_result.get("status") or "").strip().lower()
                if candidate_status in {"completed", "partial", "failed", "blocked"}:
                    contract_status = candidate_status
        if result:
            terminal_status = contract_status or "completed"
            terminal_resumable = terminal_status in {"partial", "failed", "blocked"}
            _term_path, _term_meta = await _mark_terminal_state_async(
                task_id, conv_id, status=terminal_status, resumable=terminal_resumable,
                resume_count=_resume_count_use,
                original_request=_orig_req_use,
                reason="" if not terminal_resumable else f"contract:{terminal_status}",
            )
            _resumable = bool(_term_path) and terminal_resumable
            _resume_reason = (
                f"contract:{terminal_status}" if terminal_resumable else "completed 不可恢复"
            )
            if _resumable and _resume_count_use >= _resume_max_cfg:
                _resumable = False
                _resume_reason = "resume_limit_reached"
            _resume_errors = _term_meta.get("errors") or []
        else:
            if _state_already_terminal:
                _resumable = _timeout_resumable
                _resume_reason = f"interrupted:{_state_terminal_reason or '执行中断'}"
                _resume_errors = [] if _resumable else ["checkpoint_persist_failed"]
            else:
                _term_path, _term_meta = await _mark_terminal_state_async(
                    task_id, conv_id, status="failed", resumable=True,
                    resume_count=_resume_count_use,
                    original_request=_orig_req_use,
                    reason=fail_reason or "执行失败（无详细原因）",
                )
                _resumable = bool(_term_path)
                _resume_reason = f"failed:{fail_reason or '执行失败'}"
                _resume_errors = _term_meta.get("errors") or []
        
        if result:
            out_text = result
        else:
            out_text = ("[unverified] 子会话执行失败/未完成交付签核（"
                        + (fail_reason or "无详细原因")
                        + "）——不要不检查已有产出就重跑或『修复』同一份工作，"
                        + "先读 ref 对应 transcript 再决定重试/换法/放弃")
        return ToolResult(
            success=bool(result),
            data={
                "result": out_text,
                "conv_id": conv_id,
                "task_id": task_id,
                "ref": ref,
                "model": model,
                "role": role,
                "tool_events": tool_events,
                "resumable": _resumable,
                "resume_reason": _resume_reason,
                "resume_count": _resume_count_use,
                "errors": _resume_errors,
                "original_request": _orig_req_use,
            },
            message=(
                f"委派{role}{'完成' if result else '失败'}: {goal[:40]}"
                + (f"（{fail_reason}）" if fail_reason else "")
                + persist_note
                + ("；失败可带 resume={conv_id, task_id} 原地续跑" if (not result and _resumable) else "")
            ),
        )
