# -*- coding: utf-8 -*-
"""压缩链路 LLM 流式调用助手（worker → subtask 角色回退）。

摘要生成（summarizer）与事实提取（fact_extractor）共用。stream_chat 的失败
有两种形态，都必须视为调用失败：
- 初始请求失败（鉴权错误/模型不存在/连接拒绝等）→ 异常直接抛出；
- 流中断（传输错误）→ stream_chat 内部捕获后以 ("stream_error", ...) 事件
  收尾，不抛异常——只拼 content/text 事件会静默得到空文本。

回退语义：主角色（worker）失败 → 回退角色（subtask）凭证重试一次；
回退凭证与主凭证相同（如两者均未配置同落 main）时不重复调用直接上抛；
回退仍失败时上抛原始异常（保留主因，回退失败仅记 warning 日志）。
asyncio.CancelledError 继承 BaseException，不被 except Exception 捕获，
取消语义不受影响。
"""

import logging

logger = logging.getLogger(__name__)


class LLMStreamError(RuntimeError):
    """流式调用失败：stream_chat 以 stream_error 事件收尾（未抛异常形态）。"""


def _creds_kwargs(creds: tuple) -> dict:
    model, api_key, base_url, api_format, provider_id = creds
    return {
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
        "api_format": api_format,
        "provider_id": provider_id,
    }


def _same_creds(a: tuple, b: tuple) -> bool:
    return tuple(str(x or "") for x in a) == tuple(str(x or "") for x in b)


async def stream_text(llm_manager, messages: list, max_tokens: int, creds: tuple) -> str:
    """执行一次流式调用并拼接 content/text 事件；stream_error 事件 → LLMStreamError。"""
    text = ""
    async for evt in llm_manager.stream_chat(
        messages=messages, user_message="", max_tokens=max_tokens, **_creds_kwargs(creds)
    ):
        if evt and evt[0] in ("content", "text"):
            text += evt[1] or ""
        elif evt and evt[0] == "stream_error":
            raise LLMStreamError(str(evt[1] or "流式响应错误"))
    return text


async def stream_text_with_role_fallback(llm_manager, messages: list, max_tokens: int,
                                         primary: tuple, fallback: tuple) -> str:
    """主角色凭证调用失败（异常或 stream_error）→ 回退角色凭证重试一次。"""
    try:
        return await stream_text(llm_manager, messages, max_tokens, primary)
    except Exception as primary_err:
        if _same_creds(primary, fallback):
            raise
        try:
            return await stream_text(llm_manager, messages, max_tokens, fallback)
        except Exception as fallback_err:
            logger.warning("压缩链路回退模型调用仍失败（primary_err=%r, fallback_err=%r）",
                           primary_err, fallback_err)
            raise primary_err from fallback_err


def role_credentials(config, role: str = "worker") -> tuple[str, str, str, str, str, int]:
    """解析角色实时凭证 + 该配置的 max_tokens（压缩链路共用，含上限截断）。"""
    from backend.core.context import resolve_role_credentials_live

    cfg, model, api_key, base_url, api_format, provider_id = resolve_role_credentials_live(config, role)
    try:
        max_tokens = int((cfg.get("llm") or {}).get("max_tokens", 1024))
        max_tokens = min(max_tokens, 2048)
    except (TypeError, ValueError):
        max_tokens = 1024
    return model, api_key, base_url, api_format, provider_id, max_tokens
