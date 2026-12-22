from backend.core import file_snapshot
from backend.tools.base import Tool, ToolResult


def _as_list(raw) -> list:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        return [raw]
    return [str(x) for x in raw]


class SnapshotTool(Tool):
    name = "snapshot"
    description = (
        "文件修改快照：apply_patch 每次新建/修改/删除文件前，系统自动把原文件内容存一份副本"
        "（系统行为，不由模型决定也无法跳过）。"
        "快照属中间产物，存于 <工作区>/.deepcollab/temp/<会话>/snapshot，"
        "本轮正常结束时随中间产物整目录清空（用户停止/断线/异常结束则保留现场），"
        "所以回滚要在同一轮内完成。"
        "action=list 列出最近批次；action=show 查看某批次涉及的文件与操作类型；"
        "action=restore 按批次恢复文件内容（files 参数可只恢复其中几个）——"
        "恢复前系统会把当前内容另存为新批次，所以恢复本身也可再回滚。"
    )
    permissions = {"write"}
    idempotent = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "show", "restore"],
                "description": "list=列批次；show=看批次内文件；restore=恢复文件内容",
            },
            "batch_id": {
                "type": "string",
                "description": "批次 id（show/restore 必填，取自 list 结果或 apply_patch 返回的快照批次）",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "restore 时只恢复这些相对路径（相对工作区）；省略=整批恢复",
            },
        },
        "required": ["action"],
    }

    async def execute(self, action: str = "list", batch_id: str = "", files=None, **kwargs) -> ToolResult:
        act = str(action or "list").strip().lower()
        if act == "list":
            batches = file_snapshot.list_batches()
            root = file_snapshot.root_dir()
            if not batches:
                return ToolResult(success=True, message=f"还没有文件修改快照（目录: {root}）。",
                                  data={"batches": [], "root": root})
            lines = [f"快照目录: {root}", f"最近 {len(batches)} 个快照批次（新→旧）："]
            for item in batches:
                lines.append(
                    f"- {item.get('id')}  {item.get('time') or ''}  "
                    f"{item.get('file_count')} 个文件  tool={item.get('tool') or '-'}"
                )
                if item.get("paths"):
                    lines.append("  文件: " + "、".join(str(p) for p in item["paths"][:10]))
            return ToolResult(success=True, message="\n".join(lines),
                              data={"batches": batches, "root": root})

        if act == "show":
            if not batch_id:
                return ToolResult(success=False, message="show 需要 batch_id（先用 action=list 查）")
            manifest = file_snapshot.describe_batch(batch_id)
            if not manifest:
                return ToolResult(success=False, message=f"快照批次不存在: {batch_id}")
            lines = [
                f"批次 {manifest.get('id')}  {manifest.get('time') or ''}  "
                f"tool={manifest.get('tool') or '-'}",
                "文件：",
            ]
            for entry in manifest.get("files") or []:
                state = f"{entry.get('size')} 字节" if entry.get("blob") else "改前不存在（恢复=删除该文件）"
                lines.append(f"- [{entry.get('action')}] {entry.get('path')}  {state}")
            return ToolResult(success=True, message="\n".join(lines), data={"batch": manifest})

        if act == "restore":
            if not batch_id:
                return ToolResult(success=False, message="restore 需要 batch_id（先用 action=list 查）")
            result = file_snapshot.restore_batch(batch_id, only=_as_list(files))
            if not result.get("restored") and not result.get("failed"):
                return ToolResult(success=False, message=str(result.get("reason") or "恢复失败"), data=result)
            lines: list[str] = []
            if result.get("restored"):
                lines.append("已恢复：" + "、".join(result["restored"]))
            if result.get("failed"):
                lines.append("失败：" + "；".join(
                    f"{item.get('path')}（{item.get('reason')}）" for item in result["failed"]))
            if result.get("safety_batch"):
                lines.append(
                    f"恢复前状态已存为批次 {result['safety_batch']}（要撤回本次恢复可用它）"
                )
            return ToolResult(success=bool(result.get("ok")), message="\n".join(lines), data=result)

        return ToolResult(success=False, message=f"未知 action: {action}（可用 list/show/restore）")
