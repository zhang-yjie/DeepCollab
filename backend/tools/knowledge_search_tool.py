import os
"""tools/knowledge_search_tool.py — search_knowledge_base 工具（8-14，§5.5）。

包装 KnowledgeIndexer.search：知识库关键词检索（段落粒度，0 LLM）。
L1 向量开启后由 KnowledgeIndexer.search 内部做 L0+L1 RRF 融合（自动回退 L0）。
v3.68：索引库位置统一 = data_dir/kb（与 /api/knowledge/reindex 写入一致——
此前用 __workspace__（项目工作目录）解析，工具读的是项目 kb、重建写的是
data_dir kb，两者永不匹配导致检索恒空）。文档源 = config.knowledge_base_dir。
"""

from backend.config import get_data_dir
from backend.knowledge.indexer import KnowledgeIndexer
from backend.tools.base import Tool, ToolResult


class KnowledgeSearchTool(Tool):
    name = "search_knowledge_base"
    description = (
        "在知识库（用户绑定的本地知识库文件夹，设置 → 高级设置 → 本地知识库）中按关键词"
        "检索内容，返回命中的文档与段落摘录。"
        "用于查项目约定、设计文档、历史结论；纯机械检索 0 token。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "检索关键词（子串/短语匹配）",
            },
            "limit": {
                "type": "integer",
                "description": "返回条数上限（默认 8，最大 50）",
            },
        },
        "required": ["keyword"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        keyword = str(kwargs.get("keyword") or "").strip()
        if not keyword:
            return ToolResult(success=False, message="检索关键词不能为空")
        try:
            limit = max(1, min(int(kwargs.get("limit") or 8), 50))
        except (TypeError, ValueError):
            limit = 8
        
        
        index_dir = ""
        try:
            config = kwargs.get("__config__") or {}
            kb_cfg = config.get("knowledge_base") or {}
            rel = str(kb_cfg.get("index_dir") or "kb/")
            index_dir = os.path.join(get_data_dir(), rel)
        except Exception:
            index_dir = ""
        try:
            idx = KnowledgeIndexer(index_dir)
            hits = idx.search(keyword, limit=limit)
        except Exception as e:
            return ToolResult(success=False, message=f"知识库检索失败: {e}")
        if not hits:
            return ToolResult(
                success=True,
                message=f"知识库未检索到「{keyword}」（可先对文档目录执行索引）",
                data=[],
            )
        return ToolResult(
            success=True,
            message=f"知识库命中 {len(hits)} 条",
            data=hits,
        )
