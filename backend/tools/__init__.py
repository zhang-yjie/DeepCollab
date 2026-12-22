"""backend/tools — 工具注册表（迭代 2 版）。

与 deep-agent 版差异：
- 声明类工具（DeclareDeliverablesTool）不注册——声明机制整体废弃（§12#15）；
- SubtaskTool 通用化（role profile：expert/subtask，§6.2）随委派通道接入；
- 已实现锚点通道（delegate/request_confirm）经 AnchorTool 桥接进工具列表
  （§4.4：注册后自动出现在模型工具列表）；
- ReviewTool（迭代 4）、记忆检索（迭代 3）、批量委派（迭代 3）后续接入。
"""

from backend.tools.base import Tool, ToolResult, ToolRegistry, strip_tool_prefix, tool_registry
from backend.tools.file_tools import FileReadTool, FileListTool, FileTreeTool
from backend.tools.command_tools import CommandTool
from backend.tools.web_tools import WebFetchTool
from backend.tools.web_search_tool import WebSearchTool
from backend.tools.image_gen_tool import ImageGenerateTool
from backend.tools.video_gen_tool import VideoGenerateTool
from backend.tools.cleanup_tools import CleanupTempTool, DeclareDeliverablesTool
from backend.tools.search_tools import GrepTool, GlobTool
from backend.tools.apply_patch_tool import ApplyPatchTool
from backend.tools.snapshot_tools import SnapshotTool
from backend.tools.subtask_tool import SubtaskTool, ReadSubtaskResultTool, BatchSubtasksTool
from backend.tools.search_history_tool import SearchHistoryTool
from backend.tools.current_time_tool import CurrentTimeTool
from backend.tools.tool_anchor_tool import GetToolResultTool
from backend.tools.knowledge_search_tool import KnowledgeSearchTool
from backend.tools.code_nav_tools import OutlineTool, SymbolDetailTool, ReadLinesTool, ProjectIndexTool
from backend.tools.database_tools import DbConnectionsTool, DbQueryTool, DbSchemaTool
from backend.tools.semantic_tasks import register_semantic_tasks
from backend.tools.plan_tools import register_plan_tools
from backend.tools.skill_tools import register_skill_tools
from backend.tools.experience_tools import ExperienceDraftTool
from backend.orchestration.anchors import register_implemented_anchors_to_tools


MAIN_TOOLSET = frozenset({
    "file_read", "file_list", "file_tree", "grep", "glob", "web_fetch",
    "web_search",
    "search_history", "search_knowledge_base",
    "get_current_time",
    "get_tool_result",
    "db_connections", "db_schema", "db_query",
    "apply_patch", "snapshot", "command", "cleanup_temp",
    "declare_deliverables", "plan", "step_done", "run_mechanical_tests",
    "request_stage_transition",
    "vision_analyze", "read_large_file", "plan_review", "debug_test", "explore",
    "install_package", "download_file",
    "image_generate",
    "video_generate",
    "skill_list", "skill_start", "skill_status", "skill_transition", "skill_confirm", "skill_abort",
    "skill_consult", "skill_create", "skill_update", "skill_get", "skill_delete",
    "experience_draft",
})


def is_tool_exposed(name: str) -> bool:
    from backend.tools.mcp_bridge import is_mcp_alias

    bare = strip_tool_prefix(name)
    return bare in MAIN_TOOLSET or is_mcp_alias(bare)


tool_registry.register(FileReadTool())        
tool_registry.register(FileListTool())
tool_registry.register(FileTreeTool())
tool_registry.register(CommandTool())         
tool_registry.register(WebFetchTool())        
tool_registry.register(WebSearchTool())
tool_registry.register(ImageGenerateTool())
tool_registry.register(VideoGenerateTool())
tool_registry.register(CleanupTempTool())     
tool_registry.register(DeclareDeliverablesTool())  
tool_registry.register(GrepTool())
tool_registry.register(GlobTool())
tool_registry.register(ApplyPatchTool())            
tool_registry.register(SnapshotTool())
tool_registry.register(SubtaskTool())         
tool_registry.register(BatchSubtasksTool())  
tool_registry.register(ReadSubtaskResultTool())  
tool_registry.register(SearchHistoryTool())  
tool_registry.register(CurrentTimeTool())
tool_registry.register(GetToolResultTool())
tool_registry.register(KnowledgeSearchTool())  
tool_registry.register(OutlineTool())
tool_registry.register(SymbolDetailTool())
tool_registry.register(ReadLinesTool())
tool_registry.register(ProjectIndexTool())
tool_registry.register(DbConnectionsTool())
tool_registry.register(DbSchemaTool())
tool_registry.register(DbQueryTool())


register_implemented_anchors_to_tools()


register_plan_tools()


register_skill_tools()


tool_registry.register(ExperienceDraftTool())


register_semantic_tasks()


for _t in tool_registry._tools.values():
    if _t.name in ("apply_patch", "snapshot", "cleanup_temp", "declare_deliverables", "image_generate", "subtask", "batch_subtasks", "delegate",
                   "video_generate",
                   "request_confirm", "request_review", "run_mechanical_tests",
                   "request_stage_transition", "experience_draft"):
        _t.permissions = {"write"}
        _t.idempotent = True
    elif _t.name == "command":
        _t.permissions = {"command"}
        _t.idempotent = False
    elif _t.name in ("web_fetch", "web_search"):
        _t.permissions = {"read", "web"}
    elif _t.name in ("file_read", "file_list", "file_tree", "glob", "grep",
                     "search_memory", "search_knowledge_base", "search_history",
                     "get_current_time",
                     "get_tool_result",
                     "outline", "symbol_detail", "read_lines", "project_index",
                     "db_connections", "db_schema", "db_query",
                     "read_subtask_result",
                     "read_large_file", "batch_fetch", "vision_analyze", "inspect_code",
                     "plan_review", "deliverable_audit", "plan", "step_done"):
        _t.permissions = {"read"}

__all__ = ["Tool", "ToolResult", "ToolRegistry", "tool_registry"]
