"""tools/apply_patch_tool.py — apply_patch 补丁式编辑工具（v3.80，对齐 OpenAI Codex apply_patch）。

替代 file_write / edit：
- 模型只传文件路径 + 改动内容（补丁文本），不再传全文——旧内容由本地磁盘读取做上下文匹配，
  从源头消除「写参数全文进入上下文并每轮重传」的上下文膨胀（见 tools/__init__.py 头注）。
- 定位机制：**上下文内容匹配**（非行号）——每个 hunk 的旧行序列（context/删除行）在磁盘原文中
  顺序查找首个完整匹配；找不到即拒绝（fail-closed，宁可报错也不乱改）。

补丁语法（对齐 Codex apply_patch 的可靠子集）：
```
*** Begin Patch
*** Add File: <path>            # 新建文件：+ 前缀逐行 = 完整内容（仅新建场景需要全量）
+line1
+line2
*** Update File: <path>         # 修改：@@ 开始一个 hunk，行前缀 空格=上下文 / -=删除 / +=新增
@@
  上下文行（磁盘原文，用于定位）
-old line
+new line
*** Delete File: <path>
*** End Patch
```
- 行号（`@@ -x,y +x,y @@`）可省略也可带，解析时忽略，匹配全凭内容。
- 一个 Update File 可有多个 hunk，按出现顺序自前向后定位（不重叠）。
- 支持一次补丁内多个操作（多个文件），按顺序逐个应用。

安全：路径访问控制（_require_access）、prompts 写保护（_guard_prompt_target）、
补丁文本 token 守卫（防输出截断，同 file_write 时代的 max_write_tokens 机制）。
"""

import os
import re

from backend.core import file_snapshot
from backend.tools.base import Tool, ToolResult
from backend.tools.file_tools import (
    _resolve_path,
    _require_access,
    _guard_prompt_target,
    record_temp_file,
)

_BEGIN = "*** Begin Patch"
_END = "*** End Patch"
_ADD = "*** Add File:"
_UPDATE = "*** Update File:"
_REPLACE = "*** Replace:"
_BETWEEN = "*** Between:"
_DELETE = "*** Delete File:"
_HUNK_RE = re.compile(r"^@@")

_MAX_PATCH_TOKENS = 10000


def _estimate_patch_tokens(text: str) -> int:
    """补丁文本 token 粗估（utf-8 字节 / 4，与熔断口径一致，防输出截断）。"""
    return (len(text.encode("utf-8")) + 3) // 4 + 1


class _PatchError(Exception):
    pass


def _split_ops(patch: str) -> list[dict]:
    """解析补丁文本 → 操作列表。语法错误抛 _PatchError（fail-closed）。"""
    lines = patch.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or lines[0].strip() != _BEGIN:
        raise _PatchError("补丁必须以 `*** Begin Patch` 开头")
    ops: list[dict] = []
    idx = 1
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if stripped == _END:
            idx += 1
            break
        if stripped.startswith(_ADD):
            path = line[len(_ADD):].strip()
            if not path:
                raise _PatchError(f"第 {idx + 1} 行：Add File 缺少路径")
            body = []
            idx += 1
            while idx < len(lines) and not lines[idx].startswith("*** ") and lines[idx].strip() != _END:
                if not lines[idx].startswith("+"):
                    raise _PatchError(f"第 {idx + 1} 行：Add File 内容行必须以 `+` 开头（当前：{lines[idx][:40]!r}）")
                body.append(lines[idx][1:])
                idx += 1
            ops.append({"op": "add", "path": path, "lines": body})
            continue
        if stripped.startswith(_UPDATE):
            path = line[len(_UPDATE):].strip()
            if not path:
                raise _PatchError(f"第 {idx + 1} 行：Update File 缺少路径")
            hunks = []
            upd_notes: list[str] = []
            idx += 1
            while idx < len(lines) and not lines[idx].startswith("*** ") and lines[idx].strip() != _END:
                if not _HUNK_RE.match(lines[idx]):
                    raise _PatchError(f"第 {idx + 1} 行：Update File 块内只允许 `@@` 开头的 hunk（当前：{lines[idx][:40]!r}）")
                ctx: list[str] = []
                old: list[str] = []
                new: list[str] = []
                blank_ignored = 0
                idx += 1
                while idx < len(lines) and not lines[idx].startswith("@@") and not lines[idx].startswith("*** ") and lines[idx].strip() != _END:
                    l = lines[idx]
                    if not l:
                        blank_ignored += 1
                        idx += 1
                        continue
                    pre = l[0]
                    body = l[1:]
                    if pre == " ":
                        ctx.append(body)
                        old.append(body)
                        new.append(body)
                    elif pre == "-":
                        old.append(body)
                    elif pre == "+":
                        new.append(body)
                    else:
                        raise _PatchError(f"第 {idx + 1} 行：hunk 行前缀必须是 空格/`-`/`+`（当前：{l[:40]!r}）")
                    idx += 1
                if not old and not new:
                    raise _PatchError(f"第 {idx + 1} 行附近：空 hunk（既无 context/删除行也无新增行）")
                if blank_ignored:
                    upd_notes.append(f"{path}：已忽略 {blank_ignored} 行未带前缀的空行")
                hunks.append({"ctx": ctx, "old": old, "new": new})
            if not hunks:
                raise _PatchError(f"第 {idx + 1} 行附近：Update File {path} 没有 hunk")
            ops.append({"op": "update", "path": path, "hunks": hunks, "notes": upd_notes})
            continue
        if stripped.startswith(_REPLACE):
            path = line[len(_REPLACE):].strip()
            if not path:
                raise _PatchError(f"第 {idx + 1} 行：Replace 缺少路径")
            start_ctx: list[str] = []
            end_ctx: list[str] = []
            new_lines: list[str] = []
            dash_ignored = 0
            blank_ignored = 0
            rep_notes: list[str] = []
            phase = "start"
            idx += 1
            while idx < len(lines):
                _l_strip = lines[idx].strip()
                if _l_strip == _END or (_l_strip.startswith("*** ") and not _l_strip.startswith(_BETWEEN)):
                    break
                if _HUNK_RE.match(lines[idx]):
                    idx += 1
                    continue
                if _l_strip.startswith(_BETWEEN):
                    if phase == "end":
                        raise _PatchError(f"第 {idx + 1} 行：出现多个 `{_BETWEEN}` 分隔标记")
                    phase = "end"
                    idx += 1
                    continue
                l = lines[idx]
                if not l:
                    blank_ignored += 1
                    idx += 1
                    continue
                pre = l[0]
                body = l[1:]
                if pre == " ":
                    if phase == "start":
                        start_ctx.append(body)
                    else:
                        end_ctx.append(body)
                elif pre == "+":
                    new_lines.append(body)
                elif pre == "-":
                    dash_ignored += 1
                else:
                    raise _PatchError(f"第 {idx + 1} 行：Replace 块行前缀必须是 空格/`+`（当前：{l[:40]!r}）")
                idx += 1
            if not start_ctx:
                raise _PatchError(f"第 {idx + 1} 行附近：Replace 缺少起始锚点（`{_BETWEEN}` 前的 context 行）")
            if not end_ctx:
                raise _PatchError(f"第 {idx + 1} 行附近：Replace 缺少结束锚点（`{_BETWEEN}` 后的 context 行）")
            if dash_ignored:
                rep_notes.append(f"{path}：已忽略 {dash_ignored} 行 `-` 旧内容（Replace 由锚点区间定位，无需列出旧行）")
            if blank_ignored:
                rep_notes.append(f"{path}：已忽略 {blank_ignored} 行未带前缀的空行")
            ops.append({"op": "replace", "path": path, "start": start_ctx, "end": end_ctx, "new": new_lines, "notes": rep_notes})
            continue
        if stripped.startswith(_DELETE):
            path = line[len(_DELETE):].strip()
            if not path:
                raise _PatchError(f"第 {idx + 1} 行：Delete File 缺少路径")
            ops.append({"op": "delete", "path": path})
            idx += 1
            continue
        if not stripped:
            idx += 1
            continue
        raise _PatchError(f"第 {idx + 1} 行：无法识别的操作指令（{line[:40]!r}）")
    return ops


def _find_sequence(lines: list[str], pattern: list[str], start: int) -> int | None:
    """在 lines[start:] 中查找 pattern 首次完整匹配的位置，找不到返回 None。"""
    if not pattern:
        return start
    n = len(pattern)
    for i in range(start, len(lines) - n + 1):
        if lines[i : i + n] == pattern:
            return i
    return None


def _find_unique_sequence(lines: list[str], pattern: list[str], start: int = 0) -> int | None:
    """查找 pattern 在 lines[start:] 中的唯一匹配位置。

    返回唯一索引；找不到或出现多处返回 None（fail-closed，绝不猜）。
    用多行序列匹配：锚点给得越多，唯一性越强。
    """
    if not pattern:
        return start
    first = _find_sequence(lines, pattern, start)
    if first is None:
        return None
    if _find_sequence(lines, pattern, first + 1) is not None:
        return None
    return first


def _closest_excerpt(lines: list[str], pattern: list[str], max_diff: int = 1) -> str:
    """在原文中找与期望旧行最接近的片段，逐行对照差异，供报错时给模型可照着改的线索。"""
    import difflib

    anchor = next((p for p in pattern if p.strip()), None)
    if not anchor:
        return ""
    key = anchor.strip()
    candidates = [
        i
        for i, line in enumerate(lines)
        if line.strip() == key or (key and key in line) or (line.strip() and line.strip() in key)
    ]
    if not candidates:
        return ""
    n = max(len(pattern), 1)
    best_idx = candidates[0]
    best_ratio = -1.0
    for i in candidates[:500]:
        ratio = difflib.SequenceMatcher(None, pattern, lines[i : i + n], autojunk=False).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = i
    snippet = lines[best_idx : best_idx + n]
    diffs = []
    for k in range(max(len(pattern), len(snippet))):
        want = pattern[k] if k < len(pattern) else "(补丁无此行)"
        got = snippet[k] if k < len(snippet) else "(文件无此行)"
        if want != got:
            diffs.append(f"  第 {k + 1} 行: {want!r}  ->  {got!r}")
    out = [f"文件第 {best_idx + 1} 行附近最接近，逐行对照（补丁行 -> 文件实际行）："]
    if not diffs:
        out.append("  内容一致但位置不同（可能有重复片段或文件已被改动）")
    else:
        out.extend(diffs[:max_diff])
        if len(diffs) > max_diff:
            out.append(f"  其后还有 {len(diffs) - max_diff} 行不一致（可能是锚点行数或顺序不同）")
    return "\n".join(out)


def _apply_update(orig: str, hunks: list[dict], path: str) -> str:
    """应用一组 hunk 到文件原文，返回新内容。任何 hunk 匹配失败即抛 _PatchError。

    定位：从磁盘原文行序列顺序查找每个 hunk 的旧行（context+删除）锚点。
    纯追加 hunk（只有 `+` 行、无 context/删除行）：追加到文件末尾。
    末尾空行哨兵处理：pattern 末尾是空串（表示文件末尾换行）时去掉末尾空串重试一次。
    """
    lines = orig.split("\n")
    replacements: list[tuple[int, int, list[str]]] = []
    appends: list[str] = []
    line_index = 0
    for hunk_no, hunk in enumerate(hunks, 1):
        pattern = hunk["old"]
        new_lines = hunk["new"]
        if not pattern:
            appends.extend(new_lines)
            continue
        found = _find_sequence(lines, pattern, line_index)
        if found is None and pattern and pattern[-1] == "":
            p2 = pattern[:-1]
            if p2:
                found = _find_sequence(lines, p2, line_index)
                if found is not None:
                    pattern = p2
        if found is None:
            want = "\n".join(pattern[:8]) if pattern else "(空)"
            hint = _closest_excerpt(lines, pattern)
            raise _PatchError(
                f"在 {path} 中未找到要修改的内容（第 {hunk_no}/{len(hunks)} 个 hunk 上下文匹配失败）。"
                f"期望的旧行：\n{want}\n"
                + (f"{hint}\n" if hint else "")
                + "请按上面的对照逐字修正（缩进、全角半角、行首符号都要一致）；"
                "或先 file_read 查看文件当前内容后再构造补丁。"
            )
        replacements.append((found, len(pattern), list(new_lines)))
        line_index = found + len(pattern)
    # 从后往前应用替换，避免位移
    for start, old_len, new_seg in sorted(replacements, reverse=True):
        lines[start : start + old_len] = new_seg
    # 纯追加统一追加到文件末尾（保持顺序）
    if appends:
        idx = len(lines)
        while idx > 0 and lines[idx - 1] == "":
            idx -= 1
        lines[idx:idx] = appends
    return "\n".join(lines)


def _apply_replace(orig: str, start_ctx: list[str], end_ctx: list[str], new_lines: list[str], path: str) -> str:
    """区间替换：定位起始锚点序列与结束锚点序列（多行 context，唯一匹配），
    删除两锚点之间的全部旧内容（可含大片空白/重复行），换成新内容；两个锚点行保留。

    锚点必须唯一（fail-closed）：找不到或多处匹配都拒绝，绝不猜测——
    模型只需给 2~3 行有区分度的相邻上下文，无需把要替换的旧内容逐行列出来。
    """
    lines = orig.split("\n")
    s = _find_unique_sequence(lines, start_ctx, 0)
    if s is None:
        if _find_sequence(lines, start_ctx, 0) is not None:
            raise _PatchError(
                f"Replace 起始锚点在 {path} 中出现多处，无法唯一定位。"
                "请把起始锚点扩展为多行（含相邻的唯一上下文行），使序列在文件中只出现一次。"
            )
        hint = _closest_excerpt(lines, start_ctx)
        raise _PatchError(
            f"Replace 起始锚点在 {path} 中未找到。"
            f"期望的锚点行：\n{chr(10).join(start_ctx[:6])}\n"
            + (f"{hint}\n" if hint else "")
            + "请检查锚点与文件实际内容是否逐字一致（含缩进/换行）。"
        )
    interval_start = s + len(start_ctx)
    e = _find_unique_sequence(lines, end_ctx, interval_start)
    if e is None:
        if _find_sequence(lines, end_ctx, interval_start) is not None:
            raise _PatchError(
                f"Replace 结束锚点在 {path} 中出现多处，无法唯一定位。"
                "请把结束锚点扩展为多行（含相邻的唯一上下文行）。"
            )
        hint_end = _closest_excerpt(lines, end_ctx)
        raise _PatchError(
            f"Replace 结束锚点在 {path} 中未找到（在起始锚点之后）。"
            f"期望的锚点行：\n{chr(10).join(end_ctx[:6])}\n"
            + (f"{hint_end}\n" if hint_end else "")
            + "请检查锚点与文件实际内容是否逐字一致（含缩进/换行）。"
        )
    if e < interval_start:
        raise _PatchError(f"Replace 结束锚点位置在起始锚点之前，无法构成区间：{path}")
    keep = lines[:interval_start] + new_lines + lines[e:]
    return "\n".join(keep)


def _read_text(path: str) -> tuple[str, str]:
    with open(path, "r", encoding="utf-8", newline="") as f:
        raw = f.read()
    if "\r\n" in raw:
        return raw.replace("\r\n", "\n"), "\r\n"
    return raw, "\n"


def _write_text(path: str, text: str, newline: str) -> None:
    data = text.replace("\n", newline) if newline != "\n" else text
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(data)


def _guard_temp_target(full: str, path: str):
    from backend.core import temp_manifest
    from backend.core.context import temp_dir_var, workspace_var

    turn_temp = temp_dir_var.get() or ""
    full_abs = os.path.abspath(full)
    if turn_temp:
        try:
            if os.path.commonpath([full_abs, os.path.abspath(turn_temp)]) == os.path.abspath(turn_temp):
                return None
        except ValueError:
            pass
    ws = workspace_var.get() or ""
    inside_ws = False
    if ws:
        try:
            inside_ws = os.path.commonpath([full_abs, os.path.abspath(ws)]) == os.path.abspath(ws)
        except ValueError:
            inside_ws = False
    target = os.path.join(turn_temp, os.path.basename(full_abs)) if turn_temp else ""
    if not inside_ws and temp_manifest.is_system_temp_path(full_abs):
        return ToolResult(
            success=False,
            message=(f"拒绝写入系统临时目录: {path}。中间脚本/临时输出请写到本轮临时文件目录"
                     + (f": {target}" if target else "（见运行环境块）")),
        )
    if not temp_manifest.is_temp_artifact_name(full_abs):
        return None
    if not inside_ws:
        return None
    name = os.path.relpath(full_abs, os.path.abspath(ws))
    if os.sep in name:
        return None
    return ToolResult(
        success=False,
        message=(f"{path} 是过程产物，不允许写在工作区根目录——根目录只放项目正式文件。"
                 + (f"请改写到本轮临时文件目录: {target}" if target else "请改写到临时文件目录。")),
    )


def _build_diff(orig: str, new: str, path: str) -> str:
    """生成 unified diff 文本（限制返回长度，防撑爆上下文）。"""
    import difflib

    diff = list(difflib.unified_diff(
        orig.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    ))
    MAX_DIFF_CHARS = 6000
    text = "".join(diff)
    if len(text) > MAX_DIFF_CHARS:
        keep = MAX_DIFF_CHARS // 2
        text = text[:keep] + f"\n…diff 过长，中间 {len(text) - 2 * keep} 字符省略…\n" + text[-keep:]
    return text


class ApplyPatchTool(Tool):
    name = "apply_patch"
    description = (
        "补丁式修改文件（写/改/删文件的唯一工具，新建、修改、删除都走它）。"
        "传入一段补丁文本：`*** Begin Patch` + 操作（Add File / Update File / Replace / Delete File）+ `*** End Patch`。"
        "Update File 用 `@@` hunk 定位：行前缀 空格=上下文行（磁盘原文，用于定位）、`-`=被删除行、`+`=新增行；"
        "只写变更与上下文，不写整个文件——旧内容由本地从磁盘读取匹配（无需行号）。"
        "新建文件用 Add File（+ 前缀逐行=完整内容）。匹配失败会拒绝并报错，不会误改。\n"
        "大段内容（几十行以上，尤其大段空白/重复行）用 Replace：只需给起始锚点和结束锚点"
        "（`*** Between:` 分隔，每侧 1~3 行有区分度的相邻上下文），中间的旧内容会被整段删除并换成新内容，"
        "无需逐行列旧行；锚点不唯一时工具会拒绝并提示补上下文。"
        "\n快照：每次新建/修改/替换/删除之前，系统自动把原文件内容存一份副本"
        "（系统行为，不由模型决定、也无法跳过），存于 <工作区>/.deepcollab/temp/<会话>/snapshot。"
        "本轮正常结束时随中间产物整目录清空（用户停止/断线/异常结束则保留现场），"
        "所以回滚要在同一轮内用 snapshot 工具完成。返回里给出快照批次号。"
    )
    permissions = {"write"}
    idempotent = True
    parameters = {
        "type": "object",
        "properties": {
            "patch": {
                "type": "string",
                "description": (
                    "补丁文本。示例：\n"
                    "*** Begin Patch\n"
                    "*** Update File: src/app.py\n"
                    "@@\n"
                    "  def old(x):\n"
                    "-    return 1\n"
                    "+    return 2\n"
                    "*** Add File: src/notes.md\n"
                    "+# 说明\n"
                    "*** End Patch\n"
                    "大段替换示例（无需列出旧行）：\n"
                    "*** Begin Patch\n"
                    "*** Replace: src/big.py\n"
                    "@@\n"
                    "  def start_here():\n"
                    "  def end_here():\n"
                    "*** Between:\n"
                    "  def keep_after():\n"
                    "+新内容第一行\n"
                    "+新内容第二行\n"
                    "*** End Patch\n"
                    "单次补丁 ≤guards.max_write_tokens（默认 10000 token）；"
                    "更大内容按文件/按锚点区间分多次 apply_patch。"
                ),
            },
        },
        "required": ["patch"],
    }

    async def execute(self, patch: str = "", **kwargs) -> ToolResult:
        if not patch or not patch.strip():
            return ToolResult(success=False, message="patch 不能为空")
        est = _estimate_patch_tokens(patch)
        limit = int((((kwargs.get("__config__") or {}) or {}).get("guards") or {}).get("max_write_tokens") or _MAX_PATCH_TOKENS)
        if est > limit:
            return ToolResult(
                success=False,
                message=(
                    f"补丁文本约 {est} token，超过单次上限 {limit} token"
                    "（思考模式与正文共享输出预算，超长补丁会被截断）。"
                    "请按文件或按 hunk 拆分，多次 apply_patch：每次只改一个文件的局部。"
                ),
            )
        try:
            ops = _split_ops(patch)
        except _PatchError as e:
            return ToolResult(success=False, message=f"补丁语法错误：{e}")
        if not ops:
            return ToolResult(success=False, message="补丁未包含任何操作")

        summary: list[str] = []
        diffs: dict[str, str] = {}
        created: list[str] = []
        batch_id: str | None = None

        def _snapshot(full_path: str, display: str, action: str) -> None:
            nonlocal batch_id
            if batch_id is None:
                batch_id = file_snapshot.begin_batch(tool=self.name)
            result = file_snapshot.capture(batch_id, full_path, action=action)
            if not result.get("ok"):
                raise _PatchError(
                    f"文件快照失败，已中止写入 {display}: {result.get('reason')}"
                    "（快照是系统级保护，模型无法跳过；请把该情况写进正文告知用户）"
                )

        try:
            for op in ops:
                path = op["path"]
                full = _resolve_path(path)
                if not full:
                    return ToolResult(success=False, message="工作区未设置")
                if op["op"] == "add":
                    denied = _guard_temp_target(full, path)
                    if denied:
                        return denied
                denied = await _require_access(full, path, self.name)
                if denied:
                    return denied
                denied = _guard_prompt_target(full)
                if denied:
                    return denied
                if op["op"] == "add":
                    if os.path.exists(full):
                        content_new = "\n".join(op["lines"])
                        if not content_new.endswith("\n"):
                            content_new += "\n"
                        try:
                            with open(full, "r", encoding="utf-8") as f:
                                if f.read() == content_new:
                                    created.append(path)
                                    summary.append(f"新增 {path}（已存在且内容一致，幂等跳过）")
                                    continue
                        except Exception:
                            pass
                        return ToolResult(
                            success=False,
                            message=f"Add File 目标已存在且内容不一致: {path}——如要修改已有文件请用 Update File",
                        )
                    _snapshot(full, path, "create")
                    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
                    content = "\n".join(op["lines"])
                    if not content.endswith("\n"):
                        content += "\n"
                    with open(full, "w", encoding="utf-8") as f:
                        f.write(content)
                    record_temp_file(full, tool="apply_patch")
                    created.append(path)
                    summary.append(f"新增 {path}（{len(op['lines'])} 行）")
                elif op["op"] == "update":
                    if not os.path.isfile(full):
                        return ToolResult(
                            success=False,
                            message=f"Update File 目标不存在: {path}——新建文件请用 Add File",
                        )
                    try:
                        orig, newline = _read_text(full)
                    except Exception as e:
                        return ToolResult(success=False, message=f"读取 {path} 失败: {e}")
                    try:
                        new_content = _apply_update(orig, op["hunks"], path)
                    except _PatchError as e:
                        return ToolResult(success=False, message=str(e))
                    if new_content == orig:
                        return ToolResult(
                            success=False,
                            message=f"补丁未产生任何改动：{path} 内容与期望一致（删除行与新增行抵消）",
                        )
                    _snapshot(full, path, "modify")
                    _write_text(full, new_content, newline)
                    diff = _build_diff(orig, new_content, path)
                    diffs[path] = diff
                    summary.append(f"修改 {path}（{len(diff.splitlines())} 行 diff）")
                elif op["op"] == "replace":
                    if not os.path.isfile(full):
                        return ToolResult(
                            success=False,
                            message=f"Replace 目标不存在: {path}——新建文件请用 Add File",
                        )
                    try:
                        orig, newline = _read_text(full)
                    except Exception as e:
                        return ToolResult(success=False, message=f"读取 {path} 失败: {e}")
                    try:
                        new_content = _apply_replace(orig, op["start"], op["end"], op["new"], path)
                    except _PatchError as e:
                        return ToolResult(success=False, message=str(e))
                    if new_content == orig:
                        return ToolResult(
                            success=False,
                            message=f"Replace 未产生任何改动：{path} 锚点区间内容与预期一致（无需替换）",
                        )
                    _snapshot(full, path, "modify")
                    _write_text(full, new_content, newline)
                    diff = _build_diff(orig, new_content, path)
                    diffs[path] = diff
                    summary.append(f"区间替换 {path}（{len(diff.splitlines())} 行 diff）")
                elif op["op"] == "delete":
                    if not os.path.isfile(full):
                        return ToolResult(success=False, message=f"Delete File 目标不存在: {path}")
                    _snapshot(full, path, "delete")
                    try:
                        os.remove(full)
                    except Exception as e:
                        return ToolResult(success=False, message=f"删除 {path} 失败: {e}")
                    summary.append(f"删除 {path}")
        except _PatchError as e:
            return ToolResult(success=False, message=str(e))
        finally:
            if batch_id:
                try:
                    file_snapshot.commit_batch(batch_id)
                except Exception:
                    pass

        notes = [n for op in ops for n in (op.get("notes") or [])]
        data = {"summary": summary, "created": created, "diff": diffs, "notes": notes}
        message = "补丁已应用。\n" + "\n".join(summary)
        if notes:
            message += "\n" + "\n".join(notes)
        if batch_id:
            message += (f"\n快照批次: {batch_id}（原内容已存于 {file_snapshot.root_dir()}；"
                        "回滚用 snapshot 工具 action=restore，本轮正常结束即随中间产物清空）")
            data["snapshot"] = batch_id
        return ToolResult(success=True, message=message, data=data)
