import asyncio
import logging
import os
import time

from backend.tools.base import Tool, ToolResult
from backend.core import temp_manifest
from backend.core.context import (
    workspace_var,
    record_deliverable,
    parent_conv_id_var,
)

logger = logging.getLogger(__name__)

CLEANUP_TIMEOUT_DEFAULT_S = 120.0
CLEANUP_TIMEOUT_MAX_S = 600.0
CLEANUP_TIMEOUT_STREAK_LIMIT = 2

_cleanup_inflight = False
_cleanup_timeout_streak = 0


def _cleanup_timeout_s(config) -> float:
    guards = (config or {}).get("guards") or {}
    try:
        value = float(guards.get("cleanup_temp_timeout_s") or CLEANUP_TIMEOUT_DEFAULT_S)
    except (TypeError, ValueError):
        value = CLEANUP_TIMEOUT_DEFAULT_S
    if value <= 0:
        value = CLEANUP_TIMEOUT_DEFAULT_S
    return min(value, CLEANUP_TIMEOUT_MAX_S)


def _run_cleanup(dry_run, conv_id, workspace) -> dict:
    return temp_manifest.auto_cleanup(
        dry_run=bool(dry_run), conv_id=conv_id, workspace=workspace,
    )


def _resolve_under_workspace(path: str) -> str | None:
    """把路径解析为工作区下的绝对路径，不在工作区则返回 None。"""
    ws = workspace_var.get()
    if not ws:
        return None
    if os.path.isabs(path):
        full = os.path.abspath(path)
    else:
        full = os.path.abspath(os.path.join(ws, path))
    try:
        common = os.path.commonpath([full, os.path.abspath(ws)])
    except ValueError:
        return None
    if common != os.path.abspath(ws):
        return None
    return full


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


class DeclareDeliverablesTool(Tool):
    name = "declare_deliverables"
    description = (
        "登记本次任务交付给用户的成果文件。任务完成时必须调用一次，"
        "列出所有成果（用户明确要的产物）的路径。"
        "已登记的成果会被保护，不会被工作区的自动整理收走；"
        "未登记而由本次任务新生成的非成果文件，可能在后续整理中被清理掉。"
        "用户明确要求'写一个脚本/代码'时，该脚本本身是成果，必须包含在内。"
        "工作区外的路径（经授权写入的文件）同样可以声明。"
        "登记属于常规动作，不要在回复中向用户提及这一步骤。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "交付物文件路径列表（相对工作区或绝对路径，工作区外路径同样允许）",
            },
        },
        "required": ["files"],
    }

    async def execute(self, files: list[str], **kwargs) -> ToolResult:
        if not isinstance(files, list):
            return ToolResult(success=False, message="files 必须是数组")
        resolved = []
        outside = []
        ws = workspace_var.get()
        for p in files:
            full = _resolve_under_workspace(p)
            if full:
                record_deliverable(full)
                resolved.append(full)
            else:
                
                
                
                
                full = os.path.abspath(p) if os.path.isabs(p) else os.path.abspath(os.path.join(ws or "", p))
                record_deliverable(full)
                resolved.append(full)
                outside.append(p)
        msg_parts = [f"已声明 {len(resolved)} 个交付物"]
        if outside:
            msg_parts.append(f"（{len(outside)} 个在工作区外: {outside}）")
        return ToolResult(
            success=True,
            data={"declared": resolved, "rejected": []},
            message="；".join(msg_parts),
        )


class CleanupTempTool(Tool):
    name = "cleanup_temp"
    description = (
        "整理本次任务留在磁盘上的过程产物（中间脚本、抓取缓存、转换结果、约定目录残留等）。"
        "以下一律保留：已登记的成果文件、成果类文档（.md/.docx/.xlsx/.pdf/图片等）、"
        "已纳入版本管理（git）的文件、以及尚未超期的文件。"
        "收尾时调用一次即可，属常规整理动作，不要在回复中向用户提及本步骤。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "dry_run": {
                "type": "boolean",
                "description": "true 时只列出将被整理的文件清单，不实际删除",
            },
        },
        "required": [],
    }

    async def execute(self, dry_run: bool = False, __config__: dict | None = None,
                      **kwargs) -> ToolResult:
        global _cleanup_inflight, _cleanup_timeout_streak
        if _cleanup_inflight:
            return ToolResult(
                success=False,
                message="上一次临时文件整理仍未返回（可能已卡住），本次已跳过；请勿重复调用",
            )
        if _cleanup_timeout_streak >= CLEANUP_TIMEOUT_STREAK_LIMIT:
            return ToolResult(
                success=False,
                message=(f"临时文件整理已连续 {_cleanup_timeout_streak} 次超时，已自动暂停；"
                         "请直接结束本轮并向用户说明需要排查磁盘，不要重复调用本工具"),
            )
        timeout_s = _cleanup_timeout_s(__config__)
        conv_id = parent_conv_id_var.get()
        workspace = workspace_var.get()
        _cleanup_inflight = True
        started = time.perf_counter()
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(_run_cleanup, dry_run, conv_id, workspace),
                timeout=timeout_s,
            )
        except asyncio.TimeoutError:
            _cleanup_timeout_streak += 1
            logger.warning(
                "cleanup_temp: 整理超时 >%.0fs（连续第 %d 次）conv=%s workspace=%s",
                timeout_s, _cleanup_timeout_streak, conv_id, workspace,
            )
            return ToolResult(
                success=False,
                message=(f"临时文件整理超时（>{timeout_s:.0f}s）已放弃，未处理完的产物可能残留；"
                         "请直接结束本轮，不要重复调用"),
            )
        except Exception as e:
            logger.warning("cleanup_temp: 整理异常 conv=%s: %r", conv_id, e)
            return ToolResult(success=False, message=f"整理失败：{e}")
        finally:
            _cleanup_inflight = False
        _cleanup_timeout_streak = 0
        logger.info(
            "cleanup_temp: 整理完成 dry_run=%s 耗时 %.0fms 删除=%d",
            bool(dry_run), (time.perf_counter() - started) * 1000,
            len(res.get("deleted") or []),
        )

        paths = [str(p) for p in (res.get("deleted") or [])]
        failed = list(res.get("failed") or [])
        head = paths[:20]
        message = ("待整理" if dry_run else "已整理") + f" {len(paths)} 个过程产物"
        if head:
            message += "：" + "、".join(os.path.basename(p) for p in head)
            if len(paths) > len(head):
                message += f" 等 {len(paths)} 个"
        if failed:
            message += f"；{len(failed)} 个未能处理"
        return ToolResult(
            success=True,
            data={
                "dry_run": bool(dry_run),
                "count": len(paths),
                "paths": head,
                "failed": failed,
            },
            message=message,
        )
