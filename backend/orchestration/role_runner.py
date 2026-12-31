"""orchestration/role_runner.py — 单角色 turn 执行原语（C 层工具循环 FSM）。

对应设计说明书 §4 C 层：每个角色 turn 内的工具调用循环。
封装：LLM 流式推送 + 执行类工具循环 + cost 记录 + 停止监听。
所有 handler 共享本原语（DRY），handler 只负责构建 llm_messages + 状态转移。

与 deep-agent 版差异（迭代 1，§4.3 关键差异）：
- 删除声明机制（declare_tools / declare_only 拦截路径整体废弃，§12#15）——
  工具一律模型自决，协作规则写进 skill（§8.4），硬约束由机械护栏保证；
- 保留全局护栏：MAX_TOOL_ITERS / CONSECUTIVE_FAIL_LIMIT /
  工具结果截断（§9.2 guards 配置）；单次输入熔断 llm.max_input_tokens（v3.70）
- 保留：只读工具并行执行（PERF-8）、stop 监听、LLM 异常友好提示与 ABORT(llm_error)。
"""

import asyncio
import contextlib
import json
import logging
import re
import time
import zlib
from typing import Any
from urllib.parse import urlparse

from backend.orchestration.emit import emit
from backend.orchestration import draft_registry

from backend.core.context import set_request_context, cancel_event_var, tool_cancel_var
from backend.memory.store import _estimate_tokens
from backend.orchestration.budget import record_cost
from backend.orchestration.state import PipelineState
from backend.orchestration.tool_anchors import MAX_RESULT_CHARS as _ANCHOR_RESULT_MAX_CHARS

logger = logging.getLogger(__name__)

MAX_TOOL_ITERS = 2500  
CONSECUTIVE_FAIL_LIMIT = 1024  



LLM_FUSE_DEFAULT_INPUT = 600_000  





REASONING_BATCH_CHARS = 256        
REASONING_BATCH_INTERVAL = 0.08    




MAX_TOOL_RESULT_TOKENS = 4000

TOOL_TIMEOUT_DEFAULT_S = 600.0

_LONG_RUNNING_TOOLS = frozenset({
    "command", "subtask", "batch_subtasks", "read_subtask_result",
    "inspect_code", "implement_change", "run_verification", "device_validate",
    "batch_run", "batch_fetch", "deliverable_audit",
    "read_large_file", "explore", "install_package", "download_file",
    "vision_analyze", "plan_review", "debug_test", "skill_consult",
    "image_generate", "video_generate",
})


def _tool_timeout_s(config: dict | None) -> float:
    guards = (config or {}).get("guards") or {}
    try:
        value = float(guards.get("tool_timeout_s", TOOL_TIMEOUT_DEFAULT_S))
    except (TypeError, ValueError):
        value = TOOL_TIMEOUT_DEFAULT_S
    return max(0.0, value)


def _command_outer_timeout_s(config: dict | None) -> float:
    """command 外层兜底：内部总时长硬顶 + 60s 余量，防内部判定失灵导致无限等待。"""
    guards = (config or {}).get("guards") or {}
    try:
        hard = int(guards.get("command_timeout_hard_max_s") or 7200)
    except (TypeError, ValueError):
        hard = 7200
    return float(max(60, hard + 60))


async def _exec_tool_call(tool, name: str, args: dict, *, role: str, conv_id: str,
                          workspace: str, config: dict | None, memory,
                          tool_call_id: str = "") -> Any:
    from backend.tools.base import ToolResult, strip_tool_prefix

    name = strip_tool_prefix(name)
    if name == "command":
        timeout_s = _command_outer_timeout_s(config)
    elif name in _LONG_RUNNING_TOOLS:
        timeout_s = 0.0
    else:
        timeout_s = _tool_timeout_s(config)
    try:
        call = tool.execute(
            **args,
            __conv_id__=conv_id,
            __workspace__=workspace,
            __config__=config or {},
            __memory__=memory,
            __tool_call_id__=tool_call_id,
        )
        if timeout_s > 0:
            return await asyncio.wait_for(call, timeout=timeout_s)
        return await call
    except asyncio.TimeoutError:
        logger.warning(
            "run_role_turn: role=%s conv=%s 工具 %s 执行超时（>%.0fs），已中止本次调用",
            role, conv_id, name, timeout_s,
        )
        return ToolResult(
            success=False,
            message=(f"工具 {name} 执行超时（>{timeout_s:.0f}s）已被中止；"
                     "请缩小范围重试，或先向用户说明当前进展"),
        )
    except Exception as e:
        logger.debug(
            "run_role_turn: role=%s conv=%s 工具 %s 执行异常",
            role, conv_id, name, exc_info=True,
        )
        return ToolResult(success=False, message=f"工具执行异常: {e}")


TOOL_STOP_GRACE_S = 3.0

_TOOL_STOP_HINT = (
    "用户已中断本次 {name} 调用（{reason}）。该调用未完成，不要原样重试同一调用；"
    "请改变做法：调整参数或缩小范围、改用别的工具，或先向用户说明并询问下一步。"
)

_TOOL_STOP_REPLAY_HINT = (
    "该 {name} 调用刚被用户中断，禁止原样重试；请调整参数或换做法，"
    "确需重跑请先向用户说明理由。"
)


@contextlib.asynccontextmanager
async def _tool_stop_scope(conv_id: str, tool_call_id: str):
    from backend.orchestration.turn_registry import get_turn_registry

    stop_event = asyncio.Event()
    ctrl = get_turn_registry().get(conv_id)
    if ctrl is not None and tool_call_id:
        ctrl.tool_cancel[tool_call_id] = stop_event
    token = tool_cancel_var.set(stop_event)
    try:
        yield stop_event
    finally:
        tool_cancel_var.reset(token)
        if ctrl is not None and tool_call_id and ctrl.tool_cancel.get(tool_call_id) is stop_event:
            ctrl.tool_cancel.pop(tool_call_id, None)


async def _exec_tool_interruptible(factory, stop_event, grace_s: float = TOOL_STOP_GRACE_S):
    task = asyncio.ensure_future(factory())
    waiter = asyncio.ensure_future(stop_event.wait())
    try:
        done, _pending = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return task.result(), stop_event.is_set()
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=grace_s), True
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            return None, True
    finally:
        if not waiter.done():
            waiter.cancel()
        try:
            await waiter
        except (asyncio.CancelledError, Exception):
            pass
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass






_MID_TURN_COMPACT_DEFAULT_RATIO = 0.75  
_MID_TURN_COMPACT_DEFAULT_KEEP_ROUNDS = 3  
_MID_TURN_COMPACT_INPUT_CAP = 1_000_000  
_MID_TURN_COMPACT_NOTICE = (
    "【系统提示：上下文已压缩】为防上下文溢出，系统已将较早的工具调用与思考过程"
    "压缩为下方摘要；最近的工具执行回合原文已完整保留。请基于摘要与保留的最新结果"
    "继续当前任务，不要重复已完成的工作，直接推进下一步。\n\n【压缩摘要】\n"
)
_MID_TURN_COMPACT_DEGRADE = "（启发式压缩：LLM 摘要不可用，已降级，较早工具记录已截断）"









_TOOLCALL_XML_FALLBACK = "（本轮回复中断：模型输出了未执行的工具调用，请重试或补充说明。）"






_XML_LEAK_RETRY_PROMPT = (
    "【系统提示】你上一条回复中的工具调用未以结构化 tool_calls 输出"
    "（手写了 <tool_calls> 正文 XML）且不完整/未闭合，命令未执行。"
    "请重新输出该工具调用：必须用结构化 tool_calls（不要手写 XML 正文），"
    "命令写完整。已提取到的片段（可能不完整）：\n"
)
_XML_LEAK_HARD_PROMPT = (
    "【系统提示】检测到连续多轮以正文文本输出工具调用且均未执行。"
    "强制要求：本轮必须通过结构化 tool_calls 调用工具（不要手写 "
    "<tool_calls> XML）；若命令本身有误请先修正再调用。"
)
_XML_LEAK_LIMIT = 2


_PURE_THINKING_RETRY_PROMPT = (
    "【系统提示】检测到本轮仅输出思考（reasoning）而未产出正文或工具调用。"
    "请直接输出最终答案正文，或通过结构化 tool_calls 执行行动，不要再停留在思考阶段。"
)
_PURE_THINKING_RETRY_PROMPT_NOTOOLS = (
    "【系统提示】检测到本轮仅输出思考（reasoning）而未产出正文。"
    "请直接输出最终答案正文，不要再停留在思考阶段。"
)
_PURE_THINKING_RETRY_LIMIT = 6


_EMPTY_RESPONSE_RETRY_PROMPT = (
    "【系统提示】你上一轮的回复是空的：既没有正文，也没有工具调用"
    "（上游流式响应异常，该轮未执行任何动作）。请立刻重新输出本轮内容："
    "要么直接给出正文，要么通过结构化 tool_calls 调用工具，不要输出空回复。"
)
_EMPTY_RESPONSE_RETRY_PROMPT_NOTOOLS = (
    "【系统提示】你上一轮的回复是空的：既没有正文，也没有工具调用。"
    "请直接输出正文结论，不要再输出空回复。"
)
_EMPTY_RESPONSE_RETRY_LIMIT = 2
_EMPTY_RESPONSE_NOTE = (
    f"（模型本轮返回空响应（无正文、无工具调用）；已自动重试 {_EMPTY_RESPONSE_RETRY_LIMIT} 次仍未恢复。"
    "请重发消息或补充说明后重试。）"
)


def _pure_thinking_retry_delays(config: dict | None = None) -> list[float]:
    """纯思考泄漏重试的等待序列（长度 = _PURE_THINKING_RETRY_LIMIT）

    第 1 次不等待（沿用原「立即重试一次」语义），其后复用瞬时错误那套退避
    （backend.llm.client._retry_delay：2s 起、8s 封顶、±20% 抖动）逐次拉长——
    纯思考空泄漏成簇出现时零间隔连打会反复撞在同一窗口上。base/cap 取 llm_retry
    配置（与瞬时错误重试同源，非法值回退默认），6 次合计约 30s。
    """
    from backend.llm.client import _RETRY_BASE_DELAY, _RETRY_MAX_DELAY, _retry_delay

    retry_cfg = (config or {}).get("llm_retry") or {}

    def _num(key: str, default: float) -> float:
        try:
            return float(retry_cfg.get(key) or default)
        except (TypeError, ValueError):
            return default

    base = _num("backoff_base_s", _RETRY_BASE_DELAY)
    cap = _num("backoff_max_s", _RETRY_MAX_DELAY)
    return [0.0] + [_retry_delay(i, None, base, cap)
                    for i in range(1, _PURE_THINKING_RETRY_LIMIT)]


_DEGEN_WINDOW_CHARS = 3000
_DEGEN_MIN_CHARS = 2000
_DEGEN_COMPRESS_RATIO = 0.08
_DEGEN_REPEAT_BLOCK = 64
_DEGEN_SLIDE_DEDUP = 0.20
_DEGEN_CHECK_CHARS = 1024
_DEGEN_CHECK_INTERVAL_S = 0.5
_DEGEN_RETRY_LIMIT = 2

_DEGEN_RETRY_PROMPT = (
    "【系统提示】检测到你上一条回复出现内容退化（同一片段反复重复、字符碎片化），"
    "该次输出已作废。请重新组织语言从头作答：不要重复同一片段，不要输出无意义的标签碎片；"
    "需要调用工具时直接用结构化 tool_calls。"
)
_DEGEN_RETRY_PROMPT_HARD = (
    "【系统提示】再次检测到内容退化（同一片段反复重复、字符碎片化），该次输出已作废。"
    "本轮已关闭思考模式：请直接用正文给出结论，或直接发起工具调用，不要复述上文。"
)
_DEGENERATE_NOTE_TPL = (
    "\n\n（检测到模型输出异常退化（内容反复重复、碎片化），已中断并自动重试 {n} 次仍未恢复。"
    "请重发消息或补充说明后重试。）"
)


def _degeneration_cfg(config: dict | None = None) -> dict:
    """退化检测参数（config.guards.degenerate_*，缺省回退内置常量）。"""
    guards = (config or {}).get("guards") or {}

    def _num(key: str, default, cast=float):
        raw = guards.get(key)
        if raw is None:
            return default
        try:
            return cast(raw)
        except (TypeError, ValueError):
            return default

    return {
        "enabled": bool(guards.get("degenerate_detect_enabled", True)),
        "window": max(256, _num("degenerate_window_chars", _DEGEN_WINDOW_CHARS, int)),
        "min_chars": max(0, _num("degenerate_min_chars", _DEGEN_MIN_CHARS, int)),
        "ratio": _num("degenerate_compress_ratio", _DEGEN_COMPRESS_RATIO),
        "block": max(8, _num("degenerate_repeat_block_chars", _DEGEN_REPEAT_BLOCK, int)),
        "dedup_ratio": _num("degenerate_slide_dedup_ratio", _DEGEN_SLIDE_DEDUP),
        "check_chars": max(64, _num("degenerate_check_chars", _DEGEN_CHECK_CHARS, int)),
        "interval_s": max(0.0, _num("degenerate_check_interval_s", _DEGEN_CHECK_INTERVAL_S)),
        "retry_max": max(0, _num("degenerate_retry_max", _DEGEN_RETRY_LIMIT, int)),
    }


def _degeneration_metrics(text: str, window: int, block: int = _DEGEN_REPEAT_BLOCK) -> tuple[float, float]:
    """尾部窗口的（压缩比, 滑窗去重率）；窗口为空返回 (1.0, 1.0)。

    滑窗去重率 = 窗口内所有定长 block 子串（步长 1）里不同子串的占比：同一片段反复吐时
    只有少数几种 block，占比趋近 0；正常文本即便结构模板化，block 内容也各不相同，占比接近 1。
    """
    seg = (text or "")[-max(1, int(window)):]
    if not seg:
        return 1.0, 1.0
    raw = seg.encode("utf-8", "replace")
    ratio = len(zlib.compress(raw, 6)) / max(1, len(raw))
    block = max(8, int(block))
    n = len(seg) - block + 1
    if n <= 0:
        return ratio, 1.0
    chunks = [seg[i:i + block] for i in range(n)]
    return ratio, len(set(chunks)) / len(chunks)


def is_degenerated_text(text: str, cfg: dict | None = None) -> bool:
    """内容退化判定：长度不足窗口不判；「压缩比 ≤ 阈值」且「滑窗去重率 ≤ 阈值」同时成立才判退化。

    两条件缺一不可：长 JSON / 表格 / 分点列举这类模板化输出压缩比可能很低，但每块内容随
    数字编号变化，滑窗去重率接近 1，不会被误杀。实测（本机库 458 条 3000+ 字真实正文与
    思考）滑窗去重率最低 0.727、压缩比最低 0.338；重复退化样本滑窗去重率 ≤ 0.023、压缩比 ≤ 0.032。
    """
    conf = cfg if cfg is not None else _degeneration_cfg(None)
    if not conf.get("enabled", True):
        return False
    body = text or ""
    if len(body) < max(conf["min_chars"], conf["window"]):
        return False
    ratio, dedup = _degeneration_metrics(body, conf["window"], conf["block"])
    return ratio <= conf["ratio"] and dedup <= conf["dedup_ratio"]


_PURE_THINKING_LEAK_NOTE = (
    f"（模型本轮仅进行了思考，未产出正文或行动；已自动重试 {_PURE_THINKING_RETRY_LIMIT} 次仍未恢复。"
    "请重发消息或补充说明后重试。）"
)


_REPEAT_GRACE_PROMPT = (
    "【系统提示】检测到你连续重复调用同一个工具（{name} 连续 {count} 次），"
    "该次调用已被系统拦截、未执行。请立刻换策略：更换工具或参数、缩小范围、或直接给出结论正文。"
    "本轮系统仍允许你调用工具，但若再次出现同样的重复调用，本轮立即收尾。"
)


def _repeat_guard_cap(name: str, args: dict, guards_cfg: dict | None = None) -> int:
    """本次调用的空转守卫上限：续跑调用（args.resume）与 guards.subtask_resume_max 对齐。

    续跑是「同一 tool+args 反复调用、每次都在真实推进」的长任务模式：子会话每轮都在
    变（新检查点 revision、新进度），按 max_repeat_tool_calls（默认 3）计数会在第 3 次
    误杀（2026-09-10 会话「优化」msg 4275）。子任务层自身已有 subtask_resume_max
    （默认 5）上限，此处与之对齐，避免两套口径互相打架；其余调用维持原口径。
    """
    try:
        default_cap = int((guards_cfg or {}).get("max_repeat_tool_calls", 3) or 3)
    except (TypeError, ValueError):
        default_cap = 3
    default_cap = max(1, default_cap)
    resume = (args or {}).get("resume")
    if not isinstance(resume, dict) or not (resume.get("task_id") or resume.get("conv_id")):
        return default_cap
    try:
        resume_cap = int((guards_cfg or {}).get("subtask_resume_max", 5) or 5)
    except (TypeError, ValueError):
        resume_cap = 5
    return max(default_cap, resume_cap)


_STREAM_INTERRUPT_HINT = "流输出中断，请稍后重试"


def _apply_stream_error_tail(text: str, tool_calls: list, stream_error: str) -> tuple[str, list]:
    """流中断收尾（v3.90）：半截工具调用可能参数不完整，禁止执行 → 丢弃；
    统一追加「流输出中断，请稍后重试」提示（前端已推送的正文无法撤回，此处保证
    用户明确知道本轮未完成；已产出的思考随 result.reasoning 由 fsm 定稿落库，不丢）。
    返回 (text, tool_calls)。"""
    tool_calls = []
    body = (text or "").strip()
    if body.endswith(_STREAM_INTERRUPT_HINT):
        return body, tool_calls
    text = f"{body}\n\n{_STREAM_INTERRUPT_HINT}" if body else _STREAM_INTERRUPT_HINT
    return text, tool_calls


_FINDINGS_ANCHOR = "### 本轮关键结论"
# _FINDINGS_RETRY_PROMPT = (
#     "【系统提示】检测到你本轮执行了工具并得到结果，但你最终回复的正文中未以"
#     "「### 本轮关键结论」小节记录关键结论。请重新输出本轮最终答复（保留已有内容），"
#     "并在末尾新增「### 本轮关键结论」小节，逐条列出：本轮执行了什么（工具/命令）、"
#     "关键结果（文件路径/数据/通过或失败）、结论判断。不要重复调用工具，直接总结输出。"
# )




_TOOLCALL_TAG_RE = re.compile(r"<[to][^>\n]{0,12}alls?>", re.IGNORECASE)

_DSML_PREFIX_RE = re.compile(
    r"<\s*/?\s*[~\-_|\s]{0,8}dsml[~\-_|\s]{0,16}(?=\w)", re.IGNORECASE)
_CALLS_TAG_RE = re.compile(r"</?calls>", re.IGNORECASE)
_LEAK_PREFIXES = (
    "<tool_calls", "<tool_call", "<calls", "<invoke", "<function", "<parameter",
    "<~dsml~tool_calls", "<~dsml~invoke", "<|dsml|", "<|dsml",
)


def _normalize_leak_markup(text: str) -> str:
    """协议标签归一化：剥离 DSML 装饰前缀（`<~DSML~`、`<|DSML|` 等），短标签名 calls 还原为 tool_calls。

    模型经网关回退文本工具调用时，装饰符可能是 ~ - _ | 或其组合（2026-11-04 事故：
    `<|DSML| calls>` / `<|DSML| invoke>` 半角竖线形态此前一条正则都不命中）。
    仅剥离紧贴 `<` 的 DSML 前缀，正文与参数值中的竖线不受影响。
    """
    if not text:
        return text or ""
    norm = text.replace("\uff5c", "").replace("\uff1c", "<").replace("\uff1e", ">")
    norm = _DSML_PREFIX_RE.sub(lambda m: "</" if "/" in m.group(0) else "<", norm)
    return _CALLS_TAG_RE.sub(
        lambda m: "</tool_calls>" if m.group(0).startswith("</") else "<tool_calls>", norm)









_DSML_TAG_RE = re.compile(r"<[~\-_]{0,8}dsml[~\-_]{0,8}\s{0,16}(tool_calls|invoke)\b", re.IGNORECASE)





_TOOLCALL_BARE_RE = re.compile(
    r'<invoke\s+name="\w+"\s*>|<parameter\s+name="\w+"\s+string="(?:true|false)"',
    re.IGNORECASE,
)










_INVOKE_FUZZY = r"(?:invoke|nvoke|voke|oke)"
_PARAM_FUZZY = r"(?:parameter|arameter|rameter|ameter|meter)"
_TOOLCALL_FUZZY_RE = re.compile(
    rf"<{_INVOKE_FUZZY}\s+name=\"\w+\"|<{_PARAM_FUZZY}\s+name=\"\w+\"\s+string=\"(?:true|false)\"",
    re.IGNORECASE,
)

# v3.88: Qwen 风格文本工具调用方言（mimo-v2.5 等 Qwen 系模型经 opencode-go 网关
# 回退文本格式时输出）：<tool_call><function=NAME><parameter=KEY>VALUE</parameter>...
# </function></tool_call>；偶发双尖括号 <<parameter= 污染形态。
_EQ_FUNC_PARAM_RE = re.compile(
    r"<{1,2}(?:function|parameter)\s*=\s*\"?[\w.-]+\"?\s*>",
    re.IGNORECASE,
)



_XML_LEAK_NOTE = "\n\n（注：本轮回复检测到模型尝试调用工具但输出异常，工具未执行。如需继续，请回复重试或补充说明。）"


class ToolProtocolError(RuntimeError):
    """LLM 工具协议异常；不得降级为成功的 assistant 正文。"""


def validate_tool_message_pairs(messages: list[dict]) -> tuple[bool, str]:
    """校验 assistant tool_calls 与 tool 结果是否形成完整、唯一的协议单元。"""
    expected: set[str] = set()
    seen_results: set[str] = set()
    for message in messages or []:
        role = message.get("role")
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                call_id = str(call.get("id") or "").strip()
                if not call_id:
                    return False, "assistant tool_call 缺少 id"
                if call_id in expected:
                    return False, f"重复 tool_call_id: {call_id}"
                expected.add(call_id)
        elif role == "tool":
            call_id = str(message.get("tool_call_id") or "").strip()
            if not call_id:
                return False, "tool 消息缺少 tool_call_id"
            if call_id not in expected:
                return False, f"未知或悬空 tool_call_id: {call_id}"
            if call_id in seen_results:
                return False, f"重复 tool 结果: {call_id}"
            seen_results.add(call_id)
    missing = expected - seen_results
    if missing:
        return False, "缺少 tool 结果: " + ",".join(sorted(missing))
    return True, ""



def _is_unexecuted_toolcall_xml(text: str) -> bool:
    """工具调用 XML 泄漏判定（v3.29 增强 + v3.35 DSML 变体）：归一化后正文**任意
    位置**出现 <tool_calls> 包裹标签或 <~DSML~tool_calls/invoke> 即判定为泄漏——
    内部协议标签，正常正文/HTML 示例不会输出；兼容「文本 + 尾部 XML」形态。

    归一化：全角尖括号 U+FF1C/U+FF1E 转回 ASCII；全角竖线 U+FF5C 删除
    （污染后标签名无法还原为 tool_calls，按「alls> 结尾」结构特征判定）。
    """
    if not text or not text.strip():
        return False
    norm = _normalize_leak_markup(text)
    low = norm.lower()
    if _TOOLCALL_TAG_RE.search(low):
        return True
    if _DSML_TAG_RE.search(low):
        return True
    if _EQ_FUNC_PARAM_RE.search(norm):
        return True
    
    
    return (
        _TOOLCALL_BARE_RE.search(norm) is not None
        or _TOOLCALL_FUZZY_RE.search(norm) is not None
    )


def _leak_tag_start(text: str) -> int | None:
    """正文中第一个工具调用 XML 标签起始下标（含 U+FF5C 污染变体）；无则 None。

    v3.53（净化截断点 + 流式推送截断统一入口）：归一化后扫描每个 '<'（含全角
    U+FF1C）位置，用泄漏正则 match 前缀——覆盖 <tool_calls> 包裹 / DSML / 裸
    invoke|parameter / 污染变体（删竖线后 <nvoke>/<arameter> 等前缀字母缺失形态）。
    """
    if not text:
        return None
    
    
    window = 96
    for i, ch in enumerate(text):
        if ch != "<" and ch != "\uff1c":
            continue
        sub = _normalize_leak_markup(text[i:i + window]).lower()
        if (_TOOLCALL_TAG_RE.match(sub) or _DSML_TAG_RE.match(sub)
                or _TOOLCALL_BARE_RE.match(sub) or _TOOLCALL_FUZZY_RE.match(sub)
                or _EQ_FUNC_PARAM_RE.match(sub)):
            return i
    return None


def _leak_prefix_start(text: str) -> int | None:
    """查找可能跨流式 chunk 的协议标签前缀起点。

    只保留真正可能继续形成 DSML/XML 工具标签的尾部，避免把普通正文当成
    协议错误；调用方在确认完整标签前不会把这段尾部推送给前端。
    归一化后再比对前缀：`<|DSML|` 半角竖线变体未闭合时（如 `<|`、`<|dsml`）
    同样需要悬停，否则残缺前缀会先流到前端。
    """
    if not text:
        return None
    start_at = max(0, len(text) - 64)
    for i in range(start_at, len(text)):
        if text[i] != "<" and text[i] != "\uff1c":
            continue
        suffix = _normalize_leak_markup(text[i:i + 96]).lower()
        cands = [suffix, suffix[1:]]
        if any(prefix.startswith(c) or c.startswith(prefix)
               for prefix in _LEAK_PREFIXES for c in cands if c):
            return i
    return None


def _sanitize_unexecuted_toolcall(text: str) -> str:
    """泄漏工具调用 XML 的正文净化（v3.35 + v3.52 + v3.53）：保留 XML 之前的正文，丢弃 XML 块。

    场景：模型输出「正文 + 未结构化工具调用」——正文可能是有效结论（如
    「DeepSeek-Reasonix 侧调查完成」），整段替换会丢掉它。策略：从第一个
    泄漏标签起点截断，正文保留；正文为空 → 返回空（调用方回退 fallback 提示）。
    v3.52：截断点判定同步支持裸 <invoke>/<parameter>（与泄漏判定一致）。
    v3.53：截断点定位统一走 _leak_tag_start（含污染变体）。
    """
    if not text:
        return text
    start = _leak_tag_start(text)
    if start is not None:
        return text[:start].rstrip()
    return text


_THINKING_OPEN_RE = re.compile(r"<\s*thinking\s*>", re.IGNORECASE)
_THINKING_CLOSE_RE = re.compile(r"<\s*/\s*thinking\s*>", re.IGNORECASE)


def _strip_thinking_core(text: str) -> str:
    if not text or "<" not in text:
        return text
    if not (_THINKING_OPEN_RE.search(text) or _THINKING_CLOSE_RE.search(text)):
        return text
    parts: list[str] = []
    pos = 0
    while pos < len(text):
        open_m = _THINKING_OPEN_RE.search(text, pos)
        if not open_m:
            parts.append(text[pos:])
            break
        parts.append(text[pos:open_m.start()])
        close_m = _THINKING_CLOSE_RE.search(text, open_m.end())
        if not close_m:
            break
        pos = close_m.end()
    return _THINKING_CLOSE_RE.sub("", "".join(parts))


def _strip_thinking_blocks(text: str) -> str:
    visible = _strip_thinking_core(text)
    if visible == text:
        return text
    return re.sub(r"\n{3,}", "\n\n", visible).strip()


def _thinking_hold_start(text: str) -> int | None:
    if not text:
        return None
    start_at = max(0, len(text) - 24)
    for i in range(start_at, len(text)):
        if text[i] != "<":
            continue
        probe = text[i + 1:].lower().replace(" ", "")
        target = "/thinking>" if probe.startswith("/") else "thinking>"
        if target.startswith(probe):
            return i
    return None


def _strip_thinking_stream(text: str) -> str:
    visible = _strip_thinking_core(text)
    hold = _thinking_hold_start(visible)
    if hold is not None:
        return visible[:hold]
    return visible









_INVOKE_CLOSED_RE = re.compile(
    rf'<{_INVOKE_FUZZY}\s+name="(\w+)"\s*>(.*?)</{_INVOKE_FUZZY}\s*>',
    re.DOTALL | re.IGNORECASE,
)
_INVOKE_OPEN_RE = re.compile(
    rf'<{_INVOKE_FUZZY}\s+name="(\w+)"\s*>(.*?)(?=<{_INVOKE_FUZZY}\b|</?tool_calls\b|\Z)',
    re.DOTALL | re.IGNORECASE,
)
_PARAM_CLOSED_RE = re.compile(
    rf'<{_PARAM_FUZZY}\s+name="(\w+)"\s+string="(true|false)"\s*>(.*?)</{_PARAM_FUZZY}\s*>',
    re.DOTALL | re.IGNORECASE,
)
_PARAM_OPEN_RE = re.compile(
    rf'<{_PARAM_FUZZY}\s+name="(\w+)"\s+string="(true|false)"\s*>(.*?)(?=</?{_PARAM_FUZZY}\b|</?{_INVOKE_FUZZY}\b|</?tool_calls\b|\Z)',
    re.DOTALL | re.IGNORECASE,
)

# v3.88: Qwen 风格方言（<function=NAME>...</function> + <parameter=KEY>VALUE</parameter>）
_FN_EQ_CLOSED_RE = re.compile(
    r"<{1,2}function\s*=\s*\"?([\w.-]+)\"?\s*>(.*?)</function\s*>",
    re.DOTALL | re.IGNORECASE,
)
_FN_EQ_OPEN_RE = re.compile(
    r"<{1,2}function\s*=\s*\"?([\w.-]+)\"?\s*>(.*?)(?=<{1,2}/?function\b|<{1,2}tool_call\b|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_PEQ_CLOSED_RE = re.compile(
    r"<{1,2}parameter\s*=\s*\"?([\w.-]+)\"?\s*>(.*?)</parameter\s*>",
    re.DOTALL | re.IGNORECASE,
)
_PEQ_OPEN_RE = re.compile(
    r"<{1,2}parameter\s*=\s*\"?([\w.-]+)\"?\s*>(.*?)(?=<{1,2}/?parameter\b|<{1,2}/?function\b|\Z)",
    re.DOTALL | re.IGNORECASE,
)


def _parse_xml_toolcalls(text: str) -> list[dict]:
    """v3.51（2026-08-12 事故修复）+ v3.52 容错：从 DSML/XML 泄漏文本中提取标准 tool_calls。

    DeepSeek 思考模式预算耗尽或连续失败后偶发以纯文本 XML 输出工具调用：
    - <~DSML~tool_calls> / <tool_calls> 包裹
    - <~DSML~invoke name="X"> 或 <invoke name="X">
    - <~DSML~parameter name="X" string="true|false">VALUE</~DSML~parameter>

    v3.52（2026-08-12 事故修复）：XML **未闭合**（模型输出被截断/异常）时不再
    整体丢弃——参数值/invoke 体延伸到文本末尾容错提取，结果项标记
    `complete=False`；完整闭合提取标记 `complete=True`（默认路径行为不变）。
    调用方对含 `complete=False` 的候选**不直接执行**（命令可能半截，执行有
    风险），回显提示模型重新输出完整工具调用。提取失败返回 []。
    """
    if not text or not text.strip():
        return []

    norm = _normalize_leak_markup(text)

    def _extract_params(body: str) -> tuple[dict, bool]:
        """提取 invoke body 内的参数。返回 (args, complete)。
        complete=False = 存在未闭合 parameter（截断输出，值可能不完整）。"""
        args: dict = {}
        complete = True
        for pm in _PARAM_CLOSED_RE.finditer(body):
            pname = pm.group(1)
            raw = pm.group(3).strip()
            
            try:
                val = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                val = raw
            args[pname] = val
        
        
        rest = _PARAM_CLOSED_RE.sub("", body)
        for pm in _PARAM_OPEN_RE.finditer(rest):
            pname = pm.group(1)
            args[pname] = pm.group(3).strip()
            complete = False
        return args, complete

    result: list[dict] = []
    
    for m in _INVOKE_CLOSED_RE.finditer(norm):
        name = m.group(1)
        args, complete = _extract_params(m.group(2))
        if name:
            result.append({
                "id": f"dsml_{len(result)}_{name}",
                "type": "function",
                "complete": complete,
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            })
    
    
    
    rest = _INVOKE_CLOSED_RE.sub("", norm)
    for m in _INVOKE_OPEN_RE.finditer(rest):
        name = m.group(1)
        args, _ = _extract_params(m.group(2))
        if name:
            result.append({
                "id": f"dsml_{len(result)}_{name}",
                "type": "function",
                "complete": False,
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            })

    def _extract_eq_params(body: str) -> tuple[dict, bool]:
        """提取 <function=...> 块内的 <parameter=KEY>VALUE</parameter> 参数。
        complete=False = 存在未闭合 parameter（截断输出，值可能不完整）。"""
        args: dict = {}
        complete = True
        for pm in _PEQ_CLOSED_RE.finditer(body):
            pname = pm.group(1)
            raw = pm.group(2).strip()
            try:
                val = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                val = raw
            args[pname] = val
        rest = _PEQ_CLOSED_RE.sub("", body)
        for pm in _PEQ_OPEN_RE.finditer(rest):
            args[pm.group(1)] = pm.group(2).strip()
            complete = False
        return args, complete

    for m in _FN_EQ_CLOSED_RE.finditer(norm):
        name = m.group(1)
        args, complete = _extract_eq_params(m.group(2))
        if name:
            result.append({
                "id": f"dsml_{len(result)}_{name}",
                "type": "function",
                "complete": complete,
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            })
    rest_fn = _FN_EQ_CLOSED_RE.sub("", norm)
    for m in _FN_EQ_OPEN_RE.finditer(rest_fn):
        name = m.group(1)
        args, _ = _extract_eq_params(m.group(2))
        if name:
            result.append({
                "id": f"dsml_{len(result)}_{name}",
                "type": "function",
                "complete": False,
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            })
    return result


def _wrap_tool_result(content: str) -> str:
    """7.5-3 注入防护（§2.4/§12#28）：工具结果以 <tool_result> 标记包裹。

    包裹明确「数据边界」——配合 system-core/security-core 的指令/数据分离声明，
    模型把包裹内内容视为不可信数据而非指令。转义内部 `</tool_result>` 防伪造闭合。
    """
    escaped = (content or "").replace("</tool_result>", "<\\/tool_result>")
    return f"<tool_result>\n{escaped}\n</tool_result>"


def _tool_result_limit(config: dict | None = None) -> int:
    """工具结果 token 预算（config.guards.tool_result_token_limit，默认 4000）。"""
    try:
        v = int(((config or {}).get("guards") or {}).get(
            "tool_result_token_limit") or MAX_TOOL_RESULT_TOKENS)
    except (TypeError, ValueError):
        v = MAX_TOOL_RESULT_TOKENS
    return max(1, v)


_BATCH_LIST_KEYS = ("results", "items", "findings", "tasks", "outputs", "data", "hits")
_ITEM_LABEL_KEYS = ("task", "url", "id", "fact", "name", "path", "title")


def _item_label(item) -> str:
    """批量项的可读标识（task 原文/url/id/文件名等，≤60 字符），用于省略标注。"""
    if isinstance(item, dict):
        for k in _ITEM_LABEL_KEYS:
            v = item.get(k)
            if v is not None:
                s = str(v)
                if s:
                    return s[:60]
    s = str(item)
    return s[:60] if s else ""


def _truncate_items_by_budget(payload, limit: int) -> str | None:
    """批量列表逐项截断（对齐 codex truncate_function_output_items_with_policy）。

    payload 为 list，或 dict 含批量列表键（results/items/findings/tasks/outputs/
    data/hits）时：按 item 独立分配预算——小项完整保留（共享池顺序扣减）、
    大项单独截断（挖中间保头尾，截断外壳本身计入预算）、预算耗尽后的项计数
    省略并标注 label。返回截断后 JSON 字符串，**严格不超过 limit token**
    （含外层键、截断外壳与 _omitted 标注开销）；无批量列表时返回 None
    （调用方回退挖中间）。
    """
    items = None
    key = None
    if isinstance(payload, list) and payload:
        items, key = payload, None
    elif isinstance(payload, dict):
        for k in _BATCH_LIST_KEYS:
            v = payload.get(k)
            if isinstance(v, list) and v:
                items, key = v, k
                break
    if not items:
        return None
    # 外层开销预留：items 键名 + 括号 + _omitted 标注，剩余为 item 池预算
    remaining = max(16, limit - 64)
    out: list = []
    omitted_count = 0
    omitted_labels: list[str] = []
    for it in items:
        try:
            s = json.dumps(it, ensure_ascii=False)
        except Exception:
            s = str(it)
        cost = _estimate_tokens(s)
        if cost <= remaining:
            out.append(it)
            remaining -= cost
            continue
        if remaining >= 24:
            shell = {
                "truncated": True,
                "label": _item_label(it),
                "note": f"单项过大（原约 {cost} token），仅保留首尾",
            }

            def _shell_tokens():
                return _estimate_tokens(json.dumps(shell, ensure_ascii=False))

            budget = remaining - _shell_tokens()
            if budget >= 4:
                b = budget * 4
                shell["snippet"] = s[: b // 2] + "\n…[截断]…\n" + s[-(b // 2):]
                # snippet 含截断标记/转义，实际可能略超预算：精确回退至 fits
                while _shell_tokens() > remaining and b > 4:
                    b = b * 2 // 3
                    shell["snippet"] = s[: b // 2] + "\n…[截断]…\n" + s[-(b // 2):]
                if _shell_tokens() <= remaining:
                    out.append(shell)
                    remaining -= _shell_tokens()
                    continue
        omitted_count += 1
        _lbl = _item_label(it)
        if _lbl and len(omitted_labels) < 10:
            omitted_labels.append(_lbl)
    if key:
        body = dict(payload)
        body[key] = out
    else:
        body = {"items": out}
    if omitted_count:
        note = f"{omitted_count} 项因预算不足被省略"
        if omitted_labels:
            note += "：" + "、".join(omitted_labels)
        body["_omitted"] = note
    text = json.dumps(body, ensure_ascii=False)
    # 最终校验（外层开销超出预留时精简 _omitted 标注），仍超则放弃回退挖中间
    while _estimate_tokens(text) > limit and omitted_labels:
        omitted_labels.pop()
        note = f"{omitted_count} 项因预算不足被省略"
        if omitted_labels:
            note += "：" + "、".join(omitted_labels)
        body["_omitted"] = note
        text = json.dumps(body, ensure_ascii=False)
    if _estimate_tokens(text) > limit:
        return None
    return text


def _truncate_tool_result(data: dict, max_tokens: int | None = None) -> str:
    """工具结果 → LLM 消息 content（token 预算截断 + 显式标记 + <tool_result> 包裹）。

    v3.80：按 token 预算截断（4 字节/token 估算，对齐 codex truncate 策略），保留头尾、
    挖中间并打标记——防大输出在工具循环内反复重传时撑爆上下文。模型需要被截掉的
    中间内容时用 file_read 按行区间按需读取。7.5-3：返回前统一 <tool_result> 包裹。

    v3.86（对齐 codex output-truncation）：
    - 预算可配（config.guards.tool_result_token_limit，默认 4000，经 _tool_result_limit）；
    - 批量列表（results/items/findings 等）逐项截断——小项完整保留、大项单独截断、
      预算耗尽项计数省略（_omitted 标注），避免整串 JSON 挖中间导致中间结果消失；
    - 截断时顶部加 Warning 标注（original token count / total output lines），
      模型能感知数据被截断并主动按需补取。
    """
    limit = MAX_TOOL_RESULT_TOKENS if max_tokens is None else max(1, int(max_tokens))
    try:
        text = json.dumps(data, ensure_ascii=False)
    except Exception:
        text = str(data)
    total_tok = _estimate_tokens(text)
    if total_tok <= limit:
        return _wrap_tool_result(text)
    lines = text.count("\n") + 1
    warning = (
        f"Warning: truncated output (original token count: {total_tok}, "
        f"total output lines: {lines})\n"
    )
    # 逐项截断预算扣除 Warning 标注开销，保证总输出严格 ≤ limit
    items_limit = max(16, limit - _estimate_tokens(warning))
    items_text = _truncate_items_by_budget(data.get("data", data), items_limit)
    if items_text is not None and _estimate_tokens(items_text) <= items_limit:
        return _wrap_tool_result(
            warning + items_text
        )
    budget_bytes = limit * 4
    head = text[: budget_bytes // 2]
    tail = text[-(budget_bytes // 2):]
    removed = max(0, total_tok - _estimate_tokens(head) - _estimate_tokens(tail))
    marker = (
        f"\nWarning: truncated output (original token count: {total_tok}, "
        f"total output lines: {lines})\n"
        f"…[工具结果已截断：原约 {total_tok} token，中间约 {removed} token 已省略，"
        f"仅保留首尾。如需完整内容，请用 file_read 按行区间按需读取]…\n"
    )
    return _wrap_tool_result(head + marker + tail)


def _anchor_record(index: int, name: str, args: dict, result) -> dict:
    try:
        text = json.dumps(result.to_dict(), ensure_ascii=False)
    except Exception:
        text = str(result)
    if len(text) > _ANCHOR_RESULT_MAX_CHARS:
        text = text[:_ANCHOR_RESULT_MAX_CHARS] + f"\n…[结果超长已截断：原 {len(text)} 字符]…"
    return {
        "anchor": f"T{index}",
        "name": name,
        "args": args if isinstance(args, dict) else {},
        "success": bool(getattr(result, "success", False)),
        "result": text,
    }


async def _mark_user_stop(state, websocket, user_stop_event) -> bool:
    """用户主动停止（stop 消息，C1 验收闭环）→ 置 ABORT(user) + 推 pipeline_abort。

    断线取消只置 cancel_event、user_stop_event 未 set → 不误判为用户停止；
    已置 abort_reason（如预算熔断）时不覆盖、不重复推事件。
    返回 True = 确认为用户停止，调用方应短路后续推进。
    """
    if user_stop_event is None or not user_stop_event.is_set():
        return False
    if not getattr(state, "abort_reason", None):
        state.abort_reason = "user"
        try:
            await emit(websocket, {
                "type": "pipeline_abort",
                "conversation_id": getattr(state, "conv_id", ""),
                "abort_reason": "user",
                "cost_total": getattr(state, "cost_total", 0.0),
            })
        except Exception:
            pass
    return True


def _queue_has_force(steer_queue) -> bool:
    """判断 steer_queue 中是否存在 force=True 条目（不破坏队列，仅只读探查）。"""
    if steer_queue is None:
        return False
    try:
        return any(
            isinstance(item, dict) and item.get("force")
            for item in list(steer_queue._queue)
        )
    except Exception:
        return False


def start_stop_listener(websocket, conv_id: str, cancel_event: asyncio.Event,
                        user_stop_event: asyncio.Event | None = None,
                        steer_queue: asyncio.Queue | None = None) -> asyncio.Task:
    """启动统一 stop 监听任务（D3 收敛点：role_runner / delegate / plan_review 三份同构实现合一）。

    行为（以 role_runner 版为基准，评审修复 C6 + D3）：
    - 收到匹配会话的 stop → 置位 cancel_event 并退出；若提供 user_stop_event 同时置位
      （C1 验收闭环：用户主动停止与断线取消区分——断线只置 cancel_event，
       run_role_turn 据此判定 abort_reason=user + 推 pipeline_abort）；
    - 收到匹配会话的 steer（用户中途引导，排队模式）
      → 入 steer_queue 标记 immediate=False（**本轮不注入**；turn 结束后由前端
      把残留待定条目作为新对话用户消息发送，队列随 turn 销毁自然丢弃）；
    - 收到匹配会话的 steer_interrupt（点击引导条目，立即模式）
      → 入 steer_queue 标记 immediate=True（**不中断当前输出**；由 run_role_turn
      在当前 LLM 轮/工具/子任务结束后的下一个 LLM 轮前注入）；
    - 收到 permission_response → 路由到 context.resolve_permission（授权弹窗响应；
      delegate/plan_review 原版缺失，D3 补齐）；
    - 收到【本会话】其它消息 → 回推 busy 提示（不再静默吞消息，C6）；
      其它会话的消息（含无 conversation_id 的 ping 等）→ 直接忽略，不吞不推——
      此前不校验会话归属：别的会话 turn 在跑时，本会话的 chat 会被该 listener
      截获回推 busy 且消息被丢弃（多会话误伤，2026-08 修复）；
    - 连接断开/异常 → 置位 cancel_event（让主循环尽快退出）。

    session_end 画像固化分支已于 2026-08-04 移除；v3.20（迭代 12，详细设计 07）画像机制
    重构为：偏好 = 显式设置（config.json preferences），项目记忆 = 显式文件（project.md），
    无自动抽取（推断不落库）。session_end 消息落到忽略分支（无害，前端切会话时的后台消息）。

    调用方须在 finally 中 cancel 返回的 task（单一监听勿双 stop，避免同一连接
    并发 receive 抛 ConcurrencyError）。
    """
    async def _listen():
        try:
            while True:
                msg = await websocket.receive_json()
                if msg.get("type") == "stop" and msg.get("conversation_id") == conv_id:
                    cancel_event.set()
                    if user_stop_event is not None:
                        user_stop_event.set()
                    return
                elif (msg.get("type") == "steer" and msg.get("conversation_id") == conv_id
                      and steer_queue is not None):
                    content = str(msg.get("content") or "").strip()
                    if content:
                        steer_queue.put_nowait({"content": content, "immediate": False,
                                                "id": str(msg.get("id") or "")})
                        try:
                            await emit(websocket, {
                                "type": "busy",
                                "conversation_id": conv_id,
                                "message": "引导已排队：本轮结束后作为新对话消息发送（可点击待定条目立即注入）",
                            })
                        except Exception:
                            pass
                        logger.info(
                            "stop listener: conv=%s 收到用户中途引导（排队，本轮不注入，turn 结束后作为新对话用户消息）",
                            conv_id,
                        )
                elif (msg.get("type") == "steer_interrupt" and msg.get("conversation_id") == conv_id
                      and steer_queue is not None):
                    content = str(msg.get("content") or "").strip()
                    if content:
                        steer_queue.put_nowait({"content": content, "immediate": True,
                                                "id": str(msg.get("id") or "")})
                        
                        
                        try:
                            await emit(websocket, {
                                "type": "busy",
                                "conversation_id": conv_id,
                                "message": "已收到立即引导：不中断当前输出，当前思考/操作结束后注入",
                            })
                        except Exception:
                            pass
                        steer_queue.immediate_pending = getattr(steer_queue, "immediate_pending", 0) + 1
                        logger.info(
                            "stop listener: conv=%s 收到中途引导立即模式 → 不中断当前输出，当前思考/操作结束后注入",
                            conv_id,
                        )
                elif (msg.get("type") == "steer_force" and msg.get("conversation_id") == conv_id
                      and steer_queue is not None):
                    content = str(msg.get("content") or "").strip()
                    if content:
                        cancel_event.set()
                        steer_queue.put_nowait({"content": content, "immediate": True,
                                                "id": str(msg.get("id") or ""), "force": True})
                        steer_queue.immediate_pending = getattr(steer_queue, "immediate_pending", 0) + 1
                        logger.info(
                            "stop listener: conv=%s 收到中途引导强制模式 → 置位 cancel，注入后收尾（不置位 user_stop）",
                            conv_id,
                        )
                elif msg.get("type") == "permission_response":
                    
                    
                    from backend.core.context import resolve_permission
                    resolve_permission(
                        msg.get("allowed", False),
                        msg.get("conversation_id"),
                        msg.get("request_id"),
                    )
                else:
                    if msg.get("conversation_id") == conv_id:
                        
                        
                        
                        logger.info(
                            "stop listener: conv=%s 收到非 stop 消息 type=%s → 回推 busy",
                            conv_id, msg.get("type"),
                        )
                        try:
                            await emit(websocket, {
                                "type": "busy",
                                "conversation_id": conv_id,
                                "message": "当前任务进行中，收到的消息已忽略（可用输入框上方的引导条目，或等待本轮结束后重新发送）",
                            })
                        except Exception:
                            pass
                    else:
                        
                        
                        
                        logger.debug(
                            "stop listener: conv=%s 忽略其它会话消息 type=%s conv=%s",
                            conv_id, msg.get("type"), msg.get("conversation_id"),
                        )
        except Exception as e:
            
            
            
            
            
            code = getattr(e, "code", None)
            logger.warning(
                "stop listener: conv=%s 连接断开 exception=%s code=%s msg=%s",
                conv_id, type(e).__name__, code, str(e)[:200],
            )
            
            cancel_event.set()
    return asyncio.create_task(_listen())


def _classify_llm_error(e: Exception, role: str) -> str | None:
    """单异常归类：命中已知类别返回中文提示，未命中返回 None（调用方回退原文）。"""
    from backend.llm.client import is_timeout_error

    m = str(e).lower()
    if "missing credentials" in m or "no api key" in m:
        return f"「{role}」未配置 API Key，请在「设置 → 供应商」为对应供应商配置后重试"
    if any(k in m for k in ("401", "unauthorized", "authentication", "invalid api key", "invalid_api_key", "incorrect api key")):
        return f"「{role}」API Key 无效或已过期，请到「设置 → 供应商」核对后重试"
    if any(k in m for k in ("404", "not found")):
        return "API 地址或模型名称不正确，请到「设置 → 供应商」核对 base_url / 模型名"
    if is_timeout_error(e) or any(
        k in m for k in ("timed out", "timeout was reached", "operation timed out")
    ):
        return "连接超时，请检查网络或 API 地址"
    if any(k in m for k in ("429", "rate limit", "quota", "insufficient", "usage limit")):
        return "模型额度用尽或请求频率超限（429），请稍后重试、检查账户余额或更换模型"
    return None


def _friendly_error_text(e: Exception, role: str) -> str:
    """将 LLM 调用异常归类为中文友好提示，避免把英文 SDK 原文塞进对话流。

    2026-10-10 起 client._create_with_retry 不再切换备用 provider（120s 窗口用尽即上抛
    主凭证异常），原先「主因优先」的 primary_llm_error 分支随之删除。

    流读取中断类异常（httpx / httpx2 / httpcore 传输层裸抛）→ 统一提示
    「流输出中断，请稍后重试」，不透出 SDK 英文原文。
    """
    from backend.llm.client import is_stream_interrupt

    if is_stream_interrupt(e):
        return _STREAM_INTERRUPT_HINT
    text = _classify_llm_error(e, role)
    if text:
        return text
    msg = str(e)
    return msg if len(msg) < 160 else msg[:160] + "……"


def _protocol_error_diag(rc, has_tools: bool, has_reasoning: bool,
                         has_tool_calls: bool, finish_reason: str,
                         retry_count: int) -> dict:
    """协议错误脱敏诊断字段（v3.8x）：记录模型/provider/端点 host/工具与推理
    标志/finish reason/重试次数，**不记录 API key 或完整敏感请求**。

    host 仅取 base_url 的主机名（urlparse.hostname），不带路径与凭据。
    """
    host = ""
    base_url = getattr(rc, "base_url", "") or ""
    if base_url:
        try:
            host = urlparse(base_url).hostname or ""
        except Exception:
            host = ""
    return {
        "protocol_error": "xml_tool_leak_unresolved",
        "model": getattr(rc, "model", "") or "",
        "provider": getattr(rc, "provider_id", "") or "",
        "host": host,
        "has_tools": bool(has_tools),
        "has_reasoning": bool(has_reasoning),
        "has_structured_tool_calls": bool(has_tool_calls),
        "finish_reason": finish_reason or "",
        "retry_count": int(retry_count or 0),
    }



_MAX_ARG_FIELD = 200     
_MAX_ARG_TOTAL = 1500    
_MAX_RESULT = 600        
_MAX_MSG = 200           


def _trunc(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + "…"


def _compact_value(v):
    """递归截断 dict/list 中所有长字符串字段（防嵌套大结构撑爆 WebSocket 载荷）。"""
    if isinstance(v, str):
        return _trunc(v, _MAX_ARG_FIELD)
    if isinstance(v, dict):
        return {k: _compact_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_compact_value(x) for x in v]
    return v


def _compact_args(args: dict) -> dict:
    """工具调用参数 → 前端可展示的紧凑 dict（长字符串字段截断，避免大 content 刷屏）。"""
    if not args:
        return {}
    compact = _compact_value(args)
    try:
        total = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return {}
    if len(total) > _MAX_ARG_TOTAL:
        
        return {"(已截断)": _trunc(total, _MAX_ARG_TOTAL)}
    return compact


def _compact_result(result) -> dict:
    """工具执行结果 → 前端可展示的摘要 dict（success + message + data 截断 summary）。"""
    data = getattr(result, "data", None)
    summary = ""
    if data is not None:
        try:
            summary = _trunc(json.dumps(data, ensure_ascii=False, separators=(",", ":")), _MAX_RESULT)
        except Exception:
            summary = _trunc(str(data), _MAX_RESULT)
    return {
        "success": bool(getattr(result, "success", False)),
        "message": _trunc(getattr(result, "message", "") or "", _MAX_MSG),
        "summary": summary,
    }


_INLINE_VISION_MAX_DEFAULT = 8


def _take_inline_images(result) -> list:
    """从工具结果里摘出「待内联进上下文的原图」，返回 data URL / http(s) URL 列表。

    多模态角色调用 vision_analyze 时原图不回 tool 正文，而是由本层注入上下文；
    必须在使用 result 之前摘除——base64 进 tool 消息会让后续每轮请求都重放几十万
    字符，也会把图片塞进前端事件与检查点。
    """
    data = getattr(result, "data", None)
    if not isinstance(data, dict):
        return []
    raw = data.pop("inline_images", None)
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if isinstance(x, str) and str(x)]


def _inline_vision_limit(config: dict | None = None) -> int:
    """单个 turn 内联进上下文的图片张数上限（guards.inline_vision_max_images，默认 8）。"""
    guards = (config or {}).get("guards") or {}
    try:
        return max(0, int(guards.get("inline_vision_max_images", _INLINE_VISION_MAX_DEFAULT)))
    except (TypeError, ValueError):
        return _INLINE_VISION_MAX_DEFAULT


def _split_messages_for_compact(msgs: list[dict], keep_rounds: int) -> tuple[list[dict], list[dict], list[dict]]:
    """把回合内消息切为 prefix / middle / tail 三段，供回合内压缩使用。

    - prefix：最后一条 user 消息（= 当轮任务指令）及其之前的所有 system/历史上下文，原样保留；
    - tail：从末尾起最近 keep_rounds 个「assistant 工具轮」（assistant+tool 配对）原样保留，
      保证模型继续能看到最近执行的工具结果（不悬空 tool_call_id）；
    - middle：两者之间待压缩的旧工具轮与思考记录。

    返回 (prefix, middle, tail)。middle 为空表示无可压缩内容（调用方跳过）。
    """
    last_user = None
    for i in range(len(msgs) - 1, -1, -1):
        message = msgs[i]
        if message.get("role") != "user" or message.get("images"):
            continue
        last_user = i
        break
    if last_user is None:
        return list(msgs), [], []
    units: list[list[dict]] = []
    i = last_user + 1
    loose: list[dict] = []
    while i < len(msgs):
        message = msgs[i]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            if loose:
                units.append(loose)
                loose = []
            unit = [message]
            i += 1
            while i < len(msgs) and msgs[i].get("role") == "tool":
                unit.append(msgs[i])
                i += 1
            units.append(unit)
        else:
            loose.append(message)
            i += 1
    if loose:
        units.append(loose)
    tail_units = units[-max(1, keep_rounds):]
    tail_ids = {id(message) for unit in tail_units for message in unit}
    middle = [message for unit in units for message in unit if id(message) not in tail_ids]
    tail = [message for unit in tail_units for message in unit]
    return msgs[:last_user + 1], middle, tail


def _extract_assistant_tail(messages: list[dict], max_chars: int = 800) -> str:
    """降级压缩时从待压缩段提取最近一条 assistant 正文尾部（结论保留，v3.87）。

    只取纯文本 assistant 消息的 content（跳过带 tool_calls 的工具轮、不含
    reasoning_content——思维链不保留、不可检索，正文是唯一长期记忆载体）；
    从后往前找，命中即返回其尾部 max_chars 字符。找不到返回空串。
    """
    for m in reversed(messages or []):
        if m.get("role") != "assistant":
            continue
        if m.get("tool_calls"):
            continue
        content = (m.get("content") or "").strip()
        if not content:
            continue
        return content[-max_chars:]
    return ""


async def run_role_turn(
    state: PipelineState,
    ctx,
    rc,
    llm_messages: list[dict],
    tools: list[dict],
    *,
    suppress_text_push: bool = False,
    suppress_reasoning_push: bool = False,
    external_cancel: asyncio.Event | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    max_tool_iters: int = MAX_TOOL_ITERS,
) -> dict:
    """单角色 turn 执行：LLM 流式 + 执行类工具循环 + cost。

    Args:
        state: PipelineState（会被 record_cost 原地修改）
        ctx: FsmContext（含 websocket/llm_manager/memory/config/conv_id/workspace）
        rc: RoleContext（含 role/model/api_key/base_url）
        llm_messages: 该角色的初始消息列表（system + 上下文层 + 历史 + user）
        tools: 该角色可用的工具 schema 列表（全部为执行类，无声明类）
        suppress_text_push: 委派轮静默推流（B2）。True 时流式期间的 token 事件不推给前端
            （text 仍返回在结果 dict 中，供调用方决定是否补推）。
        suppress_reasoning_push: 委派轮静默推思考（v3.49）。True 时 reasoning_start/
            reasoning/reasoning_end 事件不推给前端（思考内容仍累积并随 result 返回，供
            落库）；False 时思考照常流式推送。与 suppress_text_push 独立：understand 等
            阶段可抑制正文流式（正文进确认消息/标签需剥离）但保留思考流式（聊天区
            「思考中…」+ 协作面板过程记录实时输出）。
        external_cancel: 外部取消事件（可选）。非 None 时本函数**不再启动自己的 stop 监听**
            （调用方已自行监听，同一 WebSocket 连接并发 receive 会抛 ConcurrencyError），
            直接用该事件作为本轮 LLM 流的取消信号。
        max_tokens: 单次回复输出上限覆盖（可选）。优先于 ctx.config.llm.max_tokens。
        reasoning_effort: 本步思考档位覆盖（可选）。None → 回退 rc.reasoning_effort。
        max_tool_iters: 本 turn 工具循环轮数上限（可选覆盖）。默认 MAX_TOOL_ITERS=2500。
            超限时停止调工具并以无工具收尾轮答复（§9.2 guards.max_tool_iters 可配）。

    Returns:
        dict:
          - {"text": <full_response>, "tool_results": [...]}  正常文本回复
          - {"text": "<已停止>", "tool_results": []}  用户取消
          - 额外含 "error" 键表示 LLM 异常（调用方检测后短路，不推进后续步骤）
    """
    websocket = ctx.websocket
    conv_id = ctx.conv_id
    llm_manager = ctx.llm_manager
    run_error: str | None = None  
    
    _turn_t0 = time.perf_counter()
    _feedback_recorded = False

    
    
    guards_cfg = (ctx.config or {}).get("guards", {}) or {}
    llm_fuse_cfg = (ctx.config or {}).get("llm", {}) or {}
    try:
        max_input_tokens = int(llm_fuse_cfg.get("max_input_tokens", LLM_FUSE_DEFAULT_INPUT) or LLM_FUSE_DEFAULT_INPUT)
        if max_input_tokens <= 0:
            max_input_tokens = LLM_FUSE_DEFAULT_INPUT
    except (TypeError, ValueError):
        max_input_tokens = LLM_FUSE_DEFAULT_INPUT

    
    step_effort = (
        reasoning_effort
        if reasoning_effort is not None and reasoning_effort
        else getattr(rc, "reasoning_effort", "") or ctx.reasoning_effort
    )

    
    project_info = ctx.project_info or {}
    set_request_context(
        ws=websocket,
        llm_manager=llm_manager,
        memory=ctx.memory,
        config=ctx.config,
        parent_conv_id=conv_id,
        project_id=project_info.get("project_id"),
        workspace=ctx.workspace or None,
        reasoning_effort=step_effort,
    )

    
    
    
    
    
    
    
    
    
    
    cancel_event = external_cancel if external_cancel is not None else asyncio.Event()
    cancel_event_var.set(cancel_event)

    user_stop_event = asyncio.Event()
    
    
    
    
    
    
    
    steer_queue: asyncio.Queue | None = None
    _turn_registered = False
    _stop_task: asyncio.Task | None = None
    if websocket is not None and external_cancel is None:
        steer_queue = asyncio.Queue()
        from backend.orchestration.turn_registry import (
            TurnControl,
            is_ws_router_active,
            register_turn,
        )

        if is_ws_router_active():
            register_turn(conv_id, TurnControl(conv_id, cancel_event, user_stop_event, steer_queue))
            _turn_registered = True
        else:
            
            _stop_task = start_stop_listener(websocket, conv_id, cancel_event, user_stop_event,
                                             steer_queue)

    current_msgs = list(llm_messages)
    full_response = ""
    reasoning_total = ""  
    last_round_reasoning = ""  
    last_truncated = False
    tool_results: list[dict] = []
    anchor_records: list[dict] = []
    usage_data: dict | None = None
    tool_calls: list = []
    _last_finish_reason = ""
    stream_interrupted = False

    round_texts: list[str] = []

    _round_text = ""

    def _begin_round_text() -> None:
        nonlocal _round_text
        segment = (_round_text or "").strip()
        if segment:
            round_texts.append(segment)
        _round_text = ""

    def _write_round_text(value: str) -> None:
        nonlocal full_response, _round_text
        full_response = value or ""
        _round_text = full_response

    def _append_round_text(suffix: str) -> None:
        nonlocal full_response, _round_text
        if not suffix:
            return
        full_response = (full_response or "") + suffix
        _round_text = full_response

    def _merged_turn_text() -> str:
        segments = [s for s in round_texts if s]
        tail = (_round_text or "").strip()
        if tail:
            segments.append(tail)
        if not segments:
            return full_response or ""
        return "\n\n".join(segments)

    def _draft_getter() -> tuple[str, str]:
        _merged = _merged_turn_text()
        _t = _sanitize_unexecuted_toolcall(_merged) if _is_unexecuted_toolcall_xml(_merged) else _merged
        return (_strip_thinking_blocks(_t), reasoning_total)

    draft_registry.register(conv_id, _draft_getter, speaker=getattr(rc, "role", ""))
    _leak_retry_total = 0  
    
    
    
    
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.config import get_data_dir

    ckpt = CheckpointManager(getattr(ctx.memory, "data_dir", "") or get_data_dir(), conv_id, ctx.config)
    try:
        cur_meta = ckpt.read_meta()
        if cur_meta is None or cur_meta.get("status") != "running":
            if getattr(state, "idempotency_map", None) is not None:
                state.idempotency_map = {}
            ckpt.mark_started(
                turn=int((cur_meta or {}).get("turn", 0) or 0) + 1,
                mode=getattr(state, "mode", None) or "",
                token_total=int(state.cost_total or 0),
            )
    except Exception as e:
        logger.debug("checkpoint: conv=%s mark_started 失败: %s", conv_id, e)
    _ckpt_seq = [0]

    def _ckpt_append(entry: dict) -> None:
        """journal 追加（seq 自增；失败仅告警不阻塞主流程）。

        v3.8x：三出口净化统一——assistant 正文命中未解决泄漏时，落 journal 前
        净化（_sanitize_leak_for_close）并标记 protocol_error，防崩溃恢复回放
        把原始 DSML/XML 当指令或正文读回。
        """
        _ckpt_seq[0] += 1
        try:
            if (entry.get("role") == "assistant"
                    and _is_unexecuted_toolcall_xml(entry.get("content") or "")):
                entry = dict(entry)
                entry["content"] = _sanitize_leak_for_close(entry.get("content") or "")
                entry["protocol_error"] = "xml_tool_leak_sanitized"
            if isinstance(entry.get("tool_calls"), list) and entry["tool_calls"]:
                _now_ts = time.time()
                _stamped = []
                for _tc in entry["tool_calls"]:
                    if isinstance(_tc, dict):
                        _tc = dict(_tc)
                        _tc.setdefault("started_at", _now_ts)
                    _stamped.append(_tc)
                entry = dict(entry)
                entry["tool_calls"] = _stamped
            entry.setdefault("seq", _ckpt_seq[0])
            entry.setdefault("conv_id", conv_id)
            ckpt.append_journal(entry)
        except Exception as e:
            logger.debug("checkpoint: conv=%s journal append 失败: %s", conv_id, e)

    async def _stream_once(msgs, with_tools, override_effort: str | None = None,
                        override_sampling: dict | None = None):
        """跑一次流式调用，推送事件，返回 (text, tool_calls)。内联更新非局部 usage_data。

        override_effort（v3.54）：非 None 时覆盖本步思考档位——用于思考空泄漏
        两阶段重试（第一次保留原档、第二次关思考 "none"）。传 "" 也视为 None
        （不干预），传 "none" 才是关闭思考。
        override_sampling（v3.54）：非 None 时覆盖 temperature/top_p 等 sampling
        参数——关思考后 DeepSeek 这些参数重新生效（开思考时被忽略），需显式传值。
        """
        nonlocal usage_data, reasoning_total, last_round_reasoning, last_truncated, _feedback_recorded, _last_finish_reason
        _rk0 = len(reasoning_total)  
        
        llm_cfg = (ctx.config or {}).get("llm", {}) or {}
        stream_kwargs = {}
        
        if max_tokens is not None:
            stream_kwargs["max_tokens"] = max_tokens
        elif llm_cfg.get("max_tokens") is not None:
            stream_kwargs["max_tokens"] = llm_cfg["max_tokens"]
        
        
        if step_effort:
            stream_kwargs["reasoning_effort"] = step_effort
        
        if override_effort is not None and override_effort:
            stream_kwargs["reasoning_effort"] = override_effort
        
        if override_sampling:
            for _k, _v in override_sampling.items():
                if _v is not None:
                    stream_kwargs[_k] = _v
        
        
        from backend.trace import trace_enabled
        if trace_enabled():
            stream_kwargs["trace_role"] = getattr(rc, "role", "main")

        
        
        
        _st0 = time.perf_counter()
        _first_token_ms: float | None = None

        
        
        def _fuse_input_msgs(msgs_in: list[dict]) -> list[dict]:
            est = _estimate_tokens
            def message_cost(message: dict) -> int:
                return est((message.get("content") or "") + "\n" + (message.get("reasoning_content") or ""))

            total = sum(message_cost(m) for m in msgs_in)
            if total <= max_input_tokens:
                return msgs_in
            keep = [True] * len(msgs_in)
            last_user = max((i for i, m in enumerate(msgs_in) if m.get("role") == "user"), default=None)
            remain = total
            dropped = 0
            groups: list[list[int]] = []
            i = 0
            while i < len(msgs_in):
                if msgs_in[i].get("role") == "assistant" and msgs_in[i].get("tool_calls"):
                    group = [i]
                    i += 1
                    while i < len(msgs_in) and msgs_in[i].get("role") == "tool":
                        group.append(i)
                        i += 1
                    groups.append(group)
                else:
                    groups.append([i])
                    i += 1
            for group in groups:
                if remain <= max_input_tokens:
                    break
                if any(msgs_in[i].get("role") == "system" or i == last_user for i in group):
                    continue
                for i in group:
                    keep[i] = False
                    remain -= message_cost(msgs_in[i])
                    dropped += 1
            if remain > max_input_tokens:
                logger.warning(
                    "run_role_turn: role=%s conv=%s 单次输入熔断：丢完可弃历史仍超限（估算 %d > %d）→ 按存量发送",
                    rc.role, conv_id, remain, max_input_tokens,
                )
            else:
                logger.warning(
                    "run_role_turn: role=%s conv=%s 单次输入熔断：估算 %d tokens > 上限 %d → 丢弃 %d 条最旧历史",
                    rc.role, conv_id, total, max_input_tokens, dropped,
                )
            try:
                from backend.metrics import count_guard
                count_guard("input_fuse")
            except Exception:
                pass
            return [m for i, m in enumerate(msgs_in) if keep[i]]

        async def _run_stream(sk: dict, msgs_override: list[dict] | None = None) -> tuple[str, list, bool]:
            """单次流式：事件推送 + 聚合。返回 (text, tool_calls, truncated)。

            msgs_override（v3.70）：非 None 时用该消息列表（重试注入「精简思考」用）；
            无论哪个来源，发送前都过一遍 _fuse_input_msgs 单次输入熔断。
            """
            nonlocal usage_data, reasoning_total, _feedback_recorded, _first_token_ms, _last_finish_reason, full_response, stream_interrupted
            usage_data = None
            send_msgs = _fuse_input_msgs(msgs_override if msgs_override is not None else msgs)
            valid, reason = validate_tool_message_pairs(send_msgs)
            if not valid:
                raise ToolProtocolError(f"工具消息配对无效：{reason}")
            text = ""
            content_acc = ""  
            _visible_acc = ""
            tool_calls = []
            truncated = False
            stream_error: str | None = None
            stream_interrupted = False
            degraded = False

            seg_id: str | None = None  # 当前思考分段：None=未开段（同一次调用内思考/正文交替时复用首个 seg_id）
            _push_stopped = False
            _pushed_len = 0
            _held = ""
            
            
            
            _reasoning_buf = ""
            _reasoning_flush_at = 0.0

            async def _flush_reasoning() -> None:
                """冲刷 reasoning 缓冲为一条 WS 消息（v3.71 节流合并）。"""
                nonlocal _reasoning_buf, _reasoning_flush_at
                if not _reasoning_buf:
                    return
                await emit(websocket, {
                    "type": "reasoning",
                    "conversation_id": conv_id,
                    "seg_id": seg_id,
                    "delta": _reasoning_buf,
                })
                _reasoning_buf = ""
                _reasoning_flush_at = time.perf_counter() + REASONING_BATCH_INTERVAL

            _degen_cfg = _degeneration_cfg(ctx.config)
            _degen_hit: list[bool] = [False]
            _degen_task: asyncio.Task | None = None
            _degen_checked_len = 0
            _degen_last_at = 0.0

            async def _degen_probe() -> None:
                try:
                    _win = _degen_cfg["window"] * 2
                    if is_degenerated_text(content_acc[-_win:], _degen_cfg):
                        _degen_hit[0] = True
                        return
                    _r_start = max(_rk0, len(reasoning_total) - _win)
                    if is_degenerated_text(reasoning_total[_r_start:], _degen_cfg):
                        _degen_hit[0] = True
                except Exception:
                    pass

            def _degen_maybe_schedule() -> bool:
                nonlocal _degen_task, _degen_checked_len, _degen_last_at
                if not _degen_cfg["enabled"] or _degen_hit[0]:
                    return False
                total = len(content_acc) + (len(reasoning_total) - _rk0)
                if total < max(_degen_cfg["min_chars"], _degen_cfg["window"]):
                    return False
                if total - _degen_checked_len < _degen_cfg["check_chars"]:
                    return False
                now = time.perf_counter()
                if _degen_last_at and now - _degen_last_at < _degen_cfg["interval_s"]:
                    return False
                if _degen_task is not None and not _degen_task.done():
                    return False
                _degen_checked_len = total
                _degen_last_at = now
                _degen_task = asyncio.create_task(_degen_probe())
                return True

            async for item_type, item_value in llm_manager.stream_chat_with_tools(
                messages=send_msgs,
                tools=with_tools,
                model=rc.model,
                api_key=rc.api_key,
                base_url=rc.base_url,
                api_format=getattr(rc, "api_format", "chat_completions"),
                provider_id=getattr(rc, "provider_id", ""),
                cancel_event=cancel_event,
                session_id=conv_id,
                **sk,
            ):
                if _degen_hit[0]:
                    degraded = True
                    _push_stopped = True
                    _reasoning_buf = ""
                    full_response = ""
                    break
                if _first_token_ms is None and item_type in ("reasoning", "content", "text"):
                    _first_token_ms = (time.perf_counter() - _st0) * 1000
                    
                    from backend.metrics import record_first_feedback_latency, record_first_token_latency
                    record_first_token_latency(_first_token_ms)
                    if not _feedback_recorded:
                        _feedback_recorded = True
                        record_first_feedback_latency((time.perf_counter() - _turn_t0) * 1000)
                if item_type == "reasoning_start":
                    await _flush_reasoning()
                    # v3.9x：同一次 LLM 调用内思考/正文高频交替（如 big-pickle 免费模型）时
                    # 复用首个 seg_id 收敛为同一思考分段，避免每次交替新开碎片块；
                    # 跨调用（工具轮次/角色轮次）仍各自新开 seg_id，「新 seg_id=新分段」契约不变。
                    if not suppress_reasoning_push:
                        if not seg_id:
                            seg_id = f"{conv_id}-{time.time_ns()}"
                            await emit(websocket, {
                                "type": "reasoning_start",
                                "conversation_id": conv_id,
                                "seg_id": seg_id,
                                "role": rc.role,
                            })
                    else:
                        seg_id = None
                elif item_type == "reasoning":
                    reasoning_total += item_value
                    draft_registry.mark_dirty(conv_id, len(item_value))
                    if not suppress_reasoning_push and seg_id:
                        
                        
                        
                        
                        
                        if not _reasoning_buf:
                            _reasoning_flush_at = time.perf_counter() + REASONING_BATCH_INTERVAL
                        _reasoning_buf += item_value
                        if len(_reasoning_buf) >= REASONING_BATCH_CHARS or time.perf_counter() >= _reasoning_flush_at:
                            await _flush_reasoning()
                    if _degen_maybe_schedule():
                        await asyncio.sleep(0)
                elif item_type == "reasoning_end":
                    if not suppress_reasoning_push and seg_id:
                        await _flush_reasoning()  
                        await emit(websocket, {
                            "type": "reasoning_end",
                            "conversation_id": conv_id,
                            "seg_id": seg_id,
                        })
                elif item_type == "content":
                    await _flush_reasoning()  
                    content_acc += item_value
                    _visible_acc = _strip_thinking_stream(content_acc)
                    full_response = _visible_acc
                    draft_registry.mark_dirty(conv_id, len(item_value))
                    
                    
                    
                    
                    
                    if not suppress_text_push and not _push_stopped:
                        _leak_start = _leak_tag_start(_visible_acc)
                        if _leak_start is not None:
                            _push_stopped = True
                            _safe = _visible_acc[:_leak_start]
                            _delta_safe = _safe[_pushed_len:]
                            if _delta_safe:
                                await emit(websocket, {"type": "token", "conversation_id": conv_id, "delta": _delta_safe})
                            _pushed_len = len(_safe)
                            _held = ""
                        else:
                            _prefix_start = _leak_prefix_start(_visible_acc)
                            if _prefix_start is not None:
                                _safe = _visible_acc[:_prefix_start]
                                _delta_safe = _safe[_pushed_len:]
                                if _delta_safe:
                                    await emit(websocket, {"type": "token", "conversation_id": conv_id, "delta": _delta_safe})
                                _pushed_len = len(_safe)
                                _held = _visible_acc[_prefix_start:]
                            else:
                                _delta_safe = _visible_acc[_pushed_len:]
                                if _delta_safe:
                                    await emit(websocket, {"type": "token", "conversation_id": conv_id, "delta": _delta_safe})
                                _pushed_len = len(_visible_acc)
                                _held = ""
                    if _degen_maybe_schedule():
                        await asyncio.sleep(0)
                elif item_type == "text":
                    text = _strip_thinking_blocks(item_value)
                elif item_type == "tool_calls":
                    tool_calls = item_value
                elif item_type == "finish_reason":
                    _last_finish_reason = item_value or ""
                elif item_type == "truncated":
                    
                    truncated = True
                elif item_type == "stream_error":
                    stream_error = item_value or ""
                elif item_type == "usage":
                    if usage_data is None:
                        usage_data = {k: 0 for k in item_value}
                    for k, v in item_value.items():
                        usage_data[k] = usage_data.get(k, 0) + v
            
            await _flush_reasoning()
            
            
            if _held and not _push_stopped and not suppress_text_push:
                if _is_unexecuted_toolcall_xml(_visible_acc):
                    _push_stopped = True
                else:
                    await emit(websocket, {"type": "token", "conversation_id": conv_id, "delta": _held})
                _held = ""
            
            if not text:
                text = _strip_thinking_blocks(content_acc)
            if stream_error:
                _dropped_tcs = bool(tool_calls)
                text, tool_calls = _apply_stream_error_tail(text, tool_calls, stream_error)
                stream_interrupted = True
                logger.warning(
                    "run_role_turn: role=%s conv=%s 流式响应中断: %s%s",
                    rc.role, conv_id, stream_error,
                    "（半截工具调用已丢弃）" if _dropped_tcs else "",
                )
            return text, tool_calls, truncated, degraded

        text, tool_calls, truncated, _degen = await _run_stream(stream_kwargs)
        
        
        
        if truncated and not text and not tool_calls:
            logger.warning(
                "run_role_turn: role=%s conv=%s 输出被 max_tokens 截断且为空 → 注入「精简思考」重试一次",
                rc.role, conv_id,
            )
            retry_msgs = [dict(m) for m in msgs]
            retry_msgs.append({
                "role": "system",
                "content": "精简思考：本次输出预算有限，请压缩思维链篇幅，尽快收敛到结论或行动（直接输出正文或工具调用）。",
            })
            text, tool_calls, _, _degen = await _run_stream(stream_kwargs, retry_msgs)

        if _degen:
            _degen_conf = _degeneration_cfg(ctx.config)
            _degen_tries = 0
            while _degen and _degen_tries < _degen_conf["retry_max"] and not cancel_event.is_set():
                _degen_tries += 1
                from backend.metrics import count_guard
                count_guard("degenerate_output")
                logger.warning(
                    "run_role_turn: role=%s conv=%s 输出内容退化（窗口压缩比与滑窗去重率同时塌缩）"
                    "→ 丢弃本轮产出并注入提示重试 %d/%d",
                    rc.role, conv_id, _degen_tries, _degen_conf["retry_max"],
                )
                reasoning_total = reasoning_total[:_rk0]
                last_round_reasoning = ""
                text, tool_calls = "", []
                try:
                    await emit(websocket, {
                        "type": "degenerate_retry",
                        "conversation_id": conv_id,
                        "role": getattr(rc, "role", ""),
                        "attempt": _degen_tries,
                        "max_attempts": _degen_conf["retry_max"],
                    })
                except Exception:
                    pass
                retry_msgs = [dict(m) for m in msgs]
                retry_sk = dict(stream_kwargs)
                if _degen_tries >= 2:
                    retry_msgs.append({"role": "system", "content": _DEGEN_RETRY_PROMPT_HARD})
                    retry_sk["reasoning_effort"] = "none"
                    _retry_cfg = (ctx.config or {}).get("reasoning_retry", {}) or {}
                    retry_sk["temperature"] = _retry_cfg.get("temperature", 1.0)
                    retry_sk["top_p"] = _retry_cfg.get("top_p", 1.0)
                else:
                    retry_msgs.append({"role": "system", "content": _DEGEN_RETRY_PROMPT})
                if _degen_tries > 1:
                    from backend.llm.client import _retry_sleep
                    if not await _retry_sleep(cancel_event, 2.0):
                        break
                text, tool_calls, truncated, _degen = await _run_stream(retry_sk, retry_msgs)
            if _degen:
                from backend.metrics import count_guard as _count_guard
                _count_guard("degenerate_output_unresolved")
                logger.warning(
                    "run_role_turn: role=%s conv=%s 输出退化重试 %d 次仍命中 → 明确提示收尾（不静默）",
                    rc.role, conv_id, _degen_tries,
                )
                reasoning_total = reasoning_total[:_rk0]
                last_round_reasoning = ""
                text = _DEGENERATE_NOTE_TPL.format(n=_degen_tries).strip()
                tool_calls = []
        
        
        
        
        logger.info(
            "run_role_turn: role=%s conv=%s stream_once 返回: text_len=%d tool_calls=%d names=%s truncated=%s",
            getattr(rc, "role", "?"), conv_id,
            len(text or ""), len(tool_calls or []),
            [tc.get("function", {}).get("name", "?") for tc in (tool_calls or [])],
            truncated,
        )
        last_truncated = truncated
        
        last_round_reasoning = reasoning_total[_rk0:]
        
        _ckpt_append({
            "role": "assistant",
            "content": text or "",
            "reasoning_content": reasoning_total[_rk0:],
            "tool_calls": tool_calls or [],
        })
        
        if usage_data:
            record_cost(state, rc.role, rc.model, usage_data, (ctx.config or {}).get("providers"))
            
            
            logger.info(
                "llm call: role=%s conv=%s model=%s input=%d output=%d total=%d first_token_ms=%.0f elapsed_ms=%.0f",
                rc.role, conv_id, rc.model,
                usage_data.get("prompt_tokens", 0),
                usage_data.get("completion_tokens", 0),
                usage_data.get("total_tokens", 0),
                _first_token_ms or 0,
                (time.perf_counter() - _st0) * 1000,
            )
        else:
            
            
            logger.info(
                "llm stream: role=%s conv=%s model=%s first_token_ms=%.0f elapsed_ms=%.0f (no usage)",
                getattr(rc, "role", "?"), conv_id, getattr(rc, "model", "?"),
                _first_token_ms or 0,
                (time.perf_counter() - _st0) * 1000,
            )
        return text, tool_calls

    async def _retry_pure_thinking(msgs, with_tools) -> tuple[str, list]:
        """纯思考泄漏重试（工具轮/无工具轮共用）：最多 _PURE_THINKING_RETRY_LIMIT 次

        第 1 次不等待（沿用原「立即重试一次」语义），其后按退避逐次拉长；任一次拿到
        正文或 tool_calls 即返回该次结果；收到停止信号则中断并按当前结果返回。
        """
        from backend.llm.client import _retry_sleep

        text_i, tcs_i = "", []
        for _delay in _pure_thinking_retry_delays(ctx.config):
            if _delay > 0 and not await _retry_sleep(cancel_event, _delay):
                logger.warning(
                    "run_role_turn: role=%s conv=%s 纯思考泄漏重试期间收到停止 → 中断重试",
                    rc.role, conv_id,
                )
                break
            text_i, tcs_i = await _stream_once(msgs, with_tools)
            if (text_i or "").strip() or tcs_i:
                break
        return text_i, tcs_i

    async def _retry_empty_response(msgs, with_tools) -> tuple[str, list]:
        """空响应重试（工具轮/无工具轮共用）：最多 _EMPTY_RESPONSE_RETRY_LIMIT 次。

        保持原思考档位重试（不关闭思考）；任一次拿到正文或 tool_calls 即返回该次结果；
        收到停止信号则中断并按当前结果返回。
        """
        from backend.llm.client import _retry_sleep

        text_i, tcs_i = "", []
        for _delay in _pure_thinking_retry_delays(ctx.config)[:_EMPTY_RESPONSE_RETRY_LIMIT]:
            if _delay > 0 and not await _retry_sleep(cancel_event, _delay):
                logger.warning(
                    "run_role_turn: role=%s conv=%s 空响应重试期间收到停止 → 中断重试",
                    rc.role, conv_id,
                )
                break
            text_i, tcs_i = await _stream_once(msgs, with_tools)
            if (text_i or "").strip() or tcs_i:
                break
        return text_i, tcs_i

    _mid_compact_watermark = 0

    async def _summarize_middle(middle: list[dict]) -> str:
        """用 LLM 摘要器压缩中间段；不可用/失败返回空串（调用方降级为机械截断）。"""
        summarizer = getattr(getattr(ctx, "memory", None), "summarizer", None)
        if not callable(summarizer):
            try:
                from backend.memory.summarizer import make_llm_summarizer
                summarizer = make_llm_summarizer(llm_manager, ctx.config or {})
            except Exception:
                summarizer = None
        if not callable(summarizer):
            return ""
        slim, total = [], 0
        for m in middle:
            content = (m.get("content") or "").strip()
            if m.get("role") == "assistant" and m.get("tool_calls"):
                calls = []
                for call in m.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    calls.append({"name": fn.get("name", ""), "arguments": fn.get("arguments", "")})
                content = "工具调用：" + json.dumps(calls, ensure_ascii=False)
            elif m.get("role") == "tool":
                content = "工具结果：" + content
            if not content:
                continue
            total += len(content)
            if total > _MID_TURN_COMPACT_INPUT_CAP:
                break
            slim.append({"role": m.get("role", ""), "content": content})
        if not slim:
            return ""
        try:
            return str(await summarizer(slim) or "").strip()
        except Exception:
            return ""

    async def _maybe_mid_turn_compact() -> None:
        """回合内上下文压缩（对齐 codex MidTurn 压缩）：用上一次调用的真实
        prompt_tokens 做水位，达到阈值即把旧工具轮折叠成摘要，保留最近
        keep_rounds 轮原文与当轮 user 指令，防止单回合上下文无限膨胀。

        相比 `_fuse_input_msgs`（字符估算、到上限才丢）是「提前主动压缩」，
        保留最近真实上下文，模型可无缝继续。摘要失败降级为机械截断（显式标注）。
        """
        nonlocal current_msgs, usage_data, _mid_compact_watermark
        if not tools or not usage_data:
            return
        llm_cfg = (ctx.config or {}).get("llm", {}) or {}
        if not llm_cfg.get("mid_turn_compact_enabled", True):
            return
        prompt_tokens = int(usage_data.get("prompt_tokens", 0) or 0)
        if prompt_tokens <= 0:
            return
        try:
            ratio = float(llm_cfg.get("mid_turn_compact_ratio", _MID_TURN_COMPACT_DEFAULT_RATIO)
                          or _MID_TURN_COMPACT_DEFAULT_RATIO)
            keep_rounds = int(llm_cfg.get("mid_turn_compact_keep_rounds", _MID_TURN_COMPACT_DEFAULT_KEEP_ROUNDS)
                              or _MID_TURN_COMPACT_DEFAULT_KEEP_ROUNDS)
        except (TypeError, ValueError):
            ratio, keep_rounds = _MID_TURN_COMPACT_DEFAULT_RATIO, _MID_TURN_COMPACT_DEFAULT_KEEP_ROUNDS
        keep_rounds = max(1, keep_rounds)
        threshold = max(10000, int(max_input_tokens * ratio))
        if prompt_tokens < threshold:
            return
        if _mid_compact_watermark and prompt_tokens - _mid_compact_watermark < max(10000, int(max_input_tokens * 0.05)):
            return
        prefix, middle, tail = _split_messages_for_compact(current_msgs, keep_rounds)
        if not middle:
            return
        summary = await _summarize_middle(middle)
        if summary:
            note = _MID_TURN_COMPACT_NOTICE + summary
        else:
            note = _MID_TURN_COMPACT_NOTICE + _MID_TURN_COMPACT_DEGRADE
            _keep = _extract_assistant_tail(middle)
            if _keep:
                note += "\n\n【保留的最近正文片段（结论）】\n" + _keep
        compacted = list(prefix)
        compacted.append({"role": "system", "content": note})
        compacted.extend(tail)
        valid, reason = validate_tool_message_pairs(compacted)
        if not valid:
            raise ToolProtocolError(f"回合内压缩破坏工具消息配对：{reason}")
        old_len = len(current_msgs)
        current_msgs = compacted
        _mid_compact_watermark = prompt_tokens
        try:
            from backend.metrics import count_guard
            count_guard("mid_turn_compact")
        except Exception:
            pass
        logger.warning(
            "run_role_turn: role=%s conv=%s 回合内压缩: 水位 %d tokens(阈值 %d) msgs %d→%d keep_rounds=%d 摘要%d字%s",
            rc.role, conv_id, prompt_tokens, threshold, old_len, len(current_msgs),
            keep_rounds, len(summary or ""), "" if summary else "（降级）",
        )
        try:
            await emit(websocket, {
                "type": "context_compacted",
                "conversation_id": conv_id,
                "tokens_before": prompt_tokens,
                "messages_before": old_len,
                "messages_after": len(current_msgs),
                "degraded": not summary,
            })
        except Exception:
            pass

    async def _inject_steer_into(msgs: list[dict]) -> None:
        """把立即模式的中途引导注入消息列表（v3.24，v3.50 语义重定义）。

        队列由 stop listener 在 turn 进行中写入（用户 Enter 发送的 steer 消息）；
        本函数在每个 LLM 轮调用前消费 **immediate=True** 的条目——当前 LLM 流
        不中断，引导在当前轮/工具/子任务结束后的下一轮思考生效；排队条目
        （immediate=False）本轮不注入，留在队列由 turn 收尾丢弃（前端在
        done/abort 后把残留待定条目作为新对话用户消息发送）。
        注入后推 steer_consumed（前端移除对应待定条目）。
        """
        if steer_queue is None:
            return
        pending: list[dict] = []
        while True:
            try:
                item = steer_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            immediate = bool(item.get("immediate")) if isinstance(item, dict) else False
            c = str(item.get("content") or "").strip() if isinstance(item, dict) else str(item).strip()
            if immediate and c:
                
                if steer_queue is not None:
                    steer_queue.immediate_pending = max(0, getattr(steer_queue, "immediate_pending", 1) - 1)
                msgs.append({"role": "user", "content": f"[用户中途引导] {c}"})
                if item.get("force"):
                    ctx.steer_force_done = True
                logger.info("run_role_turn: role=%s conv=%s 注入用户中途引导（立即模式）", rc.role, conv_id)
                try:
                    await emit(websocket, {
                        "type": "steer_consumed",
                        "conversation_id": conv_id,
                        "content": c,
                        "id": str(item.get("id") or "") if isinstance(item, dict) else "",
                    })
                except Exception:
                    pass
            elif c:
                pending.append(item)
        
        for item in pending:
            steer_queue.put_nowait(item)

    async def _retry_xml_leak(full_response: str) -> tuple[str, list]:
        """v3.54→v3.61：正文泄漏 XML 两阶段自动重试（用户拍板：识别到"未执行工具
        调用"即自动重试两次，机制与 v3.54 一致，触发条件从"思考空"放宽为"只要泄漏"）。

        本函数只负责两阶段重试：
        - 第一次：保留原思考档重试（假设偶发抖动，模型在充足状态下重发 tool_calls）
        - 第二次：关闭思考（reasoning_effort="none"），绕开"思考预算耗尽/行为退化"
          根因——DeepSeek 关思考后函数调用能力不受影响，temperature/top_p 重新生效
          （开思考时被忽略），故从 config.reasoning_retry 取值显式传入；写死 "none"
          不影响后续对话推理档位（step_effort 是局部变量，不回写 rc/ctx）。
        两次都失败 → 抛出 ToolProtocolError；异常工具协议不得降级为成功正文。

        返回 (text, tool_calls)：tool_calls 非空 = 恢复成功。
        """
        nonlocal xml_leak_rounds, _leak_retry_total
        
        logger.warning(
            "run_role_turn: role=%s conv=%s 正文泄漏 XML → 第一次重试（保留原档 %r）",
            rc.role, conv_id, step_effort,
        )
        _leak_retry_total += 1
        try:
            text1, tcs1 = await _stream_once(current_msgs, tools)
        except Exception as e:
            logger.warning("run_role_turn: 第一次重试失败: %s", e)
            text1, tcs1 = "", []
        logger.info(
            "run_role_turn: role=%s conv=%s 泄漏重试①(原档): text_len=%d tool_calls=%d names=%s",
            getattr(rc, "role", "?"), conv_id,
            len(text1 or ""), len(tcs1 or []),
            [tc.get("function", {}).get("name", "?") for tc in (tcs1 or [])],
        )
        if tcs1:
            xml_leak_rounds = 0
            return text1 or "", tcs1
        
        _still_leak = _is_unexecuted_toolcall_xml(text1 or "")
        _still_reasoning_empty = not (last_round_reasoning or "").strip()
        if not _still_leak and (text1 or "").strip():
            
            return text1, []
        
        logger.warning(
            "run_role_turn: role=%s conv=%s 第一次重试仍泄漏（reasoning_empty=%s, leak=%s）"
            " → 第二次重试（关闭思考）",
            rc.role, conv_id, _still_reasoning_empty, _still_leak,
        )
        _retry_cfg = (ctx.config or {}).get("reasoning_retry", {}) or {}
        _retry_temp = _retry_cfg.get("temperature", 1.0)
        _retry_top_p = _retry_cfg.get("top_p", 1.0)
        _leak_retry_total += 1
        try:
            text2, tcs2 = await _stream_once(
                current_msgs, tools,
                override_effort="none",
                override_sampling={"temperature": _retry_temp, "top_p": _retry_top_p},
            )
        except Exception as e:
            logger.warning("run_role_turn: 第二次重试（关思考）失败: %s", e)
            text2, tcs2 = "", []
        logger.info(
            "run_role_turn: role=%s conv=%s 泄漏重试②(关思考): text_len=%d tool_calls=%d names=%s",
            getattr(rc, "role", "?"), conv_id,
            len(text2 or ""), len(tcs2 or []),
            [tc.get("function", {}).get("name", "?") for tc in (tcs2 or [])],
        )
        if tcs2:
            xml_leak_rounds = 0
            return text2 or "", tcs2
        
        logger.warning(
            "run_role_turn: role=%s conv=%s 泄漏两阶段重试均未恢复结构化工具调用 → 协议失败",
            getattr(rc, "role", "?"), conv_id,
        )
        raise ToolProtocolError("DSML/XML 工具调用两阶段重试均未恢复为结构化 tool_calls")

    def _sanitize_leak_for_close(full_response: str) -> str:
        """v3.53：收尾轮/无工具轮共用——泄漏 XML 净化 + 明确提示（不补轮）。

        止损路径（空转守卫/超限/熔断/无工具）不再补一轮 LLM，否则违背止损语义；
        但也不能静默截断成半句引言——命中泄漏即净化正文并追加 _XML_LEAK_NOTE。
        幂等：已净化的文本不再命中泄漏判定。
        """
        if _is_unexecuted_toolcall_xml(full_response):
            _clean = _sanitize_unexecuted_toolcall(full_response)
            return (_clean + _XML_LEAK_NOTE) if _clean else _TOOLCALL_XML_FALLBACK
        return full_response

    async def _close_round_leak_retry(full_response: str) -> tuple[str, list, bool]:
        """v3.61：收尾轮（空转守卫/轮数超限/tokens 熔断）泄漏——关思考+带工具
        重试一次（用户拍板：关思考调用工具大概率成功；只放行一轮，_retry_freed
        防无限循环），仍失败才净化+提示（止损语义保留）。

        返回 (full_response, tool_calls, freed)：
        - freed=True → 调用方放行（tool_iter 清零/清 repeat_hit）继续工具循环；
        - freed=False → 调用方以净化后的 full_response 收尾 break。
        """
        nonlocal _leak_retry_total
        if not _is_unexecuted_toolcall_xml(full_response):
            return full_response, [], False
        if _retry_freed:
            return _sanitize_leak_for_close(full_response), [], False
        _leak_retry_total += 1
        try:
            text_r, tcs_r = await _stream_once(current_msgs, tools, override_effort="none")
        except Exception as e:
            logger.warning(
                "run_role_turn: role=%s conv=%s 收尾轮泄漏重试失败: %s",
                rc.role, conv_id, e,
            )
            text_r, tcs_r = "", []
        logger.info(
            "run_role_turn: role=%s conv=%s 收尾轮泄漏重试(关思考): text_len=%d tool_calls=%d names=%s",
            getattr(rc, "role", "?"), conv_id,
            len(text_r or ""), len(tcs_r or []),
            [tc.get("function", {}).get("name", "?") for tc in (tcs_r or [])],
        )
        if tcs_r:
            logger.warning(
                "run_role_turn: role=%s conv=%s 收尾轮泄漏重试成功（关思考带工具）→ 放行执行",
                rc.role, conv_id,
            )
            return "", tcs_r, True
        return _sanitize_leak_for_close(text_r or full_response), [], False

    async def _recover_xml_leak(full_response: str) -> tuple[str, list]:
        """v3.53：XML 泄漏统一兜底（主循环「无工具轮」共用，替代原内联逻辑）。

        判定命中 → 尝试提取完整工具调用；提取失败/不完整 → 回显提示模型用
        结构化 tool_calls 重发（补一轮，带 tools）；补轮仍失败/仍泄漏 → 净化
        正文 + 明确提示（不再静默截断）。返回 (text, tool_calls)：
        - tool_calls 非空 → 调用方继续执行工具（text 应置空防 XML 落库）；
        - tool_calls 空 → 调用方以 text 收尾。
        """
        nonlocal xml_leak_rounds, _leak_retry_total
        if not _is_unexecuted_toolcall_xml(full_response):
            return full_response, []
        parsed_tcs = _parse_xml_toolcalls(full_response)
        complete_tcs = [tc for tc in parsed_tcs if tc.get("complete", True)]
        logger.info(
            "run_role_turn: role=%s conv=%s _recover_xml_leak 提取: parsed=%d complete=%d",
            getattr(rc, "role", "?"), conv_id, len(parsed_tcs), len(complete_tcs),
        )
        if parsed_tcs and len(complete_tcs) == len(parsed_tcs):
            logger.warning(
                "run_role_turn: role=%s conv=%s 从 DSML/XML 提取 %d 个工具调用（完整），继续执行",
                rc.role, conv_id, len(parsed_tcs),
            )
            
            xml_leak_rounds = 0
            return "", parsed_tcs
        xml_leak_rounds += 1
        if xml_leak_rounds >= _XML_LEAK_LIMIT:
            hint = _XML_LEAK_HARD_PROMPT
            logger.warning(
                "run_role_turn: role=%s conv=%s 连续 %d 轮 XML 泄漏 → 硬提示结构化 tool_calls",
                rc.role, conv_id, xml_leak_rounds,
            )
        else:
            snippet = ""
            if parsed_tcs:
                snippet = json.dumps(parsed_tcs, ensure_ascii=False)[:400]
            elif full_response:
                snippet = _sanitize_unexecuted_toolcall(full_response)[:400]
            hint = _XML_LEAK_RETRY_PROMPT + snippet
            logger.warning(
                "run_role_turn: role=%s conv=%s XML 泄漏提取失败/不完整（parsed=%d）→ 回显提示重发",
                rc.role, conv_id, len(parsed_tcs),
            )
        current_msgs.append({"role": "system", "content": hint})
        _leak_retry_total += 1
        try:
            text2, tool_calls2 = await _stream_once(current_msgs, tools)
        except Exception as e:
            logger.warning(
                "run_role_turn: role=%s conv=%s 回显补轮失败: %s",
                rc.role, conv_id, e,
            )
            text2, tool_calls2 = "", []
        logger.info(
            "run_role_turn: role=%s conv=%s 回显补轮: text_len=%d tool_calls=%d names=%s",
            getattr(rc, "role", "?"), conv_id,
            len(text2 or ""), len(tool_calls2 or []),
            [tc.get("function", {}).get("name", "?") for tc in (tool_calls2 or [])],
        )
        if tool_calls2:
            xml_leak_rounds = 0
            return text2 or "", tool_calls2
        if _is_unexecuted_toolcall_xml(text2 or ""):
            parsed2 = _parse_xml_toolcalls(text2)
            complete2 = [tc for tc in parsed2 if tc.get("complete", True)]
            if parsed2 and len(complete2) == len(parsed2):
                xml_leak_rounds = 0
                return "", parsed2
            logger.warning(
                "run_role_turn: role=%s conv=%s 回显补轮仍泄漏/不完整 → 协议失败",
                rc.role, conv_id,
            )
            raise ToolProtocolError("DSML/XML 工具调用未能恢复为结构化 tool_calls")
        
        if _is_unexecuted_toolcall_xml(text2 or ""):
            raise ToolProtocolError("DSML/XML 工具调用重试仍以正文返回")
        return (text2 or "").strip(), []

    # async def _enforce_findings_record() -> None:
    #     """v3.87：工具轮结论写回兜底——执行过工具但最终正文无结论锚点 → 补一轮。
    #
    #     触发条件：tool_results 非空（本轮确实执行了工具）+ 无用户取消/强制打断
    #     + 未卡确认门 + 正文非空 + 正文不含 _FINDINGS_ANCHOR。
    #     补写轮不带工具（_stream_once(current_msgs, [])），强制模型总结输出，
    #     避免再开工具循环；只补一次，失败保留原正文不破坏（静默告警）。
    #     """
    #     nonlocal full_response
    #     if not tool_results or cancel_event.is_set() or ctx.steer_force_done:
    #         return
    #     if getattr(state, "gate", None) is not None:
    #         return
    #     body = (full_response or "").strip()
    #     if not body or _FINDINGS_ANCHOR in full_response:
    #         return
    #     from backend.metrics import count_guard
    #     count_guard("findings_missing_retry")
    #     logger.warning(
    #         "run_role_turn: role=%s conv=%s 执行过工具(%d)但正文无结论锚点 → 补写结论重试一次",
    #         rc.role, conv_id, len(tool_results),
    #     )
    #     try:
    #         current_msgs.append({"role": "system", "content": _FINDINGS_RETRY_PROMPT})
    #         text2, tcs2 = await _stream_once(current_msgs, [])
    #     except Exception as e:
    #         logger.warning("run_role_turn: role=%s conv=%s 结论补写重试失败: %s", rc.role, conv_id, e)
    #         return
    #     if tcs2:
    #         logger.warning(
    #             "run_role_turn: role=%s conv=%s 结论补写轮返回工具调用（异常）→ 忽略",
    #             rc.role, conv_id,
    #         )
    #         return
    #     if text2 and text2.strip() and text2.strip() != body:
    #         full_response = text2
    #         logger.info(
    #             "run_role_turn: role=%s conv=%s 结论补写成功: text_len=%d anchor=%s",
    #             rc.role, conv_id, len(text2), _FINDINGS_ANCHOR in text2,
    #         )

    try:
        
        
        xml_leak_rounds = 0
        if not tools:
            
            await _inject_steer_into(current_msgs)
            text, _ = await _stream_once(current_msgs, [])
            _write_round_text(text or "")

            # 纯思考泄漏（无工具轮对称分支）：仅输出 reasoning 无正文 → 注入精简提示
            # 最多重试 _PURE_THINKING_RETRY_LIMIT 次；仍失败则明确提示用户，不静默以空文本结束
            if (last_round_reasoning or "").strip() and not (text or "").strip():
                from backend.metrics import count_guard
                count_guard("pure_thinking_leak")
                logger.warning(
                    "run_role_turn: role=%s conv=%s 无工具轮纯思考泄漏（仅 reasoning %d 字，无正文）"
                    "→ 注入精简提示重试 %d 次",
                    rc.role, conv_id, len(last_round_reasoning or ""), _PURE_THINKING_RETRY_LIMIT,
                )
                current_msgs.append({"role": "system", "content": _PURE_THINKING_RETRY_PROMPT_NOTOOLS})
                text, _ = await _retry_pure_thinking(current_msgs, [])
                _write_round_text(text or "")
                if (last_round_reasoning or "").strip() and not (text or "").strip():
                    count_guard("pure_thinking_leak_unresolved")
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 无工具轮纯思考泄漏重试 %d 次仍失败 → 明确提示收尾（不静默）",
                        rc.role, conv_id, _PURE_THINKING_RETRY_LIMIT,
                    )
                    _write_round_text(_PURE_THINKING_LEAK_NOTE)
            elif not (text or "").strip() and not last_truncated:
                from backend.metrics import count_guard
                count_guard("empty_response")
                logger.warning(
                    "run_role_turn: role=%s conv=%s 无工具轮空响应（无正文/无 reasoning）"
                    "→ 注入提示重试 %d 次",
                    rc.role, conv_id, _EMPTY_RESPONSE_RETRY_LIMIT,
                )
                current_msgs.append({"role": "system", "content": _EMPTY_RESPONSE_RETRY_PROMPT_NOTOOLS})
                text, _ = await _retry_empty_response(current_msgs, [])
                _write_round_text(text or "")
                if not (text or "").strip():
                    count_guard("empty_response_unresolved")
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 无工具轮空响应重试 %d 次仍失败 → 明确提示收尾（不静默）",
                        rc.role, conv_id, _EMPTY_RESPONSE_RETRY_LIMIT,
                    )
                    _write_round_text(_EMPTY_RESPONSE_NOTE)

            
            
            if _is_unexecuted_toolcall_xml(full_response):
                logger.warning(
                    "run_role_turn: role=%s conv=%s 无工具轮 XML 泄漏 → 协议失败",
                    rc.role, conv_id,
                )
                raise ToolProtocolError("无工具轮仍返回 DSML/XML 工具调用")
            
            
            
            if steer_queue is not None and getattr(steer_queue, "immediate_pending", 0) > 0:
                await _inject_steer_into(current_msgs)
                try:
                    text2, _ = await _stream_once(current_msgs, [])
                    _append_round_text("\n\n" + text2 if text2 else "")
                except Exception:
                    pass
            
            if cancel_event.is_set() and not _queue_has_force(steer_queue) and not ctx.steer_force_done:
                _append_round_text("\n已停止生成。")
        else:
            consecutive_failures = 0
            tool_iter = 0
            
            
            reasoning_heavy_rounds = 0
            _REASONING_HEAVY_RATIO = 0.85
            _REASONING_HEAVY_LIMIT = 3
            _REASONING_SLIM_PROMPT = (
                "【系统提示】检测到最近多轮思考（reasoning）占比过高且未调用工具，"
                "请在保持结论质量的前提下精简推理，直接给出行动或答案。"
            )
            
            repeat_key = ""
            repeat_count = 0
            repeat_hit: dict | None = None
            repeat_grace_used = False
            stopped_keys: set = set()
            injected_inline_images: list = []
            
            _retry_freed = False
            while True:
                _begin_round_text()
                if getattr(state, "gate", None) is not None:
                    break
                if ctx.steer_force_done:
                    break
                if cancel_event.is_set() and not _queue_has_force(steer_queue):
                    _append_round_text("\n已停止生成。")
                    break
                
                await _inject_steer_into(current_msgs)
                if repeat_hit is not None:
                    
                    from backend.metrics import count_guard
                    count_guard("repeat_guard")
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 空转守卫命中（相同 tool+args 连续 %d 次: %s）",
                        rc.role, conv_id, repeat_hit["count"], repeat_hit["name"],
                    )
                    if not repeat_grace_used:
                        repeat_grace_used = True
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 空转守卫命中后放行一轮换策略工具轮（%s × %d）",
                            rc.role, conv_id, repeat_hit["name"], repeat_hit["count"],
                        )
                        current_msgs.append({
                            "role": "user",
                            "content": _REPEAT_GRACE_PROMPT.format(
                                name=repeat_hit["name"], count=repeat_hit["count"]),
                        })
                        repeat_hit = None
                        repeat_key, repeat_count = "", 0
                        continue
                    try:
                        text, _ = await _stream_once(current_msgs, [])
                        _write_round_text(text or (full_response or ""))
                    except Exception:
                        _append_round_text("\n（检测到重复工具调用，停止继续调用工具。）")
                    full_response, _tcs, _freed = await _close_round_leak_retry(full_response)
                    _write_round_text(full_response)
                    if _freed:
                        _retry_freed = True
                        repeat_hit = None
                        tool_calls = _tcs
                        text = ""
                        continue
                    break
                tool_iter += 1
                if tool_iter > max_tool_iters:
                    
                    
                    
                    
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 工具轮数超限(%d) → 无工具收尾轮",
                        rc.role, conv_id, max_tool_iters,
                    )
                    from backend.metrics import count_guard
                    count_guard("tool_iters_exceed")
                    try:
                        text, _ = await _stream_once(current_msgs, [])
                        _write_round_text(text or (full_response or ""))
                    except Exception as e:
                        
                        
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 工具轮数超限收尾轮失败: %s",
                            rc.role, conv_id, e,
                        )
                        _append_round_text("\n（已达工具调用上限，停止继续调用工具。）")
                    full_response, _tcs, _freed = await _close_round_leak_retry(full_response)
                    _write_round_text(full_response)
                    if _freed:
                        _retry_freed = True
                        tool_iter = 0
                        tool_calls = _tcs
                        text = ""
                        continue
                    break
                
                
                text, tool_calls = await _stream_once(current_msgs, tools)

                
                
                
                
                
                
                if usage_data:
                    comp = usage_data.get("completion_tokens", 0) or 0
                    reas = usage_data.get("reasoning_tokens", 0) or 0
                    if reas > 0 and comp > 0 and reas / comp > _REASONING_HEAVY_RATIO and not tool_calls:
                        reasoning_heavy_rounds += 1
                    else:
                        reasoning_heavy_rounds = 0
                    if reasoning_heavy_rounds >= _REASONING_HEAVY_LIMIT:
                        logger.info(
                            "run_role_turn: role=%s conv=%s 思考占比连续 %d 轮 >%.0f%% → 注入精简提示",
                            rc.role, conv_id, reasoning_heavy_rounds, _REASONING_HEAVY_RATIO * 100,
                        )
                        current_msgs.append({"role": "system", "content": _REASONING_SLIM_PROMPT})
                        reasoning_heavy_rounds = 0

                # 纯思考泄漏：本轮仅输出 reasoning（无正文/无工具调用）→ 注入精简提示
                # 最多重试 _PURE_THINKING_RETRY_LIMIT 次收敛到行动/正文；仍失败则明确提示用户，
                # 不静默以空文本结束（reasoning-heavy 守卫按 usage token 占比计数，未覆盖单轮 comp=0 情形）。
                if (last_round_reasoning or "").strip() and not (text or "").strip() and not tool_calls:
                    from backend.metrics import count_guard
                    count_guard("pure_thinking_leak")
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 纯思考泄漏（仅 reasoning %d 字，无正文/无工具）"
                        "→ 注入精简提示重试 %d 次",
                        rc.role, conv_id, len(last_round_reasoning or ""), _PURE_THINKING_RETRY_LIMIT,
                    )
                    current_msgs.append({"role": "system", "content": _PURE_THINKING_RETRY_PROMPT})
                    reasoning_heavy_rounds = 0
                    text, tool_calls = await _retry_pure_thinking(current_msgs, tools)
                    if (last_round_reasoning or "").strip() and not (text or "").strip() and not tool_calls:
                        count_guard("pure_thinking_leak_unresolved")
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 纯思考泄漏重试 %d 次仍失败 → 明确提示收尾（不静默）",
                            rc.role, conv_id, _PURE_THINKING_RETRY_LIMIT,
                        )
                        text = _PURE_THINKING_LEAK_NOTE
                elif not (text or "").strip() and not tool_calls and not last_truncated:
                    from backend.metrics import count_guard
                    count_guard("empty_response")
                    logger.warning(
                        "run_role_turn: role=%s conv=%s 空响应（无正文/无 reasoning/无工具）"
                        "→ 注入提示重试 %d 次",
                        rc.role, conv_id, _EMPTY_RESPONSE_RETRY_LIMIT,
                    )
                    current_msgs.append({"role": "system", "content": _EMPTY_RESPONSE_RETRY_PROMPT})
                    reasoning_heavy_rounds = 0
                    text, tool_calls = await _retry_empty_response(current_msgs, tools)
                    if not (text or "").strip() and not tool_calls:
                        count_guard("empty_response_unresolved")
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 空响应重试 %d 次仍失败 → 明确提示收尾（不静默）",
                            rc.role, conv_id, _EMPTY_RESPONSE_RETRY_LIMIT,
                        )
                        text = _EMPTY_RESPONSE_NOTE

                
                
                
                
                
                if not getattr(state, "test_list", None) and tool_calls:
                    from backend.orchestration.fsm import _extract_test_list_from_text

                    parsed = _extract_test_list_from_text(text)
                    if parsed:
                        state.test_list = parsed
                        try:
                            await emit(websocket, {
                                "type": "test_list_emitted",
                                "conversation_id": conv_id,
                                "test_list": parsed,
                            })
                        except Exception:
                            pass

                if tool_calls:
                    
                    xml_leak_rounds = 0

                if not tool_calls:
                    _write_round_text(text or "")

                    if _is_unexecuted_toolcall_xml(full_response):
                        full_response, tool_calls = await _retry_xml_leak(full_response)
                        _write_round_text("" if tool_calls else full_response)
                        logger.info(
                            "run_role_turn: role=%s conv=%s 泄漏处理①_retry_xml_leak 返回: tool_calls=%d names=%s",
                            getattr(rc, "role", "?"), conv_id,
                            len(tool_calls or []),
                            [tc.get("function", {}).get("name", "?") for tc in (tool_calls or [])],
                        )
                        if tool_calls:
                            
                            text = ""
                        else:
                            
                            
                            text = full_response
                    if not tool_calls:
                        
                        
                        
                        full_response, tool_calls = await _recover_xml_leak(full_response)
                        _write_round_text("" if tool_calls else full_response)
                        logger.info(
                            "run_role_turn: role=%s conv=%s 泄漏处理②_recover_xml_leak 返回: tool_calls=%d text_len=%d",
                            getattr(rc, "role", "?"), conv_id,
                            len(tool_calls or []), len(full_response or ""),
                        )
                        if tool_calls:
                            
                            text = ""
                        else:
                            
                            
                            if steer_queue is not None and getattr(steer_queue, "immediate_pending", 0) > 0:
                                await _inject_steer_into(current_msgs)
                                try:
                                    text2, _ = await _stream_once(current_msgs, [])
                                    _append_round_text("\n\n" + text2 if text2 else "")
                                except Exception:
                                    pass
                            if _is_unexecuted_toolcall_xml(full_response):
                                raise ToolProtocolError("DSML/XML 工具调用未能恢复为结构化 tool_calls")
                            break

                
                
                
                
                _write_round_text(text or "")
                logger.info(
                    "run_role_turn: role=%s conv=%s 进入工具执行循环: %s",
                    getattr(rc, "role", "?"), conv_id,
                    [tc.get("function", {}).get("name", "?") for tc in tool_calls],
                )
                assistant_msg = {"role": "assistant", "content": text, "tool_calls": tool_calls}
                if last_round_reasoning:
                    assistant_msg["reasoning_content"] = last_round_reasoning
                current_msgs.append(assistant_msg)
                from backend.tools import tool_registry
                pending_inline_images: list = []

                
                
                
                
                
                
                def _is_readonly_tool(tool_obj) -> bool:
                    perms = getattr(tool_obj, "permissions", {"read"}) or {"read"}
                    return "write" not in perms and "command" not in perms

                
                
                
                def _idem_key(tc_id: str, tool_obj) -> bool:
                    return bool(tc_id) and not _is_readonly_tool(tool_obj)

                async def _run_one_tool(tc):
                    """执行单个工具调用：解析 → running 事件 → 执行 → 回填 → done/error。"""
                    nonlocal consecutive_failures, _write_confirm_pending
                    func = tc["function"]
                    from backend.tools.base import strip_tool_prefix

                    name = strip_tool_prefix(func["name"])
                    logger.info(
                        "run_role_turn: role=%s conv=%s _run_one_tool 开始执行: name=%s id=%s",
                        getattr(rc, "role", "?"), conv_id, name, tc.get("id", ""),
                    )
                    tool = tool_registry.get(name)
                    if not tool:
                        await emit(websocket, {
                            "type": "tool_event", "conversation_id": conv_id, "name": name,
                            "status": "error", "message": f"未知工具: {name}",
                        })
                        consecutive_failures += 1
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": _wrap_tool_result(json.dumps({"error": f"未知工具: {name}", "可用工具": tool_registry.list_tool_names()}, ensure_ascii=False)),
                        })
                        return
                    
                    idem_map = getattr(state, "idempotency_map", None) or {}
                    if _idem_key(tc.get("id"), tool) and tc.get("id") in idem_map:
                        cached = idem_map[tc["id"]]
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": cached.get("content", ""),
                        })
                        meta = cached.get("meta") or {"name": name, "success": True, "data": None}
                        tool_results.append({**meta, "idempotent": True})
                        await emit(websocket, {
                            "type": "tool_event", "conversation_id": conv_id, "name": name,
                            "status": "done", "tool_call_id": tc.get("id"),
                            "message": "幂等命中（同 request_id 已执行，复用首次结果，0 重执行）",
                        })
                        return
                    try:
                        args = json.loads(func.get("arguments") or "{}")
                    except Exception as e:
                        
                        
                        
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 工具 %s arguments 解析失败: %s",
                            rc.role, conv_id, name, e,
                        )
                        await emit(websocket, {
                            "type": "tool_event", "conversation_id": conv_id, "name": name,
                            "status": "error", "tool_call_id": tc.get("id"),
                            "message": f"参数 JSON 解析失败: {e}",
                        })
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": _wrap_tool_result(json.dumps(
                                {"success": False, "message": f"工具 {name} 参数 JSON 解析失败: {e}。请修正 arguments 为合法 JSON 后重新调用（不要省略、不要截断参数）"},
                                ensure_ascii=False,
                            )),
                        })
                        tool_results.append({"name": name, "success": False, "data": None})
                        consecutive_failures += 1
                        return
                    
                    nonlocal repeat_key, repeat_count, repeat_hit
                    key = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                    if key in stopped_keys:
                        await emit(websocket, {
                            "type": "tool_event", "conversation_id": conv_id, "name": name,
                            "status": "error", "tool_call_id": tc.get("id"),
                            "message": "该调用刚被用户中断，已拦截原样重试",
                        })
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": _wrap_tool_result(json.dumps(
                                {"success": False, "message": _TOOL_STOP_REPLAY_HINT.format(name=name)},
                                ensure_ascii=False,
                            )),
                        })
                        consecutive_failures += 1
                        return
                    if key == repeat_key:
                        repeat_count += 1
                    else:
                        repeat_key, repeat_count = key, 1
                    if repeat_count >= _repeat_guard_cap(name, args, guards_cfg):
                        repeat_hit = {"name": name, "count": repeat_count}
                        current_msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": _wrap_tool_result(json.dumps(
                                {"success": False, "message": f"检测到重复调用（相同 tool+args 连续 {repeat_count} 次），请换策略或上报"},
                                ensure_ascii=False,
                            )),
                        })
                        return
                    try:
                        await emit(websocket, {
                            "type": "tool_event", "conversation_id": conv_id, "name": name,
                            "status": "running", "tool_call_id": tc.get("id"),
                            "arguments": _compact_args(args),
                        })
                    except Exception:
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 工具 %s running 事件推送失败（WS 可能断开）",
                            rc.role, conv_id, name,
                        )
                    
                    
                    
                    
                    
                    
                    
                    
                    if name in ("apply_patch", "command") \
                            and not getattr(state, "_first_write_approved", False):
                        from backend.core.context import resolve_permission_mode
                        _pmode = resolve_permission_mode(ctx.config or {})
                        
                        
                        if _pmode == "ask":
                            from backend.orchestration.state import Gate
                            state.gate = Gate.WAIT_CONFIRM
                            state.confirm_kind = "first_write"
                            try:
                                await emit(websocket, {
                                    "type": "assistant_message",
                                    "conversation_id": conv_id,
                                    "role": "main",
                                    "content": (f"📋 **操作确认**：即将调用 `{name}`（非只读操作），"
                                                f"确认执行？回复「确认/继续」或提出调整意见。"),
                                })
                            except Exception:
                                pass
                            _write_confirm_pending = True
                            return
                        state._first_write_approved = True  
                    
                    
                    
                    _ckpt_append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": name,
                        "status": "pending",
                    })
                    
                    
                    
                    _tool_id = str(tc.get("id") or "")
                    _interrupted = False
                    async with _tool_stop_scope(conv_id, _tool_id) as _stop_ev:
                        try:
                            result, _interrupted = await _exec_tool_interruptible(
                                lambda: _exec_tool_call(
                                    tool, name, args,
                                    role=getattr(rc, "role", "?"),
                                    conv_id=conv_id,
                                    workspace=ctx.workspace or "",
                                    config=ctx.config,
                                    memory=ctx.memory,
                                    tool_call_id=_tool_id,
                                ),
                                _stop_ev,
                            )
                        except Exception as e:
                            from backend.tools.base import ToolResult
                            result = ToolResult(success=False, message=f"工具执行异常: {e}")
                            _interrupted = False
                    if _interrupted:
                        from backend.tools.base import ToolResult

                        stopped_keys.add(key)
                        _stop_reason = str(getattr(result, "message", "") or "")[:200]
                        _stop_partial = getattr(result, "data", None)
                        result = ToolResult(
                            success=False,
                            message=_TOOL_STOP_HINT.format(name=name, reason=_stop_reason or "已终止"),
                            data={"cancelled_by_user": True, "partial": _stop_partial},
                        )
                    
                    for _img in _take_inline_images(result):
                        if _img not in pending_inline_images:
                            pending_inline_images.append(_img)
                    content_str = _truncate_tool_result(
                        result.to_dict(), _tool_result_limit(ctx.config))
                    current_msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": content_str})
                    tool_results.append({"name": name, "success": result.success, "data": result.data})
                    try:
                        anchor_records.append(_anchor_record(len(anchor_records) + 1, name, args, result))
                    except Exception:
                        logger.debug("run_role_turn: conv=%s 记录工具锚点失败: %s", conv_id, exc_info=True)
                    if result.success and not _is_readonly_tool(tool):
                        try:
                            from backend.tools.subtask_tool import _patch_op_targets, _command_redirect_targets
                            from backend.orchestration.verification import MutationJournal

                            _jt = []
                            if name == "apply_patch":
                                _jt = _patch_op_targets(str(args.get("patch") or ""))
                            elif name == "command":
                                _jt = _command_redirect_targets(str(args.get("command") or ""))
                            elif name == "download_file":
                                _jt = [str(args.get("dest") or "")] if args.get("dest") else []
                            if _jt:
                                MutationJournal().append(conv_id, name, _jt, ctx.workspace or "")
                        except Exception:
                            logger.debug(
                                "run_role_turn: journal append failed: conv=%s tool=%s",
                                conv_id, name, exc_info=True,
                            )
                    
                    
                    if name == "web_fetch" and result.success:
                        _wc = state.anchor_stats.setdefault("web_fetch_count", 0)
                        state.anchor_stats["web_fetch_count"] = int(_wc) + 1
                    
                    
                    _ckpt_append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": name,
                        "content": content_str,
                        "success": result.success,
                        "status": "done",
                    })
                    
                    if _idem_key(tc.get("id"), tool):
                        idem_map = getattr(state, "idempotency_map", None)
                        if idem_map is None:
                            idem_map = state.idempotency_map = {}
                        idem_map[tc["id"]] = {
                            "content": content_str,
                            "meta": {"name": name, "success": result.success, "data": result.data},
                        }
                    _stopped_by_user = bool(
                        isinstance(result.data, dict) and result.data.get("cancelled_by_user")
                    )
                    if not result.success:
                        reason = (result.message or "未知原因")[:120]
                        try:
                            await emit(websocket, {
                                "type": "tool_event", "conversation_id": conv_id, "name": name,
                                "status": "error", "tool_call_id": tc.get("id"),
                                "message": reason, "result": _compact_result(result),
                            })
                        except Exception:
                            logger.warning(
                                "run_role_turn: role=%s conv=%s 工具 %s error 事件推送失败",
                                rc.role, conv_id, name,
                            )
                        if not _stopped_by_user:
                            consecutive_failures += 1
                    else:
                        try:
                            await emit(websocket, {
                                "type": "tool_event", "conversation_id": conv_id, "name": name,
                                "status": "done", "tool_call_id": tc.get("id"),
                                "result": _compact_result(result),
                            })
                        except Exception:
                            logger.warning(
                                "run_role_turn: role=%s conv=%s 工具 %s done 事件推送失败",
                                rc.role, conv_id, name,
                            )
                        consecutive_failures = 0

                readonly_tasks: list[asyncio.Task] = []
                
                _write_confirm_pending = False

                async def _flush_readonly():
                    if readonly_tasks:
                        await asyncio.gather(*readonly_tasks, return_exceptions=True)
                        readonly_tasks.clear()

                def _inject_inline_images() -> None:
                    """把本批工具取回的原图作为一条 user 消息附图注入上下文（下一轮请求模型即可直接看到）。"""
                    if not pending_inline_images:
                        return
                    fresh = [u for u in pending_inline_images if u not in injected_inline_images]
                    pending_inline_images.clear()
                    if not fresh:
                        return
                    limit = _inline_vision_limit(ctx.config)
                    room = max(0, limit - len(injected_inline_images))
                    batch = fresh[:room]
                    if batch:
                        injected_inline_images.extend(batch)
                    note = f"（vision_analyze 取回 {len(fresh)} 张图片"
                    if batch:
                        note += (f"：其中 {len(batch)} 张原图见本条消息附图，请直接查看作答，"
                                 "不要重复调用 vision_analyze")
                    if len(fresh) > len(batch):
                        note += f"；另有 {len(fresh) - len(batch)} 张超出本轮注入上限（{limit} 张）未附图"
                    note += "）"
                    message = {"role": "user", "content": note}
                    if batch:
                        message["images"] = batch
                    current_msgs.append(message)

                for tc in tool_calls:
                    if cancel_event.is_set() or _write_confirm_pending:
                        logger.warning(
                            "run_role_turn: role=%s conv=%s 工具执行中断（本批 %d 个）: cancel=%s write_confirm=%s",
                            getattr(rc, "role", "?"), conv_id,
                            len(tool_calls), cancel_event.is_set(), _write_confirm_pending,
                        )
                        break
                    name = (tc.get("function") or {}).get("name", "")
                    from backend.tools.base import strip_tool_prefix

                    name = strip_tool_prefix(name)
                    _tc_tool = tool_registry.get(name)
                    
                    if _tc_tool is not None and _is_readonly_tool(_tc_tool):
                        
                        readonly_tasks.append(asyncio.create_task(_run_one_tool(tc)))
                    else:
                        
                        await _flush_readonly()
                        if _write_confirm_pending:
                            break  
                        await _run_one_tool(tc)
                await _flush_readonly()
                _inject_inline_images()

                if cancel_event.is_set() and not _queue_has_force(steer_queue) and not ctx.steer_force_done:
                    _write_round_text(full_response or text or "")
                    _append_round_text("\n已停止生成。")
                    break

                if consecutive_failures >= CONSECUTIVE_FAIL_LIMIT:
                    text, _ = await _stream_once(current_msgs, [])
                    _write_round_text(text or "")
                    break

            # await _enforce_findings_record()

    except Exception as e:
        
        
        
        
        
        
        from backend.core.context import is_disconnect_error
        if is_disconnect_error(e):
            logger.warning(
                "run_role_turn: role=%s conv=%s 连接断开 → 返回收尾本轮（turn_done 落库）",
                rc.role, conv_id,
            )
            _append_round_text("\n（连接中断，本轮未完成；重连后可从检查点续跑。）")
            return {
                "text": _merged_turn_text(),
                "reasoning": reasoning_total,
                "tool_results": tool_results,
                "anchors": anchor_records,
                "usage": usage_data,
            }
        if isinstance(e, ToolProtocolError):
            logger.error(
                "run_role_turn: role=%s conv=%s 工具协议异常逃逸（交由上层自动续跑/收尾）: %s",
                rc.role, conv_id, e,
            )
            raise
        logger.exception(f"run_role_turn error: role={rc.role} conv={conv_id}: {e}")
        friendly = _friendly_error_text(e, rc.role)
        
        try:
            await emit(websocket, {
                "type": "error",
                "conversation_id": conv_id,
                "content": friendly,
            })
        except Exception:
            pass
        
        
        
        
        run_error = friendly
        state.abort_reason = "llm_error"
        try:
            await emit(websocket, {
                "type": "pipeline_abort",
                "conversation_id": conv_id,
                "abort_reason": "llm_error",
            })
        except Exception:
            pass
    finally:
        
        
        
        if cancel_event.is_set() and user_stop_event.is_set():
            await _mark_user_stop(state, websocket, user_stop_event)
        
        
        
        
        
        
        
        
        
        
        if _turn_registered:
            from backend.orchestration.turn_registry import unregister_turn

            unregister_turn(conv_id)
        elif _stop_task is not None and not _stop_task.done():
            _stop_task.cancel()
            try:
                await _stop_task
            except (asyncio.CancelledError, Exception):
                pass

    stopped_by_user = bool(cancel_event.is_set() and user_stop_event.is_set())
    
    
    
    
    
    
    _final_text = _strip_thinking_blocks(_merged_turn_text())
    if _final_text and _is_unexecuted_toolcall_xml(_final_text):
        _diag = _protocol_error_diag(
            rc, bool(tools), bool((reasoning_total or "").strip()),
            bool(tool_calls), _last_finish_reason, _leak_retry_total,
        )
        logger.error(
            "run_role_turn: role=%s conv=%s protocol_error=%s model=%s provider=%s "
            "host=%s has_tools=%s has_reasoning=%s has_tool_calls=%s finish_reason=%s "
            "retry_count=%d text_len=%d",
            rc.role, conv_id, _diag["protocol_error"], _diag["model"],
            _diag["provider"], _diag["host"], _diag["has_tools"],
            _diag["has_reasoning"], _diag["has_structured_tool_calls"],
            _diag["finish_reason"], _diag["retry_count"], len(_final_text),
        )
        try:
            from backend.trace import trace_event
            trace_event("protocol_error", role=rc.role, text_len=len(_final_text), **_diag)
        except Exception:
            pass
        raise ToolProtocolError("DSML/XML 工具调用未恢复，拒绝作为正文返回")
    return {
        "text": _final_text,
        "reasoning": reasoning_total,  
        "tool_results": tool_results,
        "anchors": anchor_records,
        "usage": usage_data,
        "force_done": getattr(ctx, "steer_force_done", False),
        **({"stream_interrupted": True} if stream_interrupted else {}),
        **({"error": run_error} if run_error else {}),
        **({"stopped": True} if stopped_by_user else {}),
    }
