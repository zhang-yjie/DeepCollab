"""backend/main.py — Deep Collab FastAPI 入口 + `/ws/chat` WebSocket 端点（迭代 1）。

与 deep-agent 版差异（迭代 1）：
- 编排层为「模式记录 + 锚点通道」（fsm.step 按 mode 分发，§4.1）；
- 每条用户消息：落库 → start 事件 → step 循环（护栏上限）→ 到用户 gate / 完成 / 中断停；
- 事件协议集中类型化（src/types.ts 与后端事件同源，§15.6-5）。

运行：`python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000`
"""

import asyncio
import base64
import json
import logging
import os
import time
import uuid

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from backend.config import _DEFAULT_ROLES, get_data_dir, get_local_token, get_uploads_dir, load_config
from backend.skill_engine.service import init_skill_service, get_skill_service
from backend.llm.client import CLIENT_USER_AGENT, LLMManager, preload_openai, session_headers, set_session_context
from backend.memory.files import resolve_global_memory_path
from backend.memory.store import MemoryManager
from backend.orchestration.emit import emit
from backend.orchestration.state import PipelineState
from backend.orchestration.store import PipelineStore
from backend.orchestration.fsm import FsmContext, resolve_at_role, resolve_user_addressee, step
from backend.orchestration.role_runner import ToolProtocolError
from backend.orchestration.handlers.analyze import role_has_vision
from backend.orchestration.turn_registry import route_turn_message
from backend.orchestration.side_chat import run_side_chat



_IMAGE_DESC_SYSTEM = (
    "你是多模态图片识别助手。用户会发送一张或多张图片，请详细描述图片内容"
    "（界面布局、文字、控件、配色、关键数据等），供不具多模态能力的模型理解。"
    "只输出对图片的描述文本，不要任何多余内容。"
)


def _resolve_image_recognition_target(config, ctx=None):
    """识图降级目标：临时工（subtask）角色绑定的模型。

    用户拍板（2026-09 第 4 轮）：识图不再固定走内置 mimo——主模型未开多模态时
    图片交临时工角色模型识别；临时工未显式勾选多模态则图片不交给任何模型；
    provider_id/model 跟随会话级角色覆盖（role_overrides，协作面板按会话绑定）。
    返回 (source, model, api_key, base_url, api_format, provider_id)，
    source="subtask"；角色未开多模态 / 未解析到凭证时返回 None，由调用方提示原因。
    """
    from backend.llm.providers import resolve_vision_fallback

    overrides = {}
    if ctx is not None and getattr(ctx, "memory", None) is not None and getattr(ctx, "conv_id", ""):
        try:
            from backend.core.context import load_role_overrides

            overrides = load_role_overrides(ctx.memory, ctx.conv_id) or {}
        except Exception:
            overrides = {}
    hit = resolve_vision_fallback(config, overrides)
    if hit is None:
        return None
    return ("subtask",) + hit

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)





def _setup_file_logging() -> None:
    import logging.handlers

    root = logging.getLogger()
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        return
    log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
    try:
        os.makedirs(log_dir, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, "deep_collab.log"),
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        root.addHandler(fh)
    except Exception as e:
        logging.getLogger(__name__).warning("文件日志配置失败（不影响 console 输出）: %s", e)


_setup_file_logging()

app = FastAPI(title="Deep Collab")






@app.middleware("http")
async def local_token_guard(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.url.path != "/api/health":
        if request.headers.get("X-Local-Token") != get_local_token():
            return JSONResponse(status_code=403, content={"ok": False, "error": "forbidden: missing/invalid X-Local-Token"})
    return await call_next(request)








app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "null"],
    allow_methods=["*"],
    allow_headers=["*"],
)



memory: MemoryManager | None = None
store: PipelineStore | None = None
llm_manager = LLMManager()


_startup_ts: float = time.time()



_trace_flush_task: asyncio.Task | None = None


MAX_STEPS_PER_TURN = 50
MAX_PROTOCOL_AUTO_RETRIES = 2


MAX_AUTO_RESUME_RETRIES = 3




SUPPLEMENT_LOCK_TIMEOUT_S = 5
CHAT_LOCK_TIMEOUT_S = 120


def _ensure_memory_files() -> None:
    """全局记忆文件兜底（0 字节空文件）：文件已存在不改写；失败仅告警不阻断启动。"""
    from backend.memory.files import ensure_memory_file, resolve_global_memory_path

    path = resolve_global_memory_path(load_config())
    if ensure_memory_file(path):
        logger.info("全局记忆文件已就绪: %s", path)


async def _report_orphan_temp_files() -> dict:
    from backend.core import temp_manifest

    try:
        logger.info("Deep Collab startup: %s", temp_manifest.cleanup_startup_report())
    except Exception as e:
        logger.warning("临时文件自动整理失败（不影响启动）: %s", e)

    try:
        report = temp_manifest.orphan_report()
    except Exception as e:
        logger.warning("临时文件遗留清单扫描失败（不影响启动）: %s", e)
        return {}
    if not report:
        logger.info("Deep Collab startup: 无跨进程遗留的过程产物")
        return {}
    total = sum(len(paths) for paths in report.values())
    preview = "；".join(
        f"{conv}: {len(paths)} 个（{paths[0]}{'…' if len(paths) > 1 else ''}）"
        for conv, paths in list(report.items())[:5]
    )
    logger.info(
        "Deep Collab startup: 受保护或未超期的过程产物 %d 个（保留不退）。明细：%s",
        total, preview,
    )
    return report


@app.on_event("startup")
async def _startup() -> None:
    global memory, store
    data_dir = get_data_dir()
    logger.info("Deep Collab startup: data_dir=%s", data_dir)
    try:
        from backend.orchestration.orphan_procs import cleanup_orphans

        _orphans = await cleanup_orphans(data_dir)
        if _orphans.get("killed"):
            logger.warning(
                "Deep Collab startup: 清理上一轮遗留的命令子进程 %d 个：%s",
                len(_orphans["killed"]), _orphans["killed"],
            )
        elif _orphans.get("checked"):
            logger.info(
                "Deep Collab startup: 命令进程登记 %d 条，无需清理（%s）",
                _orphans["checked"], _orphans.get("skipped"),
            )
    except Exception as e:
        logger.warning("Deep Collab startup: 命令孤儿进程清理失败: %s", e)
    try:
        from backend.orchestration import orphan_procs as _orphan_mod

        _mcp_orphans = await _orphan_mod.cleanup_orphans(
            data_dir, name=_orphan_mod.MCP_REG_NAME, loose_match=True)
        if _mcp_orphans.get("killed"):
            logger.warning(
                "Deep Collab startup: 清理上一轮遗留的 MCP 服务子进程 %d 个：%s",
                len(_mcp_orphans["killed"]), _mcp_orphans["killed"],
            )
        elif _mcp_orphans.get("checked"):
            logger.info(
                "Deep Collab startup: MCP 进程登记 %d 条，无需清理（%s）",
                _mcp_orphans["checked"], _mcp_orphans.get("skipped"),
            )
    except Exception as e:
        logger.warning("Deep Collab startup: MCP 孤儿进程清理失败: %s", e)
    memory = MemoryManager(data_dir=data_dir)
    store = PipelineStore(memory.conn, memory.conn_lock)
    from backend.orchestration import draft_registry

    draft_registry.bind_memory(memory)
    
    init_skill_service(conn=memory.conn, conn_lock=memory.conn_lock)
    try:
        import backend.collaboration.turn_handler  # noqa: F401  注册 collaboration 轮次处理器

        logger.info("Deep Collab startup: 协作技能轮次处理器已注册（turn_handler=collaboration）")
    except Exception as e:
        logger.warning("协作技能轮次处理器注册失败（协作技能轮次将回退 Solo）: %s", e)
    
    def _on_conv_deleted(conv_id: str) -> None:
        # 会话删除钩子：清理 per-conv 锁 + 技能实例级联删除
        store.drop_conv_lock(conv_id)
        draft_registry.unbind_turn_client_id(conv_id)
        try:
            get_skill_service().repository.delete_by_conv(conv_id)
        except Exception:
            logger.warning("会话 %s 技能实例删除失败（不影响会话删除）", conv_id)
    memory.on_conversation_deleted = _on_conv_deleted
    try:
        _ensure_memory_files()
    except Exception as e:
        logger.warning("全局记忆文件初始化失败（不影响启动）: %s", e)
    
    try:
        _cfg = load_config()
        llm_manager.configure(
            providers=_cfg.get("providers") or [],
            retry_cfg=_cfg.get("llm_retry") or {},
        )
        
        try:
            from backend.metrics import configure_token_rate

            _rt = (_cfg.get("metrics") or {}).get("token_rate") or {}
            configure_token_rate(_rt.get("window_s"), _rt.get("max_tokens"))
        except Exception:
            pass
    except Exception as e:
        logger.warning("LLMManager.configure 失败（降级链按默认配置运行）: %s", e)

    try:
        from backend.metrics import enable_metrics_persistence

        _restored = enable_metrics_persistence()
        logger.info(
            "Deep Collab startup: metrics 单次峰值持久化已启用（盘上状态恢复=%s）",
            _restored,
        )
    except Exception as e:
        logger.warning("metrics 峰值持久化启用失败（本次运行按内存态）: %s", e)
    
    
    
    try:
        from backend.memory.summarizer import make_llm_summarizer

        memory.summarizer = make_llm_summarizer(llm_manager, load_config())
        logger.info("Deep Collab startup: LLM summarizer 已注入（自动压缩链路就绪）")
    except Exception as e:
        logger.warning("summarizer 注入失败（压缩回退启发式摘要）: %s", e)
    
    
    try:
        from backend.memory.fact_extractor import make_llm_fact_extractor

        memory.fact_extractor = make_llm_fact_extractor(llm_manager, load_config())
        logger.info("Deep Collab startup: LLM fact_extractor 已注入（事实候选提取链路就绪）")
    except Exception as e:
        logger.warning("fact_extractor 注入失败（事实候选提取降级为空）: %s", e)

    try:
        global _trace_flush_task
        from backend.trace import flush_loop

        _trace_flush_task = asyncio.get_running_loop().create_task(flush_loop())
        logger.info("Deep Collab startup: trace flush_loop 已启动（操作流水落库就绪）")
    except Exception as e:
        logger.warning("trace flush_loop 启动失败（操作流水将不落库）: %s", e)

    try:
        def _ensure_trace_index_bg() -> None:
            try:
                from backend.trace import ensure_trace_indexes

                ensure_trace_indexes()
                logger.info("Deep Collab startup: trace 索引已就绪（conv_id / parent_conv_id）")
            except Exception as e:
                logger.warning("trace 索引后台创建失败（会话删除将回退全表扫描）: %s", e)

        asyncio.get_running_loop().run_in_executor(None, _ensure_trace_index_bg)
    except Exception as e:
        logger.warning("trace 索引后台创建任务启动失败: %s", e)

    try:
        await _report_orphan_temp_files()
    except Exception as e:
        logger.warning("临时文件遗留报告失败（不影响启动）: %s", e)

    try:
        if _auto_resume_enabled(load_config()):
            _pending_resumes = _scan_pending_resumes()
            if _pending_resumes:
                _AUTO_RESUME_PENDING.update(_pending_resumes)
                logger.warning(
                    "Deep Collab startup: 发现 %d 个崩溃遗留的未完成会话，"
                    "前端连接后自动续跑：%s",
                    len(_pending_resumes), _pending_resumes[:5],
                )
    except Exception as e:
        logger.warning("崩溃遗留会话扫描失败（不影响启动）: %s", e)

    try:
        _stale = _reset_stale_running_states(set(_AUTO_RESUME_PENDING))
        if _stale:
            logger.warning(
                "Deep Collab startup: 复位 %d 个无进行中轮次的残留编排状态"
                "（turn_done=0 且无 gate/abort → abort_reason=disconnect）：%s",
                len(_stale), _stale[:5],
            )
    except Exception as e:
        logger.warning("残留编排状态复位失败（不影响启动）: %s", e)

    try:
        def _rebuild_index_bg() -> None:
            try:
                from backend.orchestration.project_index import ensure_index

                if ensure_index():
                    logger.info("Deep Collab startup: 源码索引已后台重建（git/mtime 变化触发，不阻塞就绪）")
            except Exception as e:
                logger.warning("源码索引后台重建失败（optimization 会话索引引导将降级为 0 注入）: %s", e)

        asyncio.get_running_loop().run_in_executor(None, _rebuild_index_bg)
    except Exception as e:
        logger.warning("源码索引后台重建任务启动失败: %s", e)

    try:
        asyncio.get_running_loop().create_task(_auto_sync_deepseek_models())
    except Exception as e:  # noqa: BLE001
        logger.warning("deepseek 模型自动同步任务启动失败: %s", e)

    try:
        asyncio.get_running_loop().run_in_executor(None, preload_openai)
    except Exception as e:
        logger.warning("openai SDK 后台预热任务启动失败（首次 LLM 调用按需导入）: %s", e)


async def _auto_sync_deepseek_models() -> None:
    """启动后台同步 deepseek 模型列表（仅配置了真实 api_key 时；失败静默）。

    从 https://api.deepseek.com/models 拉取官方模型，与现有列表合并（保留现有
    富信息条目，追加新模型），有变化才写回配置并刷新 LLMManager。
    """
    try:
        from backend.config import MASKED_KEY_MARK, is_masked_key, load_config, save_config
        from backend.llm.providers import find_provider, merge_model_lists

        cfg = load_config()
        ds = find_provider(cfg.get("providers") or [], "deepseek")
        if not ds:
            return
        key = str(ds.get("api_key") or "").strip()
        if not key or is_masked_key(key) or MASKED_KEY_MARK in key:
            return
        base_url = str(ds.get("base_url") or "https://api.deepseek.com/v1").strip()
        models_url = "https://api.deepseek.com/models" if "api.deepseek.com" in base_url else base_url.rstrip("/") + "/models"

        import httpx

        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                models_url,
                headers={
                    "Authorization": f"Bearer {key}",
                    "User-Agent": CLIENT_USER_AGENT,
                },
            )
        if resp.status_code != 200:
            logger.info("deepseek 模型自动同步跳过（HTTP %s）: %s", resp.status_code, resp.text[:120])
            return
        data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return
        fetched = []
        for it in items:
            mid = str(it.get("id") or "") if isinstance(it, dict) else ""
            if mid:
                fetched.append({"name": mid, "label": "", "capabilities": None})
        old_models = ds.get("models") or []
        merged = merge_model_lists(old_models, fetched)
        if len(merged) == len(old_models):
            return
        ds["models"] = merged
        save_config(cfg)
        llm_manager.configure(providers=cfg.get("providers") or [])
        logger.info("deepseek 模型自动同步完成：%d → %d 个", len(old_models), len(merged))
    except Exception as e:  # noqa: BLE001
        logger.info("deepseek 模型自动同步跳过（%s）", e)


@app.on_event("shutdown")
async def _shutdown() -> None:
    """v3.27：取消 trace flush_loop 并做最后一次落库（防 task 泄漏 + 丢尾部缓冲）。"""
    global _trace_flush_task
    task = _trace_flush_task
    _trace_flush_task = None
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    try:
        from backend.trace import flush_once

        await flush_once()
    except Exception:
        pass
    try:
        from backend.tools import mcp_stdio

        await mcp_stdio.close_all()
    except Exception:
        logger.warning("Deep Collab shutdown: MCP 子进程清理失败", exc_info=True)


def _new_conv_id() -> str:
    return f"conv-{int(time.time() * 1000)}"


async def _handle_manual_fold(websocket: WebSocket, msg: dict) -> None:
    """v3.19（迭代 11 §4.5，详细设计 06）：手动折叠上下文（前端「折叠上下文」按钮）。

    前端发送 {type:'manual_fold', conversation_id} → per-conv 锁（5s 超时）+
    set_request_context（8 项）+ reset_turn_state →
    `memory.reset_fold(conv_id)`（深度重置折叠，模拟开新窗口）→ 回 `manual_fold_result` 事件。

    语义：手动折叠**不受** reset_fold_turns 间隔限制（用户主动操作，信任意图）、
    **不受**压缩防抖限制；但同样更新水位 + 折叠间隔标记（折叠后自动折叠 3 轮内不重复触发）。
    """
    if memory is None or store is None:
        await emit(websocket, {"type": "error", "content": "后端未完成初始化"})
        return
    conv_id = msg.get("conversation_id")
    if not conv_id or not store.exists(conv_id):
        await emit(websocket, {"type": "error", "content": "会话不存在，无法折叠"})
        return
    set_session_context(conv_id)
    lock = store.get_conv_lock(conv_id)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
    except asyncio.TimeoutError:
        await emit(websocket, {
            "type": "manual_fold_result",
            "conversation_id": conv_id,
            "success": False,
            "summary": None,
            "folded": 0,
            "reason": "会话有进行中任务，请稍后再折叠",
        })
        return
    try:
        state = store.load(conv_id)
        if state is None:
            await emit(websocket, {"type": "error", "content": "编排状态不存在"})
            return
        
        proj_info, proj_workspace = _resolve_conv_project(conv_id)
        ctx = FsmContext(
            websocket=websocket,
            memory=memory,
            llm_manager=llm_manager,
            config=_load_conv_config(conv_id),
            conv_id=conv_id,
            workspace=proj_workspace,
            project_info=proj_info,
        )
        from backend.core.context import set_request_context, reset_turn_state
        set_request_context(
            ws=websocket,
            llm_manager=llm_manager,
            memory=memory,
            config=ctx.config,
            parent_conv_id=conv_id,
            project_id=(ctx.project_info or {}).get("project_id"),
            workspace=ctx.workspace or None,
            reasoning_effort=ctx.reasoning_effort or "",
        )
        reset_turn_state()
        try:
            try:
                
                with memory.conn_lock:
                    arch_before = memory.conn.execute(
                        "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND msg_type = 'archived'",
                        (conv_id,),
                    ).fetchone()[0] or 0
                summary = await memory.reset_fold(conv_id)
                fold_error = None
            except Exception as e:
                summary = None
                fold_error = str(e)[:200]
        finally:
            lock.release()
            lock = None  
        folded = 0
        if summary:
            
            try:
                with memory.conn_lock:
                    arch_after = memory.conn.execute(
                        "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND msg_type = 'archived'",
                        (conv_id,),
                    ).fetchone()[0] or 0
                folded = max(0, int(arch_after) - int(arch_before))
            except Exception:
                folded = 0
        await emit(websocket, {
            "type": "manual_fold_result",
            "conversation_id": conv_id,
            "success": bool(summary),
            "summary": summary,
            "folded": folded,
            "reason": None if summary else (fold_error or "无可折叠内容（会话过短或已是最新状态）"),
        })
        if summary:
            try:
                cands = memory.take_last_fact_candidates()
                if cands:
                    await emit(websocket, {
                        "type": "fact_candidates",
                        "conversation_id": conv_id,
                        "items": cands,
                    })
            except Exception:
                pass
    finally:
        if lock is not None:
            lock.release()


async def _handle_experience_reshape(websocket: WebSocket, msg: dict) -> None:
    """经验包整理入口已由技能「经验总结」取代（聊天输入 /exp）。"""
    conv_id = str(msg.get("conversation_id") or "")
    await emit(websocket, {
        "conversation_id": conv_id,
        "type": "experience_reshape_result",
        "success": False,
        "reason": "经验整理已改为技能：在聊天输入 /exp（或 /exp 描述）触发",
    })


async def _handle_set_budget(websocket: WebSocket, conv_id, budget) -> None:
    """M-opt B4：设置会话预算（ws 消息 set_budget；前端成本仪表调用，仪表 UI 迭代 8 完善）。

    双入口之一（另一为 config.json budget.default_cost_budget 会话默认预算）：
    - 走 store.update_field 原子 UPDATE（白名单含 cost_budget，方案 a——不受 chat
      主循环 INSERT OR REPLACE(save) 覆盖）；
    - B1 per-conv 锁保护（短超时）：与 chat 主循环互斥，避免 UPDATE 落在进行中
      turn 的 save 之前被整行覆盖回滚。
    """
    if store is None:
        await emit(websocket, {"type": "error", "content": "后端未完成初始化"})
        return
    if not conv_id or not store.exists(conv_id):
        await emit(websocket, {"type": "error", "content": "会话不存在，无法设置预算"})
        return
    
    if budget is not None:
        try:
            budget = float(budget)
        except (TypeError, ValueError):
            await emit(websocket, {"type": "error", "content": f"预算必须是数字或 null（不限）：{budget!r}"})
            return
        if budget < 0 or budget != budget or budget == float("inf"):
            await emit(websocket, {"type": "error", "content": f"预算非法（须为非负有限数字）：{budget!r}"})
            return
    lock = store.get_conv_lock(conv_id)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
    except asyncio.TimeoutError:
        await emit(websocket, {"type": "error", "content": "会话有进行中任务，请稍后设置预算"})
        return
    try:
        store.update_field(conv_id, "cost_budget", budget)
    finally:
        lock.release()
    await emit(websocket, {"type": "budget_set", "conversation_id": conv_id, "cost_budget": budget})


async def _handle_set_role(websocket: WebSocket, msg: dict) -> None:
    """v3.87（角色面板假死修复）：指定发言角色（固定 solo）。

    本分支不产生任何轮次，只广播角色变更事件，因此不改写 turn_done——
    原实现把 turn_done 抹回 False，详情接口 turn_running 据此算出 True，
    前端 applyConvDetail 认定该会话正在执行 → 永久显示「思考中」（实际没跑）。
    新建状态（会话从无编排状态）时置 turn_done=True，表示当前无进行中轮次。
    """
    from backend.orchestration.state import compute_collaborators

    conv_id = str(msg.get("conversation_id") or "")
    role = str(msg.get("role") or "").strip()
    if role not in ("main", "expert", "worker", "subtask", "inspector"):
        await emit(websocket, {"type": "error", "content": f"未知角色: {role}", "conversation_id": conv_id})
        return
    _conv_exists = (memory is not None and memory.get_conversation(conv_id) is not None) or (store is not None and store.exists(conv_id))
    if not conv_id or not _conv_exists:
        await emit(websocket, {"type": "error", "content": "会话不存在，无法指定角色", "conversation_id": conv_id})
        return
    _lock = store.get_conv_lock(conv_id)
    try:
        await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
    except asyncio.TimeoutError:
        await emit(websocket, {"type": "error", "content": "任务执行中，请稍后再指定角色", "conversation_id": conv_id})
        return
    try:
        state = store.load(conv_id)
        if state is None:
            state = PipelineState(conv_id=conv_id)
            state.turn_done = True
        state.active_role = role
        state.role_locked = True
        state.mode = "solo"
        store.save(state)
    finally:
        _lock.release()
    await emit(websocket, {
        "type": "mode_decided",
        "conversation_id": conv_id,
        "mode": "solo",
        "need_split": False,
        "reason": f"用户指定角色：{role}（固定 solo）",
    })
    await emit(websocket, {
        "type": "collaborators_changed",
        "conversation_id": conv_id,
        "active_role": role,
        "role_locked": True,
        "collaborators": compute_collaborators(role, None),
    })


async def _handle_reset_role(websocket: WebSocket, msg: dict) -> None:
    """v3.87（角色面板假死修复）：重置角色（大哥主持，固定 solo）。

    与 _handle_set_role 同理：不产生轮次 → 不改写 turn_done；新建状态置 True。
    """
    from backend.orchestration.state import compute_collaborators

    conv_id = str(msg.get("conversation_id") or "")
    _conv_exists = (memory is not None and memory.get_conversation(conv_id) is not None) or (store is not None and store.exists(conv_id))
    if not conv_id or not _conv_exists:
        await emit(websocket, {"type": "error", "content": "会话不存在，无法重置角色", "conversation_id": conv_id})
        return
    _lock = store.get_conv_lock(conv_id)
    try:
        await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
    except asyncio.TimeoutError:
        await emit(websocket, {"type": "error", "content": "任务执行中，请稍后再重置角色", "conversation_id": conv_id})
        return
    try:
        state = store.load(conv_id)
        if state is None:
            state = PipelineState(conv_id=conv_id)
            state.turn_done = True
        state.active_role = "main"
        state.role_locked = False
        state.mode = "solo"
        store.save(state)
    finally:
        _lock.release()
    try:
        await emit(websocket, {
            "type": "mode_decided",
            "conversation_id": conv_id,
            "mode": "solo",
            "need_split": False,
            "reason": "用户重置角色——恢复大哥主持（固定 solo）",
        })
    except Exception:
        pass
    await emit(websocket, {
        "type": "collaborators_changed",
        "conversation_id": conv_id,
        "active_role": None,
        "role_locked": False,
        "collaborators": compute_collaborators("main", None),
    })


async def _mask_provider_api_keys(providers: list) -> list:
    """/api/config 下发掩码：api_key 只保留后 4 位（前端可回传，_merge_providers 识别掩码不覆盖）。"""
    from backend.config import MASKED_KEY_MARK, is_masked_key

    out = []
    for p in providers or []:
        item = dict(p)
        key = str(item.get("api_key") or "")
        if key and not is_masked_key(key):
            item["api_key"] = f"{MASKED_KEY_MARK}{key[-4:]}" if len(key) > 4 else f"{MASKED_KEY_MARK}{key}"
        out.append(item)
    return out


def _scene_prompts_view(cfg: dict) -> dict:
    """场景配置合并视图（v3.41）：内置 7 场景（默认提示词 = prompts/expertise md）
    + config.scenes 用户覆盖/自定义，供设置面板「场景」页签展示与编辑。"""
    from backend.agents.scene_router import load_scene_prompts
    return load_scene_prompts(cfg)


def _web_search_view(cfg: dict) -> dict:
    """DeepSeek 网页搜索设置下发：api_key 掩码（前端原样回传不覆盖真实 key）。"""
    from backend.config import MASKED_KEY_MARK, is_masked_key

    ws = cfg.get("web_search")
    if not isinstance(ws, dict):
        ws = {}
    key = str(ws.get("deepseek_api_key") or "")
    if key and not is_masked_key(key):
        key = f"{MASKED_KEY_MARK}{key[-4:]}" if len(key) > 4 else f"{MASKED_KEY_MARK}{key}"
    return {
        "deepseek_enabled": ws.get("deepseek_enabled") is True,
        "deepseek_api_key": key,
    }


def _image_gen_view(cfg: dict) -> dict:
    """生图模型设置下发（v3.100）：api_key 掩码，另附 configured 计算字段（不落盘）。"""
    from backend.config import MASKED_KEY_MARK, is_masked_key

    ig = cfg.get("image_gen")
    ig = dict(ig) if isinstance(ig, dict) else {}
    a = ig.get("async")
    ig["async"] = dict(a) if isinstance(a, dict) else {}
    key = str(ig.get("api_key") or "")
    provider_id = str(ig.get("provider_id") or "").strip()
    base_url = str(ig.get("base_url") or "").strip()
    model = str(ig.get("model") or "").strip()
    ig["configured"] = bool((base_url or provider_id) and model and (key or provider_id))
    if key and not is_masked_key(key):
        ig["api_key"] = f"{MASKED_KEY_MARK}{key[-4:]}" if len(key) > 4 else f"{MASKED_KEY_MARK}{key}"
    return ig


def _video_gen_view(cfg: dict) -> dict:
    from backend.config import MASKED_KEY_MARK, is_masked_key

    vg = cfg.get("video_gen")
    vg = dict(vg) if isinstance(vg, dict) else {}
    a = vg.get("async")
    vg["async"] = dict(a) if isinstance(a, dict) else {}
    protocol = str(vg.get("protocol") or "").strip().lower()
    vg["protocol"] = protocol if protocol in ("zhipu", "ark", "kling") else "zhipu"
    key = str(vg.get("api_key") or "")
    provider_id = str(vg.get("provider_id") or "").strip()
    base_url = str(vg.get("base_url") or "").strip()
    model = str(vg.get("model") or "").strip()
    vg["configured"] = bool((base_url or provider_id) and model and (key or provider_id))
    vg.pop("access_key", None)
    vg.pop("secret_key", None)
    if key and not is_masked_key(key):
        vg["api_key"] = f"{MASKED_KEY_MARK}{key[-4:]}" if len(key) > 4 else f"{MASKED_KEY_MARK}{key}"
    return vg


def _databases_view(cfg: dict) -> dict:
    """数据库连接设置下发：口令掩码，另附驱动类型清单（未实现类型置 implemented=false）。"""
    from backend.config import mask_secret
    from backend.db import list_driver_types

    db = cfg.get("databases")
    db = dict(db) if isinstance(db, dict) else {}
    conns = []
    for conn in db.get("connections") or []:
        if not isinstance(conn, dict):
            continue
        item = dict(conn)
        item["password"] = mask_secret(item.get("password"))
        conns.append(item)
    return {
        "connections": conns,
        "max_rows": db.get("max_rows"),
        "timeout_s": db.get("timeout_s"),
        "types": list_driver_types(),
    }


@app.get("/api/config/defaults")
async def api_config_defaults():
    """设置面板「恢复默认」数据源（v3.72）：返回代码内置默认提示词（认知启发 + 内置场景），
    不合并用户覆盖——供前端「恢复默认」按钮回填表单（仍需点「保存」落盘）。"""
    from backend.config import DEFAULT_CONFIG
    from backend.agents.scene_router import SCENE_NAMES, _read_expertise_md
    scenes = {}
    for key in SCENE_NAMES:
        scenes[key] = {
            "name": SCENE_NAMES[key],
            "system_prompt": _read_expertise_md(key),
        }
    return {
        "cognitive_hints": DEFAULT_CONFIG.get("cognitive_hints") or "",
        "scenes": scenes,
    }


@app.get("/api/config")
async def api_config_get():
    """9-2 设置面板数据源（§15.6-3）：下发掩码 providers + roles 绑定 + 常用设置段。

    api_key 一律掩码（****xxxx），前端编辑后原样回传不会冲掉真实 key（F2）。
    """
    cfg = load_config()
    from backend.core.context import resolve_permission_mode  
    return {
        "providers": await _mask_provider_api_keys(cfg.get("providers") or []),
        "roles": cfg.get("roles") or {},
        "temperature": cfg.get("temperature"),
        "budget": cfg.get("budget") or {},
        "trace_enabled": cfg.get("trace_enabled", False),
        "notify_turn_end": cfg.get("notify_turn_end", True),
        "guards": cfg.get("guards") or {},
        "command_allow_prefixes": cfg.get("command_allow_prefixes") or [],
        "checkpoint": cfg.get("checkpoint") or {},
        "scene_router": cfg.get("scene_router") or {},
        
        "permission_mode": resolve_permission_mode(cfg),
        
        "confirm_mode": cfg.get("confirm_mode", "regular"),
        
        "scenes": _scene_prompts_view(cfg),
        
        "context": cfg.get("context") or {},
        
        "preferences": cfg.get("preferences") or {},
        
        
        "cognitive_hints": cfg.get("cognitive_hints") or "",
        
        "llm": cfg.get("llm") or {},
        
        "knowledge_base_dir": cfg.get("knowledge_base_dir") or "",
        
        
        "memory_global_path": resolve_global_memory_path(cfg),
        "web_search": _web_search_view(cfg),
        "image_gen": _image_gen_view(cfg),
        "video_gen": _video_gen_view(cfg),
        "databases": _databases_view(cfg),
    }


@app.put("/api/config")
async def api_config_put(body: dict):
    """9-2 设置保存（§15.6-3，§14.5 防复发）：_merge_providers 按 id 合并（空 key/掩码不覆盖），

    删除只走显式 deleted_providers 通道；其余字段白名单浅合并后 save_config 原子写。
    保存成功返回合并后的掩码配置（前端据此单向同步回写表单）。
    """
    from backend.config import _merge_providers, save_config
    from backend.core.context import PERMISSION_MODES

    body = body or {}
    cfg = load_config()
    
    if isinstance(body.get("providers"), list):
        cfg["providers"] = _merge_providers(cfg.get("providers") or [], body["providers"])
    
    deleted = body.get("deleted_providers")
    if isinstance(deleted, list) and deleted:
        ids = {str(d) for d in deleted if d}
        cfg["providers"] = [p for p in cfg.get("providers") or [] if p.get("id") not in ids]
    
    for key in ("temperature", "command_allow_prefixes"):
        if key in body:
            cfg[key] = body[key]
    
    
    if "knowledge_base_dir" in body:
        _kb = body["knowledge_base_dir"]
        cfg["knowledge_base_dir"] = str(_kb or "").strip() if isinstance(_kb, str) else cfg.get("knowledge_base_dir", "")
    if isinstance(body.get("web_search"), dict):
        from backend.config import is_masked_key

        _ws_in = body["web_search"]
        _ws = cfg.get("web_search")
        if not isinstance(_ws, dict):
            _ws = {}
        if isinstance(_ws_in.get("deepseek_enabled"), bool):
            _ws["deepseek_enabled"] = _ws_in["deepseek_enabled"]
        _k = _ws_in.get("deepseek_api_key")
        if isinstance(_k, str):
            _k = _k.strip()
            if not _k:
                _ws["deepseek_api_key"] = ""
            elif not is_masked_key(_k):
                _ws["deepseek_api_key"] = _k
        cfg["web_search"] = _ws

    if isinstance(body.get("image_gen"), dict):
        from backend.config import is_masked_key

        _ig_in = body["image_gen"]
        _ig = cfg.get("image_gen")
        if not isinstance(_ig, dict):
            _ig = {}
        for _k in ("source", "provider_id", "base_url", "model", "size"):
            _v = _ig_in.get(_k)
            if isinstance(_v, str):
                _ig[_k] = _v.strip()
        if _ig.get("source") not in ("custom", "role_provider"):
            _ig["source"] = "custom"
        if _ig_in.get("mode") in ("sync", "async"):
            _ig["mode"] = _ig_in["mode"]
        if "quality" in _ig_in and _ig_in.get("quality") in ("", "hd", "standard"):
            _ig["quality"] = _ig_in["quality"]
        if "watermark" in _ig_in and _ig_in.get("watermark") in (None, True, False):
            _ig["watermark"] = _ig_in["watermark"]
        _ik = _ig_in.get("api_key")
        if isinstance(_ik, str):
            _ik = _ik.strip()
            if not _ik:
                _ig["api_key"] = ""
            elif not is_masked_key(_ik):
                _ig["api_key"] = _ik
        _ia_in = _ig_in.get("async")
        if isinstance(_ia_in, dict):
            _ia = _ig.get("async")
            if not isinstance(_ia, dict):
                _ia = {}
            for _k in ("poll_interval_s", "timeout_s"):
                _v = _ia_in.get(_k)
                if isinstance(_v, (int, float)) and not isinstance(_v, bool) and _v >= 0:
                    _ia[_k] = float(_v)
            _ig["async"] = _ia
        cfg["image_gen"] = _ig

    if isinstance(body.get("video_gen"), dict):
        from backend.config import is_masked_key

        _vg_in = body["video_gen"]
        _vg = cfg.get("video_gen")
        if not isinstance(_vg, dict):
            _vg = {}
        for _k in ("provider_id", "base_url", "model", "size"):
            _v = _vg_in.get(_k)
            if isinstance(_v, str):
                _vg[_k] = _v.strip()
        _vp = str(_vg_in.get("protocol") or "").strip().lower()
        if _vp in ("zhipu", "ark", "kling"):
            _vg["protocol"] = _vp
        if _vg_in.get("quality") in ("", "speed", "quality"):
            _vg["quality"] = _vg_in["quality"]
        if isinstance(_vg_in.get("with_audio"), bool):
            _vg["with_audio"] = _vg_in["with_audio"]
        for _k in ("duration", "fps"):
            _v = _vg_in.get(_k)
            if isinstance(_v, int) and not isinstance(_v, bool):
                _vg[_k] = _v
        for _k in ("api_key",):
            _v = _vg_in.get(_k)
            if not isinstance(_v, str):
                continue
            _v = _v.strip()
            if not _v:
                _vg[_k] = ""
            elif not is_masked_key(_v):
                _vg[_k] = _v
        _va_in = _vg_in.get("async")
        if isinstance(_va_in, dict):
            _va = _vg.get("async")
            if not isinstance(_va, dict):
                _va = {}
            for _k in ("poll_interval_s", "timeout_s"):
                _v = _va_in.get(_k)
                if isinstance(_v, (int, float)) and not isinstance(_v, bool) and _v >= 0:
                    _va[_k] = float(_v)
            _vg["async"] = _va
        cfg["video_gen"] = _vg

    if isinstance(body.get("databases"), dict):
        from backend.config import _merge_db_connections

        _db_in = body["databases"]
        _db = cfg.get("databases")
        if not isinstance(_db, dict):
            _db = {}
        _conns_in = _db_in.get("connections")
        if isinstance(_conns_in, list):
            _prepared = []
            for _raw in _conns_in:
                if not isinstance(_raw, dict):
                    continue
                _item = dict(_raw)
                if not str(_item.get("id") or "").strip():
                    _item["id"] = f"db-{uuid.uuid4().hex[:10]}"
                _prepared.append(_item)
            _db["connections"] = _merge_db_connections(_db.get("connections") or [], _prepared)
        _deleted_db = _db_in.get("deleted_connections")
        if isinstance(_deleted_db, list) and _deleted_db:
            _dead = {str(d) for d in _deleted_db if d}
            _db["connections"] = [
                c for c in (_db.get("connections") or []) if str(c.get("id")) not in _dead
            ]
        for _k in ("max_rows", "timeout_s"):
            _v = _db_in.get(_k)
            if isinstance(_v, int) and not isinstance(_v, bool) and _v > 0:
                _db[_k] = _v
        cfg["databases"] = _db

    if "auto_authorize" in body:
        cfg["auto_authorize"] = body["auto_authorize"] is True
    cfg.pop("main_vision_enabled", None)
    if "notify_turn_end" in body:
        cfg["notify_turn_end"] = body["notify_turn_end"] is not False
    
    if "permission_mode" in body and body["permission_mode"] in PERMISSION_MODES:
        cfg["permission_mode"] = body["permission_mode"]
    
    if "scenes" in body and isinstance(body["scenes"], dict):
        cfg["scenes"] = body["scenes"]
    for key in ("budget", "checkpoint", "trace_enabled"):
        if key in body and isinstance(body[key], dict if key != "trace_enabled" else (bool, int)):
            if key == "trace_enabled":
                cfg["trace_enabled"] = bool(body[key])
            else:
                cfg[key] = {**((cfg.get(key) or {}) if isinstance(cfg.get(key), dict) else {}), **body[key]}
    cfg.pop("trace", None)
    if "guards" in body and isinstance(body["guards"], dict):
        _g = cfg.get("guards")
        if not isinstance(_g, dict):
            _g = {}
        cfg["guards"] = {**_g, **body["guards"]}
    
    if isinstance(body.get("llm"), dict):
        _llm = cfg.get("llm")
        if not isinstance(_llm, dict):
            _llm = {}
        for _k in ("max_input_tokens", "max_tokens"):
            _v = body["llm"].get(_k)
            if isinstance(_v, int) and not isinstance(_v, bool) and _v > 0:
                _llm[_k] = _v
        cfg["llm"] = _llm
    
    
    if isinstance(body.get("preferences"), dict):
        old_pref = cfg.get("preferences")
        if not isinstance(old_pref, dict):
            old_pref = {}
        old_pref.pop("language", None)
        notes = body["preferences"].get("notes")
        if isinstance(notes, str):
            old_pref["notes"] = notes
        cfg["preferences"] = old_pref
    
    
    if isinstance(body.get("context"), dict):
        cfg["context"] = body["context"]
    
    
    
    if isinstance(body.get("roles"), dict):
        cur_roles = cfg.get("roles")
        if not isinstance(cur_roles, dict):
            cur_roles = json.loads(json.dumps(_DEFAULT_ROLES))
        else:
            # 深拷贝：config 文件不存在时 load_config() 返回 dict(DEFAULT_CONFIG)（浅拷贝），
            # cur_roles 与模块级 DEFAULT_CONFIG["roles"] 同一对象；直接改 target 会污染
            # DEFAULT_CONFIG 的默认值，导致后续请求/用例读到被上一轮写脏的默认值（如
            # multimodal 被 "true" 字符串测试误读为 True）。此处拷贝后再合并，写不写
            # DEFAULT_CONFIG 无副作用。
            cur_roles = json.loads(json.dumps(cur_roles))
        body_roles = body["roles"]
        for rkey, patch in body_roles.items():
            if not isinstance(patch, dict) or rkey not in cur_roles:
                continue
            target = cur_roles[rkey]
            if not isinstance(target, dict):
                target = {}
            for fkey in ("provider_id", "model", "reasoning_effort", "name", "dot"):
                fv = patch.get(fkey)
                if isinstance(fv, str) and fv.strip():
                    target[fkey] = fv.strip()
            for bkey in ("multimodal", "chinese_think"):
                if isinstance(patch.get(bkey), bool):
                    target[bkey] = patch[bkey]
            cur_roles[rkey] = target
        cfg["roles"] = cur_roles
    
    if "cognitive_hints" in body:
        _ch = body["cognitive_hints"]
        cfg["cognitive_hints"] = _ch if isinstance(_ch, str) else ""
    try:
        save_config(cfg)
    except Exception as e:
        logger.exception("api_config_put: 保存失败")
        return {"error": f"配置保存失败: {e}", "ok": False}
    if "trace_enabled" in body:
        try:
            from backend.trace import reset_trace_cache
            reset_trace_cache()
        except Exception:
            pass
    return {"ok": True, "config": await api_config_get()}


_PERSONA_ROLE_FILES = {
    "main": "host",
    "expert": "expert",
    "worker": "worker",
    "subtask": "subtask",
    "inspector": "inspector",
}


def _persona_path(role: str) -> str:
    from backend.core.prompt_registry import get_personas_dir

    fname = _PERSONA_ROLE_FILES.get(str(role or "").strip())
    if not fname:
        raise ValueError(f"未知角色：{role}")
    return os.path.join(get_personas_dir(), f"{fname}.md")


def _split_front_matter(text: str) -> tuple[str, str]:
    import re

    m = re.match(r"^---\s*\n.*?\n---\s*\n", text or "", re.DOTALL)
    if not m:
        return "", text or ""
    return text[:m.end()], text[m.end():]


def _read_persona(role: str) -> str:
    path = _persona_path(role)
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8") as f:
        _, body = _split_front_matter(f.read())
    return body.strip()


def _write_persona(role: str, content: str) -> None:
    path = _persona_path(role)
    old = ""
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            old = f.read()
    front, _ = _split_front_matter(old)
    if not front:
        fname = _PERSONA_ROLE_FILES[str(role).strip()]
        front = f"---\nname: {fname}\nversion: 1\ndescription: 角色人设\ntags: []\n---\n"
    body = (content or "").strip()
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(front + ("\n" + body + "\n" if body else ""))
    os.replace(tmp, path)


def _personas_view() -> dict:
    return {role: _read_persona(role) for role in _PERSONA_ROLE_FILES}


@app.get("/api/personas")
async def api_personas_get():
    """角色人设正文（不含 front matter），供设置面板高级设置编辑。"""
    return {"personas": _personas_view()}


@app.put("/api/personas")
async def api_personas_put(body: dict):
    """按角色写入人设正文：仅白名单角色，保留原 front matter，写后重载提示词注册表。"""
    items = (body or {}).get("personas")
    if not isinstance(items, dict) or not items:
        return {"ok": False, "error": "请求体需为 {\"personas\": {角色: 正文}}"}
    unknown = [str(k) for k in items if str(k) not in _PERSONA_ROLE_FILES]
    if unknown:
        return {"ok": False, "error": f"未知角色：{'、'.join(unknown)}"}
    bad = [k for k, v in items.items() if not isinstance(v, str)]
    if bad:
        return {"ok": False, "error": f"人设正文需为字符串：{'、'.join(map(str, bad))}"}
    try:
        for role, content in items.items():
            _write_persona(str(role), content)
    except Exception as e:
        logger.exception("api_personas_put: 写入失败")
        return {"ok": False, "error": f"人设保存失败: {e}"}
    try:
        from backend.core.prompt_registry import get_registry

        get_registry().reload()
    except Exception as e:
        logger.exception("api_personas_put: 重载提示词失败")
        return {"ok": False, "error": f"人设已写入但重载失败: {e}"}
    return {"ok": True, "personas": _personas_view()}


def _merge_mcp_env(item: dict, old: dict | None) -> dict:
    from backend.config import is_masked_key

    env = item.get("env")
    old_env = old.get("env") if isinstance(old, dict) else None
    if env is None:
        if isinstance(old_env, dict):
            return {**item, "env": dict(old_env)}
        return item
    if not isinstance(env, dict):
        return item
    merged: dict[str, str] = {}
    for raw_key, raw_value in env.items():
        key = str(raw_key)
        value = "" if raw_value is None else str(raw_value)
        if not value.strip() or is_masked_key(value):
            if isinstance(old_env, dict) and key in old_env:
                merged[key] = str(old_env[key])
            continue
        merged[key] = value
    return {**item, "env": merged}


def _mcp_set_enabled(server_id: str, enabled: bool) -> bool:
    from backend.config import save_config

    cfg = load_config()
    changed = False
    for item in cfg.get("mcp_servers") or []:
        if isinstance(item, dict) and str(item.get("id") or "").strip() == server_id:
            if bool(item.get("enabled")) != enabled:
                item["enabled"] = enabled
                changed = True
    if changed:
        try:
            save_config(cfg)
        except Exception:
            logger.warning("MCP 开关状态落盘失败: %s", server_id, exc_info=True)
            return False
    return changed


@app.post("/api/mcp/discover")
async def api_mcp_discover():
    from backend.tools import mcp_discovery

    try:
        servers = await mcp_discovery.discover_servers()
    except Exception as exc:
        logger.warning("MCP 端点发现失败: %s", exc)
        return {"ok": False, "error": f"发现失败: {exc}"}
    return {"ok": True, "servers": servers}


@app.get("/api/mcp/servers")
async def api_mcp_servers():
    from backend.tools import mcp_stdio

    return {"servers": mcp_stdio.status_list(load_config())}


@app.put("/api/mcp/servers")
async def api_mcp_servers_put(body: dict):
    from backend.config import save_config
    from backend.tools import mcp_stdio

    raw = (body or {}).get("servers")
    if not isinstance(raw, list):
        return {"ok": False, "error": "servers 必须是数组"}
    cfg = load_config()
    old_by_id: dict[str, dict] = {}
    for item in cfg.get("mcp_servers") or []:
        if isinstance(item, dict) and str(item.get("id") or "").strip():
            old_by_id[str(item["id"]).strip()] = item
    servers: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return {"ok": False, "error": "MCP 配置必须是对象"}
        item = _merge_mcp_env(item, old_by_id.get(str(item.get("id") or "").strip()))
        try:
            spec = mcp_stdio.validate_spec(item, resolve=False)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if spec["id"] in seen:
            return {"ok": False, "error": f"MCP 配置 id 重复: {spec['id']}"}
        seen.add(spec["id"])
        servers.append(spec)
    cfg["mcp_servers"] = servers
    try:
        save_config(cfg)
    except Exception as exc:
        logger.exception("api_mcp_servers_put: 保存失败")
        return {"ok": False, "error": f"配置保存失败: {exc}"}
    disconnected: list[str] = []
    kept_ids = {spec["id"] for spec in servers}
    for server_id in old_by_id:
        if server_id in kept_ids:
            continue
        if await mcp_stdio.disconnect_server(server_id):
            disconnected.append(server_id)
    for spec in servers:
        old = old_by_id.get(spec["id"])
        if old is None or mcp_stdio.fingerprint(old) == mcp_stdio.fingerprint(spec):
            continue
        if await mcp_stdio.disconnect_server(spec["id"]):
            disconnected.append(spec["id"])
    return {
        "ok": True,
        "servers": mcp_stdio.status_list(load_config()),
        "disconnected": disconnected,
    }


async def _mcp_connect_one(cfg: dict, server_id: str, confirmed: bool) -> dict:
    from backend.tools import mcp_stdio

    try:
        spec = mcp_stdio.validate_spec(mcp_stdio.find_spec(cfg, server_id))
    except ValueError as exc:
        mcp_stdio.remember_error(server_id, str(exc))
        return {"ok": False, "server": server_id, "status": "invalid", "error": str(exc)}
    if mcp_stdio.needs_confirm(spec) and not confirmed:
        return {
            "ok": False,
            "server": server_id,
            "status": "confirm_required",
            "detail": mcp_stdio.describe_spec(spec),
        }
    if confirmed:
        mcp_stdio.remember_approval(spec)
    try:
        result = await mcp_stdio.connect_by_id(
            cfg, server_id, data_dir=get_data_dir(), confirm=lambda _spec: False)
    except PermissionError as exc:
        mcp_stdio.remember_error(server_id, str(exc))
        return {"ok": False, "server": server_id, "status": "denied", "error": str(exc)}
    except Exception as exc:
        mcp_stdio.remember_error(server_id, str(exc))
        return {"ok": False, "server": server_id, "status": "error", "error": str(exc)}
    return {"ok": True, **result}


@app.post("/api/mcp/servers/connect-all")
async def api_mcp_connect_all(body: dict | None = None):
    cfg = load_config()
    confirmed = bool((body or {}).get("confirmed"))
    results: list[dict] = []
    for item in cfg.get("mcp_servers") or []:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        server_id = str(item.get("id") or "").strip()
        if not server_id:
            continue
        results.append(await _mcp_connect_one(cfg, server_id, confirmed))
    return {"ok": True, "results": results}


@app.post("/api/mcp/servers/{server_id}/connect")
async def api_mcp_connect(server_id: str, body: dict | None = None):
    cfg = load_config()
    result = await _mcp_connect_one(cfg, server_id, bool((body or {}).get("confirmed")))
    if result.get("ok"):
        _mcp_set_enabled(server_id, True)
    return result


@app.post("/api/mcp/servers/{server_id}/disconnect")
async def api_mcp_disconnect(server_id: str):
    from backend.tools import mcp_stdio

    removed = await mcp_stdio.disconnect_server(server_id)
    _mcp_set_enabled(server_id, False)
    return {"ok": True, "server": server_id, "disconnected": removed}


@app.post("/api/database/test")
async def api_database_test(body: dict):
    """数据库连接测试：body 可携带未保存的表单值，口令为掩码时沿用已存口令。"""
    from backend.config import is_masked_key
    from backend.db import DBError, get_driver

    body = body or {}
    cfg = load_config()
    conns = (cfg.get("databases") or {}).get("connections") or []
    cid = str(body.get("id") or "").strip()
    target = None
    if cid:
        for conn in conns:
            if str(conn.get("id")) == cid:
                target = dict(conn)
                break
    if target is None:
        target = {}
    for key in ("name", "type", "host", "user", "database", "charset"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            target[key] = value.strip()
    for key in ("port", "max_rows", "timeout_s"):
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            target[key] = value
    pwd = body.get("password")
    if isinstance(pwd, str) and pwd and not is_masked_key(pwd):
        target["password"] = pwd
    if not str(target.get("type") or "").strip():
        target["type"] = "mysql"
    if not str(target.get("host") or "").strip():
        return {"ok": False, "message": "主机地址不能为空"}
    driver = get_driver(target["type"])
    if driver is None:
        return {"ok": False, "message": f"不支持的数据库类型：{target['type']}"}
    if not driver.implemented:
        return {"ok": False, "message": f"{driver.label} 暂未支持，当前版本仅实现了 MySQL 连接"}
    try:
        info = await asyncio.to_thread(driver.test_connection, target)
    except DBError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:
        logger.warning("数据库连接测试异常: %s", e)
        return {"ok": False, "message": f"连接测试失败: {e}"}
    return {"ok": True, "message": "连接成功", **info}


@app.post("/api/image-gen/test")
async def api_image_gen_test(body: dict):
    """生图配置连接测试：按当前生效配置（可被 body 覆盖未保存的表单值）实发一次生图请求。"""
    from backend.config import MASKED_KEY_MARK, is_masked_key
    from backend.llm.image_gen import (
        ImageGenUnavailable,
        image_gen_async_endpoint,
        image_gen_endpoint,
        resolve_image_gen_config,
    )

    body = body or {}
    cfg = load_config()
    tmp = json.loads(json.dumps(cfg))
    ig = tmp.get("image_gen") if isinstance(tmp.get("image_gen"), dict) else {}
    for _k in ("provider_id", "base_url", "model"):
        _v = body.get(_k)
        if isinstance(_v, str) and _v.strip():
            ig[_k] = _v.strip()
            if _k in ("base_url", "model"):
                ig["source"] = "custom"
    _bk = body.get("api_key")
    if isinstance(_bk, str) and _bk.strip() and not is_masked_key(_bk) and MASKED_KEY_MARK not in _bk:
        ig["api_key"] = _bk.strip()
        ig["source"] = "custom"
    if body.get("mode") in ("sync", "async"):
        ig["mode"] = body["mode"]
    tmp["image_gen"] = ig
    try:
        target = resolve_image_gen_config(tmp, overrides={})
    except ImageGenUnavailable as e:
        return {"ok": False, "error": str(e)}

    payload = {"model": target["model"], "prompt": "连接测试：纯色方块", "size": target["size"]}
    if target["quality"]:
        payload["quality"] = target["quality"]
    if target["watermark"] is not None:
        payload["watermark_enabled"] = target["watermark"]
    headers = {"Authorization": f"Bearer {target['api_key']}"}
    mode = target["mode"]
    url = (
        image_gen_async_endpoint(target["base_url"])
        if mode == "async"
        else image_gen_endpoint(target["base_url"])
    )
    try:
        import httpx

        async with httpx.AsyncClient(timeout=90) as hc:
            resp = await hc.post(url, json=payload, headers=headers)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": (f"请求失败: {e}")[:300]}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": f"返回非 JSON: {resp.text[:300]}"}
    if mode == "async":
        tid = str(data.get("id") or "").strip()
        if not tid:
            return {"ok": False, "error": f"异步接口未返回任务 id: {str(data)[:300]}"}
        return {"ok": True, "mode": mode, "model": target["model"], "url": url, "task_id": tid}
    if not (data.get("data") or []):
        return {"ok": False, "error": f"接口未返回图片数据: {str(data)[:300]}"}
    return {"ok": True, "mode": mode, "model": target["model"], "url": url}


@app.post("/api/video-gen/test")
async def api_video_gen_test(body: dict):
    from backend.config import MASKED_KEY_MARK, is_masked_key
    from backend.llm.video_gen import (
        VideoGenUnavailable,
        parse_video_gen_submit,
        resolve_video_gen_config,
        video_gen_headers,
        video_gen_payload,
        video_gen_submit_endpoint,
    )

    body = body or {}
    cfg = load_config()
    tmp = json.loads(json.dumps(cfg))
    vg = tmp.get("video_gen") if isinstance(tmp.get("video_gen"), dict) else {}
    for _k in ("provider_id", "base_url", "model", "size"):
        _v = body.get(_k)
        if isinstance(_v, str) and _v.strip():
            vg[_k] = _v.strip()
    _bp = str(body.get("protocol") or "").strip().lower()
    if _bp in ("zhipu", "ark", "kling"):
        vg["protocol"] = _bp
    for _k in ("api_key",):
        _v = body.get(_k)
        if isinstance(_v, str) and _v.strip() and not is_masked_key(_v) and MASKED_KEY_MARK not in _v:
            vg[_k] = _v.strip()
    for _k in ("duration", "fps"):
        _v = body.get(_k)
        if isinstance(_v, int) and not isinstance(_v, bool):
            vg[_k] = _v
    if isinstance(body.get("with_audio"), bool):
        vg["with_audio"] = body["with_audio"]
    if body.get("quality") in ("", "speed", "quality"):
        vg["quality"] = body["quality"]
    tmp["video_gen"] = vg
    try:
        target = resolve_video_gen_config(tmp)
    except VideoGenUnavailable as e:
        return {"ok": False, "error": str(e)}

    payload = video_gen_payload(target, "连接测试：白色背景上一个红色圆点缓慢旋转")
    if target["protocol"] == "kling":
        payload["settings"]["duration"] = 5
    else:
        payload["duration"] = 5
    headers = video_gen_headers(target)
    url = video_gen_submit_endpoint(target)
    try:
        import httpx

        async with httpx.AsyncClient(timeout=60) as hc:
            resp = await hc.post(url, json=payload, headers=headers)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": (f"请求失败: {e}")[:300]}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": f"返回非 JSON: {resp.text[:300]}"}
    sub = parse_video_gen_submit(target["protocol"], data)
    if sub.get("error"):
        return {"ok": False, "error": sub["error"]}
    return {"ok": True, "protocol": target["protocol"], "model": target["model"], "url": url, "task_id": sub["task_id"]}


@app.post("/api/providers/test")
async def api_provider_test(body: dict):
    """供应商连接测试（deep-agent 交互对齐：「测试连接」按钮三态反馈）。

    body: {id, base_url?, api_key?, model?}
    - api_key 为空/掩码（****xxxx）→ 用已存真实 key（掩码/空串不覆盖原则一致）；
    - model 缺省 → roles.main.model 兜底；
    - 按 provider 的 api_format（chat_completions / responses / anthropic）发最小请求（max_tokens=1）。
    """
    from backend.config import MASKED_KEY_MARK, is_masked_key

    body = body or {}
    pid = str(body.get("id") or "").strip()
    if not pid:
        return {"ok": False, "error": "缺少供应商 id"}
    cfg = load_config()
    prov = next((p for p in (cfg.get("providers") or []) if p.get("id") == pid), None) or {}
    base_url = str(body.get("base_url") or "").strip() or str(prov.get("base_url") or "").strip()
    if not base_url:
        return {"ok": False, "error": "缺少 API 地址（base_url）"}
    api_key = str(body.get("api_key") or "").strip()
    if not api_key or is_masked_key(api_key) or MASKED_KEY_MARK in api_key:
        api_key = str(prov.get("api_key") or "").strip()
    if not api_key:
        return {"ok": False, "error": "缺少 API Key"}
    model = str(body.get("model") or "").strip()
    if not model:
        
        
        prov_models = prov.get("models") or []
        if prov_models and isinstance(prov_models[0], dict) and prov_models[0].get("name"):
            model = str(prov_models[0]["name"])
    if not model:
        roles = cfg.get("roles") or {}
        main_role = roles.get("main") if isinstance(roles.get("main"), dict) else {}
        model = str(main_role.get("model") or "").strip()
    if not model:
        return {"ok": False, "error": "缺少模型名（可在角色绑定或请求中指定）"}
    api_format = str(body.get("api_format") or prov.get("api_format") or "chat_completions")
    if api_format == "anthropic":
        from backend.llm.anthropic import build_headers, build_payload, messages_url

        payload = build_payload(
            messages=[{"role": "user", "content": "ping"}],
            model=model,
            max_tokens=1,
        )
        url = messages_url(base_url)
        headers = build_headers(api_key, CLIENT_USER_AGENT, session_headers(base_url))
        try:
            import httpx

            async with httpx.AsyncClient(timeout=20) as hc:
                r = await hc.post(url, json=payload, headers=headers)
            if r.status_code >= 400:
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:300]}"}
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:300]}
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=20,
            default_headers={"User-Agent": CLIENT_USER_AGENT, **session_headers(base_url)},
        )
        if api_format == "responses":
            await client.responses.create(
                model=model, max_output_tokens=1,
                input=[{"role": "user", "content": "ping"}],
            )
        else:
            await client.chat.completions.create(
                model=model, max_tokens=1,
                messages=[{"role": "user", "content": "ping"}],
            )
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}


@app.post("/api/providers/sync-models")
async def api_provider_sync_models(body: dict):
    """同步供应商模型列表（deep-agent 交互：OpenCode 套餐「同步模型」按钮）。

    body: {api_key, base_url, models_url, free_only, provider_id}
    调 OpenAI 兼容的 `GET {base_url}/models`（或显式 models_url）拉取模型；
    free_only（免费套餐）时
    只保留名称以 `-free` 结尾或 big-pickle 的模型（deep-agent 同款过滤规则）。
    返回模型带 capabilities（生图/工具调用默认值；多模态能力由角色开关决定）。
    api_key 为掩码或缺失时，按 provider_id 从配置取真实 key（前端表单存掩码）。
    """
    import httpx
    from backend.config import MASKED_KEY_MARK, is_masked_key, load_config
    from backend.llm.providers import default_capabilities, find_provider

    body = body or {}
    api_key = str(body.get("api_key") or "").strip()
    base_url = str(body.get("base_url") or "").strip()
    models_url = str(body.get("models_url") or "").strip()
    provider_id = str(body.get("provider_id") or "").strip()
    free_only = bool(body.get("free_only"))
    if not models_url and not base_url:
        return {"ok": False, "error": "缺少 API 地址"}
    if not api_key or is_masked_key(api_key) or MASKED_KEY_MARK in api_key:
        if provider_id:
            prov = find_provider(load_config().get("providers") or [], provider_id)
            api_key = str((prov or {}).get("api_key") or "").strip()
    if not api_key or is_masked_key(api_key) or MASKED_KEY_MARK in api_key:
        return {"ok": False, "error": "缺少 API Key"}
    url = models_url or (base_url.rstrip("/") + "/models")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": CLIENT_USER_AGENT,
                },
            )
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {"ok": False, "error": "响应缺少 data 列表"}
        models = []
        for it in items:
            mid = str(it.get("id") or "") if isinstance(it, dict) else ""
            if not mid:
                continue
            if free_only and not (mid.endswith("-free") or mid == "big-pickle"):
                continue
            models.append({"name": mid, "label": "", "capabilities": default_capabilities()})
        if not models:
            return {"ok": False, "error": "未获取到任何模型"}
        return {"ok": True, "models": models}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}





PROJECT_MEMORY_MAX_CHARS = 20000


def _resolve_conv_project(conv_id: str) -> tuple[dict | None, str]:
    """按会话所属项目解析 (project_info, workspace)（多项目二期，workspace 语义对齐）。

    - 会话有项目 → 项目信息 + 项目工作目录（工具执行根目录跟随项目）；
    - 无项目 → (None, data_dir)（现状默认，孤儿会话）。
    供 chat_fsm / 补评 / 手动折叠三处 FsmContext 构造统一使用。
    注意：project_info 键名须与消费方对齐——role_runner/subtask_tool 用
    `project_info.get("project_id")`（store.get_project_by_conversation 返回 `id`，
    此处补 `project_id` 别名，防子任务项目继承静默切断）。
    """
    if memory is None:
        return None, get_data_dir()
    try:
        proj = memory.get_project_by_conversation(conv_id)
    except Exception:
        proj = None
    # v3.72：系统优化会话（skill=optimization）工作区固定为 Deep Collab 自身代码目录
    # （repo_root = 仓库根）。系统优化会话的目标是系统自身源码，不再跟随业务项目工作区
    # （否则改自己代码每次访问源码都需逐次弹窗授权）。project_info 仍返回所属项目
    # （若绑定），仅 workspace 替换为 repo_root；子任务/委派继承 ctx.workspace 自动跟随。
    try:
        if memory.get_skill(conv_id) == "optimization":
            from backend.orchestration.project_index import repo_root
            info = None
            if proj:
                info = {
                    "id": proj.get("id"),
                    "project_id": proj.get("id"),
                    "name": proj.get("name") or "",
                    "workspace": proj.get("workspace") or "",
                }
            return info, repo_root()
    except Exception:
        pass
    if proj:
        info = {
            "id": proj.get("id"),
            "project_id": proj.get("id"),   
            "name": proj.get("name") or "",
            "workspace": proj.get("workspace") or "",
        }
        return info, info["workspace"] or get_data_dir()
    return None, get_data_dir()


@app.get("/api/projects")
async def api_projects_list():
    """项目列表（多项目二期：Sidebar 项目下拉数据源）。"""
    if memory is None:
        return {"error": "后端未完成初始化"}
    try:
        projects = memory.list_projects()
    except Exception as e:
        return {"error": f"项目列表读取失败: {e}"}
    
    out = []
    for p in projects:
        try:
            with memory.conn_lock:
                n = memory.conn.execute(
                    "SELECT COUNT(*) FROM conversations WHERE project_id = ?", (p["id"],)
                ).fetchone()[0] or 0
        except Exception:
            n = 0
        try:
            f = memory.count_project_facts(p["id"])
        except Exception:
            f = 0
        out.append({**p, "conversation_count": int(n), "fact_count": int(f)})
    return {"projects": out}


def _valid_scene_key(scene: str) -> bool:
    """场景 key 合法性校验：空串（清除）或属于当前场景配置合并视图的 key。"""
    if not scene:
        return True
    
    if str(scene) in ("system-optimization", "系统优化"):
        return False
    from backend.agents.scene_router import load_scene_prompts

    return scene in load_scene_prompts(load_config())


@app.post("/api/projects")
async def api_projects_create(body: dict):
    """创建项目（{name: 必填, workspace: 可选——默认 data_dir, scene: 可选——项目应用场景}）。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    body = body or {}
    name = str(body.get("name") or "").strip()
    if not name:
        return {"error": "项目名称必填", "ok": False}
    workspace = str(body.get("workspace") or "").strip() or get_data_dir()
    scene = str(body.get("scene") or "").strip()
    if not _valid_scene_key(scene):
        return {"error": f"未知场景: {scene}", "ok": False}
    try:
        proj = memory.create_project(name, workspace, scene=scene)
    except Exception as e:
        return {"error": f"项目创建失败: {e}", "ok": False}
    return {"ok": True, "project": proj}


@app.put("/api/projects/{proj_id}")
async def api_projects_update(proj_id: str, body: dict):
    """更新项目（{name?} 改名 / {workspace?} 改工作目录 / {scene?} 改应用场景，至少一个）。

    scene 可为空串（清除项目场景）——此后新建会话将提示先设置项目场景。
    """
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if memory.get_project(proj_id) is None:
        return {"error": "项目不存在", "ok": False}
    body = body or {}
    name = str(body.get("name") or "").strip()
    workspace = str(body.get("workspace") or "").strip()
    scene = str(body.get("scene") or "").strip() if "scene" in body else None
    if scene is not None and not _valid_scene_key(scene):
        return {"error": f"未知场景: {scene}", "ok": False}
    try:
        if name:
            memory.update_project(proj_id, name)
        if workspace:
            memory.update_project_workspace(proj_id, workspace)
        if scene is not None:
            memory.update_project_scene(proj_id, scene)
    except ValueError as e:
        return {"error": str(e), "ok": False}
    except Exception as e:
        return {"error": f"项目更新失败: {e}", "ok": False}
    return {"ok": True, "project": memory.get_project(proj_id)}


@app.delete("/api/projects/{proj_id}")
async def api_projects_delete(proj_id: str):
    """删除项目（级联清理其全部会话/消息/pipeline_state/记忆目录；孤儿会话不受影响）。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if memory.get_project(proj_id) is None:
        return {"error": "项目不存在", "ok": False}
    try:
        memory.delete_project(proj_id)
    except Exception as e:
        return {"error": f"项目删除失败: {e}", "ok": False}
    return {"ok": True}


def _resolve_project_memory_path(project_id: str | None = None) -> str:
    """项目记忆文件路径解析（多项目二期：project_id → 项目工作目录为 workspace）。

    优先级：config.project_memory_path（显式全局指定）> 项目工作目录
    `<project.workspace>/.deepcollab/memory/project.md` > `<data_dir>/.deepcollab/memory/project.md`。
    """
    from backend.memory.files import resolve_project_memory_path

    cfg = load_config()
    if cfg.get("project_memory_path"):
        return cfg["project_memory_path"]
    workspace = get_data_dir()
    if project_id and memory is not None:
        try:
            proj = memory.get_project(project_id)
            if proj and proj.get("workspace"):
                workspace = proj["workspace"]
        except Exception:
            pass
    return resolve_project_memory_path(cfg, workspace)


@app.get("/api/project-memory")
async def api_project_memory_get(project_id: str | None = None):
    """项目记忆读取（§5.3，多项目二期：project_id 可选，缺省 = 单项目模式 data_dir）。
    返回 {path, exists, content, updated_at}；路径未配置/文件不存在/内容为空 → exists=false。"""
    from backend.memory.files import load_memory_file

    path = _resolve_project_memory_path(project_id)
    if not path:
        return {"path": "", "exists": False, "content": "", "updated_at": None}
    content = load_memory_file(path)
    updated_at = None
    try:
        st = os.stat(path)
        from datetime import datetime, timezone

        updated_at = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
    except OSError:
        pass
    return {"path": path, "exists": bool(content and content.strip()), "content": content, "updated_at": updated_at}


@app.put("/api/project-memory")
async def api_project_memory_put(body: dict):
    """项目记忆写入（§5.3，多项目二期：body 可带 project_id）：白名单仅 {"content": str}；
    ≤20000 字符；空串 = 重置（写空文件，下次 GET exists=false）。"""
    from backend.memory.files import save_memory_file

    body = body or {}
    content = body.get("content")
    if not isinstance(content, str):
        return {"ok": False, "error": "content 必须是字符串"}
    if len(content) > PROJECT_MEMORY_MAX_CHARS:
        return {"ok": False, "error": f"项目记忆超长（≤{PROJECT_MEMORY_MAX_CHARS} 字符）"}
    path = _resolve_project_memory_path(body.get("project_id") or None)
    if not path:
        return {"ok": False, "error": "未配置项目记忆路径"}
    if not save_memory_file(path, content):
        return {"ok": False, "error": "项目记忆写入失败"}
    logger.info("api_project_memory_put: 写入 %s（%d 字符）", path, len(content))
    return {"ok": True, "path": path}


def _load_conv_config(conv_id: str) -> dict:
    """turn 运行配置快照：全局 config + 会话级权限模式覆盖（跟随会话）。"""
    cfg = load_config()
    try:
        conv_pm = (memory.get_permission_mode(conv_id) or "").strip() if memory is not None else ""
    except Exception:
        conv_pm = ""
    from backend.core.context import normalize_permission_mode
    conv_pm = normalize_permission_mode(conv_pm)
    if conv_pm:
        cfg["permission_mode"] = conv_pm
    return cfg


@app.get("/api/conversations")
async def api_conversations_list(project_id: str | None = None):
    """9-2 会话列表（§15.2 L2 Sidebar）：标题/场景/模式/最近成本/更新时间。

    子会话（委派）不列入——只展示顶层会话。
    多项目二期：project_id 可选——指定时只列该项目的会话；缺省列出全部（含孤儿）。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    from backend.core.context import normalize_permission_mode, resolve_permission_mode

    default_pm = resolve_permission_mode(load_config())
    try:
        convs = memory.list_conversations_with_stats(project_id=project_id or None)
    except Exception as e:
        return {"error": f"会话列表读取失败: {e}"}
    out = []
    for c in convs:
        if c.get("parent_id"):
            continue  
        conv_id = c["id"]
        cost_total = c.get("cost_total") or 0.0
        tokens_total = c.get("tokens_total") or 0
        mode = c.get("mode") or ""
        out.append({
            "id": conv_id,
            "title": c.get("title") or "",
            "expertise": c.get("expertise") or [],
            "skill": c.get("skill") or "",  
            "permission_mode": normalize_permission_mode(c.get("permission_mode")) or default_pm,
            "mode": mode,
            "cost_total": cost_total,
            "tokens_total": tokens_total,
            "updated_at": c.get("updated_at") or "",
            "created_at": c.get("created_at") or "",
            "project_id": c.get("project_id") or "",
            "sort_at": c.get("sort_at") or "",
            "starred": bool(c.get("starred")),
        })
    return {"conversations": out}


@app.post("/api/conversations")
async def api_conversations_create(body: dict | None = None):
    """新建空会话（返回 id；不落编排状态，首条消息时创建）。

    会话必须绑定项目（用户拍板：会话不能独立存在）：body 必带 {project_id}，
    校验存在性，不存在返回错误。
    v3.41：body 可带 {scene}——创建时绑定场景 expertise。
    v3.49：scene 缺省时继承项目应用场景（projects.scene）；项目未设置场景则
    场景留空（由前端引导先为项目设置场景）。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    body = body or {}
    project_id = str(body.get("project_id") or "").strip() or None
    if not project_id:
        return {"error": "会话必须绑定项目（project_id 必填）", "ok": False}
    proj = memory.get_project(project_id)
    if proj is None:
        return {"error": "项目不存在", "ok": False}
    conv = memory.create_conversation(project_id=project_id)
    scene = str(body.get("scene") or "").strip()
    if not scene:
        
        scene = str(proj.get("scene") or "").strip()
    if scene:
        try:
            from backend.agents.scene_router import SCENE_META
            
            if scene in SCENE_META:
                _expertise = (SCENE_META[scene].get("expertise") or [])
                _expertise = _expertise[:1] or [scene]
                memory.set_expertise(conv["id"], list(_expertise))
            else:
                
                memory.set_expertise(conv["id"], [scene])
        except Exception as e:
            logger.debug("api_conversations_create: 场景绑定失败（不阻塞创建）: %s", e)
    return {"ok": True, "conversation_id": conv["id"], "project_id": project_id, "scene": scene}


def _main_role_display_name() -> str:
    from backend.core.prompt_registry import ROLE_NAME_DEFAULTS

    try:
        roles = (load_config().get("roles")) or {}
        n = str((roles.get("main") or {}).get("name") or "").strip()
        if n:
            return n
    except Exception:
        pass
    return ROLE_NAME_DEFAULTS.get("main", "main")


def _format_report(report: dict) -> str:
    """v3.32：分析报告 → 分析会话首条消息正文（对话分析和总结 + 问题清单）。"""
    lines = ["【系统优化分析报告】", ""]
    summary = str(report.get("summary") or "").strip()
    if summary:
        lines.append(summary)
        lines.append("")
    issues = report.get("issues") or []
    if issues:
        lines.append("发现问题：")
        sev_map = {"high": "高", "medium": "中", "low": "低"}
        for i, iss in enumerate(issues, 1):
            sev = sev_map.get(str(iss.get("severity") or ""), str(iss.get("severity") or "中"))
            lines.append(f"{i}. [严重度 {sev}] {iss.get('problem')}")
            if iss.get("evidence"):
                lines.append(f"   证据：{str(iss['evidence'])[:200]}")
            if iss.get("suggestion"):
                lines.append(f"   初步方向：{str(iss['suggestion'])[:200]}")
        lines.append("")
    main_name = _main_role_display_name()
    scene = str(report.get("scene") or "").strip()
    if scene:
        lines.append(f"本会话场景已绑定：{scene}。可继续对话，让{main_name}基于以上分析进一步改进。")
    else:
        lines.append(f"可继续对话，让{main_name}基于以上分析进一步改进。")
    return "\n".join(lines)


@app.post("/api/optimize-session")
async def api_optimize_session_create(body: dict | None = None):
    """v3.32 方案演进（用户拍板）：手动「系统优化」——分析当前会话对话 → 生成分析会话。

    点击聊天区「系统优化」按钮触发：
    1) 校验：必须有已打开的会话；会话需有对话内容；
    2) 分析：主模型 LLM 读会话消息 → 生成对话分析和总结（含问题清单，预算熔断）；
    3) 绑定：创建「系统优化分析会话」——场景绑定软件开发（programming，v3.88 用户拍板：
       系统优化会话按软件开发类场景处理，不再绑定系统优化内置场景）、
       skill=optimization 标记、标题「系统优化：<原会话标题>」，分析报告作为首条消息；
    4) 返回新会话 id，前端切换后聊天区先呈现对话分析和总结，可继续对话。

    无会话 / 无内容 / 分析失败 → {"ok": false, "message": 明确原因}。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    body = body or {}
    conv_id = str(body.get("conv_id") or "").strip()
    if not conv_id:
        return {"ok": False, "message": "请先打开一个会话"}
    src_conv = memory.get_conversation(conv_id)
    if not src_conv:
        return {"ok": False, "message": "会话不存在"}
    from backend.evolution.analyze import _build_analysis_input, analyze_conversation

    msgs = memory.get_messages(conv_id) or []
    if not _build_analysis_input(msgs):
        return {"ok": False, "message": "会话还没有对话内容，请先进行对话"}

    report, fail_reason = await analyze_conversation(conv_id, memory, scene="系统优化")
    if not report:
        return {"ok": False, "message": fail_reason or "分析失败，请稍后重试"}

    project_id = str(body.get("project_id") or "").strip() or (src_conv.get("project_id") or "")
    
    if not project_id:
        return {"ok": False, "message": "源会话未绑定项目，无法创建系统优化分析会话"}
    
    new_conv = memory.create_conversation(parent_id=conv_id, project_id=project_id)
    new_id = new_conv["id"]
    
    
    memory.set_expertise(new_id, ["programming"])
    memory.set_skill(new_id, "optimization")
    src_title = (str(src_conv.get("title") or "").strip()) or "历史会话"
    memory.update_title(new_id, f"系统优化：{src_title}")
    report_text = _format_report(report)
    memory.add_message(new_id, "assistant", report_text, msg_type="normal", source="direct", speaker="main")
    return {"ok": True, "conversation_id": new_id, "title": f"系统优化：{src_title}"}


@app.post("/api/optimize/new")
async def api_optimize_new(body: dict | None = None):
    """侧栏「系统优化」一级菜单「+」：新建空白系统优化会话（skill=optimization）。

    与 /api/optimize-session（分析既有会话生成报告）不同——本接口不生成报告，
    直接创建挂在「系统优化」菜单下的新会话，场景绑定「软件开发」（programming，
    v3.88 用户拍板：系统优化会话按软件开发类场景处理，顶栏可见可切换）；
    用户打开后可要求大哥针对 Deep Collab 自身源码做优化（与手动分析同一会话体系）。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    body = body or {}
    project_id = str(body.get("project_id") or "").strip()
    if not project_id:
        return {"ok": False, "message": "请先选择项目"}
    proj = memory.get_project(project_id)
    if not proj:
        return {"ok": False, "message": "项目不存在"}
    conv = memory.create_conversation(project_id=project_id)
    new_id = conv["id"]
    memory.set_skill(new_id, "optimization")
    
    
    memory.set_expertise(new_id, ["programming"])
    memory.update_title(new_id, "系统优化")
    return {"ok": True, "conversation_id": new_id, "project_id": project_id, "scene": "软件开发"}


@app.get("/api/optimize/reports")
async def api_optimize_reports_list():
    """v3.32：系统优化分析会话列表（skill=optimization 标记），按更新时间倒序。

    供侧边栏「系统优化」一级菜单下拉展示；点开即切到该分析会话查看报告全文。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    try:
        convs = memory.list_conversations()
    except Exception as e:
        return {"error": f"分析列表读取失败: {e}"}
    out = []
    for c in convs:
        
        
        if c.get("skill") != "optimization":
            continue
        out.append({
            "id": c["id"],
            "title": c.get("title") or "系统优化分析",
            "expertise": c.get("expertise") or [],
            "updated_at": c.get("updated_at") or "",
            "created_at": c.get("created_at") or "",
            "project_id": c.get("project_id") or "",
            "parent_id": c.get("parent_id") or "",  
            "starred": bool(c.get("starred")),
        })
    return {"reports": out}


@app.get("/api/knowledge/status")
async def api_knowledge_status():
    """v3.68：知识库状态（设置面板「本地知识库」展示）——
    {enabled, dir, total}；dir=文档源目录（config.knowledge_base_dir），
    total=索引库（data_dir/kb/kb.db）已索引文档数。"""
    cfg = load_config()
    kb_dir = str(cfg.get("knowledge_base_dir") or "").strip()
    if not kb_dir:
        return {"enabled": False, "dir": "", "total": 0}
    if not os.path.isdir(kb_dir):
        return {"enabled": False, "dir": kb_dir, "total": 0, "error": "目录不存在"}
    try:
        from backend.knowledge.indexer import KnowledgeIndexer

        kb_cfg = cfg.get("knowledge_base") or {}
        index_dir = os.path.join(get_data_dir(), str(kb_cfg.get("index_dir") or "kb/"))
        idx = KnowledgeIndexer(index_dir)
        total = idx.count_documents()
        idx.close()
    except Exception:
        total = 0
    return {"enabled": True, "dir": kb_dir, "total": total}


@app.post("/api/knowledge/reindex")
async def api_knowledge_reindex(body: dict | None = None):
    """v3.68：扫描本地知识库文件夹重建索引（设置面板「重建索引」按钮）。

    body 可带 {dir}——显式指定文档源目录并同时落盘 config.knowledge_base_dir
    （无需先保存设置）；缺省用 config 已配目录。索引库 = data_dir/kb
    （机械 FTS5 段落倒排，0 LLM token），检索经 search_knowledge_base 工具。
    返回 {ok, scanned, indexed, changed, dir}。
    """
    cfg = load_config()
    body = body or {}
    kb_dir = str(body.get("dir") or cfg.get("knowledge_base_dir") or "").strip()
    if not kb_dir:
        return {"ok": False, "error": "未配置知识库目录，请先选择本地知识库文件夹"}
    if not os.path.isdir(kb_dir):
        return {"ok": False, "error": f"目录不存在: {kb_dir}"}
    cfg["knowledge_base_dir"] = kb_dir
    try:
        from backend.config import save_config

        save_config(cfg)
    except Exception:
        pass  
    try:
        from backend.knowledge.indexer import KnowledgeIndexer

        kb_cfg = cfg.get("knowledge_base") or {}
        index_dir = os.path.join(get_data_dir(), str(kb_cfg.get("index_dir") or "kb/"))
        idx = KnowledgeIndexer(index_dir)
        stats = idx.index_directory(kb_dir)
        idx.close()
    except Exception as e:
        return {"ok": False, "error": f"索引失败: {e}"}
    return {"ok": True, **stats, "dir": kb_dir}


@app.delete("/api/conversations/{conv_id}")
async def api_conversations_delete(conv_id: str):
    """删除会话（MemoryManager.delete_conversation 级联清理 + per-conv 锁清理钩子）。"""
    if memory is None:
        return {"error": "后端未完成初始化"}
    if not conv_id:
        return {"error": "conv_id 必填"}
    try:
        from backend.core import temp_manifest

        _proj_info, _proj_workspace = _resolve_conv_project(conv_id)
        temp_manifest.purge_run_temp(_proj_workspace, temp_manifest.conv_scope(conv_id))
    except Exception as e:
        logger.warning("api: conv=%s 删除前回收临时目录失败: %s", conv_id, e)
    try:
        memory.delete_conversation(conv_id)
    except Exception as e:
        return {"error": f"删除失败: {e}"}
    return {"ok": True}


@app.delete("/api/conversations/{conv_id}/context")
async def api_conversations_clear_context(conv_id: str):
    """清空会话上下文（会话本身保留）：删除全部消息 + 重置压缩水位 + 清理
    pipeline 运行状态与文档缓存；标题/场景/项目关系/记忆目录/trace 保留。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    try:
        memory.clear_conversation_context(conv_id)
        from backend.ws_replay import drop_conv_events
        drop_conv_events(conv_id)
    except Exception as e:
        return {"error": f"清空失败: {e}", "ok": False}
    try:
        from backend.core import temp_manifest

        _proj_info, _proj_workspace = _resolve_conv_project(conv_id)
        temp_manifest.purge_run_temp(_proj_workspace, temp_manifest.conv_scope(conv_id))
    except Exception as e:
        logger.warning("api: conv=%s 清空上下文回收临时目录失败: %s", conv_id, e)
    # v3.97：上下文已删，激活中的技能实例一并结束（置 aborted 终态，含两阶段
    # 确认挂起态）——阶段进度/待决决策随消息失去载体，挂起恢复无意义；实例
    # 结束后路由回 Solo、flow-status 面板失活。无实例/已终态时静默跳过；
    # 结束失败不阻塞清空主流程（仅记日志）。
    skill_aborted = False
    try:
        _rt = get_skill_service().runtime
        _inst = _rt.arbiter.active_instance(conv_id)
        if _inst is not None:
            _r = _rt.abort(_inst.instance_id, event_id=uuid.uuid4().hex,
                           reason="context_cleared_by_user")
            skill_aborted = bool(_r.get("ok"))
            if skill_aborted:
                from backend.core import temp_manifest

                _proj_info, proj_workspace = _resolve_conv_project(conv_id)
                temp_manifest.purge_run_temp_ws(_inst.instance_id, proj_workspace)
    except Exception as e:
        logger.warning("api: conv=%s 清空上下文结束技能实例失败: %s", conv_id, e)
    logger.info("api: conv=%s 清空上下文", conv_id)
    return {"ok": True, "skill_aborted": skill_aborted}


@app.put("/api/conversations/{conv_id}")
async def api_conversations_rename(conv_id: str, body: dict | None = None):
    """v3.68：会话重命名（侧栏会话行铅笔图标 → PUT {title}）。

    校验会话存在 + 标题非空；上限 100 字符截断。手动命名后首条消息的
    自动命名不再覆盖（自动命名只在标题为空/默认值时才生效）。
    """
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    body = body or {}
    title = str(body.get("title") or "").strip()
    if not title:
        return {"error": "标题不能为空", "ok": False}
    title = title[:100]
    try:
        memory.update_title(conv_id, title)
    except Exception as e:
        return {"error": f"重命名失败: {e}", "ok": False}
    logger.info("api: conv=%s 重命名 → %s", conv_id, title)
    return {"ok": True, "conversation_id": conv_id, "title": title}


@app.put("/api/conversations/{conv_id}/reorder")
async def api_conversation_reorder(conv_id: str):
    """v3.98：侧栏「移到顶部」——只写排序键 sort_at，最后活动时间（updated_at）保持不变。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    try:
        ok = memory.set_conversation_sort(conv_id)
    except Exception as e:
        return {"error": f"重排失败: {e}", "ok": False}
    if not ok:
        return {"error": "会话不存在", "ok": False}
    logger.info("api: conv=%s 重排到项目顶部", conv_id)
    return {"ok": True, "conversation_id": conv_id}


@app.put("/api/conversations/{conv_id}/starred")
async def api_conversation_starred(conv_id: str, body: dict | None = None):
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    body = body or {}
    starred = bool(body.get("starred"))
    try:
        ok = memory.set_conversation_starred(conv_id, starred)
    except Exception as e:
        return {"error": f"收藏失败: {e}", "ok": False}
    if not ok:
        return {"error": "会话不存在", "ok": False}
    logger.info("api: conv=%s 收藏=%s", conv_id, starred)
    return {"ok": True, "conversation_id": conv_id, "starred": starred}


@app.delete("/api/projects/{proj_id}/conversations")
async def api_projects_clear_conversations(proj_id: str):
    """v3.68：一键清空项目会话（项目保留）——逐会话走 delete_conversation
    级联清理（消息/pipeline_state/trace/记忆目录）；系统优化分析会话一并删除。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if memory.get_project(proj_id) is None:
        return {"error": "项目不存在", "ok": False}
    try:
        convs = memory.list_conversations(project_id=proj_id)
        deleted = 0
        for c in convs:
            memory.delete_conversation(c["id"])
            deleted += 1
    except Exception as e:
        return {"error": f"清空失败: {e}", "ok": False}
    return {"ok": True, "deleted": deleted}


@app.put("/api/conversations/{conv_id}/expertise")
async def api_conversation_expertise(conv_id: str, body: dict | None = None):
    """场景切换（仅用户手动：前端顶栏 ScenePicker 显式切换）。

    校验场景名（SCENE_META 白名单）→ switch_scene()——仅切换 expertise 绑定，
    不折叠上下文（旧上下文清理由「折叠上下文」按钮与自动压缩各自负责，
    切换本身毫秒级返回）。不再有自动识别/自动切换路径。
    v3.88：「系统优化」为内部场景（系统优化会话专用），用户不可手动切换。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    body = body or {}
    scene = str(body.get("scene") or body.get("expertise") or "").strip()
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在"}
    from backend.agents.scene_router import SCENE_META, _normalize_scene, load_scene_prompts

    scene = _normalize_scene(scene)
    if scene in ("系统优化", "system-optimization"):
        return {"error": "「系统优化」为内部场景（系统优化会话专用），不可手动切换", "ok": False}
    if scene not in SCENE_META:
        
        
        cfg_now = load_config()
        view = load_scene_prompts(cfg_now)
        custom = {k: m for k, m in view.items() if not m.get("builtin")}
        custom_keys = list(custom)
        custom_names = [str(m.get("name") or k) for k, m in custom.items()]
        if scene not in custom_keys and scene not in custom_names:
            return {"error": f"未知场景: {scene}，可选: {list(SCENE_META.keys())}"}
    result = await memory.switch_scene(conv_id, scene)
    if result.get("reason") == "same_scene":
        return {"ok": True, "switched": False, "folded": False, "scene": scene, "skill": result.get("skill", "")}
    if not result.get("switched"):
        return {"error": f"切换失败: {result.get('reason')}"}
    logger.info("api: conv=%s 手动切换场景 → %s", conv_id, scene)
    return {"ok": True, **result}


@app.get("/api/conversations/{conv_id}/messages")
async def api_conversation_messages(conv_id: str, after_id: int = 0, before_id: int = 0, limit: int = 0, around_id: int = 0):
    """P2-2（评审记录 02）：会话消息详情——刷新后前端重建 UI 状态（消息流/模式/gate）。

    返回：{conv_id, messages:[{id,role,content,msg_type,ts,...}], mode, gate, cost_total}
    - after_id>0 时只返回增量（轮询续传，与 get_messages_since 语义一致）；
    - limit>0 / before_id>0 / around_id>0：分页查询（前端消息区按需加载历史）——
      limit 取最近一页、before_id 取更早一页、around_id 取目标消息附近一页（定位跳转）；
      响应带 has_more（是否还有更早消息），供前端决定是否继续向上分页；
      has_more 在所有分支（含 after_id 增量）语义统一为「是否还存在比当前窗口更早的消息」，
      仅被前端向上分页逻辑消费，与增量方向无关；
    - 含 archived/summary 等 msg_type（前端按角色渲染，恢复完整对话视图）。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    if not conv_id:
        return {"error": "conv_id 必填"}
    if not memory.get_conversation(conv_id):
        return {"error": "会话不存在"}
    has_more = False
    try:
        if around_id > 0:
            msgs, has_more = memory.get_messages_page(conv_id, around_id=around_id, limit=limit or 10)
        elif before_id > 0:
            msgs, has_more = memory.get_messages_page(conv_id, before_id=before_id, limit=limit or 10)
        elif limit > 0:
            msgs, has_more = memory.get_messages_page(conv_id, limit=limit)
        elif after_id > 0:
            # 断线补拉/增量：全字段行（此前 get_messages_since 精简行缺 speaker/images 等字段）
            msgs, has_more = memory.get_messages_incremental(conv_id, after_id=after_id, limit=limit or 500)
        else:
            msgs = memory.get_messages(conv_id)
    except Exception as e:
        return {"error": f"读取消息失败: {e}"}
    state = None
    mode, gate, cost_total = "", "", 0
    active_role = ""
    plan_list: list = []
    confirm_kind = ""
    requirement_confirm = ""
    need_split = False
    role_locked = False
    try:
        if store is not None and store.exists(conv_id):
            state = store.load(conv_id)
            mode = state.mode or ""
            gate = state.gate or ""
            cost_total = float(state.cost_total or 0)
            
            
            active_role = state.active_role or ""
            role_locked = bool(getattr(state, "role_locked", False))
            
            
            plan_list = list(getattr(state, "plan_list", None) or [])
            confirm_kind = getattr(state, "confirm_kind", "") or ""
            need_split = bool(getattr(state, "need_split", False))
            if gate == "wait_confirm":
                _rc = getattr(state, "requirement_confirm", None) or {}
                if isinstance(_rc, dict):
                    requirement_confirm = _rc.get("content") or ""
    except Exception as e:
        logger.warning("conv detail: conv=%s 读取编排状态失败（plan_list/mode 按空返回）: %s", conv_id, e)
    return {
        "conv_id": conv_id,
        "messages": msgs,
        "has_more": bool(has_more),
        "mode": mode,
        "gate": gate,
        "cost_total": cost_total,
        "active_role": active_role,
        "role_locked": role_locked,
        "plan_list": plan_list,
        "confirm_kind": confirm_kind,
        "requirement_confirm": requirement_confirm,
        "need_split": need_split,
        
        
        "turn_done": bool(getattr(state, "turn_done", False)) if state is not None else False,
        "abort_reason": (getattr(state, "abort_reason", None) or "") if state is not None else "",
        "turn_running": bool(
            state is not None
            and not getattr(state, "turn_done", False)
            and not (getattr(state, "gate", None) or "")
            and not (getattr(state, "abort_reason", None) or "")
        ),
    }


@app.get("/api/conversations/{conv_id}/messages/index")
async def api_conversation_message_index(conv_id: str, limit: int = 200):
    """用户消息锚点索引（迷你地图定位入口，消息区分页加载配套）。

    返回最近 limit 条 user 消息的 {id, snippet}（snippet 取正文前 60 字符，换行转空格）。
    前端迷你地图据此展示全部轮次锚点（含未加载进窗口的更早轮次）；
    点击未加载锚点时经 /messages?around_id= 取目标附近一页后定位。
    """
    if memory is None:
        return {"error": "后端未完成初始化"}
    if not conv_id:
        return {"error": "conv_id 必填"}
    if not memory.get_conversation(conv_id):
        return {"error": "会话不存在"}
    try:
        turns = memory.get_user_message_index(conv_id, limit=limit)
    except Exception as e:
        return {"error": f"读取消息索引失败: {e}"}
    return {"conv_id": conv_id, "turns": turns}






ROLE_OVERRIDE_KEYS = ("main", "expert", "worker", "subtask", "inspector")
ROLE_OVERRIDE_FIELDS = ("provider_id", "model", "reasoning_effort")


def _normalize_role_overrides(raw: dict, providers: list | None = None) -> dict:
    """白名单归一：只保留已知角色 key 的已知字段；空串/None 删除；非法档位删除。

    档位合法性：内置四档（none/low/high/max）或命中任一模型自定义推理档位入参
    （providers[].models[].reasoning.options，见设置面板「添加模型」弹框）均可保存。
    """
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    
    custom_efforts: set[str] = set()
    for p in (providers or []):
        if not isinstance(p, dict):
            continue
        for m in (p.get("models") or []):
            if not isinstance(m, dict):
                continue
            rc = m.get("reasoning")
            if not isinstance(rc, dict):
                continue
            opts = rc.get("options")
            if isinstance(opts, str):
                opts = [o.strip() for o in opts.split(",") if o.strip()]
            for o in (opts or []):
                custom_efforts.add(str(o).strip())
    for rkey, patch in raw.items():
        if rkey not in ROLE_OVERRIDE_KEYS or not isinstance(patch, dict):
            continue
        clean: dict = {}
        for fkey in ROLE_OVERRIDE_FIELDS:
            fv = patch.get(fkey)
            if fkey == "reasoning_effort":
                if isinstance(fv, str) and fv.strip() and (fv.strip() in ("none", "low", "high", "max") or fv.strip() in custom_efforts):
                    clean[fkey] = fv.strip()
            elif isinstance(fv, str) and fv.strip():
                clean[fkey] = fv.strip()
        if clean:
            out[rkey] = clean
    return out


@app.get("/api/conversations/{conv_id}/role-overrides")
async def api_conversation_role_overrides_get(conv_id: str):
    """读取会话级角色偏好（无覆盖返回空 dict）。"""
    if memory is None:
        return {"error": "后端未完成初始化"}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在"}
    try:
        overrides = memory.get_role_overrides(conv_id)
    except Exception as e:
        return {"error": f"读取失败: {e}"}
    return {"ok": True, "overrides": overrides}


@app.put("/api/conversations/{conv_id}/role-overrides")
async def api_conversation_role_overrides_put(conv_id: str, body: dict | None = None):
    """整体覆盖保存会话级角色偏好（body = {role: {provider_id?, model?, reasoning_effort?}}）。
    空 dict = 清除全部覆盖；空角色条目/非法字段会被剔除后整体保存。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    body = body or {}
    raw = body.get("overrides") if isinstance(body.get("overrides"), dict) else body
    try:
        cfg = load_config()
        clean = _normalize_role_overrides(raw, providers=cfg.get("providers"))
        memory.set_role_overrides(conv_id, clean)
    except Exception as e:
        return {"error": f"保存失败: {e}", "ok": False}
    logger.info("api: conv=%s 保存会话角色偏好 %s", conv_id, list(clean.keys()))
    return {"ok": True, "overrides": clean}


@app.put("/api/conversations/{conv_id}/permission-mode")
async def api_conversation_permission_mode(conv_id: str, body: dict | None = None):
    """保存会话级权限模式（body = {mode}），空串清除覆盖回落全局默认。"""
    from backend.core.context import PERMISSION_MODES
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    if not conv_id or memory.get_conversation(conv_id) is None:
        return {"error": "会话不存在", "ok": False}
    body = body or {}
    mode = str(body.get("mode") or "").strip().lower()
    if mode and mode not in PERMISSION_MODES:
        return {"error": "非法权限模式", "ok": False}
    try:
        memory.set_permission_mode(conv_id, mode)
    except Exception as e:
        return {"error": f"保存失败: {e}", "ok": False}
    logger.info("api: conv=%s 保存会话权限模式 %s", conv_id, mode or "(清除)")
    return {"ok": True, "permission_mode": mode}


@app.get("/api/context-usage")
async def api_context_usage(conv_id: str):
    """会话上下文占用（右侧面板「上下文」小节数据源）：

    used = 当前会话未压缩消息的 token 估算（与压缩口径一致，estimate_context_used）；
    window = 活跃模型（roles.main）的上下文窗口（供应商 models[].context_window 声明
    优先 → 内置静态表 → 默认 128K）。ratio = used / window（前端展示百分比条）。
    """
    from backend.orchestration.context_usage import estimate_context_used, context_window_for_model

    cfg = load_config()
    roles = cfg.get("roles") or {}
    main_role = roles.get("main") if isinstance(roles.get("main"), dict) else {}
    model = str(main_role.get("model") or "")
    window = context_window_for_model(model, cfg)
    used = estimate_context_used(conv_id, memory) if memory is not None else 0
    return {"used": used, "window": window, "model": model}


@app.get("/api/balance")
async def api_balance():
    """主账号余额（会话指标：已下线——不再外呼供应商接口，恒返回空值）。"""
    return {"balance": None, "currency": ""}


@app.get("/api/metrics")
async def api_metrics(format: str = "prometheus"):
    """差距 4（评审记录 02 §四-4）：进程级指标导出。

    - format=prometheus（默认）：Prometheus 文本格式（外部抓取/Grafana）；
    - format=json：结构化快照（前端仪表直接消费）。
    指标：事件计数/模式分布/护栏命中/LLM 调用与 token/成本估算/预算告警/断线。
    """
    from backend.metrics import render_metrics, snapshot

    if format == "json":
        return snapshot()
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(render_metrics(), media_type="text/plain; version=0.0.4")


@app.post("/api/metrics/max/rollback")
async def api_metrics_max_rollback():
    from backend.metrics import rollback_llm_max

    return {"ok": True, **rollback_llm_max()}


@app.get("/api/trace")
async def api_trace(conv_id: str = "", tail: int = 0):
    """C12（第二批测试计划 #16）：会话/任务级操作流水——trace 事件按会话展示。

    与 /api/stats 一致性抽查数据源：query_trace 返回 {events, summary}，
    归档行（messages archived 含 reasoning_content 思维链）可追溯。
    """
    if not conv_id:
        return {"error": "conv_id 必填"}
    try:
        import asyncio as _asyncio

        from backend.trace import query_trace

        result = await _asyncio.to_thread(query_trace, conv_id, tail or None)
        return result
    except Exception as e:
        return {"error": f"trace 查询失败: {e}"}


@app.get("/api/replay")
async def api_replay(conv_id: str = "", tail: int = 0, detail: int = 0):
    """8-13 回放调试视图（§12#49）+ 2026-08-09「LLM 交互」数据源：
    llm_request/llm_response 按 request_id 配对成组（一次 LLM 调用 = 一组），
    含输入 messages（truncate_messages 摘要）+ 输出 content/reasoning/tool_calls/usage。

    detail=0（默认，前端列表用）：裁剪 messages/reasoning/tool_calls 只留元信息
    （轻量拉取，大会话不卡）；detail=1：完整内容（展开某次调用时取全量）。
    """
    if not conv_id:
        return {"error": "conv_id 必填"}
    try:
        import asyncio as _asyncio

        from backend.trace import replay_conversation

        result = await _asyncio.to_thread(replay_conversation, conv_id, tail or None)
    except Exception as e:
        return {"error": f"回放查询失败: {e}"}
    if int(detail) < 1:
        for t in result.get("turns") or []:
            t.pop("messages", None)
            t.pop("reasoning", None)
            t.pop("tool_calls", None)
    return result


@app.get("/api/ws/replay")
async def api_ws_replay(after: int = 0, epoch: int = 0):
    """v3.57：WS 断线补拉——返回全局事件缓冲中 seq > after 的事件（按 seq 升序）。

    前端断线重连后携带最后收到的 _seq 与 _epoch（进程纪元）调用本接口，把断线
    期间错过的事件重放回 onEvent 分发（工具 running/消息 streaming 不再永久卡死）。
    epoch 不匹配（后端重启）或缓冲淘汰 → truncated=True，前端降级全量刷新。
    """
    from backend.ws_replay import replay

    return replay(after, epoch or None)


@app.get("/api/alerts")
async def api_alerts():
    """C2 验收闭环（验收文档 §15 M3 / 附录 C2）：告警红点通道——异常计数聚合 + 最近告警事件。

    前端 TitleBar 轮询本接口显示告警徽标（不只后台日志/计数），点击进入对账面板。
    """
    from backend.metrics import snapshot as metrics_snapshot

    m = metrics_snapshot()
    counts = {
        "budget_warns": int(m.get("budget_warns", 0) or 0),
        "budget_exceeds": int(m.get("budget_exceeds", 0) or 0),
        "llm_errors": int(m.get("llm_errors", 0) or 0),
        "disconnects": int(m.get("disconnects", 0) or 0),
        
        "rate_spikes": int(m.get("rate_spikes", 0) or 0),
    }
    recent = []
    try:
        from backend.trace import recent_alert_events
        recent = recent_alert_events(limit=10)
    except Exception:
        pass
    return {"total": sum(counts.values()), "counts": counts, "recent": recent}


@app.post("/api/shutdown-flush")
async def api_shutdown_flush():
    """关闭窗口前把活跃轮次的草稿增量完整落库（Electron before-quit 调用）。"""
    from backend.orchestration import draft_registry

    try:
        flushed = draft_registry.flush_all()
    except Exception as e:
        return {"ok": False, "flushed": 0, "error": str(e)}
    return {"ok": True, "flushed": flushed}


@app.get("/api/stats")
async def api_stats(conv_id: str = ""):
    """8-3 对账数据（§14.2 + §4.6⑥）：评审轮次/verdict/锚点统计/checkpoint 统计/成本。

    供对账面板（迭代 8 数据 + 迭代 9 渲染）审计「协作模式未评审即交付」等跳过行为。
    """
    if not conv_id:
        return {"error": "conv_id 必填"}
    
    
    
    
    conv_exists = memory is not None and memory.get_conversation(conv_id) is not None
    if not conv_exists:
        return JSONResponse(status_code=404, content={"error": "会话不存在"})
    state = store.load(conv_id) if store is not None else None
    if state is None:
        
        state = PipelineState(conv_id=conv_id)
    
    ckpt = {}
    try:
        from backend.orchestration.checkpoint import CheckpointManager

        meta = CheckpointManager(get_data_dir(), conv_id, load_config()).read_meta()
        if meta:
            ckpt = {
                "status": meta.get("status"),
                "turn": meta.get("turn"),
                "recovered": meta.get("recovered", False),
                "recovery_reason": meta.get("recovery_reason"),
                "written_at": meta.get("written_at"),
            }
    except Exception:
        pass
    return {
        "conv_id": conv_id,
        "mode": state.mode,
        "gate": state.gate,
        "review": {
            "plan_review_verdicts": state.plan_review_verdicts,
            "deliver_review_verdicts": state.deliver_review_verdicts,
            "review_counter": state.review_counter,
            
        },
        "anchor_stats": state.anchor_stats,
        "checkpoint": ckpt,
        "cost_total": state.cost_total,
        "cost_budget": state.cost_budget,
        "tokens_total": sum(state.tokens_by_role.values()),
        
        "cache_hit_total": getattr(state, "cache_hit_total", 0) or 0,
        "cache_miss_total": getattr(state, "cache_miss_total", 0) or 0,
        "deliverables": state.deliverables,
        "test_results": state.test_results,
    }


@app.get("/api/budget")
async def api_budget_get(conv_id: str = ""):
    """8-3 REST 预算查询（§15.3，与 ws set_budget 同源，只读）。"""
    if not conv_id:
        return {"error": "conv_id 必填"}
    if store is None or not store.exists(conv_id):
        return {"error": "会话不存在"}
    state = store.load(conv_id)
    return {"conv_id": conv_id, "cost_budget": state.cost_budget, "cost_total": state.cost_total}




_SEMANTIC_TOOL_NAMES = (
    "read_large_file", "vision_analyze",
    "plan_review", "debug_test", "explore",
)


@app.get("/api/semantic-stats")
async def api_semantic_stats(conv_id: str = ""):
    """语义任务工具统计（明细面板「任务工具统计」模块）。

    聚合 conversation_trace：
    - tool_event（name ∈ 8 语义工具）：calls（running 数）/ success（done）/ failed（error）/
      avg_duration_ms（同 tool_call_id 的 running→done/error 时间差均值）
    - semantic_contract：契约命中 ok 计数（回传质量代理指标）
    - pipeline_state.cost_by_role / tokens_by_role：经济性（子会话 usage 已回填）
    - messages user 数：turn 数（交互性 = 工具调用/任务）
    """
    if not conv_id:
        return {"error": "conv_id 必填"}
    if memory is None:
        return {"error": "后端未初始化"}
    try:
        _rows = memory.conn.execute(
            "SELECT kind, payload_json, ts FROM conversation_trace WHERE conv_id = ?",
            (conv_id,),
        ).fetchall()
    except Exception as e:
        return {"error": f"统计查询失败: {str(e)[:120]}"}

    tools: dict[str, dict] = {n: {
        "name": n, "calls": 0, "success": 0, "failed": 0,
        "durations": [], "contract_ok": 0, "contract_total": 0,
    } for n in _SEMANTIC_TOOL_NAMES}
    running_ts: dict[str, float] = {}
    tool_events_total = 0

    for kind, payload_json, ts in _rows:
        try:
            p = json.loads(payload_json or "{}")
        except Exception:
            continue
        if kind == "tool_event":
            name = p.get("name")
            if name not in tools:
                continue
            tc_id = p.get("tool_call_id") or ""
            status = p.get("status")
            if status == "running":
                tools[name]["calls"] += 1
                tool_events_total += 1
                if tc_id:
                    running_ts[tc_id] = float(ts or 0)
            elif status == "done":
                tools[name]["success"] += 1
                if tc_id and tc_id in running_ts and running_ts[tc_id]:
                    tools[name]["durations"].append(float(ts or 0) - running_ts[tc_id])
                    running_ts.pop(tc_id, None)
            elif status == "error":
                tools[name]["failed"] += 1
                if tc_id and tc_id in running_ts and running_ts[tc_id]:
                    tools[name]["durations"].append(float(ts or 0) - running_ts[tc_id])
                    running_ts.pop(tc_id, None)
        elif kind == "semantic_contract":
            tname = p.get("tool")
            if tname in tools:
                tools[tname]["contract_total"] += 1
                if p.get("ok"):
                    tools[tname]["contract_ok"] += 1

    tool_stats = []
    for n in _SEMANTIC_TOOL_NAMES:
        t = tools[n]
        ds = t.pop("durations")
        tool_stats.append({
            "name": t["name"],
            "calls": t["calls"],
            "success": t["success"],
            "failed": t["failed"],
            "avg_duration_ms": int(sum(ds) / len(ds)) if ds else None,
            "contract_ok": t["contract_ok"],
            "contract_total": t["contract_total"],
        })

    
    cost_by_role = {}
    tokens_by_role = {}
    try:
        if store is not None and store.exists(conv_id):
            _st = store.load(conv_id)
            cost_by_role = dict(_st.cost_by_role or {})
            tokens_by_role = dict(_st.tokens_by_role or {})
    except Exception:
        pass
    tokens_total = int(sum(tokens_by_role.values()) or 0)
    main_tokens = int(tokens_by_role.get("main", 0) or 0)
    cost_total = float(sum(cost_by_role.values()) or 0)

    
    turns = 0
    try:
        _r = memory.conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user'",
            (conv_id,),
        ).fetchone()
        turns = int(_r[0] or 0)
    except Exception:
        pass

    return {
        "conv_id": conv_id,
        "tools": tool_stats,
        "economy": {
            "cost_by_role": cost_by_role,
            "tokens_by_role": tokens_by_role,
            "cost_total": round(cost_total, 4),
            "tokens_total": tokens_total,
            "main_token_ratio": round(main_tokens / tokens_total, 4) if tokens_total else None,
        },
        "interaction": {
            "turns": turns,
            "tool_calls_total": tool_events_total,
            "calls_per_turn": round(tool_events_total / turns, 2) if turns else None,
        },
    }


@app.put("/api/budget")
async def api_budget_put(body: dict):
    """8-3 REST 预算写入（§15.3，等价 ws set_budget 的 REST 备选通道）。

    复用 _handle_set_budget 的校验 + per-conv 锁 + update_field 原子 UPDATE。
    """
    conv_id = (body or {}).get("conv_id") or ""
    budget = (body or {}).get("budget")
    if not conv_id:
        return {"error": "conv_id 必填"}
    if store is None or not store.exists(conv_id):
        return {"error": "会话不存在"}
    
    if budget is not None:
        try:
            budget = float(budget)
        except (TypeError, ValueError):
            return {"error": f"预算必须是数字或 null（不限）：{budget!r}"}
        if budget < 0 or budget != budget or budget == float("inf"):
            return {"error": "预算非法（须为非负有限数字）"}
    lock = store.get_conv_lock(conv_id)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
    except asyncio.TimeoutError:
        return {"error": "会话有进行中任务，请稍后设置预算"}
    try:
        store.update_field(conv_id, "cost_budget", budget)
    finally:
        lock.release()
    return {"conv_id": conv_id, "cost_budget": budget, "ok": True}











@app.get("/api/uploads/{conv_id}/{filename}")
async def api_uploads_get(conv_id: str, filename: str):
    """GET 会话内已落盘的上传文件（仅允许 0-9a-f- 的 conv_id；filename 经 basename 净化）。"""
    if not conv_id or any(ch not in "0123456789abcdef-" for ch in conv_id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    safe_name = os.path.basename(filename)
    path = os.path.join(UPLOAD_ROOT, conv_id, safe_name)
    if not os.path.isfile(path):
        return JSONResponse({"detail": "not found"}, status_code=404)
    return FileResponse(path)


@app.get("/api/health")
async def api_health():
    """健康检查端点：Electron 重启后端后轮询此接口确认就绪。

    返回 200 = 后端运行正常（uvicorn 已接受请求、所有 import 无报错）。
    此端点不校验 X-Local-Token（Electron waitForHealth 使用 node:http
    注入 token，但健康检查应尽可能简单，避免依赖链故障误判。
    """
    
    return {
        "status": "ok",
        "version": "3.41",
        "uptime_seconds": int(time.time() - _startup_ts),
    }


def _build_project() -> tuple[bool, str]:
    """一键重启打包：vite build 重新生成 dist（替换旧产物）。返回 (成功, 日志尾部)。"""
    import subprocess

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        r = subprocess.run(
            "npm run build",
            cwd=root,
            shell=True,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except Exception as e:
        return False, str(e)
    if r.returncode != 0:
        return False, (r.stdout or r.stderr or "")[-800:]
    return True, (r.stdout or "")[-400:]


@app.post("/api/evolve/apply")
async def api_evolve_apply(body: dict | None = None):
    """后端源码自我进化：接收代码修改计划 → 执行完整管线。

    Request:
    {
        "conv_id": "opt_20260811_001",
        "plan": {
            "summary": "修复 role_runner 超时后 token 预算未正确回收",
            "label": "修复超时预算泄漏",
            "changes": [
                {"file": "backend/orchestration/role_runner.py", "diff": "...", "reason": "..."},
                ...
            ]
        }
    }

    Response:
    {
        "status": "ready" | "whitelist_blocked" | "test_failed" | "error",
        "backup_version": N or None,
        "golden_tests": {"passed": N, "failed": N, "total": N},
        "generated_tests": {"passed": N, "failed": N, "total": N, "validation": "valid"/"invalid"},
        "message": "..."
    }

    管线步骤（§2）：
    ① git diff 预校验（白名单 + 路径存在性 + diff 格式）
    ② git stash 当前工作区
    ③ 生成增量测试（LLM 调用，在应用 diff 前完成）
    ④ 逐文件应用 diff
    ⑤ 跑核心金标集 tests/evolve_core/
    ⑥ 验证增量测试
    ⑦ 通知前端 evolve_ready_restart（等待用户确认重启）
    """
    if memory is None or store is None:
        return {"status": "error", "message": "后端未完成初始化"}

    body = body or {}
    conv_id = str(body.get("conv_id") or "").strip()
    plan = body.get("plan")

    if not conv_id:
        return {"status": "error", "message": "缺少 conv_id"}
    if not plan or not isinstance(plan, dict):
        return {"status": "error", "message": "缺少 plan 字段或格式错误"}

    from backend.evolution.code_evolve import run_evolve_pipeline

    config = load_config()
    result = await run_evolve_pipeline(
        plan=plan,
        conv_id=conv_id,
        websocket=None,  
        store=store,
        memory=memory,
        llm_manager=llm_manager,
        config=config,
    )

    
    result.pop("_pre_diff_backups", None)
    result.pop("_stash_ref", None)
    result.pop("_tmp_test_dir", None)

    return result


@app.post("/api/evolve/rollback")
async def api_evolve_rollback(body: dict | None = None):
    """回滚到指定已知良好版本（或上一个版本）。

    Request: {"tag": "evolve-good-14"} 或 {}（回滚到上一个）
    Response: {"ok": true, "tag": "evolve-good-14", "message": "..."}
    """
    body = body or {}
    tag = str(body.get("tag") or "").strip() or None

    from backend.evolution.version_backup import rollback_to_tag, list_good_tags

    try:
        rolled_to = rollback_to_tag(tag)
        return {"ok": True, "tag": rolled_to, "message": f"已回滚到 {rolled_to}"}
    except RuntimeError as e:
        tags = list_good_tags()
        return {"ok": False, "error": str(e), "available_tags": tags}


@app.get("/api/evolve/versions")
async def api_evolve_versions():
    """列出所有已知良好版本（供回滚 UI）。

    Response:
    {
        "current_tag": "evolve-good-15",
        "versions": [
            {"tag": "evolve-good-15", "label": "修复超时预算泄漏", ...},
            ...
        ]
    }
    """
    from backend.evolution.version_backup import get_current_good_tag, get_version_index, list_good_tags

    index = get_version_index()
    current = get_current_good_tag()
    tags = list_good_tags()

    
    versions = []
    index_versions = {v.get("tag"): v for v in index.get("versions", []) if isinstance(v, dict)}
    for tag in tags:
        v = index_versions.get(tag, {})
        versions.append({
            "tag": tag,
            "label": v.get("label", ""),
            "summary": v.get("summary", ""),
            "files_changed": v.get("files_changed", []),
            "created": v.get("created", ""),
            "is_current": tag == current,
        })

    return {
        "current_tag": current,
        "max_versions": index.get("max_versions", 5),
        "versions": versions,
    }


@app.get("/api/evolve/whitelist")
async def api_evolve_whitelist():
    """返回代码白名单配置（供前端展示）。"""
    from backend.evolution.code_whitelist import allowed_roots
    return {
        "allowed_roots": allowed_roots(),
        "blocked_paths": [
            "backend/evolution/",
            "backend/main.py",
            "backend/config/",
            "backend/trace.py",
            "tests/evolve_core/",
        ],
    }


@app.post("/api/evolve/restart")
async def api_evolve_restart(body: dict | None = None):
    """一键重启（系统优化会话）：提交代码快照 → 重新打包（vite build 替换 dist）→ 打发布版本。

    Request: {"label": "极简摘要 ≤16 中文字符"}（可选，默认「一键重启」）
    Response: {"ok": true, "tag": "evolve-good-N", "committed": bool, "files": [...]}

    前端收到 ok 后调用 Electron restartBackend（杀旧后端 → 清 8765 端口 → 拉起新后端），
    再刷新界面加载新产物；发布版本保留最近 5 个（git tag + evolve_versions.json）。
    """
    body = body or {}
    label = str(body.get("label") or "").strip() or "一键重启"

    from backend.evolution.version_backup import commit_all_changes, mark_good_tag

    try:
        committed, files = await asyncio.to_thread(commit_all_changes, label)
    except RuntimeError as e:
        return {"ok": False, "message": str(e)}

    ok_build, build_log = await asyncio.to_thread(_build_project)
    if not ok_build:
        return {"ok": False, "message": f"重新打包失败：{build_log}"}

    try:
        tag = mark_good_tag(summary=label, label=label, files=files)
    except RuntimeError as e:
        return {"ok": False, "message": f"打发布版本失败：{e}"}

    return {"ok": True, "tag": tag, "committed": committed, "files": files}


@app.post("/api/evolve/restore")
async def api_evolve_restore(body: dict | None = None):
    """一键重启恢复：恢复到指定发布版本（未提交改动先暂存，git stash list 可找回）→ 重新打包。

    Request: {"tag": "evolve-good-14"}
    Response: {"ok": true, "tag": "evolve-good-14"}
    """
    body = body or {}
    tag = str(body.get("tag") or "").strip()
    if not tag:
        return {"ok": False, "message": "缺少 tag"}

    from backend.evolution.version_backup import list_good_tags, restore_to_tag

    if tag not in list_good_tags():
        return {"ok": False, "message": f"发布版本不存在: {tag}"}

    try:
        await asyncio.to_thread(restore_to_tag, tag)
    except RuntimeError as e:
        return {"ok": False, "message": str(e)}

    ok_build, build_log = await asyncio.to_thread(_build_project)
    if not ok_build:
        return {"ok": False, "message": f"重新打包失败：{build_log}"}

    return {"ok": True, "tag": tag}


@app.post("/api/evolve/finalize")
async def api_evolve_finalize(body: dict | None = None):
    """进化成功后打 known-good tag + 清理（由前端在重启成功后调用）。

    Request:
    {
        "summary": "修复 role_runner 超时后 token 预算未正确回收",
        "label": "修复超时预算泄漏",
        "files": ["backend/orchestration/role_runner.py", "backend/orchestration/budget.py"]
    }
    """
    body = body or {}
    summary = str(body.get("summary") or "").strip()
    label = str(body.get("label") or "").strip()
    files = body.get("files", [])

    if not summary or not label:
        return {"ok": False, "error": "缺少 summary 或 label"}

    from backend.evolution.code_evolve import finalize_evolution

    try:
        tag = await finalize_evolution(
            summary=summary,
            label=label,
            files=files if isinstance(files, list) else [],
        )
        return {"ok": True, "tag": tag, "message": f"已标记已知良好版本 {tag}"}
    except Exception as e:
        logger.exception("finalize_evolution 失败")
        return {"ok": False, "error": str(e)[:200]}


def _build_protocol_retry_prompt(original_content: str, retry_no: int, max_retries: int, progress: str) -> str:
    """工具协议异常自动续跑的纠正提示（注入本轮 user 消息，模型据此继续原任务）。"""
    parts = [
        f"【系统自动续跑 {retry_no}/{max_retries}】你上一轮输出把工具调用写成了 XML/DSML 文本"
        "（未形成结构化 tool_calls），工具未执行。请使用标准结构化 tool_calls 继续完成原任务，"
        "不要把工具调用输出为 XML/DSML 标签。",
    ]
    if progress:
        parts.append(f"\n以下工具已执行并返回结果，请基于结果继续（不要重复执行）：\n{progress}")
    parts.append(f"\n原任务：{original_content[:500]}")
    return "\n".join(parts)


def _journal_progress_summary(conv_id: str) -> str:
    """从 checkpoint journal 提取本轮已完成的工具结果摘要（续跑注入，避免模型重复执行）。"""
    try:
        from backend.orchestration.checkpoint import CheckpointManager

        ckpt = CheckpointManager(get_data_dir(), conv_id, load_config())
        entries = ckpt.read_journal()
    except Exception:
        return ""
    lines = []
    for e in entries or []:
        if e.get("role") == "tool" and e.get("status") == "done" and e.get("content"):
            name = str(e.get("name") or "?")
            content = str(e.get("content") or "").strip().replace("\n", " ")[:300]
            if content:
                lines.append(f"- {name}: {content}")
    return "\n".join(lines[-8:])


async def _prepare_protocol_auto_retry(state, ctx, store, conv_id, original_content,
                                       retry_no, err, proj_workspace) -> None:
    """工具协议异常自动续跑：重置轮级中止态、注入纠正提示（含已执行工具进度）。"""
    state.abort_reason = None
    state.turn_done = False
    state.gate = None
    state.stop_requested = False
    state.stop_reason = None
    progress = _journal_progress_summary(conv_id)
    ctx.user_message = _build_protocol_retry_prompt(
        original_content, retry_no, MAX_PROTOCOL_AUTO_RETRIES, progress,
    )
    try:
        store.save(state)
    except Exception:
        pass
    logger.warning(
        "chat_fsm: conv=%s 工具协议异常自动续跑 %d/%d（%s）",
        conv_id, retry_no, MAX_PROTOCOL_AUTO_RETRIES, err,
    )


def _auto_resume_enabled(cfg: dict | None) -> bool:
    ckpt = (cfg or {}).get("checkpoint") or {}
    return bool(ckpt.get("enabled", True)) and bool(ckpt.get("auto_resume", False))


def _auto_resume_limit(cfg: dict | None) -> int:
    try:
        value = int(((cfg or {}).get("checkpoint") or {}).get("auto_resume_max") or MAX_AUTO_RESUME_RETRIES)
    except (TypeError, ValueError):
        return MAX_AUTO_RESUME_RETRIES
    return max(1, value)


def _auto_resume_count(state) -> int:
    stats = getattr(state, "anchor_stats", None) or {}
    try:
        return int(stats.get("auto_resume_count") or 0)
    except (TypeError, ValueError):
        return 0


def _bump_auto_resume_count(state, store) -> int:
    stats = getattr(state, "anchor_stats", None)
    if stats is None:
        state.anchor_stats = stats = {}
    count = _auto_resume_count(state) + 1
    stats["auto_resume_count"] = count
    try:
        if store is not None:
            store.save(state)
    except Exception as e:
        logger.debug("chat_fsm: 自动续跑计数落盘失败: %s", e)
    return count


async def _prepare_auto_resume(state, ctx, store, conv_id, retry_no, limit,
                               reason, proj_workspace) -> None:
    """中断自动续跑：清残留中断标记 → 触发检查点回放（ctx.checkpoint_recovered=False）
    → 注入续跑提示（含中断前已完成的工具结果摘要）→ emit auto_resume。"""
    state.abort_reason = None
    state.turn_done = False
    state.gate = None
    state.stop_requested = False
    state.stop_reason = None
    ctx.checkpoint_recovered = False
    progress = _journal_progress_summary(conv_id)
    ctx.user_message = (
        f"【系统自动续跑 {retry_no}/{limit}】上一轮执行因「{reason}」中断，"
        "系统已复原中断前的执行现场（下方历史即为中断前已完成的过程）。\n"
        f"中断前已完成的工具结果（不要重复执行）：\n{progress or '（无已完成的工具结果）'}\n\n"
        "请基于上述现场继续完成原任务；若任务已完成，请直接给出最终答复。"
    )
    try:
        store.save(state)
    except Exception:
        pass
    try:
        await emit(ctx.websocket, {
            "type": "auto_resume",
            "conversation_id": conv_id,
            "retry_no": retry_no,
            "limit": limit,
            "abort_reason": reason,
            "resume_source": "inline",
        })
    except Exception:
        pass
    logger.warning("chat_fsm: conv=%s 中断自动续跑 %d/%d（%s）", conv_id, retry_no, limit, reason)


_AUTO_RESUME_PENDING: set[str] = set()


def _scan_pending_resumes() -> list[str]:
    """启动扫描：登记崩溃/中断遗留且未超龄的未完成会话（status running/interrupted）。"""
    from backend.orchestration.checkpoint import CheckpointManager

    base = os.path.join(get_data_dir(), "checkpoints")
    try:
        names = os.listdir(base)
    except OSError:
        return []
    cfg = load_config()
    found: list[str] = []
    for name in names:
        if not name.endswith(".meta.A.json"):
            continue
        conv_id = name[: -len(".meta.A.json")]
        if not conv_id:
            continue
        try:
            if CheckpointManager(get_data_dir(), conv_id, cfg).pending_recovery() is None:
                continue
        except Exception:
            continue
        found.append(conv_id)
    return found


async def _auto_resume_pending_turns(websocket: WebSocket, turn_tasks: set) -> None:
    """崩溃重启后自动续跑：对登记的未完成会话逐个发起续跑轮次（每会话一次，计数上限保护）。"""
    cfg = load_config()
    limit = _auto_resume_limit(cfg)
    while _AUTO_RESUME_PENDING:
        conv_id = next(iter(_AUTO_RESUME_PENDING))
        _AUTO_RESUME_PENDING.discard(conv_id)
        try:
            if store is None or not store.exists(conv_id):
                continue
            state = store.load(conv_id)
            if state is None:
                continue
            if _auto_resume_count(state) >= limit:
                logger.warning(
                    "chat_fsm: conv=%s 自动续跑次数已达上限（%d），跳过启动续跑", conv_id, limit,
                )
                continue
            count = _bump_auto_resume_count(state, store)
            try:
                await emit(websocket, {
                    "type": "auto_resume",
                    "conversation_id": conv_id,
                    "retry_no": count,
                    "limit": limit,
                    "abort_reason": state.abort_reason or "",
                    "resume_source": "startup",
                })
            except Exception:
                pass
            logger.warning(
                "chat_fsm: conv=%s 崩溃遗留会话自动续跑 %d/%d（启动恢复）", conv_id, count, limit,
            )
            task = asyncio.create_task(_run_chat_turn(websocket, {
                "type": "chat", "conversation_id": conv_id, "_resume": True, "content": "继续执行",
            }))
            turn_tasks.add(task)
            task.add_done_callback(turn_tasks.discard)
            await asyncio.gather(task, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("chat_fsm: conv=%s 崩溃遗留会话续跑失败: %s", conv_id, e)


async def _run_turn_with_protocol_retry(state, ctx, store, proj_workspace,
                                        original_content) -> int:
    """step 循环 + 工具协议异常自动续跑（有边界：MAX_PROTOCOL_AUTO_RETRIES 次）。

    返回自动续跑次数（0 = 未触发）。超过边界后 ToolProtocolError 逃逸，由调用方收尾。
    """
    from backend.orchestration.checkpoint import RESUMABLE_ABORT_REASONS

    protocol_retries = 0
    resume_retries = 0
    resume_limit = _auto_resume_limit(getattr(ctx, "config", None))
    resume_enabled = _auto_resume_enabled(getattr(ctx, "config", None))
    for _ in range(MAX_STEPS_PER_TURN):
        try:
            await step(state, ctx, store)
        except ToolProtocolError as e:
            if protocol_retries >= MAX_PROTOCOL_AUTO_RETRIES:
                raise
            protocol_retries += 1
            await _prepare_protocol_auto_retry(
                state, ctx, store, state.conv_id, original_content,
                protocol_retries, str(e), proj_workspace,
            )
            continue
        if resume_enabled and state.abort_reason:
            reason = str(state.abort_reason)
            if (reason in RESUMABLE_ABORT_REASONS
                    and resume_retries < resume_limit
                    and _auto_resume_count(state) < resume_limit):
                resume_retries += 1
                _bump_auto_resume_count(state, store)
                await _prepare_auto_resume(
                    state, ctx, store, state.conv_id, resume_retries,
                    resume_limit, reason, proj_workspace,
                )
                continue
        if state.abort_reason or state.gate or state.turn_done:
            break
    return protocol_retries


async def _chat_turn_fallback_abort(conv_id: str) -> None:
    """v3.7x：断线/取消兜底收尾（原 chat_fsm finally 保险丝逻辑）——turn 残留
    running 假死（turn_done=0、无 gate 等待、无 abort）时置 abort_reason=disconnect，
    重连拉状态据此恢复。gate 等待期断线是正常暂停（确认卡恢复），不置 abort。
    后台任务自带（任务化后异常不再冒泡到 chat_fsm 顶层 finally）。"""
    try:
        if conv_id and store is not None and store.exists(conv_id):
            _lock = store.get_conv_lock(conv_id)
            try:
                await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
            except asyncio.TimeoutError:
                pass
            else:
                try:
                    _st = store.load(conv_id)
                    if (_st is not None
                            and not getattr(_st, "turn_done", False)
                            and not getattr(_st, "gate", None)
                            and not getattr(_st, "abort_reason", None)):
                        _st.abort_reason = "disconnect"
                        store.save(_st)
                        logger.info(
                            "chat_fsm: conv=%s 断线兜底收尾（置 abort_reason=disconnect）",
                            conv_id,
                        )
                except Exception as _e:
                    logger.debug("chat_fsm: 断线兜底收尾失败: %s", _e)
                finally:
                    _lock.release()
    except Exception:
        pass


def _reset_stale_running_states(pending: set | None = None) -> list[str]:
    """启动兜底（v3.87 角色面板假死修复）：复位「无进行中轮次却未收尾」的编排状态。

    启动瞬间本进程没有任何轮次在跑（此刻无任务持有 per-conv 锁），因此
    turn_done=0 且 gate/abort_reason 均为空的状态必然是无轮次残留（角色切换/重置
    曾把完成标记抹回 False 是已知来源）→ 详情接口据此算出 turn_running=True，
    前端永远显示「思考中」且该会话被判为忙（停止按钮、角色行不可点）。
    处置：置 abort_reason=disconnect（与 _chat_turn_fallback_abort 同语义），
    前端详情恢复为可发送态、可正常续跑。以下情况一律不动：
    - gate 非空：合法停靠（等待确认 / 技能阶段停靠）；
    - abort_reason 非空：已是中断态；
    - turn_done=1：正常完成；
    - pending：崩溃遗留待自动续跑会话，交给 _auto_resume_pending_turns。
    返回被复位的 conv_id 列表（调用方记日志）。
    """
    if store is None or memory is None:
        return []
    skip = set(pending or ())
    try:
        with memory.conn_lock:
            rows = memory.conn.execute(
                "SELECT conv_id FROM pipeline_state WHERE turn_done = 0"
            ).fetchall()
    except Exception as e:
        logger.warning("残留编排状态扫描失败: %s", e)
        return []
    fixed: list[str] = []
    for row in rows:
        try:
            conv_id = str(row[0] or "")
        except Exception:
            conv_id = ""
        if not conv_id or conv_id in skip:
            continue
        try:
            state = store.load(conv_id)
        except Exception:
            continue
        if state is None or state.turn_done or state.gate or state.abort_reason:
            continue
        state.abort_reason = "disconnect"
        try:
            store.save(state)
        except Exception as e:
            logger.warning("残留编排状态复位落库失败 conv=%s: %s", conv_id, e)
            continue
        fixed.append(conv_id)
    return fixed


UPLOAD_ROOT = get_uploads_dir()


def _save_images(conv_id: str, images) -> list:
    """base64 data URL 图片落盘到 UPLOAD_ROOT/{conv_id}/，返回相对路径 'uploads/{conv_id}/{文件名}'。

    非 data:image/ 项原样保留；解码失败原样保留。
    """
    if not images:
        return []
    out = []
    for item in images:
        if not item or not str(item).startswith("data:image/"):
            out.append(str(item))
            continue
        try:
            header, _, b64 = str(item).partition(",")
            ext = header[len("data:image/"):header.find(";")] if ";" in header else ""
            if ext not in ("png", "jpg", "jpeg", "gif", "webp", "bmp"):
                ext = "png"
            raw = base64.b64decode(b64)
            d = os.path.join(UPLOAD_ROOT, conv_id)
            os.makedirs(d, exist_ok=True)
            name = f"{uuid.uuid4().hex}.{ext}"
            with open(os.path.join(d, name), "wb") as f:
                f.write(raw)
            out.append(f"uploads/{conv_id}/{name}")
        except Exception:
            out.append(str(item))
    return out


def _chat_lock_busy_message(conv_id: str) -> str:
    return "会话有进行中任务（技能轮次/其他消息处理），请稍后重试"


def _turn_temp_purge_allowed(normally_done: bool, *states) -> bool:
    if not normally_done:
        return False
    for st in states:
        if st is None:
            continue
        if getattr(st, "abort_reason", None):
            return False
        if getattr(st, "stop_requested", False):
            return False
    return True


async def _purge_normal_turn_temp(conv_id: str, workspace: str, state) -> int:
    if not conv_id or not workspace:
        return 0
    fresh = None
    try:
        if store is not None and store.exists(conv_id):
            fresh = store.load(conv_id)
    except Exception:
        fresh = None
    if not _turn_temp_purge_allowed(True, state, fresh):
        logger.info("chat_fsm: conv=%s 本轮带中断标记 → 保留 temp 现场（快照/中间产物不清）", conv_id)
        return 0
    from backend.core import temp_manifest

    removed = temp_manifest.purge_conversation_temp(workspace, conv_id)
    if removed:
        logger.info(
            "chat_fsm: conv=%s 本轮正常结束 → 清空 temp/%s（%d 个文件，含快照）",
            conv_id, temp_manifest.conv_scope(conv_id), removed,
        )
    return removed


def _reset_turn_state_for_new_turn(conv_id: str, state) -> None:
    _pending_ckpt = None
    try:
        from backend.orchestration.checkpoint import CheckpointManager
        _ckpt_probe = CheckpointManager(get_data_dir(), conv_id, load_config())
        _pending_ckpt = _ckpt_probe.pending_recovery()
    except Exception:
        pass
    if not state.gate and _pending_ckpt is None:
        state.reset_for_new_turn()
        store.save(state)
    elif _pending_ckpt is not None:
        # 有待恢复检查点时保留 mode/plan_list（checkpoint 恢复重建），
        # 但必须清除残留的轮级中断标记——否则 _run_autonomy 因 abort_reason
        # 提前返回且主循环不发送任何完成/错误事件，前端永远等待无响应。
        state.abort_reason = None
        state.turn_done = False
        state.stop_requested = False
        state.stop_reason = None
        logger.info("chat_fsm: conv=%s 检测到待恢复检查点 → 清除残留中断标记后恢复（保留原模式/plan_list）", conv_id)
        store.save(state)


async def _run_chat_turn(websocket: WebSocket, msg: dict) -> None:
    """v3.7x：chat 消息后台执行（不阻塞 receive 循环——多会话并行）。

    原 chat_fsm 主循环内联实现 v3.7x 抽离（主循环只保留 receive + 轻量路由）：
    - per-conv 锁：同会话串行、异会话并行（等锁超时回 error 提示）；
    - 断线/取消/内部错误：自带收尾（error + pipeline_abort + abort_reason 落库），
      不再依赖 chat_fsm 顶层 except（任务化后异常不冒泡到主循环）；
    - 连接断开由主循环 cancel 本任务 → CancelledError → 断线兜底落库后重抛。
    """
    conv_id = msg.get("conversation_id") or _new_conv_id()
    set_session_context(conv_id)
    proj_workspace = ""
    state = None
    try:
        content = (msg.get("content") or "").strip()
        images = msg.get("images") or []
        files = msg.get("files") or []
        client_msg_id = str(msg.get("client_msg_id") or "").strip()
        assistant_client_id = str(msg.get("assistant_msg_id") or "").strip()
        if not content and not images and not files:
            return

        _at_role = None
        _addressee = ""
        if not msg.get("_resume"):
            _role_names = {}
            try:
                for _rk, _rv in ((load_config().get("roles")) or {}).items():
                    _rn = str((_rv or {}).get("name") or "").strip()
                    if _rn:
                        _role_names[_rn] = _rk
            except Exception:
                _role_names = {}
            _at_role, content = resolve_at_role(content, _role_names)
            if _at_role and not content:
                content = "开始执行"

        if memory is None or store is None:
            await emit(websocket, {
                "type": "error",
                "conversation_id": conv_id,
                "content": "后端未完成初始化，请稍后重试",
            })
            return

        
        
        
        lock = store.get_conv_lock(conv_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=CHAT_LOCK_TIMEOUT_S)
        except asyncio.TimeoutError:
            await emit(websocket, {
                "type": "error",
                "conversation_id": conv_id,
                "content": _chat_lock_busy_message(conv_id),
            })
            return
        try:
            
            
            
            
            ws_project_id = str(msg.get("project_id") or "").strip() or None
            memory.ensure_conversation(conv_id, project_id=ws_project_id)
            
            
            
            
            
            if not msg.get("_resume"):
                try:
                    _conv = memory.get_conversation(conv_id)
                    _title = (_conv or {}).get("title") or ""
                    if not _title or _title in ("新会话", "!conv.title", "新对话"):
                        _named = (content[:30] or "新会话").strip()
                        memory.update_title(conv_id, _named)
                        await emit(websocket, {
                            "type": "conversation_title",
                            "conversation_id": conv_id,
                            "title": _named,
                        })
                except Exception:
                    pass
            
            _msg_id = None
            if not msg.get("_resume"):
                _prev_state = None
                if not _at_role:
                    try:
                        _prev_state = store.load(conv_id)
                    except Exception:
                        _prev_state = None
                _addressee = resolve_user_addressee(
                    _at_role or "",
                    str(getattr(_prev_state, "active_role", "") or ""),
                    bool(getattr(_prev_state, "role_locked", False)),
                )
                _msg_id = memory.add_message(conv_id, "user", content, msg_type="normal", source="direct", speaker="user",
                                             images=_save_images(conv_id, images) or None, attachments=[{"name": os.path.basename(p), "path": p} for p in files] or None,
                                             client_msg_id=client_msg_id, addressee=_addressee)

            
            
            
            
            
            
            proj_info, proj_workspace = _resolve_conv_project(conv_id)
            state = store.load(conv_id)
            if state is None:
                state = PipelineState(conv_id=conv_id, started_at=int(time.time()))
                _cfg = load_config()
                default_budget = (_cfg.get("budget") or {}).get("default_cost_budget")
                if default_budget is not None:
                    state.cost_budget = float(default_budget)
                    
                    state.cost_budget_source = "user"
                
                
                
                
            
            
            
            
            
            store.save(state)
            
            
            
            
            
            
            
            _reset_turn_state_for_new_turn(conv_id, state)

            try:
                from backend.orchestration import draft_registry as _draft_registry

                _draft_registry.bind_turn_client_id(
                    conv_id, assistant_client_id if not msg.get("_resume") else ""
                )
            except Exception:
                pass

            
            
            
            if _at_role:
                state.active_role = _at_role
                state.role_locked = True
                state.turn_done = False
                store.save(state)
                await emit(websocket, {
                    "type": "mode_decided",
                    "conversation_id": conv_id,
                    "mode": "solo",
                    "need_split": False,
                    "reason": f"用户 @ 指定角色：{_at_role}（固定 solo）",
                })
                try:
                    from backend.orchestration.state import compute_collaborators
                    await emit(websocket, {
                        "type": "collaborators_changed",
                        "conversation_id": conv_id,
                        "active_role": _at_role,
                        "role_locked": True,
                        "collaborators": compute_collaborators(_at_role, None),
                    })
                except Exception:
                    pass
                logger.info("chat_fsm: conv=%s 用户 @ 锁定执行角色=%s", conv_id, _at_role)

            ctx = FsmContext(
                websocket=websocket,
                memory=memory,
                llm_manager=llm_manager,
                config=_load_conv_config(conv_id),
                conv_id=conv_id,
                user_message=content,
                user_addressee=_addressee,
                images=images,
                files=files,
                workspace=proj_workspace,
                project_info=proj_info,
                
                
                reasoning_effort=str(msg.get("reasoning_effort") or ""),
            )

            # 请求上下文兜底注入：技能轮次路径（turn handler / state_machine_turn）
            # 不经 run_role_turn，工具执行依赖 contextvars（memory 等）——缺注入时
            # 子任务工具拿到 None 崩溃（'NoneType' object has no attribute ...）。
            from backend.core.context import set_request_context, reset_turn_state
            set_request_context(
                ws=websocket,
                llm_manager=llm_manager,
                memory=memory,
                config=ctx.config,
                parent_conv_id=conv_id,
                project_id=(ctx.project_info or {}).get("project_id"),
                workspace=ctx.workspace or None,
                reasoning_effort=ctx.reasoning_effort or "",
            )
            reset_turn_state()
            
            
            
            
            
            
            
            
            try:
                from backend.core.context import begin_turn_temp_dir

                _act_inst = get_skill_service().runtime.arbiter.active_instance(conv_id)
                begin_turn_temp_dir(
                    conv_id, ctx.workspace or "",
                    instance_id=str(getattr(_act_inst, "instance_id", "") or ""),
                )
            except Exception as e:
                logger.debug("chat_fsm: conv=%s 建本轮临时目录失败: %s", conv_id, e)

            if images and not role_has_vision(ctx.config, state.active_role or "main"):
                _img_desc = ""
                _img_err = ""
                _src = "unknown"
                _target = _resolve_image_recognition_target(ctx.config, ctx)
                if _target is None:
                    from backend.llm.providers import VISION_FALLBACK_ROLE, role_multimodal_enabled

                    if role_multimodal_enabled(ctx.config, VISION_FALLBACK_ROLE):
                        _img_err = "临时工角色已开启多模态，但未解析到可用模型/API Key"
                    else:
                        _img_err = "临时工角色未开启多模态，图片未交给任何模型识别"
                else:
                    _src, _model, _key, _base, _fmt, _pid = _target
                    try:
                        from backend.core.prompt_registry import get_guide_content

                        _img_sys = get_guide_content("image-desc") or _IMAGE_DESC_SYSTEM
                        _desc = await asyncio.wait_for(
                            llm_manager.chat_completion(
                                messages=[
                                    {"role": "system", "content": _img_sys},
                                    {"role": "user", "content": content, "images": list(images)},
                                ],
                                model=_model,
                                api_key=_key,
                                base_url=_base,
                                api_format=_fmt,
                                provider_id=_pid,
                                temperature=0.1,
                                max_tokens=4096,
                                reasoning_effort="low",
                            ),
                            timeout=60,
                        )
                        _img_desc = (_desc or "").strip()
                        if not _img_desc:
                            _img_err = "识别服务返回空结果"
                    except asyncio.TimeoutError:
                        _img_err = "图片识别超时（服务响应缓慢，已跳过识图）"
                    except Exception as _e:
                        _m = str(_e).lower()
                        if any(k in _m for k in ("429", "rate limit", "quota", "usage limit")):
                            _img_err = "图片识别服务额度/频率超限"
                        elif any(k in _m for k in ("timeout", "timed out")):
                            _img_err = "图片识别服务连接超时"
                        elif any(k in _m for k in ("401", "403", "unauthorized", "forbidden")):
                            _img_err = "图片识别服务密钥无效或无权限"
                        else:
                            _img_err = str(_e)[:120] or "图片识别失败"
                if _img_err:
                    
                    
                    _note = f"（当前角色未开启多模态，识图失败：{_img_err}。图片对当前模型不可见，请向用户明确说明图片无法识别，并提供替代方案）"
                    ctx.image_desc = _note
                    logger.warning("chat_fsm: conv=%s 识图失败（source=%s，降级继续）: %s", conv_id, _src, _img_err)
                    if _msg_id:
                        try:
                            memory.update_message_image_desc(_msg_id, _note)
                        except Exception:
                            pass
                else:
                    ctx.image_desc = _img_desc
                    if _img_desc and _msg_id:
                        try:
                            memory.update_message_image_desc(_msg_id, _img_desc)
                        except Exception:
                            pass
                    if _img_desc:
                        logger.info("chat_fsm: conv=%s 识图成功（source=%s，%d 字符）", conv_id, _src, len(_img_desc))

            
            await emit(websocket, {
                "type": "start",
                "conversation_id": conv_id,
                "content": content,
            })

            
            
            

            
            
            
            
            

            
            
            

            
            
            state._turn_t0 = time.perf_counter()
            
            
            
            try:
                from backend.orchestration.budget import tokens_total

                state._turn_base_tokens = tokens_total(state)
                state._turn_base_cost = float(state.cost_total or 0.0)
                _stats = getattr(state, "anchor_stats", None)
                if _stats is None:
                    state.anchor_stats = _stats = {}
                _stats["budget_exceed_sent"] = False
            except Exception as e:
                logger.debug("chat_fsm: conv=%s 轮内预算基点设置失败: %s", conv_id, e)
            
            
            
            _skill_handled = False
            _skill_turn_finished = False
            try:
                from backend.skill_engine.routing import resolve_chat_turn
                from backend.skill_engine.handlers import get_turn_handler
                from backend.skill_engine.state_machine_turn import read_skill_instructions

                _route = resolve_chat_turn(conv_id, content)
                _inline_sid = str(_route.get("inline_skill_id") or "")
                if _inline_sid:
                    _inl_def = get_skill_service().registry.get(_inline_sid)
                    _inl_text = read_skill_instructions(_inl_def) if _inl_def else ""
                    if _inl_text:
                        ctx.skill_definition = _inl_def
                        ctx.skill_instructions = _inl_text
                        ctx.skill_inline = True
                        ctx.skill_inline_trigger = str(_route.get("trigger") or "")
                        ctx.skill_inline_request = str(
                            _route.get("inline_request") or "")
                        logger.info(
                            "chat_fsm: conv=%s 普通技能内联注入（skill=%s trigger=%s 手册字符数=%s）",
                            conv_id, _inline_sid, ctx.skill_inline_trigger,
                            len(_inl_text))
                    else:
                        logger.warning(
                            "chat_fsm: conv=%s 普通技能手册读取失败，本轮按普通对话执行（skill=%s）",
                            conv_id, _inline_sid)
                if _route.get("mode") == "skill":
                    if _at_role and not content.startswith(f"@{_at_role}"):
                        content = f"@{_at_role} {content}"
                    if _route.get("activated_by_trigger"):
                        _tr = str(_route.get("trigger") or "")
                        _sk_id = str(_route.get("skill_id") or "")
                        _sk_def = get_skill_service().registry.get(_sk_id)
                        _sk_name = _sk_def.name if _sk_def else _sk_id
                        logger.info(
                            "chat_fsm: conv=%s 触发词激活并进入技能首轮（trigger=%s skill=%s）",
                            conv_id, _tr, _sk_id)
                    _pending_consultation = str(_route.get("pending_consultation") or "")
                    if _pending_consultation:
                        _ar = get_skill_service().answer_pending_consultation_by_conv(
                            conv_id, content)
                        _skill_handled = True
                        if _ar.get("ok"):
                            _resume_note = ("咨询回答已记录，继续当前技能流程。"
                                            if _ar.get("resumed") else
                                            "咨询回答已记录（技能实例已结束，不再恢复执行）。")
                        else:
                            _resume_note = (f"咨询回答未被接受："
                                            f"{_ar.get('error') or '未知原因'}")
                        await emit(websocket, {
                            "type": "assistant_message", "conversation_id": conv_id,
                            "role": "main", "speaker": "main", "content": _resume_note,
                        })
                        logger.info(
                            "chat_fsm: conv=%s 咨询回答路径（ok=%s error=%s）",
                            conv_id, _ar.get("ok"), _ar.get("error") or "")
                    else:
                        _handler = get_turn_handler(_route.get("turn_handler") or "")
                        if _handler is None:
                            from backend.skill_engine.state_machine_turn import run_state_machine_turn
                            _st = await run_state_machine_turn(
                                conv_id, content,
                                emit_fn=lambda ev: emit(websocket, ev),
                                state=state, ctx=ctx, store=store,
                                definition=get_skill_service().registry.get(_route.get("skill_id")),
                            )
                            _skill_handled = bool(_st.get("handled"))
                        else:
                            _st = await _handler(
                                conv_id, content,
                                emit_fn=lambda ev: emit(websocket, ev),
                                state=state, ctx=ctx, store=store,
                                definition=get_skill_service().registry.get(
                                    _route.get("skill_id")),
                            )
                            _skill_handled = bool(_st.get("handled"))
                            _skill_turn_finished = bool(_st.get("turn_finished"))
                            logger.info(
                                "chat_fsm: conv=%s 技能轮次接管（handler=%s handled=%s "
                                "state=%s reason=%s）",
                                conv_id, _route.get("turn_handler") or "",
                                _skill_handled, _st.get("state") or "",
                                _st.get("reason") or "",
                            )
            except Exception as _skill_err:
                logger.warning("chat_fsm: conv=%s 技能轮次异常（回退 Solo 主链）: %s",
                               conv_id, _skill_err)

            if _skill_handled and not _skill_turn_finished:
                try:
                    await emit(websocket, {
                        "type": "done",
                        "conversation_id": conv_id,
                        "mode": "skill",
                        "turn_duration_ms": int((time.perf_counter() - state._turn_t0) * 1000),
                        "cost_total": state.cost_total,
                        "tokens_total": sum(state.tokens_by_role.values()),
                    })
                except Exception as e:
                    logger.warning("chat_fsm: conv=%s 技能轮 done 推送失败: %s", conv_id, e)

            if not _skill_handled:
                await _run_turn_with_protocol_retry(
                    state, ctx, store, proj_workspace, content,
                )
                if not state.abort_reason and _auto_resume_count(state):
                    state.anchor_stats["auto_resume_count"] = 0
                    try:
                        store.save(state)
                    except Exception as e:
                        logger.debug("chat_fsm: conv=%s 自动续跑计数归零落盘失败: %s", conv_id, e)

            if state.gate:
                
                logger.info("chat_fsm: conv=%s 停在用户 gate=%s，等用户输入", conv_id, state.gate)

            
            
            
            
            
            
            if memory is not None:
                try:
                    
                    
                    pause_limit = 2
                    try:
                        pause_limit = int(((ctx.config or {}).get("context") or {}).get("compress_pause_limit") or 2)
                    except (TypeError, ValueError):
                        pass
                    consec_before = memory.get_compress_consecutive(conv_id)
                    summary = await memory.compress_after_turn(conv_id)
                    if summary:
                        try:
                            cands = memory.take_last_fact_candidates()
                            if cands:
                                await emit(websocket, {
                                    "type": "fact_candidates",
                                    "conversation_id": conv_id,
                                    "items": cands,
                                })
                        except Exception as e:
                            logger.warning("chat_fsm: conv=%s fact_candidates 推送失败: %s", conv_id, e)
                    consec_after = memory.get_compress_consecutive(conv_id)
                    if (
                        summary is None
                        and consec_before >= pause_limit
                        and consec_after >= pause_limit
                    ):
                        await emit(websocket, {
                            "type": "busy",
                            "conversation_id": conv_id,
                            "message": "自动压缩已暂停：连续多次压缩后上下文仍超触发线（窗口相对保留内容过小）。建议调大 max_context_tokens 或减小工具输出/保留轮数。手动折叠/强制压缩不受影响。",
                        })
                except Exception as e:
                    logger.warning("chat_fsm: conv=%s 自动压缩失败（不阻塞主流程）: %s", conv_id, e)
            try:
                await _purge_normal_turn_temp(conv_id, proj_workspace, state)
            except Exception as e:
                logger.warning("chat_fsm: conv=%s 正常结束清理临时目录失败（不阻塞）: %s", conv_id, e)
        finally:
            lock.release()
    except WebSocketDisconnect:
        
        
        await _chat_turn_fallback_abort(conv_id)
        raise
    except asyncio.CancelledError:
        
        await _chat_turn_fallback_abort(conv_id)
        raise
    except Exception as e:
        
        
        
        
        
        if isinstance(e, ToolProtocolError):
            logger.error(
                "chat_fsm: conv=%s 工具协议异常连续 %d 次未恢复，转人工收尾: %s",
                conv_id, MAX_PROTOCOL_AUTO_RETRIES + 1, e,
            )
            try:
                await emit(websocket, {
                    "type": "error",
                    "conversation_id": conv_id,
                    "content": (
                        f"工具调用协议异常连续 {MAX_PROTOCOL_AUTO_RETRIES + 1} 次未恢复"
                        f"（{e}）。请回复“继续”重试，或补充说明后重新发送。"
                    ),
                })
            except Exception:
                pass
            if conv_id:
                try:
                    await emit(websocket, {
                        "type": "pipeline_abort",
                        "conversation_id": conv_id,
                        "abort_reason": "tool_protocol",
                    })
                except Exception:
                    pass
                try:
                    if store is not None and store.exists(conv_id):
                        _lock = store.get_conv_lock(conv_id)
                        try:
                            await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
                        except asyncio.TimeoutError:
                            pass
                        else:
                            try:
                                _st = store.load(conv_id)
                                if _st is not None and not getattr(_st, "turn_done", False):
                                    _st.abort_reason = "tool_protocol"
                                    store.save(_st)
                            except Exception:
                                pass
                            finally:
                                _lock.release()
                except Exception:
                    pass
            return
        logger.exception("chat_fsm turn error: %s", e)
        try:
            await emit(websocket, {
                "type": "error",
                "conversation_id": conv_id,
                "content": f"内部错误: {e}",
            })
        except Exception:
            pass
        if conv_id:
            try:
                await emit(websocket, {
                    "type": "pipeline_abort",
                    "conversation_id": conv_id,
                    "abort_reason": "internal_error",
                })
            except Exception:
                pass
            
            
            
            
            
            try:
                if store is not None and store.exists(conv_id):
                    _lock = store.get_conv_lock(conv_id)
                    try:
                        await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
                    except asyncio.TimeoutError:
                        pass
                    else:
                        try:
                            _st = store.load(conv_id)
                            if _st is not None and not getattr(_st, "turn_done", False):
                                _st.abort_reason = "internal_error"
                                store.save(_st)
                        except Exception:
                            pass
                        finally:
                            _lock.release()
            except Exception:
                pass


_MEMORY_KINDS = ("convention", "preference", "decision", "constraint", "fact", "todo")


async def _resolve_memory_scope(conv_id: str, scope: str) -> tuple[str, str | None]:
    """解析记忆项作用域：project 需要会话绑定项目；无项目绑定或 global → (global, None)。"""
    if scope != "project":
        return "global", None
    proj = None
    try:
        if memory is not None:
            proj = memory.get_project_by_conversation(conv_id)
    except Exception:
        proj = None
    if proj:
        return "project", proj.get("id")
    return "global", None


@app.get("/api/memory-items")
async def api_memory_items_list(conversation_id: str = ""):
    """事实记录面板数据源：confirmed（active，全局在前+项目在后）与 pending（待确认）分组。

    按会话所属项目过滤：项目事实只显示在对应项目中，全局事实所有会话可见。
    无 conversation_id（或会话无项目绑定）时保持全量兼容。
    """
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    try:
        project_id = None
        if conversation_id:
            proj = memory.get_project_by_conversation(conversation_id)
            if proj:
                project_id = proj.get("id")
        if project_id:
            confirmed = memory.list_memory_items(scope="global", status="active", limit=200)
            confirmed += memory.list_memory_items(project_id=project_id, status="active", limit=200)
            pending = memory.list_memory_items(scope="global", status="pending", limit=100)
            pending += memory.list_memory_items(project_id=project_id, status="pending", limit=100)
        else:
            confirmed = memory.list_memory_items(status="active", limit=200)
            pending = memory.list_memory_items(status="pending", limit=100)
    except Exception as e:
        return {"error": f"记忆项读取失败: {e}", "ok": False}
    confirmed.sort(key=lambda it: (0 if it.get("scope") == "global" else 1, -int(it.get("updated_at") or 0)))
    pending.sort(key=lambda it: -int(it.get("updated_at") or 0))
    return {"ok": True, "confirmed": confirmed, "pending": pending}


@app.get("/api/collab/status")
async def api_collab_status(conversation_id: str = ""):
    """阶段流引擎无面板数据：状态恒未激活（面板保持隐藏）。"""
    return {"ok": True, "active": False}


@app.post("/api/collab/retry")
async def api_collab_retry(body: dict):
    """阶段流引擎无卡死态：直接发送消息即可继续或重试当前阶段。"""
    return {"ok": False, "error": "无需重试，直接发送消息即可继续"}


@app.post("/api/collab/cancel")
async def api_collab_cancel(body: dict):
    """取消协作流程：释放技能实例（控制权交还 Solo 主链）。"""
    conv_id = str((body or {}).get("conversation_id") or "")
    try:
        svc = get_skill_service()
        inst = svc.runtime.arbiter.active_instance(conv_id)
        run_id = str(getattr(inst, "instance_id", "") or "") if inst else ""
        released = bool(svc.runtime.arbiter.release(
            conv_id, "collab_cancelled_by_user"))
        if run_id:
            from backend.core import temp_manifest

            try:
                _proj_info, proj_workspace = _resolve_conv_project(conv_id)
                temp_manifest.purge_run_temp(proj_workspace, run_id)
            except Exception as e:
                logger.warning("conv=%s 取消后回收中间产物失败: %s", conv_id, e)
        return {"ok": True, "instance_released": released}
    except Exception as e:
        return {"ok": False, "error": f"取消失败: {e}"}


@app.get("/api/skills/flow-status")
async def api_skill_flow_status(conversation_id: str = ""):
    """协作技能流程状态（协作面板）：阶段表、当前进度、各阶段验收结果。"""
    from backend.collaboration.flow import load_flow_state, parse_flow

    if not conversation_id:
        return {"active": False}
    try:
        inst = get_skill_service().runtime.arbiter.active_instance(conversation_id)
    except Exception:
        return {"active": False}
    if inst is None:
        return {"active": False}
    definition = get_skill_service().registry.get(inst.skill_id)
    if definition is None:
        return {"active": False, "skill_id": inst.skill_id}
    stages, _body, err = parse_flow(definition)
    if err:
        return {"active": True, "skill_id": inst.skill_id,
                "name": definition.name, "error": err}
    flow = load_flow_state(inst.slots)
    acc = {a.get("stage_id"): a for a in flow["acceptances"] if isinstance(a, dict)}
    done_ids = {h.get("stage_id") for h in flow["history"]}
    items = []
    for i, s in enumerate(stages):
        a = acc.get(s.id) or {}
        items.append({
            "id": s.id, "title": s.title, "type": s.stage_type,
            "role": s.role, "accept_role": s.accept_role,
            "accept": s.accept,
            "verdict": a.get("verdict"), "current": i == flow["stage_index"],
            "done": s.id in done_ids,
        })
    return {"active": True, "skill_id": inst.skill_id, "name": definition.name,
            "stage_index": flow["stage_index"], "awaiting": flow["awaiting"],
            "await_type": flow["await_type"], "stages": items}


@app.get("/api/skills")
async def api_skills_list():
    """技能清单（设置-技能页签）：内置+用户技能、来源、禁用态、活跃实例、加载错误。"""
    try:
        svc = get_skill_service()
    except Exception as e:
        return {"ok": False, "skills": [], "load_errors": [],
                "error": f"技能服务未初始化: {e}"}
    try:
        return svc.list_skills()
    except Exception as e:
        return {"ok": False, "skills": [], "load_errors": [],
                "error": f"技能清单读取失败: {e}"}


@app.post("/api/skills/reload")
async def api_skills_reload():
    """重扫内置+用户技能目录（禁用清单按 id 保留）。"""
    try:
        svc = get_skill_service()
    except Exception as e:
        return {"ok": False, "error": f"技能服务未初始化: {e}"}
    try:
        return svc.reload()
    except Exception as e:
        return {"ok": False, "error": f"技能重载失败: {e}"}


@app.post("/api/skills/create")
async def api_skills_create(body: dict):
    """结构化创建用户技能包（模型/前端提交语义字段，宿主生成文件并注册）。

    400 字段/定义非法 / 409 已存在 / 500 写盘或注册失败。
    """
    try:
        svc = get_skill_service()
    except Exception as e:
        return JSONResponse(status_code=503,
                            content={"ok": False, "error": f"技能服务未初始化: {e}"})
    r = svc.create_user_skill(body or {})
    if r.get("ok"):
        return r
    code = {"invalid_skill_id": 400, "missing_field": 400, "invalid_version": 400,
            "invalid_workflow": 400, "invalid_triggers": 400, "invalid_roles": 400,
            "invalid_stages": 400, "invalid_flow": 400, "invalid_final_accept": 400,
            "invalid_definition": 400, "path_invalid": 400,
            "already_exists": 409, "write_failed": 500,
            "register_failed": 500}.get(str(r.get("error")), 400)
    return JSONResponse(status_code=code, content=r)


@app.put("/api/skills/{skill_id}")
async def api_skills_update(skill_id: str, body: dict):
    """修改用户技能包（PATCH：省略字段保留现值；workflow 传 null 移除状态机）。

    400 字段/定义非法 / 403 内置 / 404 未知 / 409 活跃实例、加载失败、
    包损坏或目录校验失败 / 500 写盘或注册失败。
    """
    try:
        svc = get_skill_service()
    except Exception as e:
        return JSONResponse(status_code=503,
                            content={"ok": False, "error": f"技能服务未初始化: {e}"})
    payload = dict(body or {})
    payload["skill_id"] = skill_id
    r = svc.update_user_skill(payload)
    if r.get("ok"):
        return r
    code = {"invalid_skill_id": 400, "missing_field": 400, "invalid_version": 400,
            "invalid_workflow": 400, "invalid_triggers": 400, "invalid_roles": 400,
            "invalid_stages": 400, "invalid_flow": 400, "invalid_final_accept": 400,
            "invalid_definition": 400,
            "not_found": 404, "builtin_readonly": 403, "load_failed": 409,
            "symlink_rejected": 409, "package_dir_invalid": 409,
            "package_invalid": 409, "active_instances": 409,
            "write_failed": 500, "register_failed": 500}.get(str(r.get("error")), 400)
    return JSONResponse(status_code=code, content=r)


@app.put("/api/skills/{skill_id}/state")
async def api_skills_set_state(skill_id: str, body: dict):
    """启用/禁用用户技能（内置只读）。404 未知 / 403 内置 / 409 保存失败。"""
    try:
        svc = get_skill_service()
    except Exception as e:
        return JSONResponse(status_code=503,
                            content={"ok": False, "error": f"技能服务未初始化: {e}"})
    body = body or {}
    r = svc.set_enabled(skill_id, bool(body.get("enabled")))
    if r.get("ok"):
        return r
    code = {"not_found": 404, "builtin_readonly": 403, "load_failed": 409,
            "state_save_failed": 409}.get(str(r.get("error")), 400)
    return JSONResponse(status_code=code, content=r)


@app.delete("/api/skills/{skill_id}")
async def api_skills_delete(skill_id: str):
    """删除用户技能包。404 未知 / 403 内置 / 409 活跃实例或目录校验失败。"""
    try:
        svc = get_skill_service()
    except Exception as e:
        return JSONResponse(status_code=503,
                            content={"ok": False, "error": f"技能服务未初始化: {e}"})
    r = svc.delete_user_skill(skill_id)
    if r.get("ok"):
        return r
    code = {"not_found": 404, "builtin_readonly": 403, "load_failed": 409,
            "active_instances": 409, "package_dir_invalid": 409,
            "delete_failed": 500}.get(str(r.get("error")), 400)
    return JSONResponse(status_code=code, content=r)


@app.post("/api/memory-items")
async def api_memory_items_create(body: dict):
    """自定义新增事实（用户手写，直接 active 入库；source_type='user'）。"""
    if memory is None or store is None:
        return {"error": "后端未完成初始化", "ok": False}
    body = body or {}
    conv_id = str(body.get("conversation_id") or "").strip()
    try:
        conv_ok = bool(memory.get_conversation(conv_id)) if conv_id else False
    except Exception:
        conv_ok = False
    if not conv_ok:
        return {"error": "会话不存在", "ok": False}
    content = str(body.get("content") or "").strip()[:2000]
    if not content:
        return {"error": "事实内容不能为空", "ok": False}
    subject = str(body.get("subject") or "").strip()[:120] or content[:40]
    kind = str(body.get("kind") or "fact").strip()[:40]
    if kind not in _MEMORY_KINDS:
        kind = "fact"
    scope, project_id = await _resolve_memory_scope(conv_id, str(body.get("scope") or "project"))
    new_id = memory.upsert_memory_item(
        project_id=project_id, kind=kind, subject=subject, content=content,
        scope=scope, source_type="user", source_id=conv_id, confidence=1.0, importance=0.6,
    )
    return {"ok": True, "id": new_id}


@app.post("/api/memory-items/reject-all")
async def api_memory_items_reject_all(body: dict):
    """一键清空待确认候选：与会话绑定项目时只清该项目+全局候选，无绑定清全量；返回数量。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    body = body or {}
    conv_id = str(body.get("conversation_id") or "").strip()
    project_id = None
    try:
        if conv_id:
            proj = memory.get_project_by_conversation(conv_id)
            if proj:
                project_id = proj.get("id")
    except Exception:
        project_id = None
    count = memory.reject_all_pending_memory(project_id=project_id)
    return {"ok": True, "count": count}


@app.put("/api/memory-items/{item_id}")
async def api_memory_items_update(item_id: str, body: dict):
    """编辑已确认事实（subject/content/scope/kind；project 无项目绑定时回落 global）。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    body = body or {}
    conv_id = str(body.get("conversation_id") or "").strip()
    scope = str(body.get("scope") or "").strip()
    if scope not in ("project", "global"):
        scope = None
    project_id = None
    if scope == "project" and conv_id:
        scope, project_id = await _resolve_memory_scope(conv_id, "project")
    kind = str(body.get("kind") or "").strip()[:40] or None
    if kind and kind not in _MEMORY_KINDS:
        kind = None
    ok = memory.update_memory_item(
        item_id,
        subject=body.get("subject"),
        content=body.get("content"),
        scope=scope,
        kind=kind,
        project_id=project_id,
    )
    return {"ok": ok}


@app.delete("/api/memory-items/{item_id}")
async def api_memory_items_delete(item_id: str):
    """删除（撤回）已确认事实：置 retracted，不再参与注入与列表。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    return {"ok": memory.retract_memory_item(item_id)}


@app.post("/api/memory-items/{item_id}/confirm")
async def api_memory_items_confirm(item_id: str, body: dict):
    """确认待确认候选 → 激活入库（scope 可切全局/项目；无会话项目绑定回落 global）。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    body = body or {}
    conv_id = str(body.get("conversation_id") or "").strip()
    scope, project_id = await _resolve_memory_scope(conv_id, str(body.get("scope") or "project"))
    activated = memory.confirm_pending_memory(item_id, scope=scope, project_id=project_id)
    return {"ok": bool(activated), "id": activated}


@app.post("/api/memory-items/{item_id}/reject")
async def api_memory_items_reject(item_id: str):
    """拒绝待确认候选：置 rejected（审计保留）。"""
    if memory is None:
        return {"error": "后端未完成初始化", "ok": False}
    return {"ok": memory.reject_pending_memory(item_id)}


@app.websocket("/ws/chat")
async def chat_fsm(websocket: WebSocket) -> None:
    
    
    
    
    if isinstance(websocket, WebSocket):
        if websocket.headers.get("X-Local-Token") != get_local_token():
            await websocket.close(code=4403)
            return
    await websocket.accept()
    
    
    
    from backend.orchestration.turn_registry import mark_ws_router_active, set_turn_registry

    set_turn_registry({})
    mark_ws_router_active()
    _turn_tasks: set[asyncio.Task] = set()
    _side_chat_tasks: dict[str, asyncio.Task] = {}

    def _register_side_chat_task(key: str, task: asyncio.Task) -> None:
        _side_chat_tasks[key] = task

        def _drop(_t: asyncio.Task) -> None:
            if _side_chat_tasks.get(key) is _t:
                _side_chat_tasks.pop(key, None)

        task.add_done_callback(_drop)
    
    
    _client = getattr(websocket, "client", None)
    logger.info(
        "chat_fsm: WS 连接建立 conv=%s client=%s:%s",
        "?",
        getattr(_client, "host", "?"),
        getattr(_client, "port", "?"),
    )
    conv_id = ""  
    if _AUTO_RESUME_PENDING and _auto_resume_enabled(load_config()):
        _resume_task = asyncio.create_task(_auto_resume_pending_turns(websocket, _turn_tasks))
        _turn_tasks.add(_resume_task)
        _resume_task.add_done_callback(_turn_tasks.discard)
    try:
        while True:
            try:
                msg = await websocket.receive_json()
            except WebSocketDisconnect:
                raise
            except Exception as _recv_e:
                
                
                
                
                
                from backend.core.context import is_disconnect_error

                if is_disconnect_error(_recv_e):
                    
                    
                    
                    
                    logger.info(
                        "chat_fsm: receive 断线归一（原始异常）conv=%s err=%s",
                        conv_id or "?", str(_recv_e)[:200],
                    )
                    raise WebSocketDisconnect(code=1000) from _recv_e
                raise
            mtype = msg.get("type")
            
            
            
            
            if route_turn_message(msg):
                continue
            if mtype == "side_chat":
                _side_conv = str(msg.get("conversation_id") or "")
                _side_req = str(msg.get("req_id") or "")
                _side_proj_info, _side_workspace = _resolve_conv_project(_side_conv)
                _side_task = asyncio.create_task(
                    run_side_chat(
                        websocket,
                        msg,
                        memory,
                        llm_manager,
                        _load_conv_config(_side_conv),
                        store,
                        workspace=_side_workspace,
                    )
                )
                _turn_tasks.add(_side_task)
                _side_task.add_done_callback(_turn_tasks.discard)
                if _side_conv and _side_req:
                    _register_side_chat_task(f"{_side_conv}:{_side_req}", _side_task)
                continue
            if mtype == "side_chat_stop":
                _stop_key = f"{msg.get('conversation_id') or ''}:{msg.get('req_id') or ''}"
                _stop_task = _side_chat_tasks.pop(_stop_key, None)
                if _stop_task is not None and not _stop_task.done():
                    _stop_task.cancel()
                continue
            if mtype == "stop":
                
                
                
                
                
                
                
                
                
                
                conv_id = msg.get("conversation_id")
                if conv_id and store is not None and store.exists(conv_id):
                    _lock = store.get_conv_lock(conv_id)
                    try:
                        await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
                    except asyncio.TimeoutError:
                        pass
                    else:
                        try:
                            store.update_field(conv_id, "stop_requested", True)
                            try:
                                _st = store.load(conv_id)
                                if (_st is not None
                                        and not getattr(_st, "turn_done", False)
                                        and not getattr(_st, "gate", None)
                                        and not getattr(_st, "abort_reason", None)):
                                    _st.abort_reason = "user"
                                    store.save(_st)
                                    logger.info(
                                        "chat_fsm: conv=%s 假死残留态复位（stop 落库时 turn_done=0 且无 gate/abort）",
                                        conv_id,
                                    )
                                    await emit(websocket, {
                                        "type": "pipeline_abort",
                                        "conversation_id": conv_id,
                                        "abort_reason": "user",
                                        "cost_total": getattr(_st, "cost_total", 0.0) or 0.0,
                                    })
                            except Exception as _e:
                                logger.warning("chat_fsm: stop 分支假死态复位失败: %s", _e)
                        finally:
                            _lock.release()
                continue
            if mtype == "delete_message":
                _del_conv = str(msg.get("conversation_id") or "")
                _del_cid = str(msg.get("client_msg_id") or "").strip()
                _del_n = 0
                if _del_conv and _del_cid and memory is not None:
                    try:
                        _del_n = memory.delete_message_by_client_id(_del_conv, _del_cid)
                        if _del_n:
                            logger.info(
                                "chat_fsm: delete_message conv=%s client_msg_id=%s 删除 %d 条",
                                _del_conv, _del_cid, _del_n,
                            )
                    except Exception as _del_e:
                        logger.warning(
                            "chat_fsm: delete_message 失败 conv=%s client_msg_id=%s err=%s",
                            _del_conv, _del_cid, _del_e,
                        )
                continue
            if mtype == "manual_fold":
                
                await _handle_manual_fold(websocket, msg)
                continue
            if mtype == "experience_reshape":
                await _handle_experience_reshape(websocket, msg)
                continue
            if mtype == "set_budget":
                
                await _handle_set_budget(websocket, msg.get("conversation_id"), msg.get("budget"))
                continue
            if mtype == "evolve_restart_result":
                
                
                _result = str(msg.get("result") or "").strip()
                _conv_id = str(msg.get("conversation_id") or "")
                logger.info("evolve_restart_result: conv=%s result=%s", _conv_id, _result)
                continue
            if mtype == "set_role":
                await _handle_set_role(websocket, msg)
                continue
            if mtype == "reset_role":
                await _handle_reset_role(websocket, msg)
                continue
            if mtype in ("steer", "steer_interrupt"):
                
                
                
                
                
                
                _sc_content = (msg.get("content") or "").strip()
                if not _sc_content:
                    continue
                await emit(websocket, {
                    "type": "steer_requeue",
                    "conversation_id": str(msg.get("conversation_id") or ""),
                    "content": _sc_content,
                    "id": str(msg.get("id") or ""),
                })
                continue
            if mtype == "resume":
                
                
                
                
                
                
                if not msg.get("conversation_id"):
                    await emit(websocket, {"type": "error", "content": "缺少会话 id，无法续跑", "conversation_id": ""})
                    continue
                msg = {**msg, "type": "chat", "_resume": True, "content": "继续执行"}
                
            if mtype not in ("chat", "send"):
                continue

            
            
            
            _turn_task = asyncio.create_task(_run_chat_turn(websocket, msg))
            _turn_tasks.add(_turn_task)
            _turn_task.add_done_callback(_turn_tasks.discard)
            continue

    except WebSocketDisconnect as e:
        
        
        
        
        
        
        logger.warning(
            "chat_fsm: WS 断开（WebSocketDisconnect）code=%s conv=%s "
            "（1000=前端正常关；1001=going away/uvicorn ping 超时；1006=网络层/进程死；1011=后端异常关）",
            getattr(e, "code", "?"), conv_id or "?",
        )
        try:
            from backend.metrics import count_disconnect
            count_disconnect()
        except Exception:
            pass
    except Exception as e:
        from backend.core.context import is_disconnect_error

        if is_disconnect_error(e):
            
            
            
            
            
            logger.warning(
                "chat_fsm: WS 断开（send RuntimeError 归一，双保险）conv=%s err=%s",
                conv_id or "?", str(e)[:200],
            )
            try:
                from backend.metrics import count_disconnect
                count_disconnect()
            except Exception:
                pass
            return
        logger.exception("chat_fsm error: %s", e)
        
        
        
        
        try:
            await emit(websocket, {
                "type": "error",
                "conversation_id": conv_id,
                "content": f"内部错误: {e}",
            })
        except Exception:
            pass
        if conv_id:
            try:
                await emit(websocket, {
                    "type": "pipeline_abort",
                    "conversation_id": conv_id,
                    "abort_reason": "internal_error",
                })
            except Exception:
                pass
            
            
            
            
            
            try:
                if store is not None and store.exists(conv_id):
                    _lock = store.get_conv_lock(conv_id)
                    try:
                        await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
                    except asyncio.TimeoutError:
                        pass
                    else:
                        try:
                            _st = store.load(conv_id)
                            if _st is not None and not getattr(_st, "turn_done", False):
                                _st.abort_reason = "internal_error"
                                store.save(_st)
                        except Exception:
                            pass
                        finally:
                            _lock.release()
            except Exception:
                pass
        
        
        
        
        
        
        try:
            _close_reason = f"internal_error: {e}"[:120]
            await websocket.close(code=1011, reason=_close_reason)
        except Exception:
            pass
    finally:
        
        
        
        
        
        if _turn_tasks:
            await asyncio.sleep(0)
            for _t in list(_turn_tasks):
                if not _t.done():
                    _t.cancel()
            await asyncio.gather(*_turn_tasks, return_exceptions=True)
        
        
        
        
        
        
        try:
            if conv_id and store is not None and store.exists(conv_id):
                _lock = store.get_conv_lock(conv_id)
                try:
                    await asyncio.wait_for(_lock.acquire(), timeout=SUPPLEMENT_LOCK_TIMEOUT_S)
                except asyncio.TimeoutError:
                    pass
                else:
                    try:
                        _st = store.load(conv_id)
                        if (_st is not None
                                and not getattr(_st, "turn_done", False)
                                and not getattr(_st, "gate", None)
                                and not getattr(_st, "abort_reason", None)):
                            _st.abort_reason = "disconnect"
                            store.save(_st)
                            logger.info(
                                "chat_fsm: conv=%s 断线兜底收尾（置 abort_reason=disconnect）",
                                conv_id,
                            )
                    except Exception as _e:
                        logger.debug("chat_fsm: 断线兜底收尾失败: %s", _e)
                    finally:
                        _lock.release()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
