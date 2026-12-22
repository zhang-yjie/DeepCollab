import asyncio
import contextvars
import logging
import os
import uuid

logger = logging.getLogger(__name__)

ws_var: contextvars.ContextVar = contextvars.ContextVar("ws", default=None)
llm_manager_var: contextvars.ContextVar = contextvars.ContextVar("llm_manager", default=None)
memory_var: contextvars.ContextVar = contextvars.ContextVar("memory", default=None)
config_var: contextvars.ContextVar = contextvars.ContextVar("config", default=None)
parent_conv_id_var: contextvars.ContextVar = contextvars.ContextVar("parent_conv_id", default=None)
project_id_var: contextvars.ContextVar = contextvars.ContextVar("project_id", default=None)
workspace_var: contextvars.ContextVar = contextvars.ContextVar("workspace", default=None)

reasoning_effort_var: contextvars.ContextVar = contextvars.ContextVar("reasoning_effort", default="")

subtask_authorization_var: contextvars.ContextVar = contextvars.ContextVar(
    "subtask_authorization", default=None
)

subtask_task_id_var: contextvars.ContextVar = contextvars.ContextVar(
    "subtask_task_id", default=""
)

fsm_state_var: contextvars.ContextVar = contextvars.ContextVar("fsm_state", default=None)
fsm_ctx_var: contextvars.ContextVar = contextvars.ContextVar("fsm_ctx", default=None)


cancel_event_var: contextvars.ContextVar = contextvars.ContextVar("cancel_event", default=None)


tool_cancel_var: contextvars.ContextVar = contextvars.ContextVar("tool_cancel", default=None)


class _CombinedCancel:
    __slots__ = ("_events",)

    def __init__(self, *events) -> None:
        self._events = events

    def is_set(self) -> bool:
        return any(ev is not None and ev.is_set() for ev in self._events)


def combined_cancel(turn_event, tool_event=None):
    tc = tool_event if tool_event is not None else tool_cancel_var.get()
    if tc is None:
        return turn_event
    return _CombinedCancel(turn_event, tc)


granted_dirs_var: contextvars.ContextVar = contextvars.ContextVar("granted_dirs", default=None)


denied_dirs_var: contextvars.ContextVar = contextvars.ContextVar("denied_dirs", default=None)


# 授权/拒绝目录改为 per-conv 模块级存储（v3.72）：ContextVar 会被 asyncio.create_task
# 拷贝快照，并行只读工具任务看不到另一任务刚写入的已授权目录 → 同一目录每轮重复弹窗。
# 模块级 dict 按 conv 隔离，跨任务可见、跨 role turn 保留（reset_turn_state 按 conv 清理）。
_conv_granted_dirs: dict[str, set] = {}
_conv_denied_dirs: dict[str, set] = {}
_conv_deliverables: dict[str, set] = {}


def _conv_key() -> str:
    """当前请求上下文对应的会话标识；无会话上下文用全局 fallback（_global）。"""
    return parent_conv_id_var.get() or "_global"


temp_files_var: contextvars.ContextVar = contextvars.ContextVar("temp_files", default=None)

temp_dir_var: contextvars.ContextVar = contextvars.ContextVar("temp_dir", default="")
temp_scope_var: contextvars.ContextVar = contextvars.ContextVar("temp_scope", default="")
temp_turn_var: contextvars.ContextVar = contextvars.ContextVar("temp_turn", default="")

generated_images_var: contextvars.ContextVar = contextvars.ContextVar("generated_images", default=None)
generated_videos_var: contextvars.ContextVar = contextvars.ContextVar("generated_videos", default=None)


memory_notes_cache_var: contextvars.ContextVar = contextvars.ContextVar("memory_notes_cache", default=None)



role_overrides_cache_var: contextvars.ContextVar = contextvars.ContextVar("role_overrides_cache", default=None)


def load_role_overrides(memory, conv_id: str) -> dict:
    """读取会话级角色覆盖（turn 级缓存：同一 turn 内多次调用只读一次 SQLite）。

    结构：{role: {provider_id?, model?, reasoning_effort?}}；无覆盖返回空 dict。
    缓存由 reset_turn_state() 在每条用户消息开始时清空（REST 保存的新值
    在下一条消息生效）。
    """
    cached = role_overrides_cache_var.get()
    if cached is not None:
        return cached
    if not conv_id or memory is None:
        return {}
    try:
        overrides = memory.get_role_overrides(conv_id) or {}
    except Exception:
        overrides = {}
    if not isinstance(overrides, dict):
        overrides = {}
    role_overrides_cache_var.set(overrides)
    return overrides


def session_role_overrides() -> dict:
    """当前请求上下文的会话级角色覆盖（主动装载）。

    与 load_role_overrides 的差别：缓存为空时用请求上下文里的 memory + 会话 id
    主动查库装载，而不是直接返回空 dict——调用方可能在 reset_turn_state() 之后、
    任何一次 load_role_overrides 之前取值（识图判定即此情形），此时只读缓存会
    读到空覆盖，与后续消息组装读到的覆盖不一致。
    """
    try:
        return load_role_overrides(memory_var.get(), parent_conv_id_var.get() or "")
    except Exception:
        return {}


def resolve_role_credentials_live(config_snapshot: dict | None = None, role: str = "worker"):
    """按当前请求上下文解析指定角色的 LLM 凭证（后台调用：压缩摘要/事实提取）。

    优先级：config_var 最新配置（turn 内热生效，运行中改角色配置即生效）>
    构造期快照 config_snapshot；会话级 role_overrides[role] 的 provider_id/model
    覆盖优先于全局 roles[role]（覆盖后重解析 provider 凭据，与
    subtask_tool._resolve_role_credentials 同语义）；roles[role] 未配置回退
    roles.main；顶层 model/api_key/base_url 特设配置最高优先（测试/生产兼容）。
    返回 (cfg, model, api_key, base_url, api_format, provider_id)。
    """
    from backend.llm.providers import resolve_llm_credentials, resolve_provider_credentials

    cfg = config_var.get() or config_snapshot or {}
    model, api_key, base_url, api_format, provider_id = resolve_llm_credentials(cfg, role=role)
    ov = (role_overrides_cache_var.get() or {}).get(role) or {}
    if str(ov.get("provider_id") or "").strip() or str(ov.get("model") or "").strip():
        provider_id = str(ov.get("provider_id") or "").strip() or provider_id
        model = str(ov.get("model") or "").strip() or model
        model, api_key, base_url, api_format = resolve_provider_credentials(
            cfg.get("providers", []) or [],
            provider_id,
            model,
            fallback_api_key="",
            fallback_base_url="https://api.deepseek.com/v1",
            fallback_api_format="chat_completions",
        )
    return cfg, model, api_key, base_url, api_format, provider_id













_permission_events: dict[str, dict[str, asyncio.Event]] = {}
_permission_allowed: dict[str, dict[str, bool]] = {}


# 并发权限等待（v3.72）：per-conv 的 {request_id: event} 映射，支持同一会话多个
# 只读工具并发请求外部访问权限，不再"单 pending 挤占"（旧实现新请求会把旧请求
# 强制置为拒绝，导致用户批准的是最后一个弹窗、被挤占工具却收到"用户拒绝"）。




_AUTO_AUTHORIZE_EXEMPT_TOOLS = {"command"}







YOLO_EXEMPT_COMMAND_PATTERNS: tuple[str, ...] = (
    "git checkout --", "git checkout .", "git checkout -f",
    "git restore", "git switch -f", "git switch --force",
    "git stash drop", "git stash clear",
)


def is_yolo_exempt_command(command: str) -> bool:
    """命令是否命中 Yolo 例外（丢弃工作区改动类）——大小写不敏感子串匹配。"""
    low = (command or "").lower().strip()
    if not low:
        return False
    return any(p in low for p in YOLO_EXEMPT_COMMAND_PATTERNS)


PERMISSION_MODES: tuple[str, ...] = ("plan", "yolo")

DEFAULT_PERMISSION_MODE = "yolo"


def normalize_permission_mode(raw) -> str:
    """权限模式归一化：plan/yolo 原样返回，其余非空值（存量 ask/auto 与非法值）归一到 plan，空值返回空串。"""
    if raw is None:
        return ""
    s = str(raw).strip().lower()
    if not s:
        return ""
    return s if s in PERMISSION_MODES else "plan"


def resolve_permission_mode(cfg) -> str:
    """两档权限模式解析（顶栏「权限」下拉 + 设置面板保存白名单）：

    - plan = 计划（只读）：只聊天 + 全量只读工具（read/web），无写权限
             （write/command 工具不注入；防御层写访问 fail-closed 拒绝）；
    - yolo = 完全免确认（默认）：文件与命令免确认执行；dangerous 黑名单仍 fail-closed
             直接拒绝，丢弃工作区改动类命令仍需用户确认。

    未设置（缺字段/空串）回落默认档 yolo；存量 ask/auto 等已下线档位与非法值读时
    归一到 plan（不改写配置与库）。旧字段 auto_authorize 不再参与解析。
    """
    cfg = cfg or {}
    return normalize_permission_mode(cfg.get("permission_mode")) or DEFAULT_PERMISSION_MODE




denied_commands_var: contextvars.ContextVar = contextvars.ContextVar("denied_commands", default=None)


def is_command_denied(command: str) -> bool:
    """检查命令是否已被用户拒绝（精确匹配去除首尾空白）。"""
    s = denied_commands_var.get()
    if not s:
        return False
    return (command or "").strip() in s


def record_denied_command(command: str) -> None:
    """登记一条被用户拒绝的命令（同 turn 内相同命令不再弹窗）。"""
    s = denied_commands_var.get()
    if s is None:
        s = set()
    s = set(s)
    s.add((command or "").strip())
    denied_commands_var.set(s)


def is_command_auto_allowed(command: str, cfg: dict | None) -> bool:
    """自动模式（用户已确认决策 §9.8）：命中 config.command_allow_prefixes 的命令免批准。

    前缀按 token 边界匹配（opencode 命令前缀 arity 粒度）：保存 `npm run *` 即存储
    `npm run`，匹配 `npm run build` / `npm run dev`；保存整条 `pytest tests/x.py` 则
    仅匹配该整条。`*` 结尾等价无 `*`（忽略尾随 `*`）。空配置/空命令 → False。
    """
    cmd = (command or "").strip()
    if not cmd:
        return False
    prefixes = []
    try:
        prefixes = (cfg or {}).get("command_allow_prefixes") or []
    except Exception:
        prefixes = []
    for p in prefixes:
        p = str(p or "").strip().rstrip("*").strip()
        if not p:
            continue
        
        if cmd == p or cmd.startswith(p + " ") or cmd.startswith(p + "/"):
            return True
    return False


def _path_under_dir(full_path: str, dir_path: str) -> bool:
    """判断 full_path 是否在 dir_path 目录或其子目录下（前缀匹配，路径归一化）。"""
    try:
        full = os.path.abspath(full_path)
        d = os.path.abspath(dir_path)
        common = os.path.commonpath([full, d])
        return common == d
    except ValueError:
        return False


def is_path_granted(full_path: str) -> bool:
    """检查路径是否已被授权（在已授权目录前缀内）。供 _require_access 调用。"""
    granted = _conv_granted_dirs.get(_conv_key())
    if not granted:
        return False
    return any(_path_under_dir(full_path, d) for d in granted)


def record_granted_dir(full_path: str) -> None:
    """把 full_path 所在目录（或其本身若是目录）登记到已授权目录集合。"""
    key = _conv_key()
    s = _conv_granted_dirs.get(key)
    if s is None:
        s = set()
    s = set(s)

    target_dir = full_path if os.path.isdir(full_path) else os.path.dirname(full_path)
    if target_dir:
        s.add(os.path.abspath(target_dir))
    _conv_granted_dirs[key] = s


def is_path_denied(full_path: str) -> bool:
    """检查路径是否已被拒绝（在已拒绝目录前缀内）。供 _require_access 调用。"""
    denied = _conv_denied_dirs.get(_conv_key())
    if not denied:
        return False
    return any(_path_under_dir(full_path, d) for d in denied)


def record_denied_dir(full_path: str) -> None:
    """把 full_path 所在目录（或其本身若是目录）登记到已拒绝目录集合。
    用户拒绝后调用，后续同目录及其子路径的直接拒绝，不再弹窗。"""
    key = _conv_key()
    s = _conv_denied_dirs.get(key)
    if s is None:
        s = set()
    s = set(s)
    target_dir = full_path if os.path.isdir(full_path) else os.path.dirname(full_path)
    if target_dir:
        s.add(os.path.abspath(target_dir))
    _conv_denied_dirs[key] = s


async def request_external_access(tool_name: str, path: str, message_override: str | None = None) -> bool:
    """向用户请求工作区外访问/命令执行权限。返回 True 表示允许，False 表示拒绝/超时。

    tool_name + path 组合决定弹窗文案：
    - 路径访问（file_read 等）：path 为文件/目录路径；
    - 命令执行（command，SEC-3 阶段 1）：path 为命令文本，message_override 可覆盖
      「访问路径」文案为「执行命令」语义。
    """
    from backend.tools.base import strip_tool_prefix

    tool_name = strip_tool_prefix(tool_name)

    conv_id = parent_conv_id_var.get()
    if not conv_id:
        
        return False

    # 子会话不能直接向用户弹权限框。把请求记录给主链路，由主模型调用
    # request_confirm 后将用户决定作为下一次语义工具调用的参数传回。
    try:
        from backend.orchestration.delegate import subtask_role_var
        if subtask_role_var.get():
            # v3.75 方案A：yolo 模式下子会话继承主模型权限——主模型已免确认，
            # 子会话不应再产生 authorization_request 往返（此前子会话分支先于
            # yolo 判断短路，子会话永远 blocked → 主模型再向用户 request_confirm，
            # 多一跳；且 read_large_file/batch_run 等无 authorization 参数的语义
            # 工具连带授权重调的位置都没有）。yolo 直接放行，plan/ask/auto 不变。
            if resolve_permission_mode(config_var.get() or {}) == "yolo":
                return True
            auth = subtask_authorization_var.get()
            if (
                isinstance(auth, dict)
                and auth.get("approved") is True
                and auth.get("tool") == tool_name
                and str(auth.get("path") or "") == str(path or "")
            ):
                return True
            subtask_authorization_var.set({
                "tool": tool_name,
                "path": path,
                "message": message_override or (
                    f"子会话请求使用工具 {tool_name} 访问/执行：{path}"
                ),
            })
            return False
    except Exception:
        pass

    # P-1 修复：conv_id/ws 检查移到子会话分支之后——ws=None 的子会话此前被
    # 提前 return 挡住，yolo 继承与授权协议永远走不到。
    if not conv_id:
        return False
    ws = ws_var.get()
    if not ws:
        return False

    
    
    
    
    cfg = config_var.get() or {}
    mode = resolve_permission_mode(cfg)
    if mode == "yolo":
        
        if tool_name == "command" and is_yolo_exempt_command(path):
            logger.info("request_external_access: conv=%s yolo 例外命令需确认: %s",
                        conv_id, (path or "")[:120])
        else:
            return True
    if mode == "plan":
        
        
        from backend.tools import tool_registry

        _t = tool_registry.get(tool_name)
        _perms = getattr(_t, "permissions", {"read"}) if _t is not None else {"read"}
        if "write" in _perms or "command" in _perms:
            return False
        return True
    if mode == "auto" and tool_name not in _AUTO_AUTHORIZE_EXEMPT_TOOLS:
        return True

    
    
    # v3.72：per-conv 多 pending 并发（request_id 维度），不再"新请求挤占旧请求"。
    # 每个工具调用独立注册自己的 event/request_id，前端按队列依次弹窗、按 request_id
    # 精确响应；互不干扰。超时/拒绝才会 record_denied_dir。
    event = asyncio.Event()
    request_id = uuid.uuid4().hex
    conv_events = _permission_events.setdefault(conv_id, {})
    conv_allowed = _permission_allowed.setdefault(conv_id, {})
    conv_events[request_id] = event
    conv_allowed[request_id] = False

    try:
        if message_override is not None:
            message = message_override
        elif tool_name == "command":
            message = f"工具 command 请求执行命令: {path}，是否允许？（只读命令免确认，非只读命令需用户批准）"
        else:
            message = f"工具 {tool_name} 尝试访问工作区外的路径: {path}，是否允许？"
        
        
        if tool_name == "command" and is_yolo_exempt_command(path):
            message = (
                f"{message}\n\n"
                "⚠️ 高风险：该命令会丢弃未提交的文件改动（git checkout -- / restore / "
                "stash drop 等），执行后未提交的修改将被覆盖或删除，且不可恢复。"
            )
        
        
        from backend.orchestration.emit import emit
        await emit(ws, {
            "type": "permission_prompt",
            "conversation_id": conv_id,
            "request_id": request_id,
            "tool": tool_name,
            "path": path,
            "message": message,
        })
        try:
            await asyncio.wait_for(event.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass
        allowed = conv_allowed.get(request_id, False)
        if not allowed:
            record_denied_dir(path)
        return allowed
    finally:
        conv_events.pop(request_id, None)
        conv_allowed.pop(request_id, None)
        if not conv_events:
            _permission_events.pop(conv_id, None)
        if not conv_allowed:
            _permission_allowed.pop(conv_id, None)


def is_disconnect_error(e: BaseException) -> bool:
    """判断异常是否为「WebSocket 连接断开」（S-1 统一断线识别）。

    starlette 在连接已关闭后 send 抛的是 RuntimeError（如
    "Unexpected ASGI message 'websocket.send', after sending 'websocket.close'"），
    而不是 WebSocketDisconnect——若不识别会被各层 except Exception 当成业务异常
    （误落 ABORT(llm_error)/ABORT(error)、清理序列不执行）。fsm/role_runner/main
    三处统一用本函数归一为断线路径。
    """
    from starlette.websockets import WebSocketDisconnect
    if isinstance(e, WebSocketDisconnect):
        return True
    if isinstance(e, RuntimeError):
        msg = str(e)
        
        
        
        
        
        
        
        
        
        
        if (
            "Unexpected ASGI message" in msg
            or 'Cannot call "send" once a close' in msg
            or 'Cannot call "receive" once a disconnect' in msg
            or "WebSocket is not connected" in msg
        ):
            return True
    return False


def resolve_permission(allowed: bool, conv_id: str | None = None, request_id: str | None = None) -> None:
    """由消息监听器调用，解析待处理的权限请求。

    conv_id 用于多连接并发场景下定位到正确的 pending 事件。单连接时可不传，
    但多 ws 并发时前端必须在 permission_response 里回带 conversation_id，否则无法定位。

    SEC-2 / v3.72：request_id 为一次性请求标识——per-conv 允许并发多个 pending，
    每个 pending 有独立 request_id；此处按 request_id 精确唤醒对应事件。request_id
    缺失/不匹配只丢弃该条响应，不影响其它 pending（旧实现单值挤占已废除）。
    """
    if not conv_id:
        if len(_permission_events) == 1:
            conv_id = next(iter(_permission_events))
        else:
            return  

    conv_events = _permission_events.get(conv_id)
    if not conv_events:
        return

    if not request_id:
        logger.warning(
            "resolve_permission: conv=%s 缺少 request_id → 丢弃（有 %d 个 pending）",
            conv_id, len(conv_events),
        )
        return
    event = conv_events.get(request_id)
    if event is None:
        logger.warning(
            "resolve_permission: conv=%s request_id=%s 无匹配 pending（当前 %d 个）→ 丢弃",
            conv_id, request_id, len(conv_events),
        )
        return
    _permission_allowed.setdefault(conv_id, {})[request_id] = allowed
    event.set()  


def set_request_context(
    *,
    ws=None,
    llm_manager=None,
    memory=None,
    config=None,
    parent_conv_id=None,
    project_id=None,
    workspace=None,
    reasoning_effort="",
):
    if ws is not None:
        ws_var.set(ws)
    if llm_manager is not None:
        llm_manager_var.set(llm_manager)
    if memory is not None:
        memory_var.set(memory)
    if config is not None:
        config_var.set(config)
    if parent_conv_id is not None:
        parent_conv_id_var.set(parent_conv_id)
    if project_id is not None:
        project_id_var.set(project_id)
    if workspace is not None:
        workspace_var.set(workspace)
    reasoning_effort_var.set(reasoning_effort or "")
    
    
    
    


def reset_turn_state() -> None:
    """turn 级状态重置（D6）：一条用户消息开始时调用一次。

    重置授权/拒绝目录、临时文件、交付物。turn 内各 fsm 步骤
    （run_role_turn）之间保留这些状态：外部目录授权一次后同轮后续步骤免询问，
    临时文件登记到本 turn 结束，交付物声明跨步骤累积。
    """
    temp_files_var.set(set())
    generated_images_var.set([])
    generated_videos_var.set([])
    granted_dirs_var.set(set())
    denied_dirs_var.set(set())
    denied_commands_var.set(set())
    memory_notes_cache_var.set({})
    role_overrides_cache_var.set(None)
    temp_dir_var.set("")
    temp_scope_var.set("")
    temp_turn_var.set("")
    # v3.72：per-conv 授权/拒绝目录随 turn 清空（跨 role turn 保留，跨 turn 重置）
    key = parent_conv_id_var.get() or "_global"
    _conv_granted_dirs.pop(key, None)
    _conv_denied_dirs.pop(key, None)
    _conv_deliverables.pop(key, None)


def begin_turn_temp_dir(conv_id: str = "", workspace: str = "", instance_id: str = "",
                        turn_key: str = "") -> str:
    """为本轮建临时目录并写入上下文：<工作区>/.deepcollab/temp/<scope>/<turn>。

    普通对话每轮一个 turn 子目录，建新目录时清掉同会话的旧轮目录；
    技能实例内 scope=实例 id，目录由实例结束时整目录回收。
    """
    from backend.core import temp_manifest

    path, scope, turn = temp_manifest.begin_turn_temp(
        workspace or workspace_var.get() or "",
        conv_id or parent_conv_id_var.get() or "",
        instance_id=instance_id,
        turn_key=turn_key,
    )
    temp_dir_var.set(path)
    temp_scope_var.set(scope)
    temp_turn_var.set(turn)
    return path


def get_turn_temp_dir() -> str:
    return temp_dir_var.get() or ""


def record_temp_files(paths, tool: str = "", turn=None) -> int:
    """批量登记本次 turn 新生成的临时文件（一次落盘 + 一次 fsync）。返回写入条数。

    单条命令可产出成百上千个文件，逐条登记会逐条 fsync；清理端只依赖清单内容，
    不依赖写入次数，故按批合并。
    """
    s = set(temp_files_var.get() or set())
    items: list = []
    for path in paths or ():
        raw = str(path or "").strip()
        if not raw:
            continue
        full = os.path.abspath(raw)
        if full in s:
            continue
        s.add(full)
        items.append(full)
    if not items:
        return 0
    temp_files_var.set(s)
    try:
        from backend.core import temp_manifest

        return temp_manifest.record_many(
            items,
            conv_id=parent_conv_id_var.get(),
            kind=temp_manifest.KIND_TEMP,
            tool=tool,
            workspace=workspace_var.get() or "",
            turn=turn,
        )
    except Exception:
        return 0


def record_temp_file(path: str, tool: str = "", turn=None) -> None:
    """把写入类工具创建的绝对路径登记到本次 turn 的集合，并落盘会话清单（跨重启可读）。"""
    record_temp_files([path], tool=tool, turn=turn)


def record_generated_image(rel_path: str) -> None:
    """登记本轮 image_generate 工具产出的图片相对路径（uploads/{conv_id}/{name}）。

    turn 级累积（reset_turn_state 清空）；_finish_turn 落库 assistant 消息时
    读取并随消息持久化 + done 事件下发前端渲染。
    """
    p = str(rel_path or "").strip()
    if not p:
        return
    cur = generated_images_var.get()
    lst = list(cur) if cur else []
    if p not in lst:
        lst.append(p)
    generated_images_var.set(lst)


def get_generated_images() -> list:
    return list(generated_images_var.get() or [])


def record_generated_video(rel_path: str) -> None:
    p = str(rel_path or "").strip()
    if not p:
        return
    cur = generated_videos_var.get()
    lst = list(cur) if cur else []
    if p not in lst:
        lst.append(p)
    generated_videos_var.set(lst)


def get_generated_videos() -> list:
    return list(generated_videos_var.get() or [])


def record_deliverable(path: str) -> None:
    """把模型声明的交付物路径登记到集合。"""
    full = os.path.abspath(path)
    _conv_deliverables.setdefault(_conv_key(), set()).add(full)
    try:
        from backend.core import temp_manifest

        temp_manifest.record(
            full,
            conv_id=parent_conv_id_var.get(),
            kind=temp_manifest.KIND_DELIVERABLE,
            tool="declare_deliverables",
            workspace=workspace_var.get() or "",
        )
    except Exception:
        pass


def get_temp_files() -> set:
    return set(temp_files_var.get() or set())


def get_deliverables() -> set:
    return set(_conv_deliverables.get(_conv_key(), set()))
