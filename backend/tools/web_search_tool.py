"""tools/web_search_tool.py — web_search 工具（DeepSeek 网页搜索）。

调 POST /v1/tools/search，返回标题 / URL / 摘要 / 权威度 / 发布时间。
开关关闭或未配置 Key 时直接失败，不发任何请求（默认关闭）。
"""

import httpx

from backend.tools.base import Tool, ToolResult
from backend.tools.web_tools import (
    DEEPSEEK_WEB_BASE_URL,
    DEEPSEEK_WEB_TIMEOUT,
    resolve_deepseek_web_credentials,
)

MAX_QUERY_CHARS = 128
MIN_COUNT = 1
MAX_COUNT = 50
DEFAULT_COUNT = 10
MAX_OUTPUT_CHARS = 20000
SUMMARY_CHARS = 600
CONTENT_CHARS = 4000


def _http_error(resp: httpx.Response) -> ToolResult:
    code = resp.status_code
    detail = (resp.text or "")[:200]
    if code in (401, 403):
        return ToolResult(
            success=False,
            message=f"DeepSeek 搜索鉴权失败（HTTP {code}），请检查网页搜索 API Key：{detail}",
        )
    if code == 429:
        return ToolResult(success=False, message="DeepSeek 搜索请求过于频繁（HTTP 429），请稍后重试")
    return ToolResult(success=False, message=f"DeepSeek 搜索接口返回 HTTP {code}：{detail}")


def _format_results(results: list) -> str:
    blocks = []
    for i, item in enumerate(results, 1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip() or "(无标题)"
        url = str(item.get("url") or "").strip()
        meta = []
        site = str(item.get("site_name") or "").strip()
        if site:
            meta.append(site)
        date = str(item.get("date") or "").strip()
        if date:
            meta.append(date)
        score = item.get("rerank_score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            meta.append(f"相关度 {score}")
        authority = item.get("authority")
        if isinstance(authority, int) and not isinstance(authority, bool) and authority >= 0:
            meta.append(f"权威度 {authority}")
        text = str(item.get("summary") or "").strip() or str(item.get("snippet") or "").strip()
        if len(text) > SUMMARY_CHARS:
            text = text[:SUMMARY_CHARS] + "…"
        content = str(item.get("content") or "").strip()
        if len(content) > CONTENT_CHARS:
            content = content[:CONTENT_CHARS] + "…"
        lines = [f"[{i}] {title}"]
        if url:
            lines.append(url)
        if meta:
            lines.append(" | ".join(meta))
        if text:
            lines.append(text)
        if content:
            lines.append(f"正文：{content}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "联网搜索网页（DeepSeek 自研搜索引擎），返回结果列表：标题 / URL / 摘要 / 权威度 / 发布时间。"
        "用于查最新资料、新闻与事实；需要读全文时取结果里的 URL 再调 web_fetch。"
        "需在设置 → 高级设置开启「DeepSeek 网页搜索」，未开启时调用会失败。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "搜索词（1-128 字符），支持 site:、-site:、引号等语法",
            },
            "count": {
                "type": "integer",
                "description": "返回条数（1-50，默认 10）",
            },
            "need_content": {
                "type": "boolean",
                "description": "是否返回网页正文（默认 false；为 true 时单条正文截断到 4000 字符）",
            },
            "ori_question": {
                "type": "string",
                "description": "触发搜索的用户原始问题（可选，1-128 字符，有助于理解搜索意图）",
            },
        },
        "required": ["query"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        enabled, api_key = resolve_deepseek_web_credentials(kwargs.get("__config__"))
        if not enabled:
            return ToolResult(
                success=False,
                message="DeepSeek 网页搜索未开启（设置 → 高级设置 → DeepSeek 网页搜索）",
            )
        if not api_key:
            return ToolResult(
                success=False,
                message="未配置 DeepSeek 网页搜索 API Key（可在高级设置填专属 Key，或配置 DeepSeek 供应商 Key）",
            )
        query = str(kwargs.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, message="query 不能为空")
        if len(query) > MAX_QUERY_CHARS:
            return ToolResult(
                success=False,
                message=f"query 超长（{len(query)} > {MAX_QUERY_CHARS} 字符），请精简后重试",
            )
        try:
            count = int(kwargs.get("count") or DEFAULT_COUNT)
        except (TypeError, ValueError):
            count = DEFAULT_COUNT
        count = max(MIN_COUNT, min(count, MAX_COUNT))
        payload = {
            "query": query,
            "count": count,
            "need_content": kwargs.get("need_content") is True,
        }
        ori_question = str(kwargs.get("ori_question") or "").strip()
        if ori_question:
            payload["ori_question"] = ori_question[:MAX_QUERY_CHARS]

        try:
            async with httpx.AsyncClient(timeout=DEEPSEEK_WEB_TIMEOUT) as client:
                resp = await client.post(
                    f"{DEEPSEEK_WEB_BASE_URL}/tools/search",
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
        except httpx.TimeoutException:
            return ToolResult(success=False, message="DeepSeek 搜索超时，请稍后重试")
        except httpx.RequestError as e:
            return ToolResult(success=False, message=f"DeepSeek 搜索请求失败: {e}")

        if resp.status_code != 200:
            return _http_error(resp)
        try:
            body = resp.json()
        except ValueError:
            return ToolResult(success=False, message="DeepSeek 搜索接口返回非 JSON 数据")
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            return ToolResult(success=False, message="DeepSeek 搜索接口返回格式异常（缺少 results）")
        if not results:
            return ToolResult(
                success=True,
                message=f"未搜到与「{query}」相关的结果",
                data={"query": query, "count": 0, "truncated": False, "text": ""},
            )

        text = _format_results(results)
        truncated = len(text) > MAX_OUTPUT_CHARS
        if truncated:
            text = text[:MAX_OUTPUT_CHARS] + f"\n...(结果截断, 共 {len(results)} 条)"
        return ToolResult(
            success=True,
            message=f"已搜索「{query}」，返回 {len(results)} 条结果",
            data={"query": query, "count": len(results), "truncated": truncated, "text": text},
        )
