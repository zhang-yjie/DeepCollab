from backend.config import get_data_dir
from backend.orchestration.tool_anchors import args_preview, load_turn_anchors
from backend.tools.base import Tool, ToolResult

DEFAULT_CHARS = 2000
MAX_CHARS = 6000


class GetToolResultTool(Tool):
    name = "get_tool_result"
    description = (
        "取回上一轮某次工具调用的完整结果（上下文里的工具结果可能已被截断）。"
        "上一轮 assistant 回复末尾会附【上一轮工具调用锚点】清单"
        "（如 [T1] file_read({\"path\": \"a.py\"}) → 成功，结果 1820 字符），"
        "把清单里的锚点编号（如 T1）传给 anchor 即可取回该次调用的完整结果。"
        "只保留最近 1 轮：更早轮次的锚点查不到（返回「锚点不存在」）。"
        "结果超长时按返回的 next_offset 继续传 offset 分页读取。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "anchor": {
                "type": "string",
                "description": "锚点编号（如 T1）",
            },
            "offset": {
                "type": "integer",
                "description": "字符偏移（默认 0；返回 has_more=true 时用 next_offset 继续读）",
            },
            "limit": {
                "type": "integer",
                "description": f"本次最多返回字符数（默认 {DEFAULT_CHARS}，最大 {MAX_CHARS}）",
            },
        },
        "required": ["anchor"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        conv_id = str(kwargs.get("__conv_id__") or "")
        memory = kwargs.get("__memory__")
        if not conv_id:
            return ToolResult(success=False, message="锚点查询上下文缺失（conv_id）")
        data_dir = getattr(memory, "data_dir", "") or get_data_dir()
        payload = load_turn_anchors(data_dir, conv_id)
        if not payload:
            return ToolResult(
                success=False,
                message="当前没有可回查的工具调用记录（只保留最近 1 轮；上一轮没有工具调用则无锚点）",
            )
        raw_anchor = str(kwargs.get("anchor") or "").strip()
        if not raw_anchor:
            return ToolResult(success=False, message="缺少 anchor 参数（如 T1）")
        records = payload.get("anchors") or []
        rec = next(
            (a for a in records if str(a.get("anchor") or "").upper() == raw_anchor.upper()),
            None,
        )
        if rec is None:
            avail = ", ".join(str(a.get("anchor")) for a in records[:50])
            return ToolResult(
                success=False,
                message=f"锚点 {raw_anchor} 不存在（只保留最近 1 轮）；当前可用锚点: {avail or '无'}",
            )
        text = rec.get("result") or ""
        total = len(text)
        try:
            offset = max(0, int(kwargs.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(kwargs.get("limit") or DEFAULT_CHARS)
        except (TypeError, ValueError):
            limit = DEFAULT_CHARS
        limit = max(1, min(limit, MAX_CHARS))
        if total > 0 and offset >= total:
            return ToolResult(
                success=False,
                message=f"offset={offset} 超出结果长度（共 {total} 字符）",
            )
        chunk = text[offset:offset + limit]
        next_offset = offset + len(chunk)
        has_more = next_offset < total
        data = {
            "anchor": rec.get("anchor"),
            "name": rec.get("name"),
            "args_preview": args_preview(rec.get("args") or {}),
            "success": bool(rec.get("success")),
            "total_chars": total,
            "offset": offset,
            "next_offset": next_offset,
            "has_more": has_more,
            "content": chunk,
        }
        msg = (
            f"锚点 {rec.get('anchor')}（{rec.get('name')}）结果第 {offset + 1}-{next_offset} 字符"
            f" / 共 {total} 字符"
        )
        if has_more:
            msg += f"；还有后续，传 offset={next_offset} 续读"
        return ToolResult(success=True, message=msg, data=data)
