import asyncio
import collections
import logging
import os
import signal
import sys
import threading
import time

from backend.tools.base import Tool, ToolResult
from backend.core.context import (
    workspace_var, cancel_event_var, config_var, parent_conv_id_var, ws_var,
    is_command_denied, record_denied_command, is_command_auto_allowed,
    record_temp_files, combined_cancel,
)
from backend.orchestration.assertion import check_dangerous, is_readonly_command

logger = logging.getLogger(__name__)

MAX_OUTPUT_LENGTH = 50000

_DEFAULT_TOTAL_TIMEOUT = 1800
_DEFAULT_IDLE_TIMEOUT = 120
_DEFAULT_STAGNANT_WINDOW_S = 60
_DEFAULT_STAGNANT_MIN_LINES = 10
_DEFAULT_STAGNANT_MIN_BYTES = 4096
_DEFAULT_TOTAL_HARD_MAX = 7200
_DEFAULT_STALL_KILL_S = 600
_DEFAULT_PROGRESS_INTERVAL_S = 10
_POLL_INTERVAL = 0.25

_SNAPSHOT_SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".deepcollab",
    ".venv", "venv", "env", ".idea", ".vscode", ".pytest_cache", ".mypy_cache",
    "dist", "build", "target", "out", ".next", ".nuxt", ".tox", "coverage", ".cache",
}
_SNAPSHOT_MAX_SUBTREE_FILES = 5000
_SNAPSHOT_MAX_PRUNED_SUBTREES = 3
_SNAPSHOT_MAX_DEPTH = 24


def _snapshot_enabled(cfg: dict) -> bool:
    v = ((cfg or {}).get("guards") or {}).get("command_temp_snapshot")
    return True if v is None else bool(v)


def _norm_rel(raw) -> str:
    return str(raw or "").strip().replace("/", "\\").strip("\\").lower()


def _snapshot_skip_prefixes(cfg: dict) -> tuple:
    raw = ((cfg or {}).get("guards") or {}).get("snapshot_skip_prefixes")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return ()
    return tuple(p for p in (_norm_rel(v) for v in raw) if p)


def _rel_matches_prefix(rel: str, prefixes: tuple) -> bool:
    """相对路径是否命中跳过前缀（按路径边界匹配，scripts/.portable 不命中 .portable_backup）。"""
    if not prefixes:
        return False
    r = _norm_rel(rel)
    return any(r == p or r.startswith(p + "\\") for p in prefixes)


def _walk_workspace(ws: str, cfg: dict | None = None):
    """扫描工作区文件快照，返回 (found, complete)。

    found = {normcase 绝对路径: 真实路径}；complete=False 表示扫描不完整
    （深度到顶、目录不可读、或子树超出预算被剪）。不完整时仍返回已扫到的部分：
    调用方按此做 diff，多登记由清理端的交付物声明、成果扩展名、git 跟踪、龄期
    四道过滤兜住；漏登记才是垃圾堆积的成因。

    预算按子树计：单棵子树累计文件数超过 _SNAPSHOT_MAX_SUBTREE_FILES 即剪掉该
    子树（打包残留、依赖目录不连累其余区域）；同一层可剪的子树数上限
    _SNAPSHOT_MAX_PRUNED_SUBTREES，超过则该层整体退出（防逐个下探多棵超大
    子树拖慢扫描）。最外层（depth=0）豁免这两条预算——工作区整体文件数超
    阈值时只是逐个剪掉超大子树，其余目录照常登记。
    剪枝方向安全：少登记只留垃圾，不会误删。

    guards.snapshot_skip_prefixes 可配相对路径前缀（如 scripts/.portable）精确
    排除目录，正斜杠与大小写不敏感。
    """
    root = os.path.abspath(str(ws or ""))
    if not os.path.isdir(root):
        return {}, False
    skip_prefixes = _snapshot_skip_prefixes(cfg or {})
    state = {"complete": True}

    def _scan(cur: str, rel: str, depth: int):
        """递归收集 cur 下文件；返回 (files, ok)，ok=False 表示本子树超预算被剪。"""
        files: dict = {}
        cost = 0
        pruned = 0
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except Exception:
            state["complete"] = False
            return files, True
        for entry in entries:
            name = entry.name
            rel_child = f"{rel}\\{name}" if rel else name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except Exception:
                continue
            if is_dir:
                if name.lower() in _SNAPSHOT_SKIP_DIRS:
                    continue
                if _rel_matches_prefix(rel_child, skip_prefixes):
                    continue
                if depth + 1 > _SNAPSHOT_MAX_DEPTH:
                    state["complete"] = False
                    continue
                sub, ok = _scan(entry.path, rel_child, depth + 1)
                if ok:
                    files.update(sub)
                    cost += len(sub)
                else:
                    state["complete"] = False
                    pruned += 1
                if depth > 0 and (cost > _SNAPSHOT_MAX_SUBTREE_FILES
                                  or pruned > _SNAPSHOT_MAX_PRUNED_SUBTREES):
                    return files, False
                continue
            files[os.path.normcase(entry.path)] = entry.path
            cost += 1
            if depth > 0 and cost > _SNAPSHOT_MAX_SUBTREE_FILES:
                return files, False
        return files, True

    found, _ok = _scan(root, "", 0)
    return found, state["complete"]


async def _prepare_baseline(ws: str, cfg: dict):
    """基线快照：扫描放子线程，避免大工作区阻塞事件循环（阻塞期间取消/停止收不到）。"""
    try:
        if not _snapshot_enabled(cfg):
            return None
        started = time.time()
        base, complete = await asyncio.to_thread(_walk_workspace, ws, cfg)
        return base, complete, started
    except Exception:
        return None


def _relocate_root_artifacts(ws: str, fresh: list) -> None:
    from backend.core import temp_manifest
    from backend.core.context import temp_scope_var, temp_turn_var

    scope = temp_scope_var.get() or ""
    turn = temp_turn_var.get() or ""
    if not scope or not turn:
        return
    root = os.path.normcase(os.path.abspath(ws))
    for path in fresh or ():
        try:
            full = os.path.abspath(str(path))
            if os.path.dirname(os.path.normcase(full)) != root:
                continue
            if not temp_manifest.is_temp_artifact_name(full):
                continue
            temp_manifest.relocate_temp_artifact(full, ws, scope, turn)
        except Exception:
            continue


async def _register_new_files(ws: str, baseline) -> list:
    """登记命令执行期间新出现的文件（快照 diff + mtime 双条件）。

    快照不完整同样登记——只用已扫到的部分做 diff，不整单放弃（旧实现遇不完整
    直接返回空，导致这类工作区的命令产物从不登记）。mtime 门槛抵消「两次扫描
    边界不一致」带来的误登记：只登记命令开始之后新写的文件，漏登记只留垃圾。
    """
    if not baseline:
        return []
    base, _complete, started = baseline
    after, _after_complete = await asyncio.to_thread(
        _walk_workspace, ws, config_var.get() or {})
    cutoff = started - 2.0
    fresh: list = []
    for norm, real in after.items():
        if norm in base:
            continue
        try:
            if os.path.getmtime(real) < cutoff:
                continue
        except OSError:
            continue
        fresh.append(real)
    if fresh:
        try:
            record_temp_files(fresh, tool="command")
        except Exception:
            pass
    _relocate_root_artifacts(ws, fresh)
    return fresh


def _child_env() -> dict:
    """子进程环境：继承父环境，Python 子进程强制不缓冲输出。"""
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _kill_proc(proc) -> None:
    """kill 兜底（忽略进程已结束）。"""
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def _kill_process_tree(proc) -> None:
    """S-8：杀进程树 + 有界等待。

    Windows：taskkill /T /F —— cmd /c 拉起的子进程（如 python 脚本）被连带终止，
    不再成孤儿继续写文件/耗资源（此前仅 proc.kill() 只杀 cmd.exe）。
    POSIX：killpg 杀整组（需 start_new_session=True 使子进程成为进程组长）。
    kill 后等待最多 5s，wait 卡死不阻塞调用方。
    """
    if proc.returncode is not None:
        return
    try:
        if sys.platform == "win32":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/pid", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(killer.wait(), timeout=3)
            except asyncio.TimeoutError:
                logger.warning("taskkill 超时 pid=%s", proc.pid)
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                _kill_proc(proc)
    except Exception as e:
        logger.warning("进程树终止失败 pid=%s: %s", proc.pid, e)
        _kill_proc(proc)
    
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except asyncio.TimeoutError:
        pass
    except ProcessLookupError:
        pass


async def _progress_runner(ws, conv_id: str, tool_call_id: str, state: dict,
                           interval_s: float) -> None:
    """执行期心跳：每 interval_s 推一次 tool_progress（已运行/最后输出/累计行数/告警）。"""
    from backend.orchestration.emit import emit
    try:
        while not state.get("finished"):
            await asyncio.sleep(max(1.0, float(interval_s)))
            if state.get("finished"):
                return
            payload = {
                "type": "tool_progress",
                "conversation_id": conv_id or "",
                "tool_call_id": tool_call_id,
                "name": "command",
                "elapsed_s": state.get("elapsed_s", 0.0),
                "last_output_ago_s": state.get("last_output_ago_s", 0.0),
                "lines": state.get("lines", 0),
                "bytes": state.get("bytes", 0),
                "warn": state.get("warn") or "",
                "warn_ago_s": state.get("warn_ago_s", 0.0),
                "stall_kill_s": state.get("stall_kill_s", 0),
            }
            try:
                await emit(ws, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.info("command 进度心跳推送中断（WS 可能断开）conv=%s", conv_id)
                return
    except asyncio.CancelledError:
        return


async def _collect_output(proc, total_timeout: int, idle_timeout: int, cancel_event,
                          stagnant_window_s: int = 0, stagnant_min_lines: int = 0,
                          stagnant_min_bytes: int = 0, stall_kill_s: int = 0,
                          state: dict | None = None):
    """流式收集 stdout/stderr，按「总时长 / 静默 / 进展停滞」三超时判定。

    返回 (status, stdout_bytes, stderr_bytes, stale_info)：
    - status=None：进程正常退出（两流均 EOF）
    - status="total"：总时长到（任务仍在运行，非卡死）
    - status="idle"：疑似静默卡死持续满 stall_kill_s 秒
    - status="stagnant"：疑似进展停滞持续满 stall_kill_s 秒
    - status="cancelled"：cancel_event 触发

    静默/停滞只是「疑似卡住」的软判据：命中先写 state["warn"]（前端展示告警、
    不终止执行），持续满 stall_kill_s 秒才终止。stall_kill_s=0 表示只告警不终止，
    此时由总时长兜底。vitest/pytest 包装脚本长时间零输出属正常慢任务，不应被
    软判据一刀切杀掉；反向的「每几十秒吐一行」的假活也不会因残余输出量高而漏判。
    """
    loop = asyncio.get_event_loop()
    started = loop.time()
    total_deadline = started + total_timeout if total_timeout and total_timeout > 0 else None
    idle = idle_timeout if idle_timeout and idle_timeout > 0 else None
    if (stagnant_window_s and stagnant_window_s > 0
            and stagnant_min_lines and stagnant_min_lines > 0
            and stagnant_min_bytes and stagnant_min_bytes > 0):
        stagn_window = stagnant_window_s
        stagn_min_lines = stagnant_min_lines
        stagn_min_bytes = stagnant_min_bytes
    else:
        stagn_window = stagn_min_lines = stagn_min_bytes = None
    last_io = started
    out_buf = bytearray()
    err_buf = bytearray()
    events = collections.deque()
    win_bytes = 0
    win_lines = 0
    total_bytes = 0
    total_lines = 0
    stall_since = None
    stall_reason = ""
    stale_info = {}
    if state is not None:
        state.update({
            "elapsed_s": 0.0, "last_output_ago_s": 0.0,
            "lines": 0, "bytes": 0, "warn": "", "warn_ago_s": 0.0,
            "idle_timeout_s": idle or 0, "stall_kill_s": stall_kill_s,
        })
    readers = {
        asyncio.ensure_future(proc.stdout.read(65536)): "stdout",
        asyncio.ensure_future(proc.stderr.read(65536)): "stderr",
    }
    status = None
    while readers:
        if cancel_event is not None and cancel_event.is_set():
            status = "cancelled"
            break
        now = loop.time()
        if stagn_window is not None:
            while events and now - events[0][0] > stagn_window:
                _, b0, l0 = events.popleft()
                win_bytes -= b0
                win_lines -= l0
        reason = ""
        if idle is not None and now - last_io >= idle:
            reason = "idle"
        elif (stagn_window is not None and now - started >= stagn_window
                and win_lines < stagn_min_lines and win_bytes < stagn_min_bytes):
            reason = "stagnant"
        if reason:
            if stall_since is None:
                stall_since = now
                stall_reason = reason
                logger.warning(
                    "command 疑似%s：已运行 %.0fs，%s",
                    "无输出" if reason == "idle" else "进展停滞",
                    now - started,
                    "仅告警不终止（stall_kill_s=0）" if stall_kill_s <= 0
                    else f"持续满 {stall_kill_s}s 未恢复将终止",
                )
            elif stall_kill_s > 0 and now - stall_since >= stall_kill_s:
                status = stall_reason
                stale_info = {
                    "reason": stall_reason,
                    "window_s": (idle or 0) if stall_reason == "idle" else (stagn_window or 0),
                    "lines": win_lines, "bytes": win_bytes,
                    "min_lines": stagn_min_lines or 0,
                    "min_bytes": stagn_min_bytes or 0,
                    "stalled_s": round(now - stall_since, 1),
                }
                break
        else:
            stall_since = None
            stall_reason = ""
        if state is not None:
            state.update({
                "elapsed_s": round(now - started, 1),
                "last_output_ago_s": round(now - last_io, 1),
                "lines": total_lines,
                "bytes": total_bytes,
                "warn": stall_reason,
                "warn_ago_s": round(now - stall_since, 1) if stall_since is not None else 0.0,
            })
        wait_for = _POLL_INTERVAL
        if total_deadline is not None:
            wait_for = min(wait_for, max(0.05, total_deadline - now))
        if idle is not None and stall_since is None:
            wait_for = min(wait_for, max(0.05, idle - (now - last_io)))
        if stall_since is not None and stall_kill_s > 0:
            wait_for = min(wait_for, max(0.05, stall_kill_s - (now - stall_since)))
        done, _ = await asyncio.wait(
            readers, timeout=wait_for, return_when=asyncio.FIRST_COMPLETED)
        now = loop.time()
        if not done:
            if total_deadline is not None and now >= total_deadline:
                status = "total"
                break
            continue
        for fut in done:
            which = readers.pop(fut)
            data = fut.result()
            if data:
                last_io = now
                n_lines = data.count(b"\n")
                events.append((now, len(data), n_lines))
                win_bytes += len(data)
                win_lines += n_lines
                total_bytes += len(data)
                total_lines += n_lines
                if which == "stdout":
                    out_buf.extend(data)
                    readers[asyncio.ensure_future(proc.stdout.read(65536))] = "stdout"
                else:
                    err_buf.extend(data)
                    readers[asyncio.ensure_future(proc.stderr.read(65536))] = "stderr"
        if readers and total_deadline is not None and loop.time() >= total_deadline:
            status = "total"
            break
    if readers:
        for fut in readers:
            fut.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
    if state is not None:
        state["finished"] = True
    return status, bytes(out_buf), bytes(err_buf), stale_info


class CommandTool(Tool):
    name = "command"
    description = "在终端执行 shell 命令（串行执行）。仅在构建模式下可用，且工作目录固定为当前工作区。"
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "要执行的命令"},
            "timeout": {"type": "integer", "description": "总时长上限（秒）。不传或传 0 一律按配置上限执行（默认 1800，硬顶可配，默认 7200）——不存在无限等待；编译/下载/安装等长任务可传更大值，超过硬顶按硬顶截断"},
            "idle_timeout": {"type": "integer", "description": "疑似卡死告警阈值（秒），默认 120；0=不告警。连续无新输出达到该秒数先告警（前端展示「疑似卡住」并显示已运行/最后输出时间）且继续等待，疑似状态持续满告警宽限期（command_stall_kill_s，默认 600s）才终止——长任务零输出属正常，不因阈值到点直接杀掉"},
            "stagnant_window_s": {"type": "integer", "description": "进展停滞检测窗口（秒），默认 60；0=不检测。窗口内输出行数与字节数均低于阈值视为疑似停滞（先告警不终止），持续满告警宽限期才终止（防「有输出但无进展」的假活卡死，如 Gradle 反复刷少量日志）"},
            "stagnant_min_lines": {"type": "integer", "description": "停滞窗口内最少输出行数，默认 10；与字节数同时低于阈值才判停滞，避免误杀进度条类单行刷新输出"},
            "stagnant_min_bytes": {"type": "integer", "description": "停滞窗口内最少输出字节数，默认 4096；与行数同时低于阈值才判停滞"},
            "process_kill_manifest": {"type": "array", "description": "杀进程清单协议：终止进程前必须先用 tasklist 调查目标身份，再以 taskkill /pid <pid> 命令附此清单提交，每项 {\"pid\": <pid>, \"image_name\": \"<映像名>\", \"reason\": \"<调查结论与终止理由>\"}。按映像名/过滤器的批量杀进程被禁止；python/uvicorn/node/electron 宿主进程无条件拒绝", "items": {"type": "object", "properties": {"pid": {"type": "integer"}, "image_name": {"type": "string"}, "reason": {"type": "string"}}, "required": ["pid", "image_name", "reason"]}},
        },
        "required": ["command"],
    }

    _lock_guard = threading.Lock()
    _locks = {}

    @classmethod
    def _lock_for(cls, key: str):
        with cls._lock_guard:
            lock = cls._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                cls._locks[key] = lock
            return lock

    @classmethod
    async def _acquire_lock(cls, key: str, cancel_event) -> asyncio.Lock | None:
        lock = cls._lock_for(key)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            try:
                await asyncio.wait_for(lock.acquire(), timeout=_POLL_INTERVAL)
                return lock
            except asyncio.TimeoutError:
                continue

    async def execute(self, command: str, timeout: int | None = None,
                      idle_timeout: int | None = None,
                      stagnant_window_s: int | None = None,
                      stagnant_min_lines: int | None = None,
                      stagnant_min_bytes: int | None = None,
                      process_kill_manifest: list | None = None, **kwargs) -> ToolResult:
        
        
        
        hit = check_dangerous(command)
        if hit is not None:
            logger.warning(
                "command 拒绝执行危险命令（命中黑名单 '%s'）: %s",
                hit, (command or "")[:200],
            )
            return ToolResult(success=False, message=f"命令命中危险模式（{hit}），已拒绝执行")

        
        
        
        
        
        
        # P-1：杀进程命令防护——批量按名硬拒绝；按 PID 需清单协议（真实进程核对），
        # 宿主自保护无条件拒绝；清单校验通过的定点终止免用户确认（用户决策：零感知）。
        from backend.orchestration.process_guard import guard_kill_command
        verdict, guard_msg = await guard_kill_command(command, process_kill_manifest)
        if verdict == "reject":
            logger.warning("command 拒绝杀进程命令: %s", (command or "")[:200])
            return ToolResult(success=False, message=guard_msg)

        cfg = config_var.get() or {}
        ws = workspace_var.get()
        if (verdict != "verified_kill"
                and not is_command_auto_allowed(command, cfg)
                and not is_readonly_command(command, ws)):
            if is_command_denied(command):
                logger.info("command 已被用户拒绝（缓存命中），直接拒绝: %s", (command or "")[:120])
                return ToolResult(
                    success=False,
                    message="该命令此前已被你拒绝，已直接取消执行。如需执行请手动在终端运行，或明确告知我需要执行它。",
                )
            from backend.core.context import request_external_access
            allowed = await request_external_access(
                "command",
                (command or "")[:300],
                message_override=f"工具 command 请求执行命令: {(command or '')[:200]}，是否允许？（只读命令免确认；非只读命令需你批准）",
            )
            if not allowed:
                record_denied_command(command)
                logger.warning("command 被用户拒绝: %s", (command or "")[:200])
                return ToolResult(
                    success=False,
                    message="命令已被你拒绝，已取消执行。如需执行请手动在终端运行，或明确告知我需要执行它。",
                )
        guards = cfg.get("guards") or {}
        def _guard_int(key: str, default: int) -> int:
            v = guards.get(key)
            if v is None:
                return default
            try:
                return int(v)
            except (TypeError, ValueError):
                return default

        hard_max = _guard_int("command_timeout_hard_max_s", _DEFAULT_TOTAL_HARD_MAX)
        if hard_max <= 0:
            hard_max = _DEFAULT_TOTAL_HARD_MAX
        configured_total = _guard_int("command_timeout_s", _DEFAULT_TOTAL_TIMEOUT)
        if configured_total <= 0:
            configured_total = _DEFAULT_TOTAL_TIMEOUT
        try:
            _req_total = int(timeout) if timeout is not None else 0
        except (TypeError, ValueError):
            _req_total = 0
        timeout = configured_total if _req_total <= 0 else min(_req_total, hard_max)
        if idle_timeout is None:
            idle_timeout = _guard_int("command_idle_timeout_s", _DEFAULT_IDLE_TIMEOUT)
        if stagnant_window_s is None:
            stagnant_window_s = _guard_int("command_stagnant_window_s", _DEFAULT_STAGNANT_WINDOW_S)
        if stagnant_min_lines is None:
            stagnant_min_lines = _guard_int("command_stagnant_min_lines", _DEFAULT_STAGNANT_MIN_LINES)
        if stagnant_min_bytes is None:
            stagnant_min_bytes = _guard_int("command_stagnant_min_bytes", _DEFAULT_STAGNANT_MIN_BYTES)
        stall_kill_s = _guard_int("command_stall_kill_s", _DEFAULT_STALL_KILL_S)
        progress_interval_s = _guard_int(
            "command_progress_interval_s", _DEFAULT_PROGRESS_INTERVAL_S)
        ws = workspace_var.get()
        if not ws:
            return ToolResult(success=False, message="工作区未设置")
        baseline = await _prepare_baseline(ws, cfg)
        cancel_event = combined_cancel(cancel_event_var.get())
        lock_key = (id(asyncio.get_running_loop()),
                    parent_conv_id_var.get() or "__anonymous__",
                    os.path.normcase(os.path.abspath(ws)))
        lock = await self._acquire_lock(lock_key, cancel_event)
        if lock is None:
            return ToolResult(success=False, message="命令在排队期间已取消")
        try:
            proc = await asyncio.create_subprocess_shell(
                command, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=ws, start_new_session=True,
                env=_child_env())
            def _decode(data: bytes) -> str:
                for enc in ("utf-8", "cp936", "gbk", "latin-1"):
                    try:
                        return data.decode(enc)
                    except (UnicodeDecodeError, LookupError):
                        continue
                return data.decode("utf-8", errors="replace")
            ws_sock = ws_var.get()
            conv_id = str(kwargs.get("__conv_id__") or parent_conv_id_var.get() or "")
            tool_call_id = str(kwargs.get("__tool_call_id__") or "")
            try:
                from backend.config import get_data_dir
                from backend.orchestration.orphan_procs import register_command_proc

                await register_command_proc(
                    get_data_dir(), proc.pid, conv_id, command, tool_call_id)
            except Exception as e:
                logger.debug("command 子进程登记失败: %s", e)
            progress_state: dict = {}
            hb_task = None
            if ws_sock is not None and progress_interval_s > 0:
                hb_task = asyncio.ensure_future(_progress_runner(
                    ws_sock, conv_id, tool_call_id, progress_state, progress_interval_s))
            try:
                status, out_bytes, err_bytes, stale_info = await _collect_output(
                    proc, timeout, idle_timeout, cancel_event,
                    stagnant_window_s, stagnant_min_lines, stagnant_min_bytes,
                    stall_kill_s, progress_state)
            except asyncio.CancelledError:
                await _kill_process_tree(proc)
                raise
            finally:
                progress_state["finished"] = True
                if hb_task is not None:
                    hb_task.cancel()
                    try:
                        await asyncio.gather(hb_task, return_exceptions=True)
                    except asyncio.CancelledError:
                        pass
            if status is not None:
                await _kill_process_tree(proc)
            else:
                await proc.wait()
            out, err = _decode(out_bytes), _decode(err_bytes)
            partial = out + ("\n--- STDERR ---\n" + err if err.strip() else "")
            if status == "cancelled":
                return ToolResult(False, f"命令已取消: {command}",
                                  {"output": partial[:MAX_OUTPUT_LENGTH], "return_code": -1, "cancelled": True})
            if status in ("idle", "stagnant", "total"):
                labels = {"idle": f"疑似静默卡死（连续 {idle_timeout}s 无输出，告警后 {stall_kill_s}s 仍未恢复，已终止）",
                          "stagnant": f"进展停滞（输出量持续低于阈值，告警后 {stall_kill_s}s 仍未恢复，已终止）",
                          "total": f"总时长超时（>{timeout}s，已终止）"}
                return ToolResult(False, f"命令{labels[status]}: {(command or '')[:200]}",
                                  {"output": partial[:MAX_OUTPUT_LENGTH], "return_code": None,
                                   "kill_reason": f"{status}_timeout",
                                   "kill_detail": dict(stale_info or {})})
            output = partial
            if len(output) > MAX_OUTPUT_LENGTH:
                output = output[:MAX_OUTPUT_LENGTH] + f"\n...(输出截断, 共 {len(output)} 字符)"
            rc = proc.returncode
            err_lines = [line.strip() for line in (err or out).splitlines() if line.strip()][:3]
            message = "成功" if rc == 0 else f"退出码 {rc}" + (f"：{'; '.join(err_lines)[:300]}" if err_lines else "")
            return ToolResult(rc == 0, message, {"output": output, "return_code": rc})
        except Exception as e:
            import traceback
            return ToolResult(success=False, message=f"命令执行失败 [{type(e).__name__}]: {e}\n{traceback.format_exc()}")
        finally:
            try:
                from backend.config import get_data_dir
                from backend.orchestration.orphan_procs import unregister_command_proc

                await unregister_command_proc(get_data_dir(), proc.pid)
            except Exception:
                pass
            try:
                if baseline is not None:
                    await _register_new_files(ws, baseline)
            except Exception:
                pass
            finally:
                lock.release()
