import json
from dataclasses import dataclass
from typing import Any


@dataclass
class ToolResult:
    success: bool
    message: str = ""
    data: Any = None

    def to_dict(self) -> dict:
        result = {"success": self.success, "message": self.message}
        if self.data is not None:
            result["data"] = self.data
        return result


class Tool:
    name: str = ""
    description: str = ""
    parameters: dict = {}
    
    
    
    permissions: set = {"read"}
    idempotent: bool = True

    def get_openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def execute(self, **kwargs) -> ToolResult:
        raise NotImplementedError


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool):
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list_openai_schemas(self, only_readonly: bool = False) -> list[dict]:
        """全部（或仅只读）工具 schema。v3.24：only_readonly 供「计划」权限档用——
        只注入 read/web 类（无 write/command），模型拿不到写工具即无法执行写操作。"""
        tools = self._tools.values()
        if only_readonly:
            tools = [t for t in tools if "write" not in t.permissions and "command" not in t.permissions]
        return [t.get_openai_schema() for t in tools]

    def list_schemas(self) -> list[dict]:
        """公开只读遍历：全部工具 schema（14 号 §3.3 阶段 5——私有 _tools 遍历改公开，
        供 ToolService 门面/委派过滤用；语义同 list_openai_schemas()）。"""
        return [t.get_openai_schema() for t in self._tools.values()]

    def list_tool_names(self) -> list[str]:
        return list(self._tools.keys())

    def list_descriptions(self) -> str:
        return "\n".join(f"- {t.name}: {t.description}" for t in self._tools.values())


tool_registry = ToolRegistry()
