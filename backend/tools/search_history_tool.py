"""tools/search_history_tool.py — search_history 工具（7.5-遗留，§5.3/§12#38）。

包装 MemoryManager.search_messages：按关键字检索会话历史（normal + summary +
archived + index 四类，v3.18 §12#56 + 详细设计 17），归只读白名单（role_runner
_READONLY_TOOL_NAMES 已含本工具名）。archived/index 行只可检索、绝不注入上下文
——本工具是旧内容唯一读通道。

详细设计 17：新增可选参数 list_index（查看折叠索引目录）/ section（按分区取原文）。
"""

from backend.tools.base import Tool, ToolResult
from backend.core.timefmt import local_text, now_line, parse_local_bound


class SearchHistoryTool(Tool):
    name = "search_history"
    description = (
        "按关键字检索当前会话的历史消息（含已压缩归档的旧内容，normal/summary/archived），"
        "返回最近命中的若干条，每条带本地可读时间（time 字段）。用于回忆此前讨论过的"
        "约定、路径、决策；只检索当前会话，不跨会话。"
        "【按时间检索】需要「昨天/上周聊了什么」时给 since/until（本地时间，"
        "YYYY-MM-DD 或 YYYY-MM-DD HH:MM，只给日期表示整日）——可与 keyword 同用，"
        "也可只给时间范围（此时返回该范围内的消息原文）。"
        "【折叠索引导航】当前会话发生过折叠时，先 search_history（list_index=true）"
        "查看折叠索引目录（标签+分区），再按标签关键词或 section 编号检索原文定位"
        "细节；索引只提供导航，细节必须检索原文。"
        "【消息直查】检索命中被截断时，用返回条目中的 id 主键以 msg_id 参数单查该条，"
        "返回完整原文（上限 30000 字符，超出仍截断并标注原始长度）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "检索关键字（子串匹配，大小写不敏感；list_index=true 或 section 指定时可省略）",
            },
            "limit": {
                "type": "integer",
                "description": "返回条数上限（默认 10，最大 50）",
            },
            "list_index": {
                "type": "boolean",
                "description": "true：返回当前会话折叠索引目录（tags + sections 列表），忽略 keyword",
            },
            "section": {
                "type": "integer",
                "description": "指定 section id：返回该分区对应原文（忽略 keyword；默认取最新索引）",
            },
            "msg_id": {
                "type": "integer",
                "description": "消息唯一主键：按 id 直查该条消息完整原文（忽略 keyword/list_index/section；id 来自检索命中条目）",
            },
            "since": {
                "type": "string",
                "description": "时间范围起点（本地时间，YYYY-MM-DD 或 YYYY-MM-DD HH:MM）；只给日期表示当日 00:00:00",
            },
            "until": {
                "type": "string",
                "description": "时间范围终点（本地时间，YYYY-MM-DD 或 YYYY-MM-DD HH:MM）；只给日期表示当日 23:59:59",
            },
        },
        
        "required": [],
    }

    @staticmethod
    def _as_bool(v) -> bool:
        """布尔参数安全转换：LLM 可能传字符串 'true'/'false'（工具 schema 虽声明 boolean）。"""
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes")
        return bool(v)

    @staticmethod
    def _resolve_bound(value: str, is_end: bool) -> tuple[str, str]:
        """本地时间参数 → (UTC ISO 边界, 本地可读文本)；空 → ("", "")，非法 → ("", "")。"""
        if not value:
            return "", ""
        parsed = parse_local_bound(value, is_end=is_end)
        if not parsed:
            return "", ""
        return parsed[0], parsed[1]

    @staticmethod
    def _with_time(item: dict) -> dict:
        """给检索条目补本地可读时间字段（time）；created_at 缺失/非法时不加。"""
        out = dict(item)
        text = local_text(out.get("created_at"), with_weekday=True)
        if text:
            out["time"] = text
        return out

    async def execute(self, **kwargs) -> ToolResult:
        memory = kwargs.get("__memory__")
        conv_id = kwargs.get("__conv_id__") or ""
        if memory is None or not conv_id:
            return ToolResult(success=False, message="检索上下文缺失（memory/conv_id）")

        since_raw = str(kwargs.get("since") or "").strip()
        until_raw = str(kwargs.get("until") or "").strip()
        since, since_txt = self._resolve_bound(since_raw, is_end=False)
        until, until_txt = self._resolve_bound(until_raw, is_end=True)
        if (since_raw and not since) or (until_raw and not until):
            return ToolResult(
                success=False,
                message=(
                    f"时间参数无法解析（since={since_raw or '-'}，until={until_raw or '-'}）："
                    f"请用本地时间 YYYY-MM-DD 或 YYYY-MM-DD HH:MM；当前 {now_line()}"
                ),
            )

        
        msg_id = kwargs.get("msg_id")
        if msg_id is not None:
            try:
                mid = int(msg_id)
            except (TypeError, ValueError):
                return ToolResult(success=False, message="msg_id 参数须为整数")
            try:
                msg = memory.get_message_by_id(conv_id, mid)
            except Exception as e:
                return ToolResult(success=False, message=f"消息直查失败: {e}")
            if not msg:
                return ToolResult(success=True, message=f"未找到消息 id={mid}（不存在或不属于当前会话）", data=[])
            _MSG_CAP = 30000
            c = msg.get("content") or ""
            if len(c) > _MSG_CAP:
                c = (
                    c[:_MSG_CAP]
                    + f"\n…[消息原文超长已截断：原 {len(c)} 字符，仅保留前 {_MSG_CAP} 字符]…"
                )
            msg = {**msg, "content": c}
            return ToolResult(
                success=True,
                message=f"消息 id={mid} 直查成功（完整原文，上限 30000 字符）",
                data=[self._with_time(msg)],
            )

        
        list_index = self._as_bool(kwargs.get("list_index"))
        if list_index:
            try:
                indexes = memory.list_fold_indexes(conv_id)
            except Exception as e:
                return ToolResult(success=False, message=f"折叠索引目录检索失败: {e}")
            if not indexes:
                return ToolResult(success=True, message="当前会话无折叠索引目录（未折叠或索引关闭）", data=[])
            
            slim = []
            for idx in indexes:
                slim.append(self._with_time({
                    "index_id": idx.get("index_id"),
                    "style": idx.get("style"),
                    "fallback": idx.get("fallback"),
                    "created_at": idx.get("created_at"),
                    "tags": idx.get("tags") or [],
                    "sections": [
                        {"id": s.get("id"), "title": s.get("title"), "hint": s.get("hint"),
                         "keywords": s.get("keywords") or []}
                        for s in (idx.get("sections") or [])
                    ],
                }))
            return ToolResult(
                success=True,
                message=f"检索到 {len(slim)} 份折叠索引目录（按 section 编号或 tags 关键词检索原文）",
                data=slim,
            )

        
        section = kwargs.get("section")
        if section is not None:
            try:
                section_id = int(section)
            except (TypeError, ValueError):
                return ToolResult(success=False, message="section 参数须为整数")
            try:
                hits = memory.search_section(conv_id, section_id)
            except Exception as e:
                return ToolResult(success=False, message=f"分区原文检索失败: {e}")
            if not hits:
                return ToolResult(success=True, message=f"未检索到 section {section_id} 的原文（索引或分区不存在）", data=[])
            slim = []
            _LONG_HIT = 1200
            _KEEP_HEAD = 800
            _KEEP_TAIL = 200
            for h in hits:
                c = h.get("content") or ""
                if len(c) > _LONG_HIT:
                    c = (
                        c[:_KEEP_HEAD]
                        + f"\n…[命中过长已截断：原 {len(c)} 字符，仅保留首尾]…\n"
                        + c[-_KEEP_TAIL:]
                    )
                slim.append({**self._with_time(h), "content": c})
            return ToolResult(
                success=True,
                message=f"检索到 section {section_id} 的 {len(slim)} 条原文（超长已截断）",
                data=slim,
            )

        
        keyword = str(kwargs.get("keyword") or "").strip()
        if not keyword and not (since or until):
            return ToolResult(
                success=False,
                message="检索关键字不能为空（可用 list_index=true 查看折叠目录，或给 since/until 按时间范围检索）",
            )
        try:
            limit = max(1, min(int(kwargs.get("limit") or 10), 50))
        except (TypeError, ValueError):
            limit = 10
        try:
            hits = memory.search_messages(conv_id, keyword, limit=limit, since=since, until=until)
        except Exception as e:
            return ToolResult(success=False, message=f"历史检索失败: {e}")
        _scope = ""
        if since_txt or until_txt:
            _scope = f"，时间范围 {since_txt or '不限'} ~ {until_txt or '不限'}"
        _kw_txt = f"包含「{keyword}」的" if keyword else ""
        if not hits:
            return ToolResult(success=True, message=f"未检索到{_kw_txt}历史消息{_scope}", data=[])
        
        
        
        _LONG_HIT = 1200
        _KEEP_HEAD = 800
        _KEEP_TAIL = 200
        slim = []
        for h in hits:
            c = h.get("content") or ""
            if len(c) > _LONG_HIT:
                c = (
                    c[:_KEEP_HEAD]
                    + f"\n…[命中过长已截断：原 {len(c)} 字符，仅保留首尾]…\n"
                    + c[-_KEEP_TAIL:]
                )
            slim.append({**self._with_time(h), "content": c})
        return ToolResult(
            success=True,
            message=f"检索到 {len(hits)} 条历史消息（超长命中已截断）{_scope}",
            data=slim,
        )
