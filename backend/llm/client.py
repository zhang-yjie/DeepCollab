"""LLM protocol client — 封装 OpenAI 兼容协议的调用层。

只负责“给定 model/api_key/base_url，去调 API”，不感知 provider 注册表细节、
角色、会话。

支持三种端点协议（api_format，provider 级可配，缺省 chat_completions）：
  - chat_completions: 标准 OpenAI Chat Completions（现状，零回归）
  - responses: OpenAI Responses API（DeepSeek 官方 https://api.deepseek.com + /responses）
  - anthropic: Anthropic Messages API（POST {base_url}/v1/messages，SSE；协议翻译见
    backend/llm/anthropic.py）
对外契约（方法名/参数/返回值/流式事件协议）三种格式完全一致，翻译在此层完成。
"""

import asyncio
import contextvars
import importlib
import logging
import random
import re
import time
from typing import TYPE_CHECKING, Any, AsyncGenerator
import httpx

from backend.trace import traced_llm

from backend.llm.anthropic import (
    AnthropicStream,
    build_headers,
    build_payload,
    finish_reason_of,
    merge_usage,
    messages_url,
    parse_message,
    thinking_kwargs,
    translate_usage,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from openai import AsyncOpenAI


_openai_mod: Any = None


def _oa() -> Any:
    global _openai_mod
    if _openai_mod is None:
        import openai

        _openai_mod = openai
    return _openai_mod


def preload_openai() -> None:
    _oa()









DEFAULT_MAX_TOKENS = 100_000          
DEFAULT_FREQUENCY_PENALTY = 0.3    
DEFAULT_PRESENCE_PENALTY = 0.2     










class _RequestCancelled(Exception):
    """请求建立/退避等待期间用户停止（cancel_event 置位）→ 内部信号。

    继承 Exception 但只在流式函数内部捕获消化（yield 空收尾），不逃逸到
    role_runner 的 LLM 异常分支（避免误判 abort(llm_error)）。
    """


async def _iter_with_cancel(stream, cancel_event: asyncio.Event | None):
    """底层流迭代与 cancel_event 竞速。yield (chunk, cancelled: bool)。

    - cancel_event 为 None → 原样透传（零行为差异）；
    - cancel 先到 → yield (None, True) 后结束（调用方 break）；
    - chunk 先到 → yield (chunk, False)。
    """
    if cancel_event is None:
        async for chunk in stream:
            yield chunk, False
        return
    aiter = stream.__aiter__()
    while True:
        if cancel_event.is_set():
            yield None, True
            return
        next_task = asyncio.create_task(aiter.__anext__())
        cancel_task = asyncio.create_task(cancel_event.wait())
        done, _pending = await asyncio.wait(
            {next_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_task in done and not next_task.done():
            
            next_task.cancel()
            try:
                await next_task
            except (asyncio.CancelledError, StopAsyncIteration):
                
                
                
                pass
            yield None, True
            return
        cancel_task.cancel()
        try:
            chunk = next_task.result()
        except StopAsyncIteration:
            return
        yield chunk, False


# 瞬时错误重试预算（v3.90 / v3.91；2026-10-10 起请求建立与流读取两阶段共用同一套）：
# - 流读取阶段中断：RemoteProtocolError 发生在 _create_with_retry 返回 stream 对象之后的
#   async for 迭代阶段（mimo 官方 api 事故：HTTP 200 后流未完整即断连），原逻辑不重试 →
#   LLM 错误 abort。此处补「未产出正文可安全重试、已产出正文降级收尾」的读取层保护。
# - 请求建立阶段瞬时错误（连接失败/读超时/408/429/5xx）：原按次数封顶（默认 3 次），故障
#   窗口持续数十秒即提前放弃（2026-09-26 生产事故：连续多轮流中断全部失败），现与本预算统一。
# - 120s 总窗口 + 指数抖动退避（2026-10-10 用户拍板；此前请求层为次数封顶、流中断为 60s）：瞬断
#   常成簇出现，固定间隔无抖动容易让并发请求同步重试、再次撞上同一故障窗口；而按次数封顶时，
#   故障窗口持续数十秒即提前放弃。窗口自首次失败起算，重试请求自身的耗时同样占用窗口，
#   窗口耗尽即上抛原异常（不再切换备用 provider，见 _create_with_retry）。
#   base/cap 可由 llm_retry 配置（backoff_base_s / backoff_max_s）覆盖。
_RETRY_WINDOW = 120.0
_RETRY_BASE_DELAY = 2.0
_RETRY_MAX_DELAY = 8.0


_STREAM_INTERRUPT_MODULES = ("httpx", "httpx2", "httpcore", "httpcore2")
_STREAM_INTERRUPT_ATTRS = ("TransportError", "TimeoutException", "NetworkError", "ProtocolError")


def _collect_stream_interrupt_types(
    module_names: tuple[str, ...] = _STREAM_INTERRUPT_MODULES,
) -> tuple[type, ...]:
    """收集流读取阶段的传输层中断异常类型（未安装的包自动跳过，结果可直接用于 except）。

    openai SDK 2.x 走 httpx、3.x 走 httpx2，两套异常类分属 httpx.TransportError /
    httpx2.TransportError 且互不继承——实测 isinstance(httpx2.ReadTimeout("x"),
    httpx.TransportError) is False。只捕 httpx.* 时 httpx2 的读超时/读错误会裸抛到
    role_runner → 整轮 ABORT(llm_error)，已产出的思考既不落库也无提示
    （2026-09-26 生产事故）。httpcore / httpcore2 原始异常同样可能裸抛
    （httpx 的 map_httpcore_exceptions 覆盖不到读取层迭代）。
    """
    types: list[type] = [_oa().APIConnectionError]
    for name in module_names:
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        for attr in _STREAM_INTERRUPT_ATTRS:
            t = getattr(mod, attr, None)
            if isinstance(t, type) and issubclass(t, BaseException) and t not in types:
                types.append(t)
    return tuple(types)


_STREAM_INTERRUPT_TYPES: tuple[type, ...] | None = None


def _stream_interrupt_types() -> tuple[type, ...]:
    """流中断异常类型集合（惰性初始化并缓存；except 子句统一经此取，禁止直接引用常量）。

    except 的目标表达式在异常发生时求值，直接写常量会在未初始化时得到 None，
    抛 TypeError: catching classes that do not inherit from BaseException is not allowed，
    把真正的流中断顶掉、重试保护整体失效（2026-10-26 事故）。
    """
    global _STREAM_INTERRUPT_TYPES
    if _STREAM_INTERRUPT_TYPES is None:
        _STREAM_INTERRUPT_TYPES = _collect_stream_interrupt_types()
    return _STREAM_INTERRUPT_TYPES


def is_stream_interrupt(exc: BaseException) -> bool:
    """流读取阶段的中断类异常判定（httpx / httpx2 / httpcore / httpcore2 + openai 包装类）。

    语义：连接已建立、流未读完（对端提前关闭 chunked 流、读超时、读错误等）——
    未产出正文时重建请求重试是安全的（无副作用），已产出正文时须降级收尾。
    """
    return isinstance(exc, _stream_interrupt_types())


def is_timeout_error(exc: BaseException) -> bool:
    """超时类异常判定（传输层 TimeoutException 系 + openai APITimeoutError + 内置 TimeoutError）。

    只按异常类型判定，不做裸 "timeout" 子串匹配：TypeError「Invalid timeout: ...」
    这类参数错误的消息里也带 timeout，按字符串会被误报成网络超时。
    """
    if isinstance(exc, TimeoutError):
        return True
    try:
        if isinstance(exc, _oa().APITimeoutError):
            return True
    except Exception:
        pass
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        t = getattr(mod, "TimeoutException", None)
        if isinstance(t, type) and isinstance(exc, t):
            return True
    return False


_STREAM_ERROR_RETRY_HINTS = (
    "rate_limit", "rate limit", "too many requests", "too many concurrent streams",
    "overloaded", "overload", "internal_error", "server_error", "api_error",
    "service_unavailable",
)
_STREAM_ERROR_RETRY_STATUS_RE = re.compile(r"\b(?:429|5\d\d)\b")


def _stream_error_retryable(message: str) -> bool:
    """SSE 流内 error 事件是否瞬时错误（限流/过载/5xx）：未产出正文时可安全重建请求重试。"""
    text = str(message or "").lower()
    if any(h in text for h in _STREAM_ERROR_RETRY_HINTS):
        return True
    return bool(_STREAM_ERROR_RETRY_STATUS_RE.search(text))


def _retry_delay(attempt: int, remaining: float | None = None,
                 base: float = _RETRY_BASE_DELAY, cap: float = _RETRY_MAX_DELAY) -> float:
    """第 attempt 次重试的等待时长（指数退避封顶 + ±20% 抖动，且不超过剩余窗口）。

    base × 2^(attempt-1) 封顶 cap，再乘 [0.8, 1.2) 随机因子：避免多路并发重试同步
    撞上同一故障窗口；remaining 为该次重试前的窗口剩余秒数；base/cap 可由 llm_retry
    配置（backoff_base_s / backoff_max_s）覆盖。

    指数位封顶 32 步：attempt 极大时 2**attempt 会是大整数，与 float 相乘抛
    OverflowError（2026-10-10 实测：未耗尽窗口的用例重试上千次即崩），
    而 2^32 步早已超过任何 cap。
    """
    steps = min(max(0, attempt - 1), 32)
    delay = min(base * (2 ** steps), cap)
    delay *= 0.8 + random.random() * 0.4
    if remaining is None:
        return delay
    return min(delay, max(0.0, remaining))


async def _retry_sleep(cancel_event: asyncio.Event | None, delay: float) -> bool:
    """重试的退避等待（请求层与流读取层共用），与 cancel_event 竞速。返回 False = 用户已停止。"""
    if cancel_event is None:
        await asyncio.sleep(delay)
        return True
    sleep_task = asyncio.create_task(asyncio.sleep(delay))
    cancel_task = asyncio.create_task(cancel_event.wait())
    done, _pending = await asyncio.wait(
        {sleep_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
    if cancel_task in done and not sleep_task.done():
        sleep_task.cancel()
        try:
            await sleep_task
        except (asyncio.CancelledError, Exception):
            pass
        return False
    cancel_task.cancel()
    return True


async def _await_with_cancel(awaitable, cancel_event: asyncio.Event | None):
    """等待 awaitable 与 cancel_event 竞速（请求建立层用）：返回结果，或抛 _RequestCancelled。

    cancel_event 为 None 时直接 await（不额外建任务）；非 None 时用户点停止即取消请求任务。
    """
    if cancel_event is None:
        return await awaitable
    task = asyncio.ensure_future(awaitable)
    cancel_task = asyncio.create_task(cancel_event.wait())
    done, _pending = await asyncio.wait(
        {task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
    if cancel_task in done and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        raise _RequestCancelled("cancelled by user stop")
    cancel_task.cancel()
    return task.result()


class _RetryWindow:
    """瞬时错误重试预算：120s 总窗口 + 指数退避封顶（v3.91；请求层与流读取层共用）。

    窗口自首次失败起算，每次重试取一次预算；剩余窗口 ≤ 0 即拒绝继续重试。
    window/base/cap 可由 llm_retry 配置（retry_window_s / backoff_base_s / backoff_max_s）覆盖。
    """

    def __init__(self, window: float = _RETRY_WINDOW, base: float = _RETRY_BASE_DELAY,
                 cap: float = _RETRY_MAX_DELAY, clock=time.monotonic):
        self._window = window
        self._base = base
        self._cap = cap
        self._clock = clock
        self._deadline: float | None = None
        self.attempt = 0

    @property
    def remaining(self) -> float:
        if self._deadline is None:
            return self._window
        return max(0.0, self._deadline - self._clock())

    @property
    def window(self) -> float:
        return self._window

    def take(self) -> tuple[bool, float]:
        now = self._clock()
        if self._deadline is None:
            self._deadline = now + self._window
        remaining = self._deadline - now
        if remaining <= 0:
            return False, 0.0
        self.attempt += 1
        return True, _retry_delay(self.attempt, remaining, self._base, self._cap)


_TIMEOUT_KWARGS = dict(connect=10, read=120, write=30, pool=10)
_HTTP_TIMEOUT = httpx.Timeout(**_TIMEOUT_KWARGS)


def _sdk_timeout():
    """按 openai SDK 实际用的传输层（2.x→httpx，3.x→httpx2）构造 Timeout。

    3.x 的 AsyncOpenAI 会把 timeout 交给 httpx2 客户端，传 httpx.Timeout 会直接
    TypeError: Invalid timeout（打包版「连接超时」误报的根因）。
    """
    try:
        from openai import _base_client as _bc

        mod = getattr(_bc, "httpx2", None) or getattr(_bc, "httpx", None)
    except Exception:
        mod = None
    return (mod or httpx).Timeout(**_TIMEOUT_KWARGS)


_SDK_TIMEOUT: Any = None


def _client_timeout():
    global _SDK_TIMEOUT
    if _SDK_TIMEOUT is None:
        _SDK_TIMEOUT = _sdk_timeout()
    return _SDK_TIMEOUT


CLIENT_USER_AGENT = "deep-collab/0.1.0"
OPENCODE_SESSION_HEADER = "x-opencode-session"
DEFAULT_OPENCODE_SESSION = "deep-collab"
_SESSION_CONTEXT: contextvars.ContextVar[str] = contextvars.ContextVar("llm_session_id", default="")


def set_session_context(conv_id: str) -> None:
    """登记当前任务所属会话 id（对话入口调用）。

    未显式传 session_id 的链路（压缩摘要、事实提取、识图、协议重试等）经
    session_headers 继承该值，保证同一会话的请求携带同一个 x-opencode-session。
    """
    _SESSION_CONTEXT.set(str(conv_id or ""))


def session_context() -> str:
    return _SESSION_CONTEXT.get()


def is_opencode_endpoint(base_url: str) -> bool:
    """opencode 网关判定（opencode.ai 及其子域）。"""
    try:
        host = (httpx.URL(str(base_url or "")).host or "").lower()
    except Exception:
        return False
    return host == "opencode.ai" or host.endswith(".opencode.ai")


def session_headers(base_url: str, session_id: str = "") -> dict:
    """opencode 网关会话标识头（Go 套餐硬性要求：缺失即 400 MissingSessionID）。

    取值优先级：显式 session_id > 当前任务会话上下文 > 固定客户端标识；
    非 opencode 端点返回空 dict（该头只发往 opencode）。
    """
    if not is_opencode_endpoint(base_url):
        return {}
    sid = str(session_id or "").strip() or session_context().strip() or DEFAULT_OPENCODE_SESSION
    return {OPENCODE_SESSION_HEADER: sid}


_CLIENT_CACHE: "dict[tuple[str, str], tuple[asyncio.AbstractEventLoop, AsyncOpenAI]]" = {}


def _make_client(api_key: str, base_url: str, http_client=None) -> "AsyncOpenAI":
    """统一 LLM 客户端工厂：UA 标识 + timeout + max_retries=1 + 按 (base_url, api_key) 缓存复用。"""
    headers = {"User-Agent": CLIENT_USER_AGENT}
    if http_client is not None:
        return _oa().AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=_client_timeout(),
            max_retries=1,
            default_headers=headers,
            http_client=http_client,
        )
    loop = asyncio.get_running_loop()
    key = (base_url, api_key)
    entry = _CLIENT_CACHE.get(key)
    if entry is None or entry[0] is not loop:
        client = _oa().AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=_client_timeout(),
            max_retries=1,
            default_headers=headers,
        )
        _CLIENT_CACHE[key] = (loop, client)
    return _CLIENT_CACHE[key][1]


_HTTP_CLIENT_CACHE: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}


def _make_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _HTTP_CLIENT_CACHE.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=_HTTP_TIMEOUT,
            headers={"User-Agent": CLIENT_USER_AGENT},
        )
        _HTTP_CLIENT_CACHE[loop] = client
    return client


def _json_body(resp) -> dict:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _http_status_error(status: int, text: str, url: str) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", url)
    resp = httpx.Response(
        status, request=req, content=(text or "")[:2000].encode("utf-8", "replace"))
    return httpx.HTTPStatusError(
        f"HTTP {status}: {(text or '')[:500]}", request=req, response=resp)


async def _anthropic_send(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    payload: dict,
    session_id: str = "",
    stream: bool = False,
):
    url = messages_url(base_url)
    headers = build_headers(
        api_key, CLIENT_USER_AGENT, session_headers(base_url, session_id), stream=stream)
    if not stream:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code >= 400:
            raise _http_status_error(resp.status_code, resp.text, url)
        return resp
    req = client.build_request("POST", url, json=payload, headers=headers)
    resp = await client.send(req, stream=True)
    if resp.status_code >= 400:
        body = await resp.aread()
        try:
            await resp.aclose()
        except Exception:
            pass
        raise _http_status_error(resp.status_code, body.decode("utf-8", "replace"), url)
    return AnthropicStream(resp)

REASONING_EFFORTS = ("none", "low", "high", "max")


# Responses API 显式请求思考明文（v3.72，对齐 openai/codex client.rs:904）：
# OpenAI 官方默认把思考内容加密/不返回，必须带 include reasoning.encrypted_content
# 才下发明文。仅对 api_format="responses" 的请求生效（chat_completions 无此参数）。
_RESPONSES_INCLUDE_REASONING = ["reasoning.encrypted_content"]


def _extract_reasoning_text(delta) -> str:
    """从流式 delta 提取思考文本（v3.72：字段名回退，兼容不同 OpenAI 兼容网关）。

    OpenAI 官方 chat.completions / DeepSeek 用 `reasoning_content`；部分第三方网关
    （OpenRouter 等）把思考放在 `reasoning` / `thinking_content` / `thinking`。
    OpenAI SDK 的 ChoiceDelta 保留全部额外字段，此处按常见命名依次尝试，只接受
    非空字符串（`thinking` 在个别网关为 dict 时不取）。返回 "" 表示无思考内容。
    """
    if delta is None:
        return ""
    for field in ("reasoning_content", "reasoning", "thinking_content", "thinking"):
        try:
            v = getattr(delta, field, None)
        except Exception:
            v = None
        if isinstance(v, str) and v:
            return v
    return ""




_OPENCODE_GLM52 = frozenset({"high", "max"})            
_OPENCODE_NORTH_MINI = frozenset({"none", "high"})      
_OPENCODE_DEEPSEEK_V4 = frozenset({"none", "low", "high", "max"})  
_OPENCODE_DEFAULT = frozenset({"none", "low", "high"})  


def _opencode_effort_policy(model: str) -> frozenset:
    """opencode-go 通道该模型允许的思考档位集合（贴 opencode 源码规则）。"""
    m = (model or "").lower()
    if "glm-5.2" in m or "glm-5-2" in m or "glm-5p2" in m:
        return _OPENCODE_GLM52
    if "north-mini-code" in m:
        return _OPENCODE_NORTH_MINI
    if "deepseek-v4" in m:
        return _OPENCODE_DEEPSEEK_V4
    return _OPENCODE_DEFAULT


_ZHIPU_FLASH = frozenset({"low", "high", "max"})
_ZHIPU_FULL = frozenset(REASONING_EFFORTS)


def _zhipu_effort_policy(model: str) -> frozenset:
    """zhipu 官方通道该模型允许的思考档位集合（2026-09 实测：flash 系不支持关闭思考）。"""
    m = (model or "").lower()
    if "glm-image" in m:
        return frozenset()
    if "flash" in m:
        return _ZHIPU_FLASH
    return _ZHIPU_FULL


def _nested_reasoning_key(dotted_key: str, value: str) -> dict:
    """点分 key 展开为嵌套 dict（v3.72）："reasoning.effort" + "high" →
    {"reasoning": {"effort": "high"}}，供 extra_body 原样展开到请求体顶层。
    支持任意级数（"a.b.c"）；空/无点走扁平字段。"""
    parts = [p for p in (dotted_key or "").split(".") if p]
    if not parts or len(parts) == 1:
        return {dotted_key: value}
    root: dict = {}
    cur = root
    for p in parts[:-1]:
        nxt: dict = {}
        cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value
    return root


def _find_model_reasoning_cfg(providers, provider_id, model):
    """按 (provider_id, model) 查找模型自定义推理档位入参（设置面板添加模型弹框配置）。

    配置形态 providers[].models[].reasoning = {"key", "options", "default"}，
    三项全填才生效（前端弹框已做全填/全空校验）。返回 {"key","options","default"} 或 None。
    """
    if not providers:
        return None
    for p in providers:
        if not isinstance(p, dict) or p.get("id") != provider_id:
            continue
        for m in (p.get("models") or []):
            if not isinstance(m, dict) or m.get("name") != model:
                continue
            rc = m.get("reasoning")
            if not isinstance(rc, dict):
                continue
            key = str(rc.get("key") or "").strip()
            options = rc.get("options")
            if isinstance(options, str):
                options = [o.strip() for o in options.split(",") if o.strip()]
            else:
                options = [str(o).strip() for o in (options or []) if str(o).strip()]
            default = str(rc.get("default") or "").strip()
            if not key or not options or not default:
                return None
            return {"key": key, "options": options, "default": default}
    return None


def _find_model_thinking_map(providers, provider_id, model):
    """按 (provider_id, model) 查找模型声明的思考档位 → 请求片段映射。

    配置形态 providers[].models[].thinking_map = {"none": {...}, "high": {...}, "*": {...}}，
    值直接并入 extra_body（{"thinking": {"type": "disabled"}} 等）；"*" 为未命中档位的兜底项。
    非 dict 值 / 空 dict 项忽略；无可用映射返回 None（回落内置规则，零回归）。
    """
    if not providers:
        return None
    for p in providers:
        if not isinstance(p, dict) or p.get("id") != provider_id:
            continue
        for m in (p.get("models") or []):
            if not isinstance(m, dict) or m.get("name") != model:
                continue
            tm = m.get("thinking_map")
            if not isinstance(tm, dict) or not tm:
                continue
            out = {}
            for k, v in tm.items():
                key = str(k or "").strip()
                if key and isinstance(v, dict) and v:
                    out[key] = v
            return out or None
    return None


def _build_reasoning_kwargs(
    api_format: str,
    model: str,
    reasoning_effort: str | None,
    provider_id: str = "",
    providers: list | None = None,
) -> dict:
    """按端点协议把思考档位翻译成 LLM 请求参数。

    语义：""/None = 不传任何思考参数（保持 provider 默认，零回归）；
    "none" = 关闭思考模式；"low"/"high"/"max" = 思考档位。

    优先级（模型配置 > 端点协议内置规则）：
    - 模型配置了 providers[].models[].thinking_map 时：档位 → 请求片段
        映射直接并入 extra_body（如 {"none": {"thinking": {"type": "disabled"}}, "high":
        {"thinking": {"type": "enabled"}}}）；档位未命中取 "*" 兜底项；两者都无则不干预。
        优先级最高（换模型按声明走，不靠模型名前缀猜；内置模型在 backend/llm/providers.py
        预设里逐个声明了 thinking_map，config.json 缺该字段时由 _ensure_builtin_providers
        按预设补齐；读不到声明才退到下面的 reasoning 与内置规则）。
    - 模型配置了 providers[].models[].reasoning（key/options/default 全填）时：
        该模型用自定义 key 传档位。reasoning_effort 显式选档位 → 发 {key: 档位}
        （档位须在 options 内，否则不干预）；未选/空 → 发 {key: default}。
        key 含句点（如 "reasoning.effort"）→ 按嵌套对象展开发送
        （{"reasoning": {"effort": "high"}}），与 Responses 原生语义一致。
    - responses 端点（模型未配置 thinking_map / reasoning）：OpenAI Responses 协议原生参数
        reasoning={"effort": "none|low|high|max"}（none 即关闭思考），原样透传。
    - chat_completions 端点，provider_id=opencode-go（opencode.ai 付费中转）：
        贴 opencode 源码对 openai-compatible 通道的做法，直接透传顶层
        reasoning_effort=<档位>（实测网关全部接受且 none 真实生效）；
        档位不在该模型允许集（_opencode_effort_policy）时返回空 dict 不干预。
    - chat_completions 端点，其余（官方 deepseek 等）：DeepSeek 兼容 OpenAI 的
        thinking + reasoning_effort 扩展参数，仅对模型名含 "deepseek" 生效——
        避免 GLM/Kimi/Mimo 等第三方兼容端点收到未知参数报 400：
        none          → thinking={"type": "disabled"}
        low/high/max  → thinking={"type": "enabled"} + reasoning_effort=<档位>
    - chat_completions 端点，provider_id=zhipu（智谱官方 open.bigmodel.cn，2026-09 实测）：
        glm-5.2 等非 flash 模型全档位；flash 系（如 glm-5.3-flash）官方报错
        「该模型始终思考，不支持关闭思考」→ 仅 low/high/max。
        none → thinking={"type": "disabled"}（实测真实关闭思考）；
        low/high/max → thinking={"type": "enabled"} + reasoning_effort=<档位>
        （实测 200 且默认即思考，enabled 显式声明）。
    - chat_completions 端点，provider_id=mimo（小米 MiMo 官方 api.xiaomimimo.com，
        官方深度思考文档：当前支持 mimo-v2.6-flash / mimo-v2.6-pro /
        mimo-v2.6-pro-ultraspeed，v2.5 系已下线）：思考控制仅有顶层 thinking.type
        （enabled/disabled），无 reasoning_effort 分级参数（未文档化字段不发送）；
        默认 enabled，思考模式下 temperature/top_p 被强制为 1.0/0.95。
        none → thinking={"type": "disabled"}；
        low/high/max → thinking={"type": "enabled"}（官方无低/中/高档，收敛为开思考）；
        非 mimo-v2.6 前缀模型（TTS/ASR 等）不干预。
    - 其余情况（非 deepseek / zhipu / mimo 官方模型 / 非法档位）返回空 dict，不干预。

    注意（官方 api-docs.deepseek.com/zh-cn/guides/thinking_mode）：
    DeepSeek 思考模式下 temperature / top_p / presence_penalty / frequency_penalty
    均不生效（兼容设计：传入不报错但被忽略）。思考模式默认开启，故对 DeepSeek
    模型这些参数实际是摆设，勿依赖其调节效果。
    """
    
    
    
    effort = (reasoning_effort or "").strip().lower()
    tm = _find_model_thinking_map(providers, provider_id, model)
    if tm:
        if not effort or effort not in REASONING_EFFORTS:
            return {}
        frag = tm.get(effort) or tm.get("*")
        if not isinstance(frag, dict) or not frag:
            return {}
        return {"extra_body": dict(frag)}
    rc = _find_model_reasoning_cfg(providers, provider_id, model)
    if rc:
        opt_lower = {o.lower(): o for o in rc["options"]}
        if effort in opt_lower:
            chosen = opt_lower[effort]
        else:
            chosen = rc["default"]
        if "." in rc["key"]:
            return {"extra_body": _nested_reasoning_key(rc["key"], chosen)}
        return {"extra_body": {rc["key"]: chosen}}
    if api_format == "responses":
        if not effort or effort not in REASONING_EFFORTS:
            return {}
        return {"reasoning": {"effort": effort}}
    if api_format == "anthropic":
        return thinking_kwargs(effort, DEFAULT_MAX_TOKENS)
    if not effort:
        return {}
    if effort not in REASONING_EFFORTS:
        return {}
    if provider_id == "opencode-go":
        if effort not in _opencode_effort_policy(model):
            return {}  
        return {"reasoning_effort": effort}
    if "deepseek" in (model or "").lower():
        if effort == "none":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": effort}}
    if provider_id == "zhipu":
        if effort not in _zhipu_effort_policy(model):
            return {}
        if effort == "none":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": effort}}
    if provider_id == "mimo":
        if not (model or "").lower().startswith("mimo-v2.6"):
            return {}
        if effort == "none":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"extra_body": {"thinking": {"type": "enabled"}}}
    return {}


def reasoning_effort_supported(
    provider_id: str,
    model: str,
    effort: str,
    api_format: str = "chat_completions",
    providers: list | None = None,
) -> bool:
    """该 (provider, model, effort) 组合是否真的会向 LLM 传思考参数（§14.7 告警用）。"""
    return bool(_build_reasoning_kwargs(api_format, model, effort, provider_id, providers))


def _anthropic_apply_model_reasoning(
    payload: dict,
    *,
    model: str,
    reasoning_effort: str | None,
    provider_id: str = "",
    providers: list | None = None,
) -> dict:
    """anthropic 端点：模型配置（thinking_map / reasoning）优先于协议内置 thinking 翻译。

    anthropic 请求体由 build_payload 生成（内置 reasoning_effort → thinking/output_config），
    不消费 _build_reasoning_kwargs 的返回值；这里在模型声明了 thinking_map 或 reasoning
    配置时，用配置片段替换内建 thinking / output_config；未声明则原样返回（零回归）。
    """
    if (_find_model_thinking_map(providers, provider_id, model) is None
            and _find_model_reasoning_cfg(providers, provider_id, model) is None):
        return payload
    payload.pop("thinking", None)
    payload.pop("output_config", None)
    extra = _build_reasoning_kwargs(
        "anthropic", model, reasoning_effort, provider_id, providers).get("extra_body")
    if isinstance(extra, dict) and extra:
        payload.update(extra)
    return payload


def _build_response_format_kwargs(json_mode: bool, api_format: str) -> dict:
    """按端点协议把 json_mode 翻译成 LLM 请求参数（v3.87 评审 JSON 契约加固）。

    json_mode=True 且 chat_completions 端点 → response_format={"type": "json_object"}
    （OpenAI 兼容 JSON mode：模型输出被约束为合法 JSON，消除 ```json 围栏/纯文本
    漂移）。responses 端点无等价参数，返回空 dict 静默降级（不干预）。
    注意：DeepSeek 官方文档明确 json_object 与 function calling 互斥（同时传
    报 400），调用方必须保证 json_mode 时不挂工具（调用点已有互斥保护）。
    """
    if not json_mode or api_format != "chat_completions":
        return {}
    return {"response_format": {"type": "json_object"}}


def _penalty_kwargs(provider_id: str, frequency_penalty: float, presence_penalty: float) -> dict:
    if provider_id == "opencode-go":
        return {}
    return {
        "frequency_penalty": frequency_penalty,
        "presence_penalty": presence_penalty,
    }


def _image_url_of(raw) -> str:
    if isinstance(raw, str):
        return raw if raw.strip() else ""
    if isinstance(raw, dict):
        if raw.get("type") == "base64" and raw.get("data"):
            media = str(raw.get("media_type") or "image/png")
            return f"data:{media};base64,{raw.get('data')}"
        url = raw.get("url")
        return str(url) if url else ""
    return ""


def _responses_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(p.get("text")) for p in content
            if isinstance(p, dict) and p.get("type") in ("text", "input_text") and p.get("text")
        )
    return ""


def _responses_content_parts(content, images=None):
    parts: list[dict] = []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = str(part.get("type") or "text")
            if ptype in ("text", "input_text"):
                text = part.get("text")
                if isinstance(text, str) and text:
                    parts.append({"type": "input_text", "text": text})
            elif ptype == "image_url":
                url = _image_url_of(part.get("image_url"))
                if url:
                    parts.append({"type": "input_image", "image_url": url})
            elif ptype == "image":
                url = _image_url_of(part.get("source") or part)
                if url:
                    parts.append({"type": "input_image", "image_url": url})
        if not parts:
            logger.warning(
                "responses API 收到无法识别的多模态 content 数组（%d 个元素）", len(content))
    elif isinstance(content, str) and content:
        parts.append({"type": "input_text", "text": content})
    for img in (images if isinstance(images, list) else []):
        url = _image_url_of(img)
        if url:
            parts.append({"type": "input_image", "image_url": url})
    if not any(p.get("type") == "input_image" for p in parts):
        return "".join(p["text"] for p in parts if p.get("type") == "input_text")
    return parts


def _to_responses_input(messages: list[dict]) -> tuple[str, list]:
    """Chat messages → (instructions, input items)。

    首条 role=system → instructions（字符串，不入 input）；
    其余按 Responses input items 规则转换：
      - 普通 message → {"type": "message", "role", "content"}
      - user 带 images / 多模态 content → content 数组（input_text + input_image）
      - assistant 带 tool_calls → assistant message + 紧跟的 function_call items
      - role=tool → function_call_output
    多轮工具循环上下文（assistant.tool_calls + tool 结果）必须完整转换，
    否则 responses 模式下多轮工具调用丢失上下文。
    """
    instructions = ""
    input_items: list[dict] = []
    for i, m in enumerate(messages):
        role = m.get("role", "")
        content = m.get("content", "")
        if i == 0 and role == "system":
            instructions = _responses_text(content)
            continue
        if role == "system":
            input_items.append({"type": "message", "role": "system", "content": _responses_text(content)})
        elif role == "user":
            input_items.append({
                "type": "message",
                "role": "user",
                "content": _responses_content_parts(content, m.get("images")),
            })
        elif role == "assistant":
            tool_calls = m.get("tool_calls") or []
            input_items.append({"type": "message", "role": "assistant", "content": _responses_text(content)})
            if tool_calls:
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    input_items.append({
                        "type": "function_call",
                        "call_id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "arguments": fn.get("arguments", "") or "",
                    })
        elif role == "tool":
            input_items.append({
                "type": "function_call_output",
                "call_id": m.get("tool_call_id", ""),
                "output": _responses_text(content),
            })
    return instructions, input_items


def _to_responses_tools(tools: list[dict]) -> list[dict]:
    """Chat 嵌套 tools schema → Responses 扁平结构。

    Chat: {"type": "function", "function": {"name", "description", "parameters"}}
    Responses: {"type": "function", "name", "description", "parameters"}
    已经是扁平结构时原样透传。
    """
    out: list[dict] = []
    for t in tools or []:
        fn = t.get("function", t)
        out.append({
            "type": "function",
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return out


def _uget(obj, name, default=0):
    """兼容 dict / pydantic 对象的属性取值。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _translate_responses_usage(usage) -> dict | None:
    """Responses usage → 现有 5 键平铺 usage dict（保证上层 cost 统计逻辑不动）。

    input_tokens → prompt_tokens；output_tokens → completion_tokens；
    total_tokens = 两者之和；input_tokens_details.cached_tokens → prompt_cache_hit_tokens；
    prompt_cache_miss_tokens Responses 无对应字段置 0（保持键集完整）；
    output_tokens_details.reasoning_tokens → 平铺新增 reasoning_tokens（可选扩展）。
    """
    if not usage:
        return None
    input_tokens = _uget(usage, "input_tokens") or 0
    output_tokens = _uget(usage, "output_tokens") or 0
    total = _uget(usage, "total_tokens") or 0
    if not total:
        total = input_tokens + output_tokens
    details_in = _uget(usage, "input_tokens_details", None)
    cached = (_uget(details_in, "cached_tokens", 0) or 0) if details_in else 0
    details_out = _uget(usage, "output_tokens_details", None)
    reasoning = (_uget(details_out, "reasoning_tokens", 0) or 0) if details_out else 0
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": total,
        "prompt_cache_hit_tokens": cached,
        "prompt_cache_miss_tokens": 0,
        "reasoning_tokens": reasoning,
    }


def _normalize_roles(messages: list[dict]) -> list[dict]:
    """内部语义角色 → 协议角色（§多角色归属）：other_assistant → system。

    other_assistant 是 fsm._history_messages 产出的内部语义角色（别的角色说过的话），
    非 OpenAI/DeepSeek 协议角色。chat_completions 端点不认识会 400；responses 端点
    _to_responses_input 无此分支会静默丢弃。故所有 LLM 入口发请求前统一归一化为
    system（content 已带【协作角色「X」发言（非你所说）】包裹，无需再改）。
    """
    out = []
    for m in messages:
        if m.get("role") == "other_assistant":
            out.append({**{k: v for k, v in m.items() if k != "role"}, "role": "system"})
        else:
            out.append(m)
    return out


def _messages_with_images(messages: list[dict]) -> list[dict]:
    """8-9 vision 通道（§2.1/§12#1/#52）：user 消息带 images（base64 data URL 列表）
    时，转 OpenAI content 数组 [{"type":"text","text":...}, {"type":"image_url",...}]。

    images 字段由消息组装方（fsm.build_messages 按 ctx.images）写入；无图原样返回
    （零侵入）。responses 格式的等价转换在 _to_responses_input 内完成（input_image）。
    """
    out = []
    for m in messages:
        if m.get("role") == "user" and m.get("images"):
            imgs = m["images"]
            if isinstance(imgs, list) and imgs:
                content = m.get("content") or ""
                parts: list[dict] = [{"type": "text", "text": content}]
                for img in imgs:
                    if isinstance(img, str) and img:
                        parts.append({"type": "image_url", "image_url": {"url": img}})
                out.append({**{k: v for k, v in m.items() if k != "images"}, "content": parts})
                continue
        out.append(m)
    return out


def _extract_responses_reasoning(resp) -> str:
    """从非流式 responses 的 output[] 中提取 reasoning 文本（type == "reasoning"）。

    output[] 元素是 pydantic 对象（ResponseReasoningItem），用 _uget 统一取字段。
    """
    parts: list[str] = []
    for item in _uget(resp, "output", []) or []:
        if _uget(item, "type") != "reasoning":
            continue
        for key in ("summary", "content"):
            seg = _uget(item, key, []) or []
            if not isinstance(seg, list):
                seg = [seg]
            for part in seg:
                if isinstance(part, str):
                    parts.append(part)
                else:
                    parts.append(_uget(part, "text", "") or "")
    return "".join(parts)


def _extract_responses_function_calls(resp) -> list[dict]:
    """从非流式 responses 的 output[] 中提取 function_call → 现有 tool_calls 结构。"""
    calls: list[dict] = []
    for item in _uget(resp, "output", []) or []:
        if _uget(item, "type") != "function_call":
            continue
        calls.append({
            "id": _uget(item, "call_id", "") or _uget(item, "id", ""),
            "type": "function",
            "function": {
                "name": _uget(item, "name", ""),
                "arguments": _uget(item, "arguments", "") or "",
            },
        })
    return calls


class LLMManager:
    
    
    
    
    
    
    
    def configure(self, providers: list | None = None, retry_cfg: dict | None = None) -> None:
        """8-8（§4.7）：注入 provider 列表与 llm_retry 配置（main.py startup 调用，幂等）。

        窗口/退避参数由 _retry_settings 解析；请求建立层与流式 4 处重试预算均经
        _new_retry_window() 取用同一套参数（无模块级状态，避免跨用例污染）。
        """
        self._providers = list(providers or [])
        self._retry_cfg = dict(retry_cfg or {})

    def _retry_settings(self) -> tuple[float, float, float]:
        """llm_retry 配置解析：返回 (窗口秒数, 退避基值, 退避封顶)；非法值回退默认。

        2026-10-10 起次数上限退役（max_attempts 不再读取）：重试次数由 120s 窗口
        与指数退避共同决定（base 2s 翻倍封顶 8s，窗口内约 15~20 次）。
        """
        cfg = getattr(self, "_retry_cfg", None) or {}
        try:
            window = float(cfg.get("retry_window_s") or _RETRY_WINDOW)
        except (TypeError, ValueError):
            window = _RETRY_WINDOW
        try:
            base = float(cfg.get("backoff_base_s") or _RETRY_BASE_DELAY)
        except (TypeError, ValueError):
            base = _RETRY_BASE_DELAY
        try:
            cap = float(cfg.get("backoff_max_s") or _RETRY_MAX_DELAY)
        except (TypeError, ValueError):
            cap = _RETRY_MAX_DELAY
        return max(1.0, window), max(0.1, base), max(base, cap)

    def _new_retry_window(self, clock=time.monotonic) -> _RetryWindow:
        """按当前 llm_retry 配置新建重试预算（请求建立层与流式 4 处共用同一套参数）。"""
        return _RetryWindow(*self._retry_settings(), clock)

    @staticmethod
    def _retryable_status(status: int | None) -> bool:
        """仅 408/429/5xx 重试；其余（含 4xx 认证/参数错）直接上抛，避免无效重试扣费。"""
        if status is None:
            return True  
        return status == 408 or status == 429 or (500 <= status < 600)

    async def _create_with_retry(
        self, factory, *,
        base_url: str = "",
        api_key: str = "",
        cancel_event: asyncio.Event | None = None,
    ) -> Any:
        """对 `factory(creds)`（发起 LLM 请求的 awaitable）做瞬时错误重试（120s 窗口 + 指数退避）。

        factory 必须是接收 creds（dict | None）的 async callable；creds 固定传 None
        （调用点闭包已绑定凭证；base_url/api_key 参数仅为调用点兼容保留——重试不再切换凭证）。
        2026-10-10 用户拍板：不再切换备用 provider（原 §4.7 降级链与 primary_llm_error
        机制一并删除）——窗口用尽即上抛最后一次异常，由 role_runner 转人工提示
        （abort_reason=llm_error，不逃逸护栏）。尊重响应头 Retry-After（受剩余窗口约束）；
        不可重试错误（非 408/429/5xx）立即上抛。

        12-1（§4）：cancel_event 非 None 时，请求建立与退避等待均与 cancel_event 竞速——
        用户点停止（思考中）不再等请求建立/退避结束，立即抛 _RequestCancelled
        （流式函数内部消化为取消收尾，不误判 LLM 异常）。
        """
        window = self._new_retry_window()
        oa = _oa()
        while True:
            try:
                return await _await_with_cancel(factory(None), cancel_event)
            except _RequestCancelled:
                raise
            except Exception as e:
                status = None
                retry_after = None
                if isinstance(e, oa.APIStatusError):
                    status = getattr(e, "status_code", None)
                    resp = getattr(e, "response", None)
                    if resp is not None:
                        try:
                            retry_after = (resp.headers or {}).get("retry-after")
                        except Exception:
                            retry_after = None
                elif isinstance(e, (oa.APIConnectionError, oa.APITimeoutError, oa.APIError)):
                    pass
                elif isinstance(e, httpx.HTTPStatusError):
                    status = getattr(getattr(e, "response", None), "status_code", None)
                    try:
                        retry_after = (getattr(e, "response", None).headers or {}).get("retry-after")
                    except Exception:
                        retry_after = None
                elif is_stream_interrupt(e):
                    pass
                else:
                    raise
                if not self._retryable_status(status):
                    raise
                allowed, delay = window.take()
                if not allowed:
                    raise
                if retry_after:
                    try:
                        delay = min(max(delay, float(retry_after)), window.remaining)
                    except (TypeError, ValueError):
                        pass
                logger.warning(
                    "LLM 请求瞬时错误，%ss 后重试（第 %d 次，窗口剩余 %ss）status=%s",
                    round(delay, 1), window.attempt, round(window.remaining, 1), status,
                )
                try:
                    from backend.trace import trace_event
                    trace_event(
                        "llm_retry",
                        attempt=window.attempt,
                        window_s=window.window,
                        status=status,
                        delay_ms=round(delay * 1000),
                    )
                except Exception:
                    pass
                if not await _retry_sleep(cancel_event, delay):
                    raise _RequestCancelled("cancelled by user stop")

    @traced_llm
    async def chat_completion(
        self,
        messages: list[dict],
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "chat_completions",
        temperature: float = 0.1,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        frequency_penalty: float = DEFAULT_FREQUENCY_PENALTY,
        presence_penalty: float = DEFAULT_PRESENCE_PENALTY,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> str:
        messages = _normalize_roles(messages)
        _t0 = time.perf_counter()
        client = _make_client(api_key, base_url)
        if api_format == "anthropic":
            payload = build_payload(
                messages=messages,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
            )
            _anthropic_apply_model_reasoning(
                payload, model=model, reasoning_effort=reasoning_effort,
                provider_id=provider_id, providers=getattr(self, "_providers", None))
            resp = await self._create_with_retry(
                lambda _ov=None: _anthropic_send(
                    _make_http_client(),
                    base_url=_ov["base_url"] if _ov else base_url,
                    api_key=_ov["api_key"] if _ov else api_key,
                    payload=payload,
                    session_id=session_id,
                    stream=False),
                base_url=base_url,
                api_key=api_key,
            )
            text, _reasoning, _tool_calls, _usage = parse_message(_json_body(resp))
            logger.info(
                "llm nonstream: model=%s format=anthropic elapsed_ms=%.0f",
                model, (time.perf_counter() - _t0) * 1000,
            )
            if not text.strip():
                logger.warning(
                    "llm nonstream empty content: model=%s format=anthropic "
                    "reasoning_chars=%d max_tokens=%s reasoning_effort=%s",
                    model, len(_reasoning or ""), max_tokens, reasoning_effort,
                )
            return text
        if api_format == "responses":
            instructions, input_items = _to_responses_input(messages)
            response = await self._create_with_retry(lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key, _ov["base_url"] if _ov else base_url).responses.create(
                model=model,
                instructions=instructions,
                input=input_items,
                temperature=temperature,
                max_output_tokens=max_tokens,
                include=_RESPONSES_INCLUDE_REASONING,
                extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
                **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
                **_build_response_format_kwargs(json_mode, api_format)))
            logger.info(
                "llm nonstream: model=%s format=responses elapsed_ms=%.0f",
                model, (time.perf_counter() - _t0) * 1000,
            )
            return getattr(response, "output_text", "") or ""
        response = await self._create_with_retry(lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key, _ov["base_url"] if _ov else base_url).chat.completions.create(
            model=model,
            messages=_messages_with_images(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            **_penalty_kwargs(provider_id, frequency_penalty, presence_penalty),
            extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
            **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
            **_build_response_format_kwargs(json_mode, api_format)))
        logger.info(
            "llm nonstream: model=%s format=%s elapsed_ms=%.0f",
            model, api_format, (time.perf_counter() - _t0) * 1000,
        )
        choice = response.choices[0] if response.choices else None
        content = (getattr(choice.message, "content", None) if choice else None) or ""
        if not content.strip():
            reasoning = getattr(choice.message, "reasoning_content", None) if choice else None
            logger.warning(
                "llm nonstream empty content: model=%s finish=%s reasoning_chars=%d "
                "max_tokens=%s reasoning_effort=%s",
                model,
                getattr(choice, "finish_reason", None),
                len(reasoning or ""),
                max_tokens,
                reasoning_effort,
            )
        return content

    @traced_llm
    async def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "chat_completions",
        temperature: float = 0.3,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        frequency_penalty: float = DEFAULT_FREQUENCY_PENALTY,
        presence_penalty: float = DEFAULT_PRESENCE_PENALTY,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> tuple[str, str, list[dict], dict | None]:
        messages = _normalize_roles(messages)
        client = _make_client(api_key, base_url)
        if json_mode and tools:
            logger.warning("json_mode 与 tools 互斥（DeepSeek 官方限制），本次降级为普通模式")
            json_mode = False
        _responses_tools_kw: dict = {"tools": _to_responses_tools(tools)} if tools else {}
        _chat_tools_kw: dict = {"tools": tools} if tools else {}
        if api_format == "anthropic":
            payload = build_payload(
                messages=messages,
                model=model,
                max_tokens=max_tokens,
                tools=tools,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
            )
            _anthropic_apply_model_reasoning(
                payload, model=model, reasoning_effort=reasoning_effort,
                provider_id=provider_id, providers=getattr(self, "_providers", None))
            resp = await self._create_with_retry(
                lambda _ov=None: _anthropic_send(
                    _make_http_client(),
                    base_url=_ov["base_url"] if _ov else base_url,
                    api_key=_ov["api_key"] if _ov else api_key,
                    payload=payload,
                    session_id=session_id,
                    stream=False),
                base_url=base_url,
                api_key=api_key,
            )
            return parse_message(_json_body(resp))
        if api_format == "responses":
            instructions, input_items = _to_responses_input(messages)
            response = await self._create_with_retry(lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key, _ov["base_url"] if _ov else base_url).responses.create(
                model=model,
                instructions=instructions,
                input=input_items,
                **_responses_tools_kw,
                temperature=temperature,
                max_output_tokens=max_tokens,
                include=_RESPONSES_INCLUDE_REASONING,
                extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
                **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
                **_build_response_format_kwargs(json_mode, api_format)))
            text = getattr(response, "output_text", "") or ""
            reasoning = _extract_responses_reasoning(response)
            tool_calls = _extract_responses_function_calls(response)
            usage = _translate_responses_usage(getattr(response, "usage", None))
            return text, reasoning, tool_calls, usage
        response = await self._create_with_retry(lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key, _ov["base_url"] if _ov else base_url).chat.completions.create(
            model=model,
            messages=_messages_with_images(messages),
            **_chat_tools_kw,
            temperature=temperature,
            max_tokens=max_tokens,
            **_penalty_kwargs(provider_id, frequency_penalty, presence_penalty),
            extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
            **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
            **_build_response_format_kwargs(json_mode, api_format)))
        msg = response.choices[0].message
        text = msg.content or ""
        reasoning = getattr(msg, "reasoning_content", None) or ""
        tool_calls = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                tool_calls.append({
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                })
        usage = None
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
                "total_tokens": response.usage.total_tokens,
                "prompt_cache_hit_tokens": getattr(response.usage, "prompt_cache_hit_tokens", 0),
                "prompt_cache_miss_tokens": getattr(response.usage, "prompt_cache_miss_tokens", 0),
            }
        return text, reasoning, tool_calls, usage

    async def _stream_responses(
        self,
        *,
        messages: list[dict],
        tools: list[dict],
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "chat_completions",
        cancel_event: asyncio.Event | None,
        temperature: float | None,
        max_tokens: int,
        emit_final: bool,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> AsyncGenerator[tuple, None]:
        """Responses API 流式实现（对外事件协议与 chat_completions 分支一致）。

        事件映射：
          response.reasoning_text.delta / response.reasoning_summary_text.delta → reasoning 三件套
          response.output_text.delta     → content
          response.output_item.added + function_call_arguments.delta → 累积 tool_calls
          response.completed/incomplete/failed → 收尾（usage 从事件携带的 response.usage 取）
          response.failed（带 response.error）→ 未产出正文时按重试窗口重建请求；预算用尽（或已产出正文）
            时把 error 写入 stream_error 上报，不再被上层当「空响应」

        Responses 流式无 data: [DONE]，结束判定以终态事件为准。
        emit_final=True → 收尾发 text / tool_calls / usage（stream_chat_with_tools 7 事件）；
        emit_final=False → 收尾只发 usage（stream_chat 5 事件）。
        tool_calls 最终 list 只在收尾处 yield 一次，不与逐 delta 事件混发。
        """
        client = _make_client(api_key, base_url)
        instructions, input_items = _to_responses_input(messages)
        kwargs: dict = {
            "model": model,
            "instructions": instructions,
            "input": input_items,
            "max_output_tokens": max_tokens,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = _to_responses_tools(tools)
        if temperature is not None:
            kwargs["temperature"] = temperature
        kwargs["include"] = _RESPONSES_INCLUDE_REASONING
        kwargs.update(_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)))
        kwargs.update(_build_response_format_kwargs(json_mode, api_format))
        reasoning_active = False
        reasoning_kind = ""
        full_text = ""
        tool_calls_acc: dict[str, dict] = {}  
        usage = None
        stream = None
        stream_error: str | None = None
        produced_body = False
        reasoning_chars = 0
        resp_status = ""
        resp_incomplete = ""
        resp_error = ""
        stream_retry = self._new_retry_window()
        while True:
            try:
                stream = await self._create_with_retry(
                    lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key,
                                                  _ov["base_url"] if _ov else base_url).responses.create(
                        **kwargs,
                        extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id)),
                    cancel_event=cancel_event,
                )
            except _RequestCancelled:
                
                yield ("text", "")
                yield ("tool_calls", [])
                return
            try:
                async for event, _cancelled in _iter_with_cancel(stream, cancel_event):
                    
                    if _cancelled:
                        break
                    etype = getattr(event, "type", "")
                    if etype in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
                        delta = getattr(event, "delta", "") or ""
                        if not delta:
                            continue
                        kind = "summary" if etype == "response.reasoning_summary_text.delta" else "text"
                        if not reasoning_kind:
                            reasoning_kind = kind
                        if kind != reasoning_kind:
                            continue
                        if not reasoning_active:
                            reasoning_active = True
                            yield ("reasoning_start", None)
                        reasoning_chars += len(delta)
                        yield ("reasoning", delta)
                    elif etype == "response.output_text.delta":
                        delta = getattr(event, "delta", "") or ""
                        if delta:
                            if reasoning_active:
                                reasoning_active = False
                                yield ("reasoning_end", None)
                            full_text += delta
                            produced_body = True
                            yield ("content", delta)
                    elif etype == "response.output_item.added":
                        item = getattr(event, "item", None)
                        
                        if _uget(item, "type") == "function_call":
                            cid = _uget(item, "call_id", "") or _uget(item, "id", "") or f"call_{len(tool_calls_acc)}"
                            tool_calls_acc[cid] = {"id": cid, "name": _uget(item, "name", ""), "arguments": ""}
                            produced_body = True
                    elif etype == "response.function_call_arguments.delta":
                        cid = getattr(event, "item_id", "") or getattr(event, "call_id", "") or ""
                        delta = getattr(event, "delta", "") or ""
                        if cid and cid in tool_calls_acc:
                            tool_calls_acc[cid]["arguments"] += delta
                        elif tool_calls_acc:
                            
                            last_key = list(tool_calls_acc.keys())[-1]
                            tool_calls_acc[last_key]["arguments"] += delta
                        produced_body = True
                    elif etype in ("response.completed", "response.incomplete", "response.failed"):
                        resp = getattr(event, "response", None)
                        if resp is not None:
                            usage = _translate_responses_usage(getattr(resp, "usage", None))
                            resp_status = str(_uget(resp, "status", "") or "")
                            _inc = _uget(resp, "incomplete_details", None)
                            if _inc is not None:
                                resp_incomplete = str(_uget(_inc, "reason", "") or "")
                            _err = _uget(resp, "error", None)
                            if _err is not None or etype == "response.failed":
                                _code = str(_uget(_err, "code", "") or "")
                                _msg = str(_uget(_err, "message", "") or "")
                                resp_error = ": ".join(x for x in (_code, _msg) if x) or "response.failed"
                        break  
            except _stream_interrupt_types() as e:
                allowed, delay = stream_retry.take()
                if produced_body or not allowed:
                    stream_error = str(e)
                    break
                logger.warning(
                    "LLM 流读取中断（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                    delay, stream_retry.attempt, e,
                )
                if not await _retry_sleep(cancel_event, delay):
                    break
                continue
            finally:
                
                try:
                    await stream.close()
                except Exception:
                    pass
            if resp_error:
                allowed, delay = (False, 0.0) if produced_body else stream_retry.take()
                if allowed:
                    logger.warning(
                        "LLM 流式响应失败（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                        delay, stream_retry.attempt, resp_error,
                    )
                    if await _retry_sleep(cancel_event, delay):
                        resp_status = ""
                        resp_incomplete = ""
                        resp_error = ""
                        continue
                else:
                    logger.warning(
                        "LLM 流式响应失败: model=%s format=responses status=%s error=%s",
                        model, resp_status or "-", resp_error,
                    )
                stream_error = stream_error or resp_error
            break

        if reasoning_active:
            yield ("reasoning_end", None)

        if not produced_body and not stream_error and not (
                cancel_event is not None and cancel_event.is_set()):
            logger.warning(
                "llm stream empty content: model=%s format=responses status=%s incomplete=%s "
                "text_len=%d tool_calls=%d reasoning_chars=%d usage=%s",
                model, resp_status or "-", resp_incomplete or "-",
                len(full_text or ""), len(tool_calls_acc), reasoning_chars, usage,
            )

        if not emit_final:
            if usage:
                yield ("usage", usage)
            if stream_error:
                yield ("stream_error", stream_error)
            return

        tool_calls = []
        for cid in tool_calls_acc:
            tc = tool_calls_acc[cid]
            tool_calls.append({
                "id": tc["id"],
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": tc["arguments"],
                },
            })
        yield ("text", full_text)
        yield ("tool_calls", tool_calls)
        if usage:
            yield ("usage", usage)
        if stream_error:
            yield ("stream_error", stream_error)

    @traced_llm
    async def stream_chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "chat_completions",
        cancel_event: asyncio.Event | None = None,
        temperature: float = 0.3,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        frequency_penalty: float = DEFAULT_FREQUENCY_PENALTY,
        presence_penalty: float = DEFAULT_PRESENCE_PENALTY,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> AsyncGenerator[tuple, None]:
        """Streaming variant of chat_with_tools.

        Yields events in order:
          ("reasoning_start", None)
          ("reasoning", <delta str>)
          ("reasoning_end", None)
          ("content", <delta str>)
          ("text", <full text str>)         # emitted once at the end
          ("tool_calls", <list[dict]>)      # emitted once at the end (may be empty)
          ("usage", <dict>)                 # emitted once when available

        若 cancel_event 在流式过程中被置位，会尽快结束迭代并关闭底层 stream，
        已累积内容的按当前存量 yield（text/tool_calls 仍发，可能为空），随上游 break 出循环。
        """
        messages = _normalize_roles(messages)
        if json_mode and tools:
            logger.warning("json_mode 与 tools 互斥（DeepSeek 官方限制），本次降级为普通模式")
            json_mode = False
        if api_format == "anthropic":
            async for evt in self._stream_anthropic(
                messages=_messages_with_images(messages),
                tools=tools,
                model=model,
                api_key=api_key,
                base_url=base_url,
                api_format=api_format,
                cancel_event=cancel_event,
                temperature=temperature,
                max_tokens=max_tokens,
                emit_final=True,
                reasoning_effort=reasoning_effort,
                provider_id=provider_id,
                json_mode=json_mode,
                session_id=session_id,
            ):
                yield evt
            return
        if api_format == "responses":
            async for evt in self._stream_responses(
                messages=_messages_with_images(messages),
                tools=tools,
                model=model,
                api_key=api_key,
                base_url=base_url,
                api_format=api_format,
                cancel_event=cancel_event,
                temperature=temperature,
                max_tokens=max_tokens,
                emit_final=True,
                reasoning_effort=reasoning_effort,
                provider_id=provider_id,
                json_mode=json_mode,
                session_id=session_id,
            ):
                yield evt
            return

        client = _make_client(api_key, base_url)
        cancelled = False
        reasoning_active = False
        full_text = ""
        tool_calls_acc: dict[int, dict] = {}
        usage = None
        finish_reason = None   
        stream = None
        stream_error: str | None = None
        produced_body = False
        reasoning_chars = 0
        stream_retry = self._new_retry_window()
        _chat_tools_kw: dict = {"tools": tools} if tools else {}
        while True:
            try:
                stream = await self._create_with_retry(
                    lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key,
                                                  _ov["base_url"] if _ov else base_url).chat.completions.create(
                        model=model,
                        messages=_messages_with_images(messages),
                        **_chat_tools_kw,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        **_penalty_kwargs(provider_id, frequency_penalty, presence_penalty),
                        stream=True,
                        stream_options={"include_usage": True},
                        extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
                        **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
                        **_build_response_format_kwargs(json_mode, api_format)),
                    cancel_event=cancel_event,
                )
            except _RequestCancelled:
                
                cancelled = True
                yield ("text", "")
                yield ("tool_calls", [])
                return
            try:
                async for chunk, _cancelled in _iter_with_cancel(stream, cancel_event):
                    
                    if _cancelled:
                        cancelled = True
                        break
                    delta = chunk.choices[0].delta if chunk.choices else None
                    if chunk.choices and chunk.choices[0].finish_reason:
                        finish_reason = chunk.choices[0].finish_reason
                    if delta:
                        rc = _extract_reasoning_text(delta)
                        if rc:
                            if not reasoning_active:
                                reasoning_active = True
                                yield ("reasoning_start", None)
                            reasoning_chars += len(rc)
                            yield ("reasoning", rc)
                        if delta.content:
                            if reasoning_active:
                                reasoning_active = False
                                yield ("reasoning_end", None)
                            full_text += delta.content
                            produced_body = True
                            yield ("content", delta.content)
                        if delta.tool_calls:
                            for tc in delta.tool_calls:
                                idx = tc.index if tc.index is not None else 0
                                if idx not in tool_calls_acc:
                                    tool_calls_acc[idx] = {"id": "", "name": "", "arguments": ""}
                                if tc.id:
                                    tool_calls_acc[idx]["id"] = tc.id
                                if tc.function:
                                    if tc.function.name:
                                        tool_calls_acc[idx]["name"] = tc.function.name
                                    if tc.function.arguments:
                                        tool_calls_acc[idx]["arguments"] += tc.function.arguments
                            produced_body = True
                    if chunk.usage:
                        if reasoning_active:
                            reasoning_active = False
                            yield ("reasoning_end", None)
                        _details_out = getattr(chunk.usage, "completion_tokens_details", None)
                        _reas = 0
                        if _details_out is not None:
                            try:
                                _reas = int(getattr(_details_out, "reasoning_tokens", 0) or 0)
                            except (TypeError, ValueError):
                                _reas = 0
                        if not _reas:
                            try:
                                _reas = int(getattr(chunk.usage, "reasoning_tokens", 0) or 0)
                            except (TypeError, ValueError):
                                _reas = 0
                        usage = {
                            "prompt_tokens": chunk.usage.prompt_tokens,
                            "completion_tokens": chunk.usage.completion_tokens,
                            "total_tokens": chunk.usage.total_tokens,
                            "prompt_cache_hit_tokens": getattr(chunk.usage, "prompt_cache_hit_tokens", 0),
                            "prompt_cache_miss_tokens": getattr(chunk.usage, "prompt_cache_miss_tokens", 0),
                            "reasoning_tokens": _reas,
                        }
            except _stream_interrupt_types() as e:
                allowed, delay = stream_retry.take()
                if produced_body or not allowed:
                    stream_error = str(e)
                    break
                logger.warning(
                    "LLM 流读取中断（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                    delay, stream_retry.attempt, e,
                )
                if not await _retry_sleep(cancel_event, delay):
                    cancelled = True
                    break
                continue
            finally:
                
                try:
                    await stream.close()
                except Exception:
                    pass
            break

        if reasoning_active:
            yield ("reasoning_end", None)
        if not produced_body and not stream_error and not cancelled:
            logger.warning(
                "llm stream empty content: model=%s format=%s finish=%s text_len=%d "
                "tool_calls=%d reasoning_chars=%d usage=%s",
                model, api_format, finish_reason, len(full_text or ""),
                len(tool_calls_acc), reasoning_chars, usage,
            )
        tool_calls = []
        for idx in sorted(tool_calls_acc.keys()):
            tc = tool_calls_acc[idx]
            tool_calls.append({
                "id": tc["id"],
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": tc["arguments"],
                },
            })

        
        
        
        if finish_reason == "length":
            yield ("truncated", True)

        yield ("finish_reason", finish_reason)
        yield ("text", full_text)
        yield ("tool_calls", tool_calls)
        if usage:
            yield ("usage", usage)
        if stream_error:
            yield ("stream_error", stream_error)

    @traced_llm
    async def stream_chat(
        self,
        messages: list[dict],
        user_message: str,
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "chat_completions",
        cancel_event: asyncio.Event | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        frequency_penalty: float = DEFAULT_FREQUENCY_PENALTY,
        presence_penalty: float = DEFAULT_PRESENCE_PENALTY,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> AsyncGenerator[tuple, None]:
        messages = _normalize_roles(messages)
        if api_format == "anthropic":
            async for evt in self._stream_anthropic(
                messages=_messages_with_images(
                    messages + ([{"role": "user", "content": user_message}] if user_message else [])),
                tools=[],
                model=model,
                api_key=api_key,
                base_url=base_url,
                api_format=api_format,
                cancel_event=cancel_event,
                temperature=None,
                max_tokens=max_tokens,
                emit_final=False,
                reasoning_effort=reasoning_effort,
                provider_id=provider_id,
                json_mode=json_mode,
                session_id=session_id,
            ):
                yield evt
            return
        if api_format == "responses":
            async for evt in self._stream_responses(
                messages=_messages_with_images(messages + ([{"role": "user", "content": user_message}] if user_message else [])),
                tools=[],
                model=model,
                api_key=api_key,
                base_url=base_url,
                api_format=api_format,
                cancel_event=cancel_event,
                temperature=None,  
                max_tokens=max_tokens,
                emit_final=False,
                reasoning_effort=reasoning_effort,
                provider_id=provider_id,
                json_mode=json_mode,
                session_id=session_id,
            ):
                yield evt
            return

        client = _make_client(api_key, base_url)

        reasoning_active = False
        stream = None
        stream_error: str | None = None
        produced_body = False
        stream_retry = self._new_retry_window()
        while True:
            try:
                stream = await self._create_with_retry(
                    lambda _ov=None: _make_client(_ov["api_key"] if _ov else api_key,
                                                  _ov["base_url"] if _ov else base_url).chat.completions.create(
                        model=model,
                        messages=_messages_with_images(messages + ([{"role": "user", "content": user_message}] if user_message else [])),
                        max_tokens=max_tokens,
                        **_penalty_kwargs(provider_id, frequency_penalty, presence_penalty),
                        stream=True,
                        stream_options={"include_usage": True},
                        extra_headers=session_headers(_ov["base_url"] if _ov else base_url, session_id),
                        **_build_reasoning_kwargs(api_format, model, reasoning_effort, provider_id, getattr(self, "_providers", None)),
                        **_build_response_format_kwargs(json_mode, api_format)),
                    cancel_event=cancel_event,
                )
            except _RequestCancelled:
                
                return
            try:
                async for chunk, _cancelled in _iter_with_cancel(stream, cancel_event):
                    
                    if _cancelled:
                        break
                    delta = chunk.choices[0].delta if chunk.choices else None
                    rc = _extract_reasoning_text(delta)
                    if rc:
                        if not reasoning_active:
                            reasoning_active = True
                            yield ("reasoning_start", None)
                        yield ("reasoning", rc)
                    if delta and delta.content:
                        if reasoning_active:
                            reasoning_active = False
                            yield ("reasoning_end", None)
                        produced_body = True
                        yield ("content", delta.content)
                    if chunk.usage:
                        if reasoning_active:
                            reasoning_active = False
                            yield ("reasoning_end", None)
                        yield ("usage", {
                            "prompt_tokens": chunk.usage.prompt_tokens,
                            "completion_tokens": chunk.usage.completion_tokens,
                            "total_tokens": chunk.usage.total_tokens,
                            "prompt_cache_hit_tokens": getattr(chunk.usage, "prompt_cache_hit_tokens", 0),
                            "prompt_cache_miss_tokens": getattr(chunk.usage, "prompt_cache_miss_tokens", 0),
                        })
            except _stream_interrupt_types() as e:
                allowed, delay = stream_retry.take()
                if produced_body or not allowed:
                    stream_error = str(e)
                    break
                logger.warning(
                    "LLM 流读取中断（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                    delay, stream_retry.attempt, e,
                )
                if not await _retry_sleep(cancel_event, delay):
                    break
                continue
            finally:
                try:
                    await stream.close()
                except Exception:
                    pass
            break

        if reasoning_active:
            yield ("reasoning_end", None)
        if stream_error:
            yield ("stream_error", stream_error)
    async def _stream_anthropic(
        self,
        *,
        messages: list[dict],
        tools: list[dict],
        model: str,
        api_key: str,
        base_url: str,
        api_format: str = "anthropic",
        cancel_event: asyncio.Event | None,
        temperature: float | None,
        max_tokens: int,
        emit_final: bool,
        reasoning_effort: str | None = None,
        provider_id: str = "",
        json_mode: bool = False,
        session_id: str = "",
    ) -> AsyncGenerator[tuple, None]:
        """Anthropic Messages 流式实现（对外事件协议与另两种格式一致）。

        事件映射：message_start → usage；content_block_start(text/tool_use) → 正文/工具起点；
        content_block_delta(thinking_delta/text_delta/input_json_delta) → reasoning/content/arguments；
        message_delta → stop_reason + usage；message_stop → 收尾。
        emit_final=True → 收尾发 text/tool_calls/usage（stream_chat_with_tools 7 事件）；
        emit_final=False → 收尾只发 usage（stream_chat 5 事件）。
        """
        payload = build_payload(
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            tools=tools,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            stream=True,
        )
        _anthropic_apply_model_reasoning(
            payload, model=model, reasoning_effort=reasoning_effort,
            provider_id=provider_id, providers=getattr(self, "_providers", None))
        reasoning_active = False
        full_text = ""
        tool_calls_acc: dict[int, dict] = {}
        tool_index_map: dict[int, int] = {}
        usage = None
        stop_reason = None
        stream = None
        stream_error: str | None = None
        produced_body = False
        reasoning_chars = 0
        stream_retry = self._new_retry_window()
        while True:
            retry_msg: str | None = None
            try:
                stream = await self._create_with_retry(
                    lambda _ov=None: _anthropic_send(
                        _make_http_client(),
                        base_url=_ov["base_url"] if _ov else base_url,
                        api_key=_ov["api_key"] if _ov else api_key,
                        payload=payload,
                        session_id=session_id,
                        stream=True),
                    base_url=base_url,
                    api_key=api_key,
                    cancel_event=cancel_event,
                )
            except _RequestCancelled:
                yield ("text", "")
                yield ("tool_calls", [])
                return
            try:
                async for evt, _cancelled in _iter_with_cancel(stream, cancel_event):
                    if _cancelled:
                        break
                    etype = evt.get("type")
                    if etype == "error":
                        msg = str(evt.get("message") or "anthropic stream error")
                        if not produced_body and _stream_error_retryable(msg):
                            retry_msg = msg
                        else:
                            stream_error = msg
                        break
                    if etype == "message_start":
                        usage = merge_usage(
                            usage,
                            translate_usage((evt.get("message") or {}).get("usage")))
                    elif etype == "content_block_start":
                        blk = evt.get("content_block") or {}
                        btype = blk.get("type")
                        if btype == "tool_use":
                            cid = str(blk.get("id") or "") or f"call_{evt.get('index')}"
                            idx = len(tool_calls_acc)
                            tool_calls_acc[idx] = {
                                "id": cid,
                                "name": str(blk.get("name") or ""),
                                "arguments": "",
                            }
                            tool_index_map[evt.get("index")] = idx
                            produced_body = True
                        elif btype == "text" and blk.get("text"):
                            if reasoning_active:
                                reasoning_active = False
                                yield ("reasoning_end", None)
                            full_text += str(blk["text"])
                            produced_body = True
                            yield ("content", str(blk["text"]))
                    elif etype == "content_block_delta":
                        delta = evt.get("delta") or {}
                        dtype = delta.get("type")
                        if dtype == "thinking_delta":
                            txt = delta.get("thinking") or ""
                            if txt:
                                if not reasoning_active:
                                    reasoning_active = True
                                    yield ("reasoning_start", None)
                                    reasoning_chars += len(txt)
                                yield ("reasoning", txt)
                        elif dtype == "text_delta":
                            txt = delta.get("text") or ""
                            if txt:
                                if reasoning_active:
                                    reasoning_active = False
                                    yield ("reasoning_end", None)
                                full_text += txt
                                produced_body = True
                                yield ("content", txt)
                        elif dtype == "input_json_delta":
                            idx = tool_index_map.get(evt.get("index"))
                            if idx is not None:
                                tool_calls_acc[idx]["arguments"] += delta.get("partial_json") or ""
                            produced_body = True
                    elif etype == "message_delta":
                        sr = (evt.get("delta") or {}).get("stop_reason")
                        if sr:
                            stop_reason = sr
                        usage = merge_usage(usage, translate_usage(evt.get("usage")))
                    elif etype == "message_stop":
                        break
            except _stream_interrupt_types() as e:
                allowed, delay = stream_retry.take()
                if produced_body or not allowed:
                    stream_error = str(e)
                    break
                logger.warning(
                    "LLM 流读取中断（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                    delay, stream_retry.attempt, e,
                )
                if not await _retry_sleep(cancel_event, delay):
                    break
                continue
            finally:
                try:
                    await stream.close()
                except Exception:
                    pass
            if retry_msg is not None:
                allowed, delay = stream_retry.take()
                if allowed:
                    logger.warning(
                        "LLM 流内错误（未产出正文），%.1fs 后重建请求重试（第 %d 次）: %s",
                        delay, stream_retry.attempt, retry_msg,
                    )
                    if await _retry_sleep(cancel_event, delay):
                        continue
                stream_error = retry_msg
            break

        if reasoning_active:
            yield ("reasoning_end", None)

        if not produced_body and not stream_error and not (
                cancel_event is not None and cancel_event.is_set()):
            logger.warning(
                "llm stream empty content: model=%s format=anthropic stop_reason=%s "
                "text_len=%d tool_calls=%d reasoning_chars=%d usage=%s",
                model, stop_reason, len(full_text or ""), len(tool_calls_acc),
                reasoning_chars, usage,
            )

        if not emit_final:
            if usage:
                yield ("usage", usage)
            if stream_error:
                yield ("stream_error", stream_error)
            return

        tool_calls = []
        for idx in sorted(tool_calls_acc.keys()):
            tc = tool_calls_acc[idx]
            tool_calls.append({
                "id": tc["id"],
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": tc["arguments"],
                },
            })
        finish_reason = finish_reason_of(stop_reason)
        if finish_reason == "length":
            yield ("truncated", True)
        yield ("finish_reason", finish_reason)
        yield ("text", full_text)
        yield ("tool_calls", tool_calls)
        if usage:
            yield ("usage", usage)
        if stream_error:
            yield ("stream_error", stream_error)
