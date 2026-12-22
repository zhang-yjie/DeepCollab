"""tools/reading_tool.py — read_document 工具（迭代 10 v3.15，大文档阅读管线）。

工具形态：普通工具（模型在工具循环中命中大文件时调用；file_read 对 M/L 档
full=true 降级为结构摘要并提示走本管线）。

纯逻辑（分级/分批/策略/goal/委派）在 backend/reading.py——本文件只做工具壳，
规避 reading → tools.base → tools.__init__ → reading 循环导入（与
knowledge_search_tool.py 同模式：工具类放 tools/，逻辑放独立模块）。
"""

import logging
import os

from backend.tools.base import Tool, ToolResult

logger = logging.getLogger(__name__)



_IMAGE_MAGIC_PREFIXES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"\xff\xd8\xff", "JPEG"),
    (b"GIF87a", "GIF"),
    (b"GIF89a", "GIF"),
    (b"BM", "BMP"),
    (b"\x00\x00\x01\x00", "ICO"),
    (b"II*\x00", "TIFF"),
    (b"MM\x00*", "TIFF"),
    (b"%PDF", "PDF"),
)


def _binary_kind(head: bytes) -> str:
    """按 magic bytes 识别图片/二进制类型；非二进制返回空串。"""
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    for magic, name in _IMAGE_MAGIC_PREFIXES:
        if head.startswith(magic):
            return name
    return ""


class ReadDocumentTool(Tool):
    """read_document 工具：大文档阅读管线（详细设计 05 §3.3）。"""

    name = "read_document"
    description = (
        "大文档阅读管线：按文件大小四档机械分级消化大文档。"
        "≤20K 字符直接返回全文；20K~200K 委派子会话按场景策略单轮消化；"
        ">200K 按 token 预算分批委派子会话消化（进度事件 reading_progress 提示分批阅读中）；"
        ">5M 字符拒绝。产物（摘要/要点/卡片）为消化结果而非原文，"
        "并持久化到会话阅读笔记（reading_notes）。"
        "场景默认策略：软件开发=code_map、文学创作=story_bible、文档整理=notes_cards、"
        "头脑风暴=rolling_memo、知识充电=progressive、其他=fallback。"
        "大文件请用本工具而非 file_read(full=true)（后者会被系统降级为结构摘要）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径（相对工作区或绝对路径）"},
            "strategy": {
                "type": "string",
                "enum": ["fallback", "progressive", "code_map", "notes_cards", "story_bible", "rolling_memo"],
                "description": "可选：阅读策略，缺省按会话场景自动绑定",
            },
        },
        "required": ["path"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, path: str, strategy: str = "", **kwargs) -> ToolResult:
        from backend.core.context import config_var, parent_conv_id_var, workspace_var
        from backend.reading import (
            _build_batch_goal,
            _note_text_from_batches,
            _reading_cfg,
            _run_reading_batch,
            _split_batches,
            _truncate,
            classify_size,
        )
        from backend.tools.file_tools import _require_access, _resolve_path

        config = config_var.get() or {}
        workspace = workspace_var.get() or ""
        full = _resolve_path(path)
        if not full:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(full, path, self.name)
        if denied:
            return denied
        if not os.path.isfile(full):
            return ToolResult(success=False, message=f"文件不存在: {path}")
        
        
        
        try:
            with open(full, "rb") as f:
                head = f.read(16)
        except Exception as e:
            return ToolResult(success=False, message=f"读取失败: {e}")
        binary_kind = _binary_kind(head)
        if binary_kind:
            return ToolResult(
                success=False,
                message=(
                    f"检测到 {binary_kind} 图片/二进制文件（magic bytes 识别），"
                    f"阅读管线只处理文本内容，已拒绝整读。"
                    f"图片请走视觉通道：发送图片给评审员识图（delegate inspector purpose=vision）"
                    f"或由支持多模态的主模型直接查看。"
                ),
            )
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception as e:
            return ToolResult(success=False, message=f"读取失败: {e}")
        chars = len(content)
        lines = content.splitlines()

        
        tier = classify_size(chars, config)
        rc = _reading_cfg(config)
        if tier == "S":
            return ToolResult(success=True, data={
                "tier": "S", "content": content,
                "info": f"文件 {chars} 字符 ≤ direct_chars，直接全文返回（现状行为）",
            })
        if tier == "XL":
            return ToolResult(
                success=False,
                message=(
                    f"文件过大（{chars} 字符 > max_strategy_chars={rc['max_strategy_chars']}），"
                    f"阅读管线拒绝整读。建议：手动分段处理，或使用知识库索引（§5.5）检索相关段落。"
                ),
            )

        
        from backend.agents.scene_router import resolve_reading_strategy
        from backend.core.context import fsm_ctx_var, memory_var, ws_var

        conv_id = parent_conv_id_var.get() or ""
        user_message = ""
        try:
            _fctx = fsm_ctx_var.get()
            if _fctx is not None:
                user_message = getattr(_fctx, "user_message", "") or ""
        except Exception:
            user_message = ""
        if not strategy:
            
            scene = ""
            try:
                mem = memory_var.get()
                if mem is not None:
                    exp = mem.get_expertise(conv_id) or []
                    if exp:
                        scene = exp[0]
            except Exception:
                scene = ""
            strategy = resolve_reading_strategy(scene, config, user_message)

        
        if tier == "M":
            product_limit = rc["fallback_summary_chars"]
            goal = _build_batch_goal(path, 1, len(lines), len(lines), strategy, product_limit, config)
            ok, result_text = await _run_reading_batch(goal, workspace)
            if not ok:
                return ToolResult(success=False, message=f"阅读管线执行失败: {_truncate(result_text, 2000)}")
            note = _truncate(result_text, product_limit)
            self._persist(conv_id, path, strategy, note, batches=1, ws=ws_var.get(), tier=tier, chars=chars)
            return ToolResult(success=True, data={
                "tier": "M", "strategy": strategy, "batches": 1, "notes": note,
                "info": f"单轮管线：子会话已按 {strategy} 策略消化 {chars} 字符文件，产物见 notes（已持久化 reading_notes）",
            })

        
        batches = _split_batches(lines, rc["batch_tokens"])
        if not batches:
            return ToolResult(success=False, message="文件为空，无需阅读管线")
        max_batches = rc["max_batches"]
        if len(batches) > max_batches:
            return ToolResult(
                success=False,
                message=(
                    f"文件需 {len(batches)} 批阅读，超过批数护栏 max_batches={max_batches}。"
                    f"建议手动分段或使用知识库索引（§5.5）。"
                ),
            )
        ws = ws_var.get()
        batch_notes: list[str] = []
        for i, (start, end, _est) in enumerate(batches, 1):
            goal = _build_batch_goal(path, start, end, len(lines), strategy, rc["fallback_summary_chars"], config)
            ok, result_text = await _run_reading_batch(goal, workspace)
            if not ok:
                
                logger.warning(
                    "reading: conv=%s %s 批次 %d/%d 失败: %s",
                    conv_id, path, i, len(batches), _truncate(result_text, 300),
                )
                note_partial = _note_text_from_batches(batch_notes)
                if note_partial:
                    self._persist(conv_id, path, strategy, note_partial, batches=len(batch_notes), ws=ws, tier=tier, chars=chars)
                return ToolResult(
                    success=False,
                    message=(
                        f"分批评读在第 {i}/{len(batches)} 批失败：{_truncate(result_text, 500)}。"
                        f"已完成的 {len(batch_notes)} 批产物已保存到 reading_notes，可后续续读。"
                    ),
                )
            batch_notes.append(_truncate(result_text, rc["fallback_summary_chars"]))
            try:
                from backend.orchestration.emit import emit

                await emit(ws, {
                    "type": "reading_progress",
                    "conversation_id": conv_id,
                    "file": path,
                    "batch_index": i,
                    "batch_total": len(batches),
                    "strategy": strategy,
                })
            except Exception:
                pass
        note = _truncate(_note_text_from_batches(batch_notes), rc["fallback_summary_chars"] * 2)
        self._persist(conv_id, path, strategy, note, batches=len(batches), ws=ws, tier=tier, chars=chars)
        return ToolResult(success=True, data={
            "tier": "L", "strategy": strategy, "batches": len(batches), "notes": note,
            "info": f"分批评读完成（{len(batches)} 批）：各批产物已合并见 notes，并持久化 reading_notes（可随压缩回收、列永久保留）",
        })

    def _persist(self, conv_id: str, file: str, strategy: str, note: str,
                 batches: int, ws, tier: str, chars: int):
        """落库：conversations.reading_notes 列（工作记忆）+ messages 表 msg_type='reading' 行（审计/压缩协同）。"""
        if not conv_id:
            return
        try:
            from backend.core.context import memory_var

            memory = memory_var.get()
            if memory is None:
                return
            memory.append_reading_notes(conv_id, file, strategy, note, batches=batches)
            
            
            
            memory.add_message(
                conv_id, "system",
                f"[阅读笔记 {file}（{strategy}，{tier} 档 {chars} 字符，{batches} 批）]\n{note}",
                msg_type="reading", source="reading_pipeline",
            )
        except Exception as e:
            logger.warning("reading: 持久化 reading_notes 失败: %s", e)
