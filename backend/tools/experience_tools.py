"""backend/tools/experience_tools.py — experience_draft 工具（经验草稿暂存与转正）。

讨论期把未定稿经验写进 <EXPERIENCE_DIR>/_pending（scan_entries 跳过，不进索引）；
定稿时 promote 到正式条目（同名旧条目先备份、索引自动重建、草稿删除）。
slug 白名单 + experience 子树校验在工具内自查，不依赖 file_tools 的授权直通。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time

from backend.memory import experience
from backend.tools.base import Tool, ToolResult

_SLUG_RE = re.compile(r"^[0-9A-Za-z\u4e00-\u9fa5][0-9A-Za-z\u4e00-\u9fa5._-]{0,63}$")
_ACTIONS = ("save", "list", "load", "promote", "discard")
_write_lock = threading.RLock()


def draft_dir() -> str:
    return os.path.join(experience.get_experience_dir(), experience.PENDING_DIRNAME)


def _draft_path(slug: str) -> str:
    return os.path.join(draft_dir(), f"{slug}.md")


def _entry_path(slug: str) -> str:
    return os.path.join(experience.get_experience_dir(), f"{slug}.md")


def _safe_slug(raw) -> str:
    s = str(raw or "").strip()
    if s.lower().endswith(".md"):
        s = s[:-3]
    if not _SLUG_RE.match(s) or ".." in s:
        raise ValueError(
            "slug 不合法：只允许字母、数字、汉字、下划线、点、连字符，"
            "长度 1-64，不得含 .. 或路径分隔符"
        )
    if not experience.is_experience_path(_draft_path(s)):
        raise ValueError("草稿路径越界")
    return s


def _render(summary: str, when: str, content: str) -> str:
    head = f"summary: {summary}\nwhen: {when}".rstrip()
    return f"{head}\n\n{content}\n"


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _backup_dest(rel_name: str) -> str:
    root = experience.get_experience_backup_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for i in range(100):
        folder = os.path.join(root, stamp if i == 0 else f"{stamp}-{i}")
        dest = os.path.join(folder, rel_name)
        if not os.path.exists(dest):
            os.makedirs(folder, exist_ok=True)
            return dest
    raise OSError("备份目录创建失败")


def _list_drafts() -> list[dict]:
    root = draft_dir()
    if not os.path.isdir(root):
        return []
    items: list[dict] = []
    for name in sorted(os.listdir(root)):
        if not name.lower().endswith(".md"):
            continue
        full = os.path.join(root, name)
        if not os.path.isfile(full):
            continue
        try:
            text = _read_text(full)
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        summary, when = experience.parse_header(text)
        items.append({
            "slug": name[:-3],
            "summary": summary,
            "when": when,
            "chars": len(text),
            "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)),
        })
    return items


class ExperienceDraftTool(Tool):
    name = "experience_draft"
    description = (
        "经验草稿的暂存、读取与转正（/exp 技能讨论期使用）。"
        "action=save 把未定稿经验写入暂存区（不进索引、不影响正式经验包），必须给 slug/summary/content；"
        "action=list 列出全部暂存草稿；action=load 读回某条草稿全文；"
        "action=promote 把草稿转为正式经验条目（同名旧条目自动备份到 experience_backup，索引自动重建，草稿删除）；"
        "action=discard 删除草稿（仅在用户明确表示不记了时使用）。"
        "用户讨论中途转去做别的任务时，先用 save 暂存再收尾。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": list(_ACTIONS),
                "description": "save 暂存 / list 列表 / load 读取 / promote 转正 / discard 删除",
            },
            "slug": {
                "type": "string",
                "description": "草稿标识（字母、数字、汉字、下划线、点、连字符；不带 .md）",
            },
            "summary": {
                "type": "string",
                "description": "save/promote 用：一句话说明这条经验记录什么（写入头部 summary 行）",
            },
            "when": {
                "type": "string",
                "description": "save 用：什么情况下该查这条经验（写入头部 when 行）",
            },
            "content": {
                "type": "string",
                "description": "save 用：经验正文（小标题 + 做法与结论）",
            },
            "target": {
                "type": "string",
                "description": "promote 用：正式条目文件名（省略则与 slug 相同）",
            },
        },
        "required": ["action"],
    }
    permissions = {"write"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        action = str(kwargs.get("action") or "").strip().lower()
        if action == "list":
            return self._list()
        if action == "load":
            return self._load(kwargs.get("slug"))
        if action == "save":
            return self._save(kwargs)
        if action == "promote":
            return self._promote(kwargs)
        if action == "discard":
            return self._discard(kwargs.get("slug"))
        return ToolResult(
            success=False,
            message=f"action 只支持 {'/'.join(_ACTIONS)}（收到 {action!r}）",
        )

    def _list(self) -> ToolResult:
        items = _list_drafts()
        if not items:
            return ToolResult(success=True, message="暂存区没有草稿", data=[])
        lines = [
            f"- {it['slug']}｜{it['summary'] or '（未标注 summary）'}｜更新 {it['updated']}"
            for it in items
        ]
        return ToolResult(
            success=True,
            message=f"暂存草稿 {len(items)} 条：\n" + "\n".join(lines),
            data=items,
        )

    def _load(self, raw) -> ToolResult:
        try:
            slug = _safe_slug(raw)
        except ValueError as e:
            return ToolResult(success=False, message=str(e))
        path = _draft_path(slug)
        if not os.path.isfile(path):
            return ToolResult(success=False, message=f"没有名为「{slug}」的草稿")
        try:
            text = _read_text(path)
        except OSError as e:
            return ToolResult(success=False, message=f"草稿读取失败: {e}")
        return ToolResult(
            success=True,
            message=f"草稿「{slug}」全文",
            data={"slug": slug, "path": path, "content": text},
        )

    def _save(self, kwargs: dict) -> ToolResult:
        try:
            slug = _safe_slug(kwargs.get("slug"))
        except ValueError as e:
            return ToolResult(success=False, message=str(e))
        summary = str(kwargs.get("summary") or "").strip()
        when = str(kwargs.get("when") or "").strip()
        content = str(kwargs.get("content") or "").strip()
        if not summary:
            return ToolResult(success=False, message="save 需要 summary（一句话说明这条经验记录什么）")
        if not content:
            return ToolResult(success=False, message="save 需要 content（经验正文）")
        path = _draft_path(slug)
        existed = os.path.isfile(path)
        try:
            with _write_lock:
                os.makedirs(draft_dir(), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(_render(summary, when, content))
        except OSError as e:
            return ToolResult(success=False, message=f"草稿写入失败: {e}")
        return ToolResult(
            success=True,
            message=f"草稿「{slug}」已{'更新' if existed else '暂存'}：{path}",
            data={"slug": slug, "path": path, "updated": existed},
        )

    def _promote(self, kwargs: dict) -> ToolResult:
        try:
            slug = _safe_slug(kwargs.get("slug"))
            target = _safe_slug(kwargs.get("target") or slug)
        except ValueError as e:
            return ToolResult(success=False, message=str(e))
        src = _draft_path(slug)
        if not os.path.isfile(src):
            return ToolResult(success=False, message=f"没有名为「{slug}」的草稿")
        dest = _entry_path(target)
        if not experience.is_experience_path(dest):
            return ToolResult(success=False, message="正式条目路径越界")
        try:
            text = _read_text(src)
        except OSError as e:
            return ToolResult(success=False, message=f"草稿读取失败: {e}")
        summary, when = experience.parse_header(text)
        if not summary or not when:
            return ToolResult(
                success=False,
                message="草稿缺少 summary/when 头部（索引只读这两行），先 save 补齐再转正",
            )
        backup = ""
        try:
            with _write_lock:
                if os.path.isfile(dest):
                    backup = _backup_dest(f"{target}.md")
                    shutil.copy2(dest, backup)
                os.makedirs(experience.get_experience_dir(), exist_ok=True)
                with open(dest, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text if text.endswith("\n") else text + "\n")
                os.remove(src)
        except OSError as e:
            return ToolResult(success=False, message=f"转正失败: {e}")
        try:
            experience.refresh_index()
        except Exception as e:  # noqa: BLE001
            return ToolResult(
                success=True,
                message=f"草稿「{slug}」已写入 {dest}，但索引重建失败: {e}",
                data={"slug": slug, "path": dest, "backup": backup, "index": False},
            )
        return ToolResult(
            success=True,
            message=(
                f"草稿「{slug}」已转正为 {dest}"
                + (f"（原条目已备份到 {backup}）" if backup else "")
            ),
            data={"slug": slug, "path": dest, "backup": backup,
                  "index": True, "summary": summary},
        )

    def _discard(self, raw) -> ToolResult:
        try:
            slug = _safe_slug(raw)
        except ValueError as e:
            return ToolResult(success=False, message=str(e))
        path = _draft_path(slug)
        if not os.path.isfile(path):
            return ToolResult(success=False, message=f"没有名为「{slug}」的草稿")
        try:
            with _write_lock:
                os.remove(path)
        except OSError as e:
            return ToolResult(success=False, message=f"草稿删除失败: {e}")
        return ToolResult(
            success=True,
            message=f"草稿「{slug}」已删除",
            data={"slug": slug, "path": path},
        )
