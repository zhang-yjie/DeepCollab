"""orchestration/process_guard.py — 杀进程命令防护（硬拦截 + 宿主自保护 + 清单协议）。

背景（实测事故）：LLM 生成 `taskkill /fi "imagename eq python.exe" /f` 清理旧测试
进程，后端自身即 python.exe，被连带强杀（进程消失无 traceback，前端断连重试）。
既有 DANGEROUS_PATTERNS 未覆盖进程终止类命令；fsm.py 恢复路径的窄防护只堵了
崩溃重发路径，首跑路径原样再犯。

策略（用户决策，2026-08）：
- 按映像名/过滤器/通配的批量杀进程 → 硬拒绝；不弹用户确认、不走评审员；
- 按 PID 的定点终止 → 必须附 process_kill_manifest 清单（PID/映像名/调查结论
  与理由），后端用真实进程查询核对；清单缺失/不一致/理由为空 → 拒绝；
- 宿主自保护：python/uvicorn/node/electron 及自身进程树无条件拒绝——清单完整、
  模型自审通过也不放行（模型输出不能作为安全边界）；
- 用户零感知：拒绝信息只回给模型作替代指引，不向用户暴露 PID 等技术细节。
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


HOST_IMAGE_NAMES = frozenset({
    "python.exe", "pythonw.exe", "uvicorn.exe", "node.exe", "electron.exe",
})
HOST_CMDLINE_MARKERS = ("uvicorn", "backend.main", "electron")


@dataclass
class KillCommand:
    kind: str
    pids: list = field(default_factory=list)
    raw: str = ""


_RE_TASKKILL = re.compile(r"\btaskkill\b", re.IGNORECASE)
_RE_TASKKILL_PID = re.compile(r"/pid\s+(\d+)", re.IGNORECASE)
_RE_TSKILL = re.compile(r"\btskill\b", re.IGNORECASE)
_RE_PKILL = re.compile(r"\bpkill\b", re.IGNORECASE)
_RE_KILLALL = re.compile(r"\bkillall\b", re.IGNORECASE)
_RE_KILL = re.compile(r"\bkill\b", re.IGNORECASE)
_RE_STOP_PROCESS = re.compile(r"\bstop-process\b", re.IGNORECASE)
_RE_STOP_PROCESS_NAME = re.compile(r"-name\s+\S", re.IGNORECASE)
_RE_STOP_PROCESS_ID = re.compile(r"-id\s+(\d+)", re.IGNORECASE)
_RE_WMIC_PROC_DELETE = re.compile(r"\bwmic\b.*\bprocess\b.*\bdelete\b", re.IGNORECASE | re.DOTALL)
_RE_PSKILL = re.compile(r"\bpskill\b", re.IGNORECASE)


def classify_kill_command(command: str) -> KillCommand | None:
    """识别杀进程命令。返回 KillCommand（by_name=硬拒绝 / by_pid=需清单），非杀进程返回 None。

    判定 fail-closed：无法确认参数形态时一律按 by_name 处理。
    """
    cmd = (command or "").strip()
    if not cmd:
        return None
    low = cmd.lower()

    if _RE_WMIC_PROC_DELETE.search(low) or _RE_PSKILL.search(low):
        return KillCommand("by_name", [], cmd)
    if _RE_PKILL.search(low) or _RE_KILLALL.search(low):
        return KillCommand("by_name", [], cmd)
    if _RE_TASKKILL.search(low):
        pids = [int(p) for p in _RE_TASKKILL_PID.findall(low)]
        return KillCommand("by_pid" if pids else "by_name", pids, cmd)
    if _RE_STOP_PROCESS.search(low):
        if _RE_STOP_PROCESS_NAME.search(low):
            return KillCommand("by_name", [], cmd)
        pids = [int(p) for p in _RE_STOP_PROCESS_ID.findall(low)]
        return KillCommand("by_pid" if pids else "by_name", pids, cmd)
    if _RE_TSKILL.search(low):
        args = low.split(None, 1)
        rest = args[1].split() if len(args) > 1 else []
        rest = [t for t in rest if not t.startswith("/")]
        if rest and all(t.isdigit() for t in rest):
            return KillCommand("by_pid", [int(t) for t in rest], cmd)
        return KillCommand("by_name", [], cmd)
    if _RE_KILL.search(low):
        tokens = low.split()[1:]
        targets = [t for t in tokens if not t.startswith("-")]
        if targets and all(t.isdigit() for t in targets):
            return KillCommand("by_pid", [int(t) for t in targets], cmd)
        return KillCommand("by_name", [], cmd)
    return None


def _norm_image(name: str) -> str:
    n = (name or "").strip().strip("\"'").lower()
    return n[:-4] if n.endswith(".exe") else n


def is_host_process(pid: int, name: str, cmdline: str, parent_pid=None) -> bool:
    """宿主/受保护进程判定（无条件拒绝层，任何清单都不能放行）。"""
    try:
        if pid and int(pid) == os.getpid():
            return True
        if parent_pid and int(parent_pid) == os.getpid():
            return True
    except (TypeError, ValueError):
        return True
    if _norm_image(name) in {_norm_image(n) for n in HOST_IMAGE_NAMES}:
        return True
    cl = (cmdline or "").lower()
    return any(m in cl for m in HOST_CMDLINE_MARKERS)


def _decode(b: bytes) -> str:
    for enc in ("utf-8", "cp936", "gbk", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


async def _query_processes_tasklist(pids: list) -> dict:
    proc = await asyncio.create_subprocess_exec(
        "tasklist", "/fo", "csv", "/nh",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    result = {}
    want = set(pids)
    for row in _decode(out).splitlines():
        parts = [c.strip().strip("\"") for c in row.split("\",\"")]
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        if pid in want:
            result[pid] = {"name": parts[0], "cmdline": "", "parent": None}
    return result


async def query_processes(pids: list) -> dict:
    """真实进程查询：PowerShell Get-CimInstance 优先（含命令行/父进程），tasklist 兜底。

    返回 {pid: {"name", "cmdline", "parent"}}；查不到的 pid 不在结果中。
    """
    pids = sorted({int(p) for p in pids})
    if not pids:
        return {}
    flt = " or ".join(f"ProcessId={p}" for p in pids)
    ps = (
        f"Get-CimInstance Win32_Process -Filter \"{flt}\" | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
        "ConvertTo-Json -Compress"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell", "-NoProfile", "-Command", ps,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode == 0:
            data = json.loads(_decode(out))
            items = data if isinstance(data, list) else [data]
            result = {}
            for it in items:
                if not isinstance(it, dict):
                    continue
                try:
                    pid = int(it.get("ProcessId") or 0)
                except (TypeError, ValueError):
                    continue
                if pid:
                    result[pid] = {
                        "name": str(it.get("Name") or ""),
                        "cmdline": str(it.get("CommandLine") or ""),
                        "parent": it.get("ParentProcessId"),
                    }
            if result:
                return result
    except Exception as e:
        logger.warning("process_guard PowerShell 进程查询失败，回退 tasklist: %s", e)
    return await _query_processes_tasklist(pids)


_GUIDANCE_PROTOCOL = (
    "杀进程命令被安全策略拦截：按 PID 的定点终止必须先调查目标进程身份，"
    "并在 command 调用中附 process_kill_manifest 清单后重发。步骤："
    "1) 用 tasklist /fo csv /nh 或 PowerShell Get-CimInstance Win32_Process "
    "查询目标 PID 的映像名与命令行，确认不是受保护的宿主进程"
    "（python/pythonw/uvicorn/node/electron 及本应用自身进程树一律禁止终止，"
    "清单完整也不会放行）；"
    "2) 重发 command，命令改用 taskkill /pid <pid> 形式，并传参数 "
    "process_kill_manifest=[{\"pid\": <pid>, \"image_name\": \"<映像名>\", "
    "\"reason\": \"<调查结论与终止理由>\"}]。"
    "清单 PID 与命令不一致、映像名与实际进程不符、理由为空都会被拒绝。"
)
_GUIDANCE_BATCH = (
    "批量杀进程命令（按映像名 /im、过滤器 /fi、通配符或进程名匹配）已被安全策略"
    "禁止：不会请求用户确认，也无法通过清单放行——按名匹配可能误杀本应用宿主进程"
    "（此前发生过 taskkill /fi \"imagename eq python.exe\" 杀死后端的事故）。"
    + _GUIDANCE_PROTOCOL
)


async def verify_kill_manifest(kc: KillCommand, manifest) -> tuple:
    """校验清单协议：结构完整、PID 覆盖一致、真实进程存在、映像名一致、非宿主。"""
    if not isinstance(manifest, list) or not manifest:
        return False, _GUIDANCE_PROTOCOL
    entries = []
    for i, m in enumerate(manifest):
        if not isinstance(m, dict):
            return False, f"process_kill_manifest[{i}] 不是对象（需含 pid/image_name/reason）"
        pid = m.get("pid")
        image = str(m.get("image_name") or "").strip()
        reason = str(m.get("reason") or "").strip()
        if not isinstance(pid, int) or pid <= 0:
            return False, f"process_kill_manifest[{i}].pid 缺失或非法"
        if not image:
            return False, f"process_kill_manifest[{i}].image_name 缺失（先调查进程身份再提交）"
        if not reason:
            return False, f"process_kill_manifest[{i}].reason 缺失（需写明调查结论与终止理由）"
        entries.append((pid, image, reason))
    cmd_pids = set(kc.pids)
    man_pids = {e[0] for e in entries}
    if cmd_pids != man_pids:
        return False, (
            f"清单 PID 与命令不一致：命令 {sorted(cmd_pids)} vs 清单 {sorted(man_pids)}。"
            "清单必须恰好覆盖命令中的全部 PID。"
        )
    procs = await query_processes(sorted(cmd_pids))
    missing = cmd_pids - set(procs)
    if missing:
        return False, f"以下 PID 不存在或查询失败，拒绝终止: {sorted(missing)}"
    for pid, image, _reason in entries:
        p = procs[pid]
        if is_host_process(pid, p["name"], p["cmdline"], p.get("parent")):
            logger.warning(
                "process_guard: 宿主自保护拒绝终止 PID %s（%s）", pid, p["name"])
            return False, (
                f"PID {pid}（{p['name']}）属于受保护的宿主进程"
                "（python/uvicorn/node/electron 或本应用自身），无条件拒绝终止；"
                "终止本应用进程会导致后端宕机。请改用应用自身的重启机制或放弃该操作。"
            )
        if _norm_image(image) != _norm_image(p["name"]):
            return False, (
                f"清单映像名与实际进程不符: PID {pid} 清单={image} 实际={p['name']}。"
                "请重新调查后提交。"
            )
    return True, ""


async def guard_kill_command(command: str, manifest=None) -> tuple:
    """command 工具守卫入口。返回 (verdict, message)：

    - "pass"：非杀进程命令，走原有流程；
    - "reject"：拒绝执行，message 为给模型的替代指引（不弹用户确认）；
    - "verified_kill"：清单校验通过的定点终止，免用户确认直接执行。
    """
    kc = classify_kill_command(command)
    if kc is None:
        return "pass", ""
    logger.info("process_guard: 检测到杀进程命令 kind=%s pids=%s cmd=%s",
                kc.kind, kc.pids, (command or "")[:200])
    if kc.kind == "by_name":
        return "reject", _GUIDANCE_BATCH
    ok, msg = await verify_kill_manifest(kc, manifest)
    if not ok:
        return "reject", msg
    return "verified_kill", ""
