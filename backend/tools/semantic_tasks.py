"""backend/tools/semantic_tasks.py — 语义任务工具（v3.62，用户拍板 2026-08-13）。

12 个语义工具 = 固定角色 + 回传契约的子会话任务，替换 delegate 自由委派：
- 临时工（subtask，none 关思考）：install_package / download_file（确定性粗活）
- 牛马（worker，low 低思考）：batch_run / read_large_file / batch_fetch（执行类）
- 专家（expert，high 深思考）：plan_review（计划/设计评审）
- 主模型：debug_test（自测调试，验收归主模型——deliverable_audit 已退役）；
  vision_analyze 不走子会话，直接调 inspector 模型识图（图片来自 msg_id 指定的消息、
  path/paths 指定的路径/URL，或当轮用户消息 ctx.images）

设计动机：委派决策系统化——模型调用语义工具即触发对应角色子会话，不再依赖
模型自选 delegate(role=...)（实测委派率 ≈ 0，多角色协作名存实亡）。回传契约
经 SubtaskTool.execute 的 output_contract 参数作为独立 system 段注入（优先级
高于 persona 的输出格式），解决「回传内容合理性」：阅读类回传「索引 + 关键
发现 + 细读指引」（主模型按需 file_read 原文），执行类回传「结果 + 验证证据」，
评审类回传裁决 JSON。
"""

import asyncio
import base64
import json
import logging
import os
import re
import time
from typing import Optional

from backend.tools.base import Tool, ToolResult

logger = logging.getLogger(__name__)




SEMANTIC_TOOL_NAMES = {
    "read_large_file", "plan_review", "vision_analyze", "debug_test", "explore",
}


RETIRED_SEMANTIC_TOOL_NAMES = {
    "inspect_code", "implement_change", "run_verification", "device_validate",
    "batch_run", "batch_fetch", "deliverable_audit",
}


_CONTRACT_KEYS = {
    "batch_run": ("results",),
    "read_large_file": ("overview", "pages", "read_guide"),
    "batch_fetch": ("results",),
    "install_package": ("success",),
    "download_file": ("success",),
    "plan_review": ("verdict",),
    "deliverable_audit": ("verdict",),
    "debug_test": ("status", "summary", "cases"),
    "explore": ("status", "summary", "evidence", "errors"),
    # v3.73：任务信封必需键收缩为核心 4 键（status/summary/evidence/errors）——
    # 子会话漏写 artifacts/changed_files/next_action 等可选键不再判契约失败，
    # 由 _task_tool_result 补默认值；「中间可以失败，最后成功即成功」。
    "inspect_code": ("status", "summary", "evidence", "errors"),
    "implement_change": ("status", "summary", "evidence", "errors"),
    "run_verification": ("status", "summary", "evidence", "errors"),
    "device_validate": ("status", "summary", "evidence", "errors"),
}




def _task_envelope_aliases() -> dict:
    """任务信封（task-envelope）键别名表：子会话常用变体 → 规范键。

    宽松抢救使用：模型把 changed_files 写成 "files"、"changes"，
    evidence 写成 "proof"/"verification" 等时，_normalize_contract_data
    仍能归一化到规范键，避免整单契约失败（invalid_output_contract）。
    """
    return {
        "status": ("status", "result", "state", "conclusion"),
        "summary": ("summary", "message", "msg", "detail"),
        "artifacts": ("artifacts", "outputs", "deliverables", "products"),
        "changed_files": ("changed_files", "files", "changed", "changes", "modified", "file_changes"),
        "evidence": ("evidence", "proof", "verification", "verified", "checks"),
        "errors": ("errors", "error", "failures", "issues"),
        "next_action": ("next_action", "next", "next_step", "follow_up"),
        "authorization_request": ("authorization_request", "auth_request", "needs_approval"),
    }


_CONTRACT_ALIASES = {
    "batch_run": {"results": ("results", "result", "tasks", "items")},
    "read_large_file": {
        "overview": ("overview", "summary", "总览"),
        "findings": ("findings", "facts", "notes", "points"),
        "read_guide": ("read_guide", "guide", "suggest", "hint"),
    },
    "batch_fetch": {"results": ("results", "result", "items")},
    "install_package": {
        "success": ("success", "ok", "status"),
        "installed": ("installed", "package", "name", "version"),
        "verify": ("verify", "verification", "checked"),
        "message": ("message", "msg", "summary", "detail"),
    },
    "download_file": {
        "success": ("success", "ok", "status"),
        "path": ("path", "file", "dest", "saved"),
        "size": ("size", "bytes", "length"),
        "verify": ("verify", "verification", "checked"),
        "message": ("message", "msg", "summary", "detail"),
    },
    "plan_review": {
        "verdict": ("verdict", "conclusion", "result", "pass"),
        "issues": ("issues", "problems", "findings"),
        "suggestions": ("suggestions", "suggests", "advice", "tips"),
    },
    "deliverable_audit": {
        "verdict": ("verdict", "conclusion", "result", "pass"),
        "issues": ("issues", "problems"),
        "suggestions": ("suggestions", "suggests", "advice"),
    },
    "debug_test": {
        **_task_envelope_aliases(),
        "cases": ("cases", "test_cases", "results", "items"),
    },
    "explore": {
        **_task_envelope_aliases(),
        "findings": ("findings", "discoveries", "conclusions", "results"),
        "open_questions": ("open_questions", "questions", "unknowns", "unresolved"),
        "explored_scope": ("explored_scope", "coverage", "explored"),
    },
    # v3.73：任务信封别名（宽松抢救：模型换键名/缩写时仍可归一化命中）
    "inspect_code": _task_envelope_aliases(),
    "implement_change": _task_envelope_aliases(),
    "run_verification": _task_envelope_aliases(),
    "device_validate": _task_envelope_aliases(),
}


_PREFERRED_KEYS = {
    "explore": ("findings",),
}


_BOOL_TRUE = {"true", "yes", "1", "ok", "成功", "通过", "pass"}
_BOOL_FALSE = {"false", "no", "0", "失败", "不通过", "fail", "error"}


def _normalize_value(key: str, value):
    """值类型归一化（仅 data 抢救用）：success 类 → bool；size 类 → 数字（剥离单位）。"""
    if key == "success":
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _BOOL_TRUE:
                return True
            if low in _BOOL_FALSE:
                return False
            return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return bool(value)
        return value
    if key == "size":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            m = re.match(r"([\d.]+)\s*(b|kb|mb|gb)?", value.strip().lower())
            if m:
                num = float(m.group(1))
                unit = (m.group(2) or "")[:2]
                mult = {"kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3}.get(unit, 1)
                return int(num * mult)
    return value


def _normalize_contract_data(tool_name: str, data: dict) -> dict:
    """键别名归一化 + 值归一化（把拼写变体映射到规范键）。"""
    aliases = _CONTRACT_ALIASES.get(tool_name) or {}
    out = dict(data)
    for canon, variants in aliases.items():
        for v in variants:
            if v in data:
                out[canon] = _normalize_value(canon, data[v])
                break
    return out


def _contract_or(name: str, fallback: str) -> str:
    """回传契约从提示词文件加载（guides/contract-<name>.md，重启生效）；
    文件缺失/解析失败回退内置常量。"""
    try:
        from backend.core.prompt_registry import get_guide_content

        content = get_guide_content(f"contract-{name}")
        if content:
            return content
    except Exception:
        pass
    return fallback


def _fence_bodies(text: str) -> list:
    """取出 markdown 代码块内容（``` / ```json 包裹）。"""
    return [m.group(1) for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text or "")]


def _fold_literal_escapes(text: str) -> str:
    """整体字面转义还原：模型把 JSON 输出成含 \\n 字面量的单行文本时，还原出真实换行/引号。"""
    return (text.replace("\\n", "\n").replace("\\r", "\r")
            .replace("\\t", "\t").replace('\\"', '"'))


def _repair_string_quotes(text: str) -> str:
    """转义字符串字面量内部的裸双引号与裸控制符。

    判定启发：双引号后（跳过空白）紧跟 , : } ] 或文本结尾 → 视为字符串结束引号；
    否则视为正文里夹带的字面引号（模型常在中文摘要里写 "专有名词"），转义为 \\"。
    """
    out = []
    i = 0
    n = len(text or "")
    in_str = False
    while i < n:
        ch = text[i]
        if not in_str:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            out.append(text[i:i + 2] if i + 1 < n else "\\\\")
            i += 2
            continue
        if ch == '"':
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j >= n or text[j] in ",:}]":
                in_str = False
                out.append('"')
            else:
                out.append('\\"')
            i += 1
            continue
        if ch in "\n\r\t":
            out.append({"\n": "\\n", "\r": "\\r", "\t": "\\t"}[ch])
            i += 1
            continue
        out.append(ch)
        i += 1
    if in_str:
        out.append('"')
    return "".join(out)


def _repair_braces(text: str) -> str:
    """清理尾随逗号、丢弃多余闭合符、按栈补全缺失的闭合符（截断兜底）。"""
    text = re.sub(r",\s*([}\]])", r"\1", text or "")
    out = []
    stack = []
    in_str = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            if ch == "\\":
                out.append(text[i:i + 2])
                i += 2
                continue
            if ch == '"':
                in_str = False
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch in "{[":
            stack.append(ch)
            out.append(ch)
        elif ch in "}]":
            if stack and ((stack[-1] == "{" and ch == "}") or (stack[-1] == "[" and ch == "]")):
                stack.pop()
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    if in_str:
        out.append('"')
    while stack:
        out.append("}" if stack.pop() == "{" else "]")
    return "".join(out)


def _json_candidates(text: str) -> list:
    """语法破损候选：代码块内容 / 首个 { 起的尾部 / 补左花括号的整段 / 原文。"""
    raw = text or ""
    cands = [body.strip() for body in _fence_bodies(raw)]
    idx = raw.find("{")
    if idx >= 0:
        cands.append(raw[idx:].strip())
    if idx != 0:
        cands.append("{" + raw.strip())
    cands.append(raw.strip())
    seen = set()
    uniq = []
    for cand in cands:
        if cand and cand not in seen:
            seen.add(cand)
            uniq.append(cand)
    return uniq


def _json_variants(cand: str) -> list:
    """单候选的多级修复变体：原文 → 字面转义还原 → 引号修复 → 括号补全。"""
    folded = _fold_literal_escapes(cand)
    variants = [cand, folded]
    for base in (cand, folded):
        quoted = _repair_string_quotes(base)
        variants.append(quoted)
        variants.append(_repair_braces(quoted))
    seen = set()
    uniq = []
    for v in variants:
        if v and v not in seen:
            seen.add(v)
            uniq.append(v)
    return uniq


def _loose_json_obj(text: str, require_keys: tuple = ()) -> dict | None:
    """宽松解析：语法破损的契约 JSON 逐级修复后解析（严格路径失败后的兜底）。"""
    for cand in _json_candidates(text):
        for variant in _json_variants(cand):
            try:
                data = json.loads(variant)
            except Exception:
                continue
            if isinstance(data, dict) and (not require_keys or all(k in data for k in require_keys)):
                return data
    return None


def _salvage_json_by_keys(text: str, keys: tuple) -> dict | None:
    """键级抢救（最后一道兜底）：不要求整体是合法 JSON，按必需键逐个 raw_decode 取值。"""
    for cand in _json_candidates(text):
        repaired = _repair_string_quotes(cand)
        decoder = json.JSONDecoder()
        found = {}
        for key in keys:
            m = re.search(r'"%s"\s*:\s*' % re.escape(key), repaired)
            if not m:
                continue
            start = m.end()
            if start >= len(repaired):
                continue
            try:
                value, _ = decoder.raw_decode(repaired, start)
            except Exception:
                continue
            found[key] = value
        if found and all(k in found for k in keys):
            return found
    return None


def _extract_first_json_obj(text: str, require_keys: tuple = ()) -> dict | None:
    """从文本中提取第一个可解析的 JSON 对象（括号配对容错——子会话常输出
    「正文 + 尾部 JSON」形态，直接整段 json.loads 会失败）。

    require_keys 非空时跳过缺少任一键的对象继续扫描：正文里的示例 JSON 或
    findings 内层对象常先于契约对象出现，取第一个对象会误判契约失败。
    """
    if not text:
        return None
    candidates = []
    for body in _fence_bodies(text):
        candidates.append(body.strip())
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
    candidates.append(text)
    for cand in candidates:
        try:
            data = json.loads(cand.strip())
        except Exception:
            continue
        if isinstance(data, dict) and (not require_keys or all(k in data for k in require_keys)):
            return data
    return None


def _extract_contract(tool_name: str, message: str, task_id: str = "") -> dict | None:
    """v3.62：回传容错提取（五级兜底）——从子会话回传文本中提取契约 JSON：

    1. 括号配对定位可解析 JSON（正文+尾部/头部/代码块形态），按必需键筛选；
    2. 严格口径：原始必需键全部命中 → 归一化后返回（埋点 ok=True）；
    3. 宽松抢救：原始键未命中但**键别名归一化后**必需键齐了 → 归一化返回
       （值类型同步归一化：success "true"→bool、size "1.7MB"→数字）；
    4. v3.94 语法抢救：JSON 语法破损（字符串内未转义双引号/裸控制符、整体字面
       \\n 转义、尾随逗号、缺闭合括号或外层花括号）→ 逐级修复后重解析；再退一步
       按必需键逐个抢救字段值 → 归一化返回（埋点 ok=False + repaired=True，
       不掩盖「模型未遵守 JSON 契约」的真相）；
    5. 抢救不了 → None（主模型读原文 message，信息不丢）。

    task_id 显式传入优先；未传时取 subtask_task_id_var（SubtaskTool.execute 每次
    子任务开始时写入），使埋点能与子任务 transcript / state 文件对号入座。
    """
    keys = _CONTRACT_KEYS.get(tool_name)
    if not task_id:
        try:
            from backend.core.context import subtask_task_id_var

            task_id = str(subtask_task_id_var.get() or "")
        except Exception:
            task_id = ""
    data = None
    _pref = tuple(_PREFERRED_KEYS.get(tool_name) or ())
    if keys and _pref:
        data = _extract_first_json_obj(message, require_keys=tuple(keys) + _pref)
    if data is None and keys:
        data = _extract_first_json_obj(message, require_keys=tuple(keys))
    if data is None:
        data = _extract_first_json_obj(message)
    ok = False
    out = None
    if data is not None:
        if keys and all(k in data for k in keys):
            ok = True
            out = _normalize_contract_data(tool_name, data)
        else:
            _norm = _normalize_contract_data(tool_name, data)
            if keys and all(k in _norm for k in keys):
                out = _norm
    repaired = False
    if out is None and keys:
        loose = _loose_json_obj(message, tuple(keys))
        if loose is None:
            loose = _loose_json_obj(message)
        if loose is None:
            loose = _salvage_json_by_keys(message, tuple(keys))
        if loose is not None:
            _norm = _normalize_contract_data(tool_name, loose)
            if all(k in _norm for k in keys):
                out = _norm
                repaired = True
    _reason = (
        "ok" if ok
        else "alias_repaired" if repaired
        else "no_json" if data is None
        else "missing_keys"
    )
    try:
        from backend.trace import trace_event

        trace_event(
            "semantic_contract", task_id=task_id or None, tool=tool_name, ok=ok,
            repaired=repaired, reason=_reason,
            want_keys=list(keys or ()),
            got_keys=sorted(str(k) for k in data) if isinstance(data, dict) else [],
            raw_len=len(message or ""),
        )
    except Exception:
        pass
    return out


def _clip_head_tail(text: str, head: int = 6000, tail: int = 2000) -> str:
    """原文兜底截断：超限时头尾各留一段。

    原实现取 text[:8000] 只留头部，长调研报告（>8000 字符）的尾部——findings
    后半与 next_action——会被整体丢弃，主模型失去可读原文。改为头 6000 + 中略
    标记 + 尾 2000，总上限与旧口径一致（8000）。
    """
    s = text or ""
    if len(s) <= head + tail:
        return s
    return f"{s[:head]}\n...[中略 {len(s) - head - tail} 字符]...\n{s[-tail:]}"


def _extract_contract_safe(tool_name: str, raw: str, task_id: str = "") -> dict | None:
    """契约提取（信息不丢版）：解析成功返回契约；失败且原文非空时返回
    status=partial 信封（contract_invalid=True）+ raw_result 原文兜底——子会话
    可能已完成工作只是没按契约交卷，标 partial 而非 failed，避免主模型把
    「格式不合规」误判成「任务失败」而重跑整批。raw 为空时返回 None。"""
    env = _extract_contract(tool_name, raw or "", task_id=task_id)
    if env is not None:
        return env
    text = (raw or "").strip()
    if not text:
        return None
    return {
        "status": "partial",
        "summary": text[:200],
        "evidence": [],
        "errors": ["invalid_output_contract"],
        "contract_invalid": True,
        "raw_result": _clip_head_tail(text),
    }


_CONTRACT_BATCH_RUN = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"results": [{"task": "任务原文", "success": true/false, '
    '"message": "结果摘要（≤80字）", "evidence": "验证方式（如退出码/文件存在性检查）"}]}'
)

_CONTRACT_READ_LARGE_FILE = (
    "产出「索引 + 分页导航」——你的任务是建索引和分页，不是压缩全文。\n"
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"overview": "一句话总览（行数/语言/结构）", '
    '"pages": [{"page": 1, "start_line": 1, "end_line": 400, "summary": "该页内容一句话摘要"}], '
    '"read_guide": "建议主模型细读的区间与理由"}\n'
    "约束：pages 必须首尾相接、无重叠地覆盖全文（每页约 300-500 行，最多 50 页）；"
    "summary 每页一句话（≤60 字），只写该页有什么；read_guide 必须给具体行区间。"
)


_CONTRACT_BATCH_FETCH = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"results": [{"url": "原 URL", "success": true/false, '
    '"summary": "内容要点（≤100字）"}]}'
)

_CONTRACT_INSTALL_PACKAGE = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"success": true/false, "installed": "包名/版本", '
    '"verify": "验证命令与关键输出（如 import 检查/版本号）", "message": "过程摘要（≤80字）"}\n'
    "约束：安装命令必须后台执行（start /b 或写脚本），避免阻塞超时；"
    "安装失败要给出失败原因和可尝试的替代方案。"
)

_CONTRACT_DOWNLOAD_FILE = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"success": true/false, "path": "实际保存路径", "size": 字节数, '
    '"verify": "存在性/大小核对结果", "message": "过程摘要（≤80字）"}\n'
    "约束：下载命令必须后台执行避免阻塞超时；下载失败要给出失败原因和可尝试的镜像/替代源。"
)

_CONTRACT_PLAN_REVIEW = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"verdict": "pass|fail", '
    '"issues": [{"issue": "问题描述", "evidence": "核查依据（引用计划中的具体步骤/事实）"}], '
    '"suggestions": ["改进建议"]}\n'
    "约束：否定结论必须说明核查过什么——否定性结论的可信度等于所做核查的可信度；"
    "不关注表述风格，只关注需求是否被满足、步骤是否可独立验证、风险是否被识别。"
)

_CONTRACT_DELIVERABLE_AUDIT = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"verdict": "pass|fail", '
    '"issues": [{"issue": "问题描述", "evidence": "核查依据（文件/命令输出）"}], '
    '"suggestions": ["修复建议"]}\n'
    "约束：每个交付物必须实际核查（读内容/运行验证），逐项给结论；"
    "否定结论必须附证据；不关注代码风格，只关注需求是否被满足。"
)

_CONTRACT_DEBUG_TEST = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"status": "completed|partial|failed|blocked", "summary": "总体结论（≤150字）", '
    '"cases": [{"id": "用例标识（与任务给定用例表一一对应）", '
    '"description": "功能描述原文", "passed": true/false, '
    '"evidence": "验证命令与退出码/关键输出（passed=true 时必填）"}], '
    '"changed_files": [{"path": "修改过的文件路径", "change": "created|modified|deleted"}], '
    '"evidence": [{"kind": "command|file", "detail": "关键验证事实", '
    '"source": "命令/退出码/文件行号"}], '
    '"errors": ["未解决项（没有则为空数组）"]}\n'
    "约束：cases 必须与任务给定的用例表一一对应（不遗漏、不多加）；"
    "cases[].id 必须使用任务给定的编号原值（如 1、2、3 或 L1/S1），不得添加「用例」「测试用例」等前后缀；"
    "passed=true 必须附证据（命令+退出码或关键输出）；"
    "status=completed 仅当全部用例 passed=true 且 errors 为空；"
    "调试失败必须如实报 failed/partial 并写明卡点，不得谎报通过；"
    "不得返回密钥、token、密码或完整敏感日志。"
)

_CONTRACT_EXPLORE = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"status": "completed|partial|failed|blocked", "summary": "探索结论摘要（≤150字）", '
    '"findings": [{"claim": "一条结论", "confidence": "high|medium|low", '
    '"evidence": [{"path": "文件路径", "lines": "行号或行区间（如 12 或 12-48）", '
    '"detail": "关键代码/事实摘录（≤100字）"}]}], '
    '"explored_scope": ["实际探索过的目录/文件"], '
    '"open_questions": ["未能查明的点及原因"], '
    '"evidence": [{"kind": "file|command", "detail": "支撑 summary 的关键事实", '
    '"source": "文件行号或命令"}], '
    '"errors": ["探索受阻项（没有则为空数组）"]}\n'
    "约束：每条 finding 必须挂至少 1 条带文件路径与行号的 evidence，禁止无证据结论；"
    "confidence 按证据直接性定级（直接证据=high、间接推断=medium、存疑=low）；"
    "status=completed 要求 findings 非空且核心问题已有结论；查不完的部分如实写入 "
    "open_questions 并把 status 设为 partial；不得修改文件；不得返回密钥、token、密码或完整敏感日志。"
)

_CONTRACT_TASK_ENVELOPE = (
    "输出恰好一个 JSON（不要任何其他文本）：\n"
    '{"status": "completed|partial|failed|blocked", "summary": "结果摘要", '
    '"artifacts": [{"path": "产物路径", "kind": "file|report|screenshot|log"}], '
    '"changed_files": [{"path": "文件路径", "change": "created|modified|deleted", '
    '"verified": true}], "evidence": [{"kind": "file|command|test|device", '
    '"detail": "可核查事实", "source": "文件行号、命令退出码或报告路径"}], '
    '"errors": ["错误或未完成项"], "next_action": "建议的下一动作，没有则为空字符串", '
    '"authorization_request": {"tool": "工具名", "path": "目标", "message": "需要用户决定的事项"} 或 null}\n'
    "约束：不得把计划或尝试当作完成；status=completed 时 errors 必须为空，且至少有一条 evidence；"
    "涉及写入时 changed_files 必须逐项列出并在写后重读核查；不得返回密钥、token、密码或完整敏感日志。"
)


_EXPLORE_CONFIDENCE = {"high", "medium", "low"}


def _normalize_findings(findings) -> list:
    """findings 结构归一化：claim/confidence/evidence 三键固定；confidence
    非法值（大小写变体除外）落 medium；非 dict 项丢弃。"""
    if not isinstance(findings, list):
        return []
    out = []
    for f in findings:
        if not isinstance(f, dict):
            continue
        conf = str(f.get("confidence") or "").strip().lower()
        out.append({
            "claim": str(f.get("claim") or "").strip(),
            "confidence": conf if conf in _EXPLORE_CONFIDENCE else "medium",
            "evidence": [e for e in (f.get("evidence") or []) if isinstance(e, dict)],
        })
    return out


def _task_tool_result(tool_name: str, role: str, result: ToolResult) -> ToolResult:
    if isinstance(result.data, dict) and result.data.get("status") == "extension_request":
        return ToolResult(success=False, message=result.message, data=result.data)
    raw = (result.data or {}).get("result") if isinstance(result.data, dict) else ""
    envelope = _extract_contract_safe(tool_name, raw)
    metadata = {}
    if isinstance(result.data, dict):
        metadata = {
            key: result.data.get(key)
            for key in ("task_id", "ref", "conv_id", "model", "role",
                        "resumable", "resume_reason", "resume_count")
            if result.data.get(key) is not None
        }
    if envelope is None:
        detail = (result.message or "").strip()
        return ToolResult(
            success=False,
            message=(
                f"{tool_name} 子任务无任何回传内容（子会话未产出结论）"
                + (f"：{detail[:200]}" if detail else "")
            ),
            data={
                "status": "failed",
                "errors": ["invalid_output_contract"],
                "subtask_message": detail,
                "execution": metadata,
            },
        )
    # v3.73：可选键缺省补默认（子会话漏写不再判失败；必需键已在 _CONTRACT_KEYS 收缩）
    envelope.setdefault("artifacts", [])
    envelope.setdefault("changed_files", [])
    envelope.setdefault("next_action", "")
    envelope.setdefault("authorization_request", None)
    if tool_name == "explore":
        envelope["findings"] = _normalize_findings(envelope.get("findings"))
    status = envelope.get("status")
    evidence = envelope.get("evidence")
    errors = envelope.get("errors")
    changed_files = envelope.get("changed_files")
    artifacts = envelope.get("artifacts")
    if (
        status not in {"completed", "partial", "failed", "blocked"}
        or not isinstance(evidence, list)
        or not isinstance(errors, list)
        or not isinstance(changed_files, list)
        or not isinstance(artifacts, list)
        or (status == "completed" and (not evidence or errors))
        or (tool_name == "implement_change" and status == "completed" and not changed_files)
        or (tool_name == "explore" and status == "completed" and not envelope.get("findings"))
    ):
        return ToolResult(
            success=False,
            message=f"{tool_name} 子任务信封未满足完成条件",
            data={**envelope, "status": "failed", "errors": ["invalid_completion_evidence"], "execution": metadata},
        )
    envelope["execution"] = {**metadata, "role": metadata.get("role") or role}
    completed = result.success and status == "completed"
    if status == "blocked" and envelope.get("authorization_request"):
        return ToolResult(
            success=False,
            message="子会话需要主模型取得用户授权后继续",
            data={**envelope, "execution": {**metadata, "role": metadata.get("role") or role}},
        )
    message = envelope.get("summary") or result.message
    if envelope.get("contract_invalid"):
        message = (
            "子会话已产出内容但未按契约交卷（invalid_output_contract），"
            f"原文见 data.raw_result（{len(str(envelope.get('raw_result') or ''))} 字符）"
        )
    if status != "completed" and metadata.get("resumable"):
        detail = (
            f"已回传 {len(envelope.get('findings') or [])} 条结论"
            if tool_name == "explore" else f"已回传 {len(artifacts)} 个产物"
        )
        message = (
            f"部分完成（{status}）：{detail}、{len(errors)} 项未完成；"
            f"可带 resume={{conv_id, task_id}} 原地续跑。{message}"
        )
    return ToolResult(success=completed, message=message, data=envelope)


def _authorization_parameter() -> dict:
    return {
        "type": "object",
        "description": "主模型取得用户决定后的授权上下文；没有授权时不要填写",
        "properties": {
            "approved": {"type": "boolean"},
            "tool": {"type": "string"},
            "path": {"type": "string"},
            "decision": {"type": "string"},
        },
    }


def _method_parameter() -> dict:
    """怎么做参数（v3.85 粒度改造）：主模型自行设计的具体操作步骤。

    语义工具参数化的对象从「做什么」（goal）改为「怎么做」（method）——
    主模型调用时把方法（读哪些文件/搜什么/按什么标准产出）参数化传下去，
    子会话变成执行器而不是决策器：严格执行给定步骤，不自行扩大范围或
    自创方法。method 必填，逼主模型先想方法再调用。
    """
    return {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "具体操作步骤（怎么做）——主模型自行设计的可执行步骤序列，如 "
            "[\"读 backend/llm/client.py 1-200 行\", \"grep max_tokens 相关配置\", "
            "\"汇总 3 条结论并附行号\"]。子会话严格执行这些步骤，不跳过、"
            "不自行扩大范围、不自创方法。调用前请先设计好方法再填本参数。"
        ),
    }


def _method_block(method: list) -> str:
    """把 method 步骤列表拼成子会话 task 中的严格执行块。"""
    lines = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(method))
    return (
        "严格执行以下操作步骤（method），逐条完成，不跳过、不自行扩大范围、"
        f"不自创方法：\n{lines}\n"
        "每步完成后核对是否达到该步目的；遇到阻碍（编码/路径/环境等）先尝试在当前"
        "步骤内解决，解决不了在最终报告中如实说明原因。"
    )


def _timeout_parameter() -> dict:
    """超时参数（v3.86）：主模型设置本次执行的超时秒数，到期未完成由子会话申请延期。"""
    return {
        "type": "integer",
        "description": (
            "本次执行的超时秒数（默认 300，取自 guards.subtask_timeout_s）。到期未完成时"
            "子会话会返回延期申请（status=extension_request + 原因 + 预计还需时间），"
            "主模型可带 resume 续跑（批准延期）或按原因调整思路（拒绝）"
        ),
    }


def _resume_parameter() -> dict:
    """续跑参数（v3.86）：批准延期时从上次进度继续执行。"""
    return {
        "type": "object",
        "description": (
            "续跑参数：从上次延期申请返回中取 {conv_id, task_id} 填入，子会话从上次"
            "进度继续执行（同工具再次调用；goal/scope 等其余参数可不重填，沿用原任务）"
        ),
        "properties": {
            "conv_id": {"type": "string", "description": "子会话 id（延期申请返回的 conv_id）"},
            "task_id": {"type": "string", "description": "任务 id（延期申请返回的 task_id）"},
        },
        "required": ["conv_id", "task_id"],
    }


def _maybe_extension(result: ToolResult) -> ToolResult | None:
    """子会话申请延期时原样透传（非 task-envelope 工具用），避免被误判为契约失败。"""
    if isinstance(result.data, dict) and result.data.get("status") == "extension_request":
        return ToolResult(success=False, message=result.message, data=result.data)
    return None


class InspectCodeTool(Tool):
    name = "inspect_code"
    description = (
        "代码库语义调研（{role:worker}执行）：调用前先自行设计操作步骤（怎么做）放入 method，"
        "子会话严格按 method 搜索和阅读源码，返回关键事实、文件行号、风险和建议细读位置；"
        "不修改文件。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "要查明的具体问题和期望证据"},
            "scope": {"type": "array", "items": {"type": "string"}, "description": "限定目录或文件（可选）"},
            "method": _method_parameter(),
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["goal", "method"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        goal = str(kwargs.get("goal") or "").strip()
        if not goal:
            return ToolResult(success=False, message="goal 不能为空")
        method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
        if not method:
            return ToolResult(
                success=False,
                message="method 不能为空——调用前请先自行设计操作步骤（怎么做），将具体方法放入 method 参数",
            )
        scope = [str(item) for item in (kwargs.get("scope") or []) if str(item).strip()]
        task = f"调研并回答：{goal}"
        if scope:
            task += "\n范围限制：\n" + "\n".join(f"- {item}" for item in scope)
        task += "\n" + _method_block(method)
        task += "\n只做读取和分析，不修改文件，不运行会产生副作用的命令。"
        result = await SubtaskTool().execute(
            role="worker", goal=task,
            output_contract=_contract_or("task-envelope", _CONTRACT_TASK_ENVELOPE),
            contract_keys=_CONTRACT_KEYS[self.name],
            readonly_tools=True,
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        return _task_tool_result(self.name, "worker", result)


class ImplementChangeTool(Tool):
    name = "implement_change"
    description = (
        "代码改动实施（{role:worker}执行）：调用前先自行设计操作步骤（怎么做）放入 method，"
        "子会话严格按 method 在给定范围和验收标准内阅读、编辑并复读核查文件，"
        "返回变更清单和证据。架构决策与危险操作仍由主模型或用户确认。"
    )
    permissions = {"write"}
    idempotent = False
    parameters = {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "要实现的行为或修复目标"},
            "scope": {"type": "array", "items": {"type": "string"}, "description": "允许修改的目录或文件"},
            "acceptance": {"type": "array", "items": {"type": "string"}, "description": "逐项可验证的验收标准"},
            "constraints": {"type": "array", "items": {"type": "string"}, "description": "不得违反的约束（可选）"},
            "method": _method_parameter(),
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["goal", "scope", "acceptance", "method"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        goal = str(kwargs.get("goal") or "").strip()
        scope = [str(item) for item in (kwargs.get("scope") or []) if str(item).strip()]
        acceptance = [str(item) for item in (kwargs.get("acceptance") or []) if str(item).strip()]
        constraints = [str(item) for item in (kwargs.get("constraints") or []) if str(item).strip()]
        method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
        if not goal or not scope or not acceptance:
            return ToolResult(success=False, message="goal、scope、acceptance 均不能为空")
        if not method:
            return ToolResult(
                success=False,
                message="method 不能为空——调用前请先自行设计操作步骤（怎么做），将具体方法放入 method 参数",
            )
        task = (
            f"实施代码改动：{goal}\n允许修改范围：\n"
            + "\n".join(f"- {item}" for item in scope)
            + "\n验收标准：\n" + "\n".join(f"- {item}" for item in acceptance)
        )
        if constraints:
            task += "\n约束：\n" + "\n".join(f"- {item}" for item in constraints)
        task += "\n" + _method_block(method)
        task += "\n先读周边代码再编辑；只改必要文件；写后必须重读核查。不要提交或推送 Git。"
        result = await SubtaskTool().execute(
            role="worker", goal=task,
            output_contract=_contract_or("task-envelope", _CONTRACT_TASK_ENVELOPE),
            contract_keys=_CONTRACT_KEYS[self.name],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        return _task_tool_result(self.name, "worker", result)


class RunVerificationTool(Tool):
    name = "run_verification"
    description = (
        "项目验证（{role:worker}执行）：调用前先自行设计操作步骤（怎么做）放入 method，"
        "子会话严格按 method 运行测试、构建、lint 或类型检查，解析真实结果，"
        "返回执行数量、退出码和报告路径；零测试执行不得判定通过。"
    )
    permissions = {"command"}
    idempotent = False
    parameters = {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "验证目标"},
            "targets": {"type": "array", "items": {"type": "string"}, "description": "受影响测试、模块或任务"},
            "acceptance": {"type": "array", "items": {"type": "string"}, "description": "通过条件"},
            "method": _method_parameter(),
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["goal", "acceptance", "method"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        goal = str(kwargs.get("goal") or "").strip()
        targets = [str(item) for item in (kwargs.get("targets") or []) if str(item).strip()]
        acceptance = [str(item) for item in (kwargs.get("acceptance") or []) if str(item).strip()]
        method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
        if not goal or not acceptance:
            return ToolResult(success=False, message="goal 和 acceptance 不能为空")
        if not method:
            return ToolResult(
                success=False,
                message="method 不能为空——调用前请先自行设计操作步骤（怎么做），将具体方法放入 method 参数",
            )
        task = f"执行项目验证：{goal}\n通过条件：\n" + "\n".join(f"- {item}" for item in acceptance)
        if targets:
            task += "\n验证目标：\n" + "\n".join(f"- {item}" for item in targets)
        task += "\n" + _method_block(method)
        task += "\n先读取仓库测试约定；报告真实退出码、执行用例数和报告路径；零测试执行视为失败。"
        result = await SubtaskTool().execute(
            role="worker", goal=task,
            output_contract=_contract_or("task-envelope", _CONTRACT_TASK_ENVELOPE),
            contract_keys=_CONTRACT_KEYS[self.name],
            allow_commands=[
                "python -m pytest", "pytest", "python scripts/", "py -m pytest",
                "npm test", "npm run test", "npm run lint", "npm run build",
                "gradlew", "gradlew.bat", ".\\gradlew.bat", "./gradlew",
            ],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        return _task_tool_result(self.name, "worker", result)


class DeviceValidateTool(Tool):
    name = "device_validate"
    description = (
        "设备语义验证（{role:worker}执行）：调用前先自行设计操作步骤（怎么做）放入 method，"
        "子会话严格按 method 用 ADB 检查设备状态并按场景采集精简 UI/截图证据；"
        "遇到未授权或锁屏时返回 blocked，不伪造验证结论。"
    )
    permissions = {"command"}
    idempotent = False
    parameters = {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "要在设备上验证的用户场景"},
            "package": {"type": "string", "description": "应用包名（可选）"},
            "acceptance": {"type": "array", "items": {"type": "string"}, "description": "设备验收标准"},
            "method": _method_parameter(),
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["goal", "acceptance", "method"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        goal = str(kwargs.get("goal") or "").strip()
        package = str(kwargs.get("package") or "").strip()
        acceptance = [str(item) for item in (kwargs.get("acceptance") or []) if str(item).strip()]
        method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
        if not goal or not acceptance:
            return ToolResult(success=False, message="goal 和 acceptance 不能为空")
        if not method:
            return ToolResult(
                success=False,
                message="method 不能为空——调用前请先自行设计操作步骤（怎么做），将具体方法放入 method 参数",
            )
        task = f"在连接设备上验证：{goal}\n验收标准：\n" + "\n".join(f"- {item}" for item in acceptance)
        if package:
            task += f"\n应用包名：{package}"
        task += "\n" + _method_block(method)
        task += (
            "\n先检查 adb 设备状态；unauthorized/offline/locked 时停止并返回 blocked。"
            "UI dump 只摘要 text/resource-id/content-desc/class/clickable/bounds，保留原始证据路径。"
        )
        result = await SubtaskTool().execute(
            role="worker", goal=task,
            output_contract=_contract_or("task-envelope", _CONTRACT_TASK_ENVELOPE),
            contract_keys=_CONTRACT_KEYS[self.name],
            allow_commands=["adb"],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        return _task_tool_result(self.name, "worker", result)


class BatchRunTool(Tool):
    name = "batch_run"
    description = (
        "批量执行 N 个独立任务（{role:worker}低思考并行执行）：如并行跑测试、批量改文件、"
        "多个独立命令。任务必须是原子化的具体指令（动词开头），互不依赖。"
        "回传逐项结果+验证证据。"
    )
    permissions = {"command"}
    parameters = {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array", "items": {"type": "string"},
                "description": "独立任务指令列表（每条动词开头、原子化、可独立验证）",
            },
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["tasks"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        tasks = kwargs.get("tasks") or []
        if not tasks:
            return ToolResult(success=False, message="tasks 不能为空")
        goal = "批量执行以下独立任务（逐项执行，可并行）：\n" + "\n".join(
            f"{i + 1}. {t}" for i, t in enumerate(tasks)
        )
        r = await SubtaskTool().execute(
            role="worker", goal=goal,
            output_contract=_contract_or("batch-run", _CONTRACT_BATCH_RUN),
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


class ReadLargeFileTool(Tool):
    name = "read_large_file"
    description = (
        "大文件阅读（{role:worker}低思考，只返回索引+分页）：产出文件总览 + 分页表"
        "（每页行号区间 + 一句话摘要）+ 建议细读区间。主模型按分页行区间用 file_read "
        "精确读原文细节，上下文不被撑爆。path 必须是已存在的**文件**绝对路径"
        "（目录、不存在的路径会被直接拒绝）；file_read 报 token 超限（>8000）的"
        "文件请用本工具先取索引与分页。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "已存在文件的绝对路径（必须是文件，不是目录）"},
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["path"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        path = str(kwargs.get("path") or "").strip()
        if not path:
            return ToolResult(success=False, message="path 不能为空")
        if not os.path.isfile(path):
            return ToolResult(
                success=False,
                message=f"path 必须是已存在的文件：{path}（目录或不存在会直接拒绝，请用 file_list/file_tree 列目录）",
            )
        goal = (
            f"阅读文件 {path}，产出「索引+分页导航」：一句话总览（行数/语言/结构）；"
            f"分页表（每页约 300-500 行，逐页给出 start_line/end_line 与一句话摘要，"
            f"必须首尾相接覆盖全文）；建议主模型细读的区间与理由。"
        )
        r = await SubtaskTool().execute(
            role="worker", goal=goal,
            output_contract=_contract_or("read-large-file", _CONTRACT_READ_LARGE_FILE),
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


EXPLORE_TOOL_WHITELIST = (
    "file_read", "file_list", "file_tree", "glob", "grep", "web_fetch",
    "command", "project_index", "outline", "symbol_detail", "read_lines",
)


class ExploreTool(Tool):
    name = "explore"
    description = (
        "探索工具（开放性调研，worker 执行）：用于路径未知的探索性任务——全局定位、"
        "跨文件调用链、架构梳理、宽上下文调研。给开放问题（goal），子代理自主执行"
        "「侦察→收敛→验证→报告」协议，回传 findings（每条结论挂 confidence 与"
        "带文件行号的证据）和 open_questions（未查明的点）。只读工具集：检索/阅读/"
        "代码导航 + command（文件查看检索、git 只读查询；写与破坏类、测试构建类命令"
        "被命令层拒绝），不修改任何文件。窄问题（一眼能 grep 到）不要用本工具，直接 grep/file_read "
        "更省；需要改代码落地时用 debug_test。"
        "时间预算与续跑：单次预算缺省取 guards.subtask_timeout_s，任务重可显式给 "
        "timeout_s（如 900/1800）；时间用掉约 70% 时系统会先要求交一版部分结论"
        "（partial + open_questions），回执标明可续跑，未查完可带 resume={conv_id, task_id} "
        "原地续跑——已查明的结论不会因超时丢失。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "goal": {
                "type": "string",
                "description": "开放性探索问题（要查明什么、期望什么形态的结论），不是操作步骤",
            },
            "scope": {
                "type": "array", "items": {"type": "string"},
                "description": "探索范围提示（目录/文件/关键词线索，可选；只约束检索方向，非硬边界）",
            },
            "constraints": {
                "type": "array", "items": {"type": "string"},
                "description": "探索约束（可选，如「只关注 v3.73 之后的变更」「忽略 tests/」）",
            },
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["goal"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        goal = str(kwargs.get("goal") or "").strip()
        resume = kwargs.get("resume")
        if not goal and not resume:
            return ToolResult(success=False, message="goal 不能为空（开放性探索问题）")
        scope = [str(item) for item in (kwargs.get("scope") or []) if str(item).strip()]
        constraints = [str(item) for item in (kwargs.get("constraints") or []) if str(item).strip()]
        task = f"探索并回答：{goal}" if goal else "继续完成上次探索任务"
        if scope:
            task += "\n探索范围提示：\n" + "\n".join(f"- {item}" for item in scope)
        if constraints:
            task += "\n探索约束：\n" + "\n".join(f"- {item}" for item in constraints)
        task += (
            "\n只读探索协议（路径未知时自主调整方向）：\n"
            "1. 侦察：file_tree/project_index/glob 建立结构认知，grep 定位候选；\n"
            "2. 收敛：挑出最相关的候选文件与符号；\n"
            "3. 验证：file_read 细读候选实现，交叉印证，记录文件与行号；\n"
            "4. 报告：按输出契约回传 findings（每条含 claim/confidence/evidence）与 "
            "open_questions。\n"
            "只做读取和分析，不修改文件；command 可用范围：文件查看与检索"
            "（dir/type/findstr/find/tree/more 等）、git 只读查询（git log/status/diff/"
            "show/blame/grep/rev-list 等，跨仓库与子目录用 git -C <目录> <子命令> 形式，"
            "路径不受工作区限制）、以及 lint 与类型检查类命令；"
            "工作目录固定为工作区根、cd 不跨命令保持，读子目录请用完整相对路径或 git -C <目录>；"
            "写文件与破坏类命令（del/copy/move/ren/mkdir/attrib/curl/powershell/"
            "git add|commit|checkout|stash 等）以及测试、构建、运行类命令"
            "（pytest/npm/go/cargo/make/dotnet/java/python 等）会被命令层直接拒绝，"
            "不要换形式反复试探，被拒后改用 file_read/file_list/grep 或如实上报。"
        )
        result = await SubtaskTool().execute(
            role="worker", goal=task,
            output_contract=_contract_or("explore", _CONTRACT_EXPLORE),
            contract_keys=_CONTRACT_KEYS[self.name],
            tool_whitelist=list(EXPLORE_TOOL_WHITELIST),
            deny_commands=list(_STATIC_FORBIDDEN_COMMANDS),
            command_readonly_only=False,
            write_scope=[],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=resume,
        )
        return _task_tool_result(self.name, "worker", result)


class BatchFetchTool(Tool):
    name = "batch_fetch"
    description = (
        "批量抓取指定 URL 列表（{role:worker}低思考）：只抓给定 URL，不做检索策略"
        "（搜索/选 URL 由主模型自己用 web_fetch 做）。回传逐 URL 结果摘要。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "urls": {
                "type": "array", "items": {"type": "string"},
                "description": "要抓取的 URL 列表（由主模型确定）",
            },
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["urls"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        urls = kwargs.get("urls") or []
        if not urls:
            return ToolResult(success=False, message="urls 不能为空")
        goal = "抓取以下 URL 列表（只负责抓取，不做检索策略）：\n" + "\n".join(f"- {u}" for u in urls)
        r = await SubtaskTool().execute(
            role="worker", goal=goal,
            output_contract=_contract_or("batch-fetch", _CONTRACT_BATCH_FETCH),
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


class InstallPackageTool(Tool):
    name = "install_package"
    description = (
        "软件安装（{role:subtask}关思考执行）：如 pip/npm 安装依赖。后台执行安装命令并验证"
        "（import/版本检查）。回传安装结果+验证证据。"
    )
    permissions = {"command"}
    parameters = {
        "type": "object",
        "properties": {
            "package": {
                "type": "string",
                "description": "安装目标（如 rembg，或完整命令如 pip install rembg -i 镜像源）",
            },
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["package"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        package = str(kwargs.get("package") or "").strip()
        if not package:
            return ToolResult(success=False, message="package 不能为空")
        goal = f"安装 {package} 并验证安装结果。"
        r = await SubtaskTool().execute(
            role="subtask", goal=goal,
            output_contract=_contract_or("install", _CONTRACT_INSTALL_PACKAGE),
            allow_commands=["pip", "pip3", "python -m pip", "python", "py -m pip",
                            "npm", "conda", "start"],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


def _record_download_output(dest, env) -> None:
    """把下载落盘的文件登记为过程产物。

    下载由子会话执行，产物未必经 command 快照登记（大工作区的快照可能不完整），
    故在工具层按契约回传的 path 与请求的 dest 直接登记。清理端有四道过滤
    （成果声明/成果扩展名/git 跟踪/龄期），多登记不会误删。
    """
    from backend.core.context import record_temp_file, workspace_var

    cands = []
    if isinstance(env, dict):
        raw = str(env.get("path") or "").strip()
        if raw:
            cands.append(raw)
    d = str(dest or "").strip()
    if d and d != "工作区目录":
        cands.append(d)
    ws = str(workspace_var.get() or "")
    for cand in cands:
        try:
            full = cand if os.path.isabs(cand) else os.path.abspath(os.path.join(ws, cand))
        except Exception:
            continue
        try:
            if os.path.isfile(full):
                record_temp_file(full, tool="download_file")
        except Exception:
            continue


class DownloadFileTool(Tool):
    name = "download_file"
    description = (
        "文件下载（{role:subtask}关思考执行）：下载 URL 到工作区并验证完整性（存在性/大小）。"
        "回传路径/大小/验证结果。"
    )
    permissions = {"command"}
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "下载源 URL"},
            "dest": {
                "type": "string",
                "description": "保存路径（可选，默认工作区下按文件名）",
            },
            "authorization": _authorization_parameter(),
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["url"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        url = str(kwargs.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, message="url 不能为空")
        dest = str(kwargs.get("dest") or "工作区目录").strip()
        goal = f"下载 {url} 到 {dest} 并验证完整性。"
        r = await SubtaskTool().execute(
            role="subtask", goal=goal,
            output_contract=_contract_or("download", _CONTRACT_DOWNLOAD_FILE),
            allow_commands=["curl", "wget", "powershell", "bitsadmin", "start"],
            authorization=kwargs.get("authorization"),
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        data = _extract_contract_safe(self.name, (r.data or {}).get("result") or "")
        _record_download_output(kwargs.get("dest"), data)
        return ToolResult(success=r.success, message=r.message, data=data)


IMAGE_MIME_BY_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}
MAX_VISION_IMAGE_COUNT = 4
MAX_VISION_IMAGE_BYTES = 8 * 1024 * 1024


def _vision_allowed_roots(ctx) -> list:
    roots = []
    try:
        from backend.config import get_uploads_dir

        roots.append(get_uploads_dir())
    except Exception:
        pass
    ws = str(getattr(ctx, "workspace", "") or "")
    if ws:
        roots.append(ws)
    out = []
    for r in roots:
        try:
            out.append(os.path.abspath(r))
        except Exception:
            continue
    return out


def _vision_resolve_local(path: str, ctx) -> str:
    if os.path.isfile(path):
        return path
    if os.path.isabs(path):
        return ""
    bases = []
    try:
        from backend.config import get_data_dir, get_uploads_dir

        bases.append(os.path.dirname(get_uploads_dir()))
        bases.append(get_data_dir())
    except Exception:
        pass
    ws = str(getattr(ctx, "workspace", "") or "")
    if ws:
        bases.append(ws)
    for base in bases:
        if not base:
            continue
        p = os.path.join(base, path)
        try:
            if os.path.isfile(p):
                return p
        except OSError:
            continue
    return ""


async def _vision_require_image_access(path: str, display: str, ctx) -> ToolResult | None:
    from backend.core.context import workspace_var
    from backend.tools.file_tools import _require_access

    p = os.path.abspath(path)
    if any(p == r or p.startswith(r + os.sep) for r in _vision_allowed_roots(ctx)):
        return None
    token = None
    if not workspace_var.get():
        ws = str(getattr(ctx, "workspace", "") or "")
        if ws:
            token = workspace_var.set(os.path.abspath(ws))
    try:
        return await _require_access(p, display, "vision_analyze")
    finally:
        if token is not None:
            workspace_var.reset(token)


def _vision_local_image(path: str):
    p = os.path.abspath(path)
    ext = os.path.splitext(p)[1].lower().lstrip(".")
    mime = IMAGE_MIME_BY_EXT.get(ext)
    if not mime:
        return "", f"不支持的图片格式（仅支持 {'/'.join(sorted(IMAGE_MIME_BY_EXT))}）：{os.path.basename(p)}"
    try:
        if os.path.getsize(p) > MAX_VISION_IMAGE_BYTES:
            return "", f"图片过大（上限 {MAX_VISION_IMAGE_BYTES // (1024 * 1024)}MB）：{os.path.basename(p)}"
        with open(p, "rb") as f:
            raw = f.read()
    except OSError as e:
        return "", f"图片读取失败：{os.path.basename(p)}（{str(e)[:80]}）"
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}", ""


def _vision_active_role() -> str:
    try:
        from backend.core.context import fsm_state_var

        state = fsm_state_var.get()
        return (getattr(state, "active_role", "") or "main") if state is not None else "main"
    except Exception:
        return "main"


def _vision_role_has_vision(ctx) -> bool:
    from backend.orchestration.handlers.analyze import role_has_vision

    return role_has_vision(getattr(ctx, "config", None), _vision_active_role())


def _vision_inline_images(images: list, ctx) -> list:
    """把取到的图片统一规范成模型可直接接收的 data URL / http(s) URL（保持顺序去重）。

    多模态角色内联取图用：`ctx.images` 回退分支可能给出相对路径，直接塞给模型会失效，
    这里对非 data/http 项补一次本地读取（已规范化的项零 IO 跳过）。
    """
    out = []
    for item in images or []:
        ref = str(item or "").strip()
        if not ref:
            continue
        low = ref.lower()
        if low.startswith("data:image/") or low.startswith("http://") or low.startswith("https://"):
            if ref not in out:
                out.append(ref)
            continue
        local = _vision_resolve_local(ref, ctx)
        if not local:
            continue
        data_url, err = _vision_local_image(local)
        if err or not data_url:
            continue
        if data_url not in out:
            out.append(data_url)
    return out


def _vision_explicit_targets(kwargs: dict) -> bool:
    if str(kwargs.get("path") or "").strip():
        return True
    raw = kwargs.get("paths")
    if isinstance(raw, list) and any(str(p or "").strip() for p in raw):
        return True
    return bool(_vision_msg_ids(kwargs))


def _vision_msg_ids(kwargs: dict) -> list:
    raw = kwargs.get("msg_id")
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        items = [str(raw).strip()] if raw is not None else []
    return [i for i in items if i]


def _vision_msg_images(kwargs: dict, ctx) -> tuple[list, str]:
    ids = _vision_msg_ids(kwargs)
    if not ids:
        return [], ""
    memory = getattr(ctx, "memory", None)
    conv_id = str(getattr(ctx, "conv_id", "") or "")
    if memory is None or not conv_id:
        return [], "缺少会话上下文，无法按消息 id 取图"
    images = []
    errors = []
    for mid in ids[:MAX_VISION_IMAGE_COUNT]:
        try:
            row = memory.get_message_by_id(conv_id, mid)
        except Exception as e:
            errors.append(f"消息 id={mid} 取图失败：{str(e)[:80]}")
            continue
        if not row:
            errors.append(f"本会话不存在消息 id={mid}")
            continue
        items = [str(i).strip() for i in (row.get("images") or []) if str(i or "").strip()]
        if not items:
            errors.append(f"消息 id={mid} 未附带图片")
            continue
        for i in items:
            if i not in images:
                images.append(i)
    return images, "；".join(errors)


async def _vision_collect_images(kwargs: dict, ctx):
    targets = []
    raw_paths = kwargs.get("paths")
    if isinstance(raw_paths, list):
        targets += [str(p).strip() for p in raw_paths if str(p or "").strip()]
    raw_path = str(kwargs.get("path") or "")
    if raw_path:
        for part in re.split(r"[\r\n,;]+", raw_path):
            part = part.strip().strip('"').strip("'")
            if part:
                targets.append(part)
    if not targets:
        msg_images, msg_err = _vision_msg_images(kwargs, ctx)
        if msg_images:
            targets = msg_images
        elif msg_err:
            return [], msg_err, None
    if not targets:
        current = list(getattr(ctx, "images", []) or [])
        if current:
            return current, "", None
        return [], (
            "没有可识别的图片——本轮用户消息未附带图片，也未指定图片路径。"
            "历史消息中标注的图片可通过 msg_id 传入，或传 path/paths 指定路径/URL"
        ), None
    images = []
    errors = []
    for t in targets[:MAX_VISION_IMAGE_COUNT]:
        low = t.lower()
        if low.startswith("data:image/") or low.startswith("http://") or low.startswith("https://"):
            images.append(t)
            continue
        local = _vision_resolve_local(t, ctx)
        if not local:
            errors.append(f"图片不存在或无法定位：{t}")
            continue
        denied = await _vision_require_image_access(local, t, ctx)
        if denied is not None:
            return [], "", denied
        data_url, err = _vision_local_image(local)
        if err:
            errors.append(err)
            continue
        images.append(data_url)
    if not images:
        return [], "；".join(errors) or "未取得可识别的图片", None
    return images, "", None


class VisionAnalyzeTool(Tool):
    name = "vision_analyze"
    description = (
        "查看图片：把你当前上下文里看不到的图片（历史消息附图、本地路径、http(s) URL）"
        "取进来直接查看。当前角色已开启多模态时，原图会直接附进你自己的上下文（你亲眼看，"
        "不经别人转述）；未开启多模态的角色由 {role:inspector} vision 模型转述成描述文本。"
        "取图方式三选一："
        "msg_id=某条用户消息 id（识别该消息附带的图片；历史注释里标注的 id 即此值，"
        "多条带图历史消息并存时注释统一给出「最近一条带图消息」的 id）；"
        "path/paths=图片路径或 URL；都不传则识别本轮用户消息附带的图片。"
        "当前角色已开启多模态时，本轮上传的图片你已直接可见，不要用本工具重复识别；"
        "图片不在当前上下文中时才调用。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "描述重点（可选，如「检查抠图是否干净、猫主体是否完整」）",
            },
            "msg_id": {
                "type": "integer",
                "description": "历史用户消息 id：识别该条消息附带的图片（取自历史注释里标注的 id，多条带图消息并存时注释给的是最近一条带图消息的 id；最多 4 张）",
            },
            "path": {
                "type": "string",
                "description": "要识别的图片路径或 URL（可选；多个用换行或逗号分隔；当前角色已开启多模态时本轮图片已直接可见，不必传）",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "要识别的图片路径/URL 列表（可选，最多 4 张）",
            },
        },
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.core.context import fsm_ctx_var
        from backend.orchestration.fsm import build_role_context
        from backend.core.prompt_registry import get_guide_content

        ctx = fsm_ctx_var.get()
        if ctx is None:
            return ToolResult(success=False, message="识图工具缺少编排上下文")
        if (
            getattr(ctx, "images", None)
            and not _vision_explicit_targets(kwargs)
            and _vision_role_has_vision(ctx)
        ):
            return ToolResult(
                success=False,
                message=(
                    "本轮图片已随消息直接提供给你（当前角色已开启多模态），无需调用本工具重复识图；"
                    "只有当前上下文中看不到的图片（历史轮次图片、本地文件、http(s) URL）"
                    "才需要传 path/paths 调用本工具。"
                ),
            )
        images, _img_err, _denied = await _vision_collect_images(kwargs, ctx)
        if _denied is not None:
            return _denied
        if not images:
            return ToolResult(success=False, message=_img_err)
        question = str(kwargs.get("question") or "").strip() or "请详细描述图片内容"
        if _vision_role_has_vision(ctx):
            inline = _vision_inline_images(images, ctx)
            if inline:
                return ToolResult(
                    success=True,
                    message=(
                        f"已取到 {len(inline)} 张图片，原图已直接放进你的上下文（紧随本工具结果的消息），"
                        "请直接查看并按需作答，不要重复调用本工具。"
                    ),
                    data={"inline_images": inline, "question": question},
                )
        _rc = build_role_context("inspector", ctx, effort="")
        _sys = get_guide_content("image-desc") or (
            "你是多模态图片识别助手。请详细描述图片内容（界面布局、文字、控件、配色、关键数据等）。"
        )
        try:
            _desc = await asyncio.wait_for(
                ctx.llm_manager.chat_completion(
                    messages=[
                        {"role": "system", "content": _sys},
                        {"role": "user", "content": question, "images": images},
                    ],
                    model=_rc.model,
                    api_key=_rc.api_key,
                    base_url=_rc.base_url,
                    api_format=getattr(_rc, "api_format", "chat_completions"),
                    provider_id=getattr(_rc, "provider_id", ""),
                    temperature=0.1,
                    max_tokens=4096,
                    reasoning_effort="low",
                ),
                timeout=60,
            )
        except asyncio.TimeoutError:
            return ToolResult(success=False, message="识图超时（60s），请重试或换用文字描述图片")
        except Exception as e:
            return ToolResult(success=False, message=f"识图失败: {str(e)[:160]}")
        _desc = (_desc or "").strip()
        if not _desc:
            return ToolResult(success=False, message="识图服务返回空结果")
        return ToolResult(success=True, message=_desc, data={"description": _desc})


class PlanReviewTool(Tool):
    name = "plan_review"
    description = (
        "计划/设计评审（专家深思考）：对照需求核查计划可行性、完整性与风险，"
        "输出裁决 JSON（pass/fail + issues + suggestions）。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "plan": {"type": "string", "description": "计划内容（步骤列表/方案说明）"},
            "requirement": {"type": "string", "description": "需求背景（可选）"},
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["plan"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        plan = str(kwargs.get("plan") or "").strip()
        if not plan:
            return ToolResult(success=False, message="plan 不能为空")
        requirement = str(kwargs.get("requirement") or "（未提供，按计划自述目标评审）")
        goal = (
            f"评审以下计划：\n\n{plan[:8000]}\n\n"
            f"需求背景：\n{requirement[:4000]}"
        )
        r = await SubtaskTool().execute(
            role="expert", goal=goal,
            output_contract=_contract_or("plan-review", _CONTRACT_PLAN_REVIEW),
            json_mode=True,
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


class DeliverableAuditTool(Tool):
    name = "deliverable_audit"
    description = (
        "交付验收（{role:inspector}）：对照需求逐项核查交付物（读内容/跑验证），"
        "输出裁决 JSON（pass/fail + issues + suggestions）。"
    )
    permissions = {"read"}
    parameters = {
        "type": "object",
        "properties": {
            "deliverables": {
                "type": "array", "items": {"type": "string"},
                "description": "交付物文件路径列表",
            },
            "requirement": {"type": "string", "description": "需求背景（可选）"},
            "timeout_s": _timeout_parameter(),
            "resume": _resume_parameter(),
        },
        "required": ["deliverables"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool

        deliverables = kwargs.get("deliverables") or []
        if not deliverables:
            return ToolResult(success=False, message="deliverables 不能为空")
        requirement = str(kwargs.get("requirement") or "（未提供，按交付物自述目标验收）")
        goal = (
            "对照需求逐项核查以下交付物是否达标：\n"
            + "\n".join(f"- {d}" for d in deliverables)
            + f"\n\n需求背景：\n{requirement[:4000]}"
        )
        r = await SubtaskTool().execute(
            role="inspector", goal=goal,
            output_contract=_contract_or("deliverable-audit", _CONTRACT_DELIVERABLE_AUDIT),
            json_mode=True,
            timeout_s=kwargs.get("timeout_s") or 0,
            resume=kwargs.get("resume"),
        )
        ext = _maybe_extension(r)
        if ext:
            return ext
        return ToolResult(success=r.success, message=r.message,
                          data=_extract_contract_safe(self.name, (r.data or {}).get("result") or ""))


_DEBUG_TEST_COMMANDS = (
    "python", "py", "python3", "pytest", "npm", "node", "npx",
    "ruff", "flake8", "mypy", "tsc", "eslint",
    "go", "cargo", "make", "gradlew", "dotnet", "java", "javac",
)


_STATIC_CHECK_COMMANDS = (
    "ruff", "py -m ruff", "python -m ruff", "python3 -m ruff",
    "flake8", "py -m flake8", "python -m flake8", "python3 -m flake8",
    "mypy", "py -m mypy", "python -m mypy", "python3 -m mypy",
    "pylint", "py -m pylint", "python -m pylint",
    "pyright", "basedpyright", "npx pyright",
    "eslint", "npx eslint", "stylelint", "npx stylelint",
    "tsc --noemit", "npx tsc --noemit",
    "shellcheck", "biome", "npx biome", "oxlint", "npx oxlint",
)


_WRITE_FORBIDDEN_COMMANDS = (
    "del ", "erase ", "ren ", "rename ", "replace ", "copy ", "xcopy ", "move ",
    "rd ", "rmdir ", "md ", "mkdir ", "mklink ", "rm ",
    "attrib ", "icacls ", "cacls ", "takeown ", "cipher ", "compact ",
    "certutil ", "bitsadmin ", "curl ", "wget ", "start ",
    "powershell", "pwsh", "cmd /c", "cmd /k", "wmic ",
    "reg add", "reg delete", "reg import", "reg copy", "reg save", "reg restore",
    "sc config", "sc create", "sc delete", "sc start", "sc stop",
    "net user", "net localgroup", "net share", "net session", "net start", "net stop",
    "robocopy ", "tar ", "7z", "unzip", "expand ", "makecab", "fsutil ",
    "schtasks ", "setx ", "assoc ", "ftype ", "diskpart", "format ",
    "mshta ", "cscript ", "wscript ", "rundll32 ", "msiexec ", "regsvr32 ",
    "pip install", "pip3 install", "pip uninstall", "pipenv", "poetry ",
    "perl ", "ruby ", "php ", "truncate ",
    "git add", "git commit", "git checkout", "git restore", "git reset", "git stash",
    "git rm", "git mv", "git clean", "git apply", "git merge", "git rebase",
    "git cherry-pick", "git push", "git fetch", "git pull", "git gc", "git prune",
    "git worktree", "git am ", "git init", "git clone", "git switch",
    "git tag ", "git branch -d", "git branch -m", "git update-ref", "git symbolic-ref",
)


_STATIC_FORBIDDEN_COMMANDS = (
    "pytest", "jest", "vitest", "mocha", "unittest", "tox", "nox",
    "playwright", "cypress",
    "python", "py", "python3", "node", "npm", "npx", "yarn", "pnpm", "bun",
    "deno", "ts-node", "tsx", "tsc --build", "tsc -b", "tsc",
    "go", "cargo", "rustc", "make", "cmake", "ninja",
    "gradlew", "gradle", "mvn", "maven", "dotnet", "msbuild", "java", "javac", "javaw",
    "eslint --fix", "npx eslint --fix", "stylelint --fix", "npx stylelint --fix",
    "ruff --fix", "ruff check --fix", "ruff format",
    "py -m ruff --fix", "py -m ruff format", "python -m ruff --fix", "python -m ruff format",
    "black", "py -m black", "python -m black", "isort", "py -m isort", "python -m isort",
    "prettier", "npx prettier", "biome --write", "npx biome --write",
    "biome check --write", "npx biome check --write",
    "gofmt", "goimports", "cargo fmt", "rustfmt",
) + _WRITE_FORBIDDEN_COMMANDS


def _resume_check_mode(task_id: str) -> str:
    if not task_id:
        return ""
    try:
        from backend.tools.subtask_tool import _read_subtask_state

        state, _err = _read_subtask_state(task_id)
    except Exception:
        return ""
    if not isinstance(state, dict):
        return ""
    req = state.get("original_request")
    saved = str((req or {}).get("check_mode") or "").strip().lower() if isinstance(req, dict) else ""
    return saved if saved in {"test", "static"} else ""


def _parse_debug_cases(raw) -> tuple[list, str]:
    """debug_test cases 入参规范化：字符串 → {id, step_id:None, description}。"""
    if not isinstance(raw, list) or not raw:
        return [], "cases 必须是非空数组（每项写功能描述）"
    out = []
    for i, c in enumerate(raw):
        if isinstance(c, str):
            if not c.strip():
                return [], f"cases[{i}] 为空"
            out.append({"id": str(i + 1), "step_id": None, "description": c.strip()})
            continue
        if not isinstance(c, dict):
            return [], f"cases[{i}] 必须是字符串或对象 {{description}}"
        desc = str(c.get("description") or "").strip()
        if not desc:
            return [], f"cases[{i}].description 不能为空（写功能描述）"
        step_id = None
        try:
            if c.get("step_id") is not None:
                step_id = int(c["step_id"])
        except (TypeError, ValueError):
            step_id = None
        out.append({
            "id": str(c.get("id") or (i + 1)),
            "step_id": step_id,
            "description": desc,
        })
    return out, ""


def _record_verification(state, step_ids: set, task_id: str, ref: str, cases_total: int,
                         *, write_targets: Optional[list] = None,
                         changed_paths: Optional[list] = None,
                         scope_entries: Optional[list] = None,
                         workspace: str = "") -> list:
    """debug_test 终态全通过 → 按 step_id 在 plan_list 步骤项登记验收记录 v2（pending）。

    v2 记录：definition_hash（步骤定义指纹——step_done 门禁先验定义未变化）、
    files（真实写目标 + 契约 changed_files + scope 声明的 SHA-256 指纹快照）、
    watch_roots（journal 增量命中的判定根）、mutation_seq（登记时 journal 最大
    seq——之后新增写操作可被检出）。patch_keys/idempotency_map 退出验收新鲜度
    职责（保留原工具幂等职责）；旧版仅 patch_keys 的记录在 step_done 时一次性
    按 legacy_unverifiable 失效。verified=False，须主模型静态代码检查复验
    （step_done verify 参数）后放行。
    """
    if state is None or not step_ids:
        return []
    from backend.orchestration.verification import (
        MutationJournal, definition_hash, fingerprint_targets,
    )

    plan_list = list(getattr(state, "plan_list", None) or [])
    touched = []
    targets = []
    for t in (write_targets or []):
        s = str(t or "").strip()
        if s:
            targets.append(s)
    for c in (changed_paths or []):
        s = str(c or "").strip()
        if s and s not in targets:
            targets.append(s)
    files = fingerprint_targets(targets, workspace)
    try:
        journal = MutationJournal()
        if not journal.healthy():
            return []
        mutation_seq = journal.max_seq()
    except Exception:
        return []
    if any(fp.get("state") in {"error", "link_escape"} for fp in files.values()):
        return []
    watch_roots = sorted(set(
        str(value).strip() for value in (scope_entries or targets) if str(value).strip()
    ))
    for item in plan_list:
        if not isinstance(item, dict) or item.get("id") not in step_ids:
            continue
        item["verification"] = {
            "task_id": task_id,
            "ref": ref,
            "completed_at": time.time(),
            "cases_total": cases_total,
            "definition_hash": definition_hash(item),
            "files": files,
            "watch_roots": watch_roots,
            "mutation_seq": mutation_seq,
            "status": "pending",
            "verified": False,
            "verify_note": "",
        }
        touched.append(item["id"])
    if touched:
        state.plan_list = plan_list
    return touched


def _norm_case_id(raw) -> str:
    """用例 id 归一化：goal 展示为「用例 1：…」，子会话常照抄回传 id="用例 1"/"用例1"，
    而任务侧 id 是 "1"——严格字符串匹配必然失配。去空白、去「用例」前缀后比较。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"[\s\u3000]+", "", s)
    for prefix in ("用例", "用例号", "case", "测试用例"):
        if s.lower().startswith(prefix.lower()):
            s = s[len(prefix):]
            break
    return s.lower()


_DEBUG_CONTRACT_STATUS = ("completed", "partial", "failed", "blocked")


def _case_passed(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {
            "true", "yes", "1", "pass", "passed", "ok", "通过",
        }
    return False


def _matched_case_ids(task_cases: list, out_cases: list) -> set:
    """把子会话回传的已通过用例映射到任务侧用例 id 集合：
    ① 归一化 id 精确匹配；② 顺序位置兜底（契约要求 cases 与任务用例表一一对应）。"""
    passed_out = [
        c for c in out_cases
        if isinstance(c, dict) and _case_passed(c.get("passed"))
        and str(c.get("evidence") or "").strip()
    ]
    by_norm = {_norm_case_id(c.get("id")): c for c in passed_out}
    matched = set()
    for i, tc in enumerate(task_cases):
        tid = tc.get("id")
        if _norm_case_id(tid) and _norm_case_id(tid) in by_norm:
            matched.add(str(tid))
            continue
        if i < len(out_cases):
            oc = out_cases[i]
            if isinstance(oc, dict) and _case_passed(oc.get("passed")) and str(oc.get("evidence") or "").strip():
                matched.add(str(tid))
    return matched


def _json_objects(text: str, limit: int = 40, max_len: int = 200_000) -> list:
    src = text or ""
    raw: list = [body.strip() for body in _fence_bodies(src)]
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(src):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth:
                depth -= 1
                if depth == 0 and start >= 0:
                    raw.append(src[start:i + 1])
                    start = -1
    out: list = []
    for cand in raw:
        cand = cand.strip()
        if not cand or len(cand) > max_len or cand in out:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def _salvage_debug_envelope(raw: str, task_cases: list, depth: int = 0) -> dict | None:
    task_cases = list(task_cases or [])
    for cand in _json_objects(raw):
        for variant in _json_variants(cand):
            try:
                data = json.loads(variant)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            out_cases = data.get("cases")
            if not isinstance(out_cases, list) or not out_cases:
                nested = data.get("result")
                if depth < 2 and isinstance(nested, str) and nested.strip():
                    found = _salvage_debug_envelope(nested, task_cases, depth + 1)
                    if found is not None:
                        return found
                continue
            status = str(data.get("status") or "").strip().lower()
            if status in _DEBUG_CONTRACT_STATUS and status != "completed":
                continue
            errors = data.get("errors")
            if (isinstance(errors, list) and errors) or (
                isinstance(errors, str) and errors.strip()
            ):
                continue
            if not all(
                isinstance(c, dict)
                and _case_passed(c.get("passed"))
                and str(c.get("evidence") or "").strip()
                for c in out_cases
            ):
                continue
            if task_cases and len(_matched_case_ids(task_cases, out_cases)) != len(task_cases):
                continue
            changed = data.get("changed_files")
            return {
                "status": "completed",
                "summary": str(data.get("summary") or "").strip(),
                "cases": out_cases,
                "changed_files": [
                    cf for cf in changed
                    if isinstance(cf, dict) and cf.get("path")
                ] if isinstance(changed, list) else [],
                "evidence": data.get("evidence") if isinstance(data.get("evidence"), list) else [],
                "errors": [],
                "contract_salvaged": True,
            }
    return None


def _debug_test_judge_reason(status, errors, cases, out_cases, missing,
                             contract_invalid: bool = False) -> str:
    if contract_invalid:
        return "contract_invalid"
    if status != "completed":
        return "status_not_completed"
    if errors:
        return "errors_present"
    if cases and missing:
        return "cases_missing"
    if not out_cases:
        return "cases_empty"
    return "case_not_passed_or_no_evidence"


def _trace_debug_test_judge(task_id: str, status, errors, cases, out_cases,
                            missing, passed_ids, contract_invalid: bool = False) -> None:
    """debug_test 结构化回传合格但判负时的原因埋点（不改判据，只让失败可归类）。"""
    try:
        from backend.trace import trace_event

        trace_event(
            "debug_test_judge", tool="debug_test", task_id=task_id or "",
            reason=_debug_test_judge_reason(
                status, errors, cases, out_cases, missing, contract_invalid),
            contract_invalid=bool(contract_invalid),
            status=status,
            errors=len(errors or []),
            declared_cases=len(cases or []),
            out_cases=len(out_cases or []),
            missing_ids=[str(c.get("id")) for c in (missing or [])],
            passed_ids=sorted(str(i) for i in (passed_ids or set())),
        )
    except Exception:
        pass


class DebugTestTool(Tool):
    """debug_test：自测调试（worker 子会话调试 + 主模型验收，deliverable_audit 替代）。

    调用链：主模型声明测试用例（功能描述）→ worker 子会话按 method 跑测试/改代码
    调试，每 interval_s 到点被系统强制收尾轮汇报结构化进度（extension_request），
    主模型决定带 resume 续跑或停止——几十轮试错细节全部留在子会话，主模型上下文
    只进「进度快照 + 最终逐用例结论」。
    终态全用例通过 → 按 step_id 登记 pending 验收记录；step_done 门禁要求主模型
    静态代码检查复验（verify 参数）后才放行，验收责任在主模型。
    """

    name = "debug_test"
    description = (
        "自测调试（{role:worker}子会话调试，验收归主模型；仅软件开发/系统优化场景可用，"
        "写完代码后直接调用本工具自测——调试循环（跑测试/读失败/改代码/复跑）在子会话内完成，"
        "主模型不必先自行用 command 反复调试）：主模型声明测试用例（每项写功能描述），"
        "子会话在给定文件范围内按 method 跑测试、读失败信息、改代码、复跑，循环调试直到"
        "用例通过，逐用例回传通过/失败与验证证据（命令+退出码）。scope 在子会话工具层"
        "机械强制：apply_patch 目标/command 重定向目标/download_file 保存路径越界时，"
        "该次调用被拒绝并回填越界提示。调试过程细节不回灌："
        "每 progress_interval_s（默认 30s）前沿推送机械心跳（subtask_progress，"
        "含 elapsed_s/iteration/last_tool/current_tool/current_args，前端据此显示"
        "「已运行多久、正在执行哪个工具及参数」），"
        "任务不被中断、心跳不占用执行预算；"
        "全部用例通过后返回逐用例结论与 changed_files，并登记验收记录——"
        "关联步骤（step_id）的 step_done 前须由主模型做静态代码检查复验（verify 参数），"
        "否则 step_done 会被拒绝。失败时可只把失败用例再调一次本工具（调试重派），"
        "或主模型自行小修后用 command 复跑验证。"
        "check_mode=static 时为只读静态核对：子会话不注入写工具、关闭命令旁路，"
        "只放行 lint/类型检查命令（ruff/flake8/mypy/pyright/pylint/eslint/tsc --noEmit 等），"
        "测试、构建与运行类命令（pytest/npm run build/go test/cargo build/make/dotnet 等）"
        "被命令层直接拒绝，发现问题只报告不修复；static 下 scope 为核对范围，"
        "同时作为验收新鲜度监看根（登记后该范围内的新写入会使记录失效）。"
    )
    permissions = {"write"}
    idempotent = False
    parameters = {
        "type": "object",
        "properties": {
            "cases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "用例标识（可选，默认按顺序 1..N）"},
                        "step_id": {
                            "type": "integer",
                            "description": "关联的计划步骤 id（该用例验收归属；可选，顶层 step_id 可统一指定）",
                        },
                        "description": {"type": "string", "description": "功能描述（必填，如「读取 1MB 文件不超时且内容完整」）"},
                    },
                    "required": ["description"],
                },
                "description": "测试用例列表（每项写功能描述；计划步骤的 tests 字段可直接搬过来）",
            },
            "step_id": {
                "type": "integer",
                "description": "所有用例统一归属的计划步骤 id（可选；用例级 step_id 优先）——用于验收登记与 step_done 门禁关联",
            },
            "check_mode": {
                "type": "string",
                "enum": ["test", "static"],
                "description": (
                    "检查方式（默认 test）。test=自测调试：子会话在 scope 内跑测试、读失败、改代码、复跑；"
                    "static=只读静态核对：子会话不注入写工具（发现问题只报告、不由子会话修复），"
                    "yolo 命令旁路关闭，命令仅放行 lint/类型检查类（ruff/flake8/mypy/pyright/pylint/"
                    "eslint/stylelint/tsc --noEmit 等），测试、构建与运行类命令（pytest/npm run build/"
                    "go test/cargo build/make/dotnet/java 等）在命令层被直接拒绝；"
                    "static 下 scope 语义为核对范围（不是可改范围，同时作为验收新鲜度监看根）"
                ),
            },
            "scope": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "允许修改的文件/目录范围（调试必然改代码，必填）。范围在子会话工具层机械强制："
                    "apply_patch 的补丁目标、command 的重定向目标、download_file 的保存路径越界时，"
                    "该次工具调用被拒绝并回填「越界拦截」提示，不会执行任何写入。"
                    "check_mode=static 时本参数语义为只读核对范围（子会话无写工具），"
                    "同时作为验收新鲜度监看根：登记后该范围内的任何新写入都会使验收记录失效"
                ),
            },
            "method": _method_parameter(),
            "progress_interval_s": {
                "type": "integer",
                "description": "进度心跳间隔秒数（默认 30，[30, 900]）。机械事件推送（started_at/iteration/last_tool/last_tool_status/elapsed_s/execution_timeout_s/event_seq/current_tool/current_args/current_elapsed_s），不中断任务、不占用执行预算",
            },
            "execution_timeout_s": {
                "type": "integer",
                "description": "单次连续执行总预算秒数（默认 1800，[60, 7200]）。到期走收尾轮：子会话自判完工（completed）或申请延期（running/blocked），主模型决定带 resume 续跑或停止",
            },
            "command_timeout_s": {
                "type": "integer",
                "description": "单次 command 总时限秒数（默认 1200，[30, execution_timeout_s]），同时受剩余执行预算封顶",
            },
            "interval_s": {
                "type": "integer",
                "description": "已弃用（保留一个版本周期）：旧参数仅映射为 progress_interval_s（心跳间隔），不再决定执行预算；请改用 progress_interval_s + execution_timeout_s",
            },
            "authorization": _authorization_parameter(),
            "resume": _resume_parameter(),
        },
        "required": [],
    }

    async def execute(self, **kwargs) -> ToolResult:
        from backend.tools.subtask_tool import SubtaskTool
        from backend.core.context import fsm_state_var

        from backend.agents.scene_router import is_code_expertise
        from backend.core.context import fsm_ctx_var

        _fctx = fsm_ctx_var.get()
        if _fctx is not None:
            _tags = []
            try:
                _mem = getattr(_fctx, "memory", None)
                if _mem is not None:
                    _tags = _mem.get_expertise(getattr(_fctx, "conv_id", "") or "") or []
            except Exception:
                _tags = []
            if not any(is_code_expertise(t) for t in _tags):
                return ToolResult(
                    success=False,
                    message="debug_test 仅软件开发/系统优化场景可用（当前会话未绑定软件开发类场景）",
                )

        resume = kwargs.get("resume")
        is_resume = (
            isinstance(resume, dict) and bool(resume.get("conv_id")) and bool(resume.get("task_id"))
        )
        _raw_check_mode = str(kwargs.get("check_mode") or "").strip().lower()
        if _raw_check_mode and _raw_check_mode not in {"test", "static"}:
            return ToolResult(
                success=False,
                message="check_mode 只能是 test（自测调试）或 static（只读静态核对），默认 test",
            )
        check_mode = _raw_check_mode
        if not check_mode and is_resume:
            check_mode = _resume_check_mode(str((resume or {}).get("task_id") or "").strip())
        check_mode = check_mode or "test"
        cases = None
        err = ""
        if kwargs.get("cases") is not None:
            cases, err = _parse_debug_cases(kwargs.get("cases"))
            if err:
                return ToolResult(success=False, message=err)
        if not is_resume:
            if cases is None:
                return ToolResult(
                    success=False,
                    message="cases 必须是非空数组（每项写功能描述）——resume 续跑时可省略，其余参数沿用原任务",
                )
            scope = [str(item) for item in (kwargs.get("scope") or []) if str(item).strip()]
            method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
            if not scope:
                return ToolResult(success=False, message="scope 不能为空——调试会改代码，必须限定可修改范围")
            if not method:
                return ToolResult(
                    success=False,
                    message="method 不能为空——调用前请先自行设计调试方法（跑什么测试、怎么定位失败），将步骤放入 method 参数",
                )
        else:
            scope = [str(item) for item in (kwargs.get("scope") or []) if str(item).strip()]
            method = [str(item) for item in (kwargs.get("method") or []) if str(item).strip()]
        try:
            progress_interval_s = int(
                kwargs.get("progress_interval_s") or kwargs.get("interval_s") or 30
            )
        except (TypeError, ValueError):
            progress_interval_s = 30
        progress_interval_s = max(30, min(progress_interval_s, 900))
        try:
            execution_timeout_s = int(kwargs.get("execution_timeout_s") or 1800)
        except (TypeError, ValueError):
            execution_timeout_s = 1800
        execution_timeout_s = max(60, min(execution_timeout_s, 7200))
        try:
            command_timeout_s = int(kwargs.get("command_timeout_s") or 1200)
        except (TypeError, ValueError):
            command_timeout_s = 1200
        command_timeout_s = max(30, min(command_timeout_s, execution_timeout_s))

        top_step_id = None
        try:
            if kwargs.get("step_id") is not None:
                top_step_id = int(kwargs["step_id"])
        except (TypeError, ValueError):
            top_step_id = None
        step_ids = {c["step_id"] for c in (cases or []) if c.get("step_id") is not None}
        if top_step_id is not None:
            step_ids.add(top_step_id)

        original_request = {"tool_name": self.name} if is_resume else None
        if not is_resume:
            original_request = {
                "tool_name": self.name,
                "cases": cases,
                "scope": scope,
                "method": method,
                "step_ids": sorted(step_ids),
                "check_mode": check_mode,
            }
        elif any(key in kwargs for key in ("cases", "scope", "method", "step_id")):
            original_request = {
                "tool_name": self.name,
                "cases": cases,
                "scope": scope,
                "method": method,
                "step_ids": sorted(step_ids),
                "check_mode": check_mode,
            }

        if is_resume and cases is None:
            goal = "（续跑）从上次进度继续完成自测调试任务，最终仍按输出契约输出结果。"
            if scope:
                goal += (
                    "\n允许修改范围（机械强制，越界的写入调用会被拒绝并提示）：\n"
                    + "\n".join(f"- {s}" for s in scope)
                )
        else:
            goal = "自测调试任务：以下测试用例必须全部通过，逐用例验证并附证据：\n" + "\n".join(
                f"- 用例[{c['id']}]：{c['description']}" for c in (cases or [])
            )
            goal += "\n回传契约时 cases[].id 必须使用任务给定的编号原值（如上表方括号内数字/字母），不得加「用例」等前后缀。"
            goal += "\n允许修改范围（机械强制，越界的写入调用会被拒绝并提示）：\n" + "\n".join(f"- {s}" for s in scope)
            goal += "\n" + _method_block(method)
            goal += (
                "\n调试纪律：跑测试→读失败信息→定位原因→改代码→复跑，循环直到用例通过；"
                "修改只限 scope 范围（工具层机械强制，越界即被拒绝），先读周边代码再编辑，写后重读核查；不要提交或推送 Git；"
                "每轮只改必要文件。测试命令执行会占用时间预算，合理安排。"
            )
        if check_mode == "static":
            _scope_title = "核对范围（只读核对，不改任何文件；该范围同时作为验收新鲜度的监看根）"
            if is_resume and cases is None:
                goal = "（续跑）从上次进度继续完成只读静态核对任务，最终仍按输出契约输出结果。"
                if scope:
                    goal += f"\n{_scope_title}：\n" + "\n".join(f"- {s}" for s in scope)
            else:
                goal = (
                    "只读静态核对任务：以下核对项必须逐项给出结论与静态证据"
                    "（只读核对，不得修改、创建、删除任何文件）：\n"
                    + "\n".join(f"- 用例[{c['id']}]：{c['description']}" for c in (cases or []))
                )
                goal += "\n回传契约时 cases[].id 必须使用任务给定的编号原值（如上表方括号内数字/字母），不得加「用例」等前后缀。"
                goal += f"\n{_scope_title}：\n" + "\n".join(f"- {s}" for s in scope)
                goal += "\n" + _method_block(method)
                goal += (
                    "\n静态核对纪律：只读代码与静态分析，不得修改/创建/删除任何文件"
                    "（写工具未注入，写文件与破坏类命令会被命令层拒绝）；"
                    "命令可用范围：文件查看与检索（dir/type/findstr/find/tree/more 等）、"
                    "git 只读查询（git log/status/diff/show/blame/grep/rev-list 等，"
                    "跨仓库与子目录用 git -C <目录> <子命令> 形式，路径不受工作区限制）、"
                    "以及 lint 与类型检查类命令"
                    "（如 ruff/flake8/mypy/pyright/pylint/eslint/stylelint/tsc --noEmit）；"
                    "测试、构建与运行类命令会被命令层直接拒绝（pytest/npm test/npm run build/"
                    "go test/cargo build/make/dotnet/java 等），不要反复尝试；"
                    "工作目录固定为工作区根、cd 不跨命令保持，读子目录请用完整相对路径"
                    "或 git -C <目录>；命令被拒绝时不要换形式反复试探，改用 file_read/"
                    "file_list/grep 或如实上报；"
                    "发现问题只报告（文件路径+行号+问题+建议），不得自行修复；"
                    "passed=true 的证据必须是静态证据（命令+退出码/关键输出，或文件行号+代码摘录）。"
                )
        _allow_cmds = (
            list(_STATIC_CHECK_COMMANDS) if check_mode == "static" else list(_DEBUG_TEST_COMMANDS)
        )
        _deny_cmds = list(_STATIC_FORBIDDEN_COMMANDS) if check_mode == "static" else None
        _tool_wl = list(EXPLORE_TOOL_WHITELIST) if check_mode == "static" else None
        _write_scope = [] if check_mode == "static" else scope
        r = await SubtaskTool().execute(
            role="worker", goal=goal,
            output_contract=_contract_or("debug-test", _CONTRACT_DEBUG_TEST),
            contract_keys=_CONTRACT_KEYS[self.name],
            allow_commands=_allow_cmds,
            deny_commands=_deny_cmds,
            tool_whitelist=_tool_wl,
            command_readonly_only=False,
            authorization=kwargs.get("authorization"),
            progress_interval_s=progress_interval_s,
            execution_timeout_s=execution_timeout_s,
            command_timeout_s=command_timeout_s,
            original_request=original_request,
            resume=resume,
            write_scope=_write_scope,
        )
        ext = _maybe_extension(r)
        if ext:
            return ext

        metadata = {}
        if isinstance(r.data, dict):
            metadata = {
                key: r.data.get(key)
                for key in ("task_id", "ref", "conv_id", "model",
                            "resumable", "resume_reason", "resume_count",
                            "original_request")
                if r.data.get(key) is not None
            }
        saved_request = metadata.get("original_request")
        if is_resume and isinstance(saved_request, dict):
            cases = saved_request.get("cases") or []
            scope = saved_request.get("scope") or []
            method = saved_request.get("method") or []
            step_ids = set(saved_request.get("step_ids") or [])
        raw_result = ""
        if isinstance(r.data, dict):
            raw_result = str(r.data.get("result") or "")
        envelope = _extract_contract_safe(self.name, raw_result)
        if not isinstance(envelope, dict) or envelope.get("contract_invalid"):
            _salvaged = _salvage_debug_envelope(raw_result, cases or [])
            if _salvaged is not None:
                envelope = _salvaged
                try:
                    from backend.trace import trace_event

                    trace_event(
                        "debug_test_salvage", tool="debug_test",
                        task_id=str((r.data or {}).get("task_id") or ""),
                        check_mode=check_mode, cases=len(cases or []),
                        raw_len=len(raw_result),
                    )
                except Exception:
                    pass
        if envelope is None:
            detail = (r.message or "").strip()
            return ToolResult(
                success=False,
                message=(
                    "debug_test 子任务无任何回传内容（子会话未产出结论）"
                    + (f"：{detail[:200]}" if detail else "")
                ),
                data={
                    "status": "failed",
                    "errors": ["invalid_output_contract"],
                    "subtask_message": detail,
                    "execution": metadata,
                },
            )

        status = envelope.get("status")
        errors = envelope.get("errors") or []
        out_cases = envelope.get("cases") if isinstance(envelope.get("cases"), list) else []
        missing = []
        passed_ids: set = set()
        if cases:
            matched = _matched_case_ids(cases, out_cases)
            missing = [c for c in cases if str(c.get("id")) not in matched]
            all_passed = status == "completed" and not errors and not missing
        else:
            passed_ids = {
                str(c.get("id") or "")
                for c in out_cases
                if isinstance(c, dict) and _case_passed(c.get("passed"))
                and str(c.get("evidence") or "").strip()
            }
            all_passed = status == "completed" and not errors and bool(out_cases) and len(passed_ids) == len(out_cases)
        if not all_passed:
            _trace_debug_test_judge(
                str(metadata.get("task_id") or ""), status, errors, cases,
                out_cases, missing, passed_ids, bool(envelope.get("contract_invalid")),
            )

        touched = []
        if all_passed and step_ids:
            state = fsm_state_var.get()
            _ws = ""
            try:
                from backend.core.context import workspace_var
                _ws = workspace_var.get() or ""
            except Exception:
                _ws = ""
            _write_targets = []
            _changed_paths = []
            if isinstance(r.data, dict):
                for ev in (r.data.get("tool_events") or []):
                    if not isinstance(ev, dict):
                        continue
                    _args = ev.get("args") or {}
                    _write_targets += list(_args.get("patch_targets") or [])
                    _write_targets += list(_args.get("redirect_targets") or [])
                    if _args.get("dest"):
                        _write_targets.append(_args["dest"])
            for cf in (envelope.get("changed_files") or []):
                if isinstance(cf, dict) and cf.get("path"):
                    _changed_paths.append(str(cf["path"]))
            touched = _record_verification(
                state, step_ids,
                str(metadata.get("task_id") or ""),
                str(metadata.get("ref") or ""),
                len(cases or out_cases),
                write_targets=_write_targets,
                changed_paths=_changed_paths,
                scope_entries=scope,
                workspace=_ws,
            )
            if touched:
                try:
                    from backend.core.context import fsm_ctx_var
                    from backend.orchestration.emit import emit

                    _ctx = fsm_ctx_var.get()
                    if _ctx is not None and getattr(_ctx, "websocket", None) is not None:
                        await emit(_ctx.websocket, {
                            "type": "plan_emitted",
                            "conversation_id": state.conv_id,
                            "plan_list": list(getattr(state, "plan_list", None) or []),
                            "mode": getattr(state, "mode", None),
                        })
                except Exception:
                    logger.debug("semantic_tasks: 验收登记后 plan_emitted 推送失败", exc_info=True)
        data = {
            **envelope,
            "step_ids": touched,
            "execution": metadata,
            "pending_verification": bool(touched),
            "check_mode": check_mode,
        }
        if all_passed:
            message = (
                envelope.get("summary")
                or (
                    f"全部 {len(cases or out_cases)} 个核对项静态核对通过"
                    if check_mode == "static"
                    else f"全部 {len(cases or out_cases)} 个用例通过"
                )
            )
            if envelope.get("contract_salvaged"):
                message += (
                    "（注意：子会话回传格式残缺——缺 status/summary 或 JSON 有破损，"
                    "已按原文 cases 逐条核对结果登记，格式问题不计入验收）"
                )
            if touched:
                if check_mode == "static":
                    message += (
                        f"；已登记步骤 {touched} 的静态核对记录（pending）——请核对子会话报告的问题清单，"
                        "随后调 step_done 并把静态核对方式与结论填入 verify 参数"
                        "（登记后核对范围内的任何新写入都会使记录失效）"
                    )
                else:
                    message += (
                        f"；已登记步骤 {touched} 的验收记录（pending）——请对改动文件做静态代码检查"
                        "（lint/typecheck 或读码复核），随后调 step_done 并把检查命令与结论填入 verify 参数"
                    )
            else:
                message += "（未关联计划步骤，step_done 门禁不认此结果）"
            return ToolResult(success=True, message=message, data=data)

        fail_list = "、".join(c["id"] for c in (missing if cases else [])) or "（无）"
        _resume_hint = ""
        if metadata.get("resumable") and metadata.get("conv_id") and metadata.get("task_id"):
            _resume_hint = (
                f"；可带 resume={{conv_id: \"{metadata['conv_id']}\", task_id: \"{metadata['task_id']}\"}} "
                f"原地继续（第 {metadata.get('resume_count') or 1} 次续跑），"
                "或仅把失败用例再调一次 debug_test 新建子会话"
            )
        if str(envelope.get("original_result") or "").strip():
            _resume_hint += (
                "；data.original_result 为子会话循环阶段原文（补交契约替换时保留），"
                "可据此复核结论与失败原因"
            )
        if envelope.get("contract_invalid"):
            _raw_len = len(str(envelope.get("raw_result") or ""))
            return ToolResult(
                success=False,
                message=(
                    "子会话已产出内容但未按契约交卷（invalid_output_contract），"
                    f"结论原文已挂在 data.raw_result（{_raw_len} 字符，头尾保留）。"
                    "先读原文：其中的用例结论与命令证据可直接复用，"
                    "不要因为格式问题重跑整批" + _resume_hint
                ),
                data=data,
            )
        return ToolResult(
            success=False,
            message=(
                f"调试未全部通过（status={status}，未通过用例：{fail_list}）。"
                + _resume_hint
                + "；主模型自行小修后用 command 复跑验证亦可——"
                "修改后必须重新验收（step_done 门禁不放行过期记录）"
            ),
            data=data,
        )


def register_semantic_tasks() -> list[str]:
    """注册语义工具（tools/__init__.py 导入时调用；返回注册名列表）。"""
    from backend.tools import tool_registry

    added = []
    for tool in (
        ReadLargeFileTool(), VisionAnalyzeTool(),
        InstallPackageTool(), DownloadFileTool(),
        PlanReviewTool(), DebugTestTool(), ExploreTool(),
    ):
        if tool_registry.get(tool.name) is None:
            tool_registry.register(tool)
            added.append(tool.name)
    return added
