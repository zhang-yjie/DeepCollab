"""tools/current_time_tool.py — get_current_time 工具（按需时间查询）。

上下文里不再注入任何时间信息，模型自身没有时钟，故由本工具按需给出当前本地时间
（日期 / 时分秒 / 星期 / 时区偏移），并供 search_history 的 since/until 换算依据。
"""

from backend.core.timefmt import now_fields
from backend.tools.base import Tool, ToolResult


class CurrentTimeTool(Tool):
    name = "get_current_time"
    description = (
        "获取当前本地日期与时间（日期、时分秒、星期、时区偏移）。"
        "你的上下文里不含任何时间信息、自身也没有时钟：用户提到「今天/昨天/本周/上周/"
        "刚才/最近几天」等相对时间，或要给 search_history 传 since/until 时，"
        "必须先调用本工具取得当前时间，不得凭训练数据猜测日期。"
    )
    parameters = {"type": "object", "properties": {}}
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        fields = now_fields()
        return ToolResult(
            success=True,
            message=f"当前本地时间 {fields['text']}",
            data=fields,
        )
