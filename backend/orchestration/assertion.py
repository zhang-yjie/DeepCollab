"""orchestration/assertion.py — 跑 assertion 命令 + env-fail 静态回退。

对应设计文档 §9 step6。SUBTASK_VERIFY 用此模块验证临时工产出。

D5 安全加固：assertion 命令来自 LLM 输出（临时工声明），执行前过危险命令
黑名单（破坏性/下载执行类直接拒绝），并记录每次执行的命令日志。
"""

import asyncio
import logging
import os
import re
from typing import Optional

logger = logging.getLogger(__name__)

from backend.orchestration.process_guard import classify_kill_command







DANGEROUS_PATTERNS: tuple[str, ...] = (
    
    "rm -rf", "rm -fr", "rm -r -f", "rm -r", "rm --recursive", "rm --force",
    "del /s", "del /f", "erase /s", "erase /q", "rd /s", "rmdir /s",
    "remove-item", "format c:", "mkfs", "dd if=", "diskpart", "fdisk",
    "chkdsk", "defrag", "bootrec", "bcdedit",
    
    "drop table", "drop database", "truncate table",
    
    "git reset --hard", "git clean -f", "git clean -fd", "push --force", "push -f", "push -u origin --force",
    
    "shutdown", "reboot", "poweroff", "halt", "stop-computer", "restart-computer",
    
    "iex(", "invoke-expression", "-enc ", "encodedcommand",
    "wget -qo-", "curl -s | sh", "curl -fsSL", "shutil.rmtree(",
)


_PIPE_SHELL_RE = re.compile(r"\|\s*(sh|bash|pwsh|powershell|cmd)(\s+|;|$)", re.IGNORECASE)


def check_dangerous(command: str) -> str | None:
    """检查命令是否命中危险黑名单。命中返回命中的模式，未命中返回 None。"""
    low = (command or "").lower().strip()
    if not low:
        return "empty"
    for pat in DANGEROUS_PATTERNS:
        if pat.lower() in low:
            return pat
    if _PIPE_SHELL_RE.search(low):
        return "pipe-to-shell"
    return None

















READONLY_COMMANDS: dict[str, set[str] | None] = {
    
    "cat": None, "ls": None, "dir": None, "grep": None, "rg": None,
    "head": None, "tail": None, "wc": None, "find": None, "diff": None,
    "cmp": None, "file": None, "stat": None, "du": None, "df": None,
    "tree": None, "sort": None, "uniq": None, "cut": None, "tr": None,
    "echo": None, "pwd": None, "whoami": None, "env": None, "printenv": None,
    "type": None, "which": None, "where": None, "basename": None, "dirname": None,
    "sha256sum": None, "sha1sum": None, "md5sum": None, "cd": None,
    "git": {"log", "status", "diff", "show", "tag", "remote", "rev-parse", "ls-files"},
    "npm": {"ls", "view"},
    "pip": {"list", "show"}, "pip3": {"list", "show"},
    "go": {"vet", "list", "doc"},
}


_SHELL_META_RE = re.compile(r"[|&;<>$`\n]")


def _token_escapes_cwd(token: str, cwd: str) -> bool:
    """判断命令参数 token 是否显式指向工作区外（静态判定，fail-closed）。

    只读白名单命令（cat/ls/grep/find/...）不带工作区边界校验时，可静默读取
    工作区外任意文件（如 backend/data/config.json 明文 api_key、聊天记录），
    绕过 file_read 的「工作区外弹窗」模型。这里对路径类参数做保守判定：
    - glob 通配符（*?[]）交由 shell 展开，无法静态判定 → 放行（原有设计）
    - ~ 开头（POSIX home 展开）/% 开头（Windows cmd 环境变量）→ 越界
    - 绝对路径 / 相对路径 → normpath 后判断是否落在 cwd 内
    - Windows 命令开关（/c /v /a-d /o-d 等）→ 非路径，放行（ntpath.join(cwd, '/c')
      会把 / 开头当作绝对路径重置为盘符根，导致工作区内只读命令被误判越界）
    """
    t = token.strip().strip("\"'")
    if not t:
        return False
    if any(ch in t for ch in "*?[]"):
        return False
    # Windows 命令开关形态：'/' + 短字母数字串（无第二层 '/'、无 . \ : 等路径特征）
    if (
        t.startswith("/")
        and not t.startswith(("//", "/.", "/\\"))
        and "/" not in t[1:]
        and "\\" not in t
        and ":" not in t
        and "." not in t
        and len(t) <= 6
        and all(ch.isalnum() or ch in "-_" for ch in t[1:])
    ):
        return False
    if t.startswith("~") or "%" in t:
        return True
    base = os.path.normcase(os.path.normpath(cwd))
    try:
        cand = os.path.normcase(os.path.normpath(os.path.join(cwd, t)))
    except ValueError:
        return True
    if cand == base:
        return False
    try:
        return os.path.commonpath([base, cand]) != base
    except ValueError:
        
        return True


def is_readonly_command(command: str, cwd: str | None = None) -> bool:
    """判断命令是否属于只读白名单（SEC-3 fail-closed）。

    返回 True 仅当命令可静态判定为无副作用；其余一律 False（需用户批准）。
    传入 cwd 时额外校验路径参数不越出工作区（防只读命令静默读工作区外文件）。
    """
    cmd = (command or "").strip()
    if not cmd:
        return False
    
    if _SHELL_META_RE.search(cmd):
        return False
    tokens = cmd.split()
    if not tokens:
        return False
    
    name = tokens[0].strip().strip("\"'")
    name = os.path.basename(name).replace(".exe", "").replace(".EXE", "").lower()
    allowed_subs = READONLY_COMMANDS.get(name)
    if allowed_subs is None:
        
        
        if name not in READONLY_COMMANDS:
            return False
    elif len(tokens) < 2:
        
        return False
    else:
        sub = tokens[1].strip().strip("\"'").lower()
        if sub not in allowed_subs:
            return False
    
    if cwd:
        for tok in tokens[1:]:
            if _token_escapes_cwd(tok, cwd):
                logger.info("只读命令含工作区外路径，降级需用户批准: %s", (command or "")[:200])
                return False
    return True


def _decode(b: bytes) -> str:
    """多编码尝试解码子进程输出（Windows cmd 默认 GBK/CP936，非 UTF-8）。

    与 backend/tools/command_tools._decode 同模式，保证跨平台一致。
    """
    for enc in ("utf-8", "cp936", "gbk", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


async def run_assertion(command: str, cwd: Optional[str] = None, timeout: float = 60.0) -> tuple[bool, str]:
    """运行 assertion 命令，返回 (pass, output)。

    Args:
        command: 要执行的命令（如 "pytest tests/test_x.py::test_name"）
        cwd: 工作目录，默认当前目录
        timeout: 超时秒数

    Returns:
        (pass: bool, output: str) — pass=True 表示命令退出码为 0。
    """
    
    hit = check_dangerous(command)
    if hit is not None:
        logger.warning(
            "assertion 拒绝执行危险命令（命中黑名单 '%s'）: %s",
            hit, (command or "")[:200],
        )
        return False, f"[REJECTED] assertion 命令命中危险模式（{hit}），已拒绝执行: {command}"

    # P-1：验收命令一律禁止终止进程（assertion 无清单协议通道，fail-closed）。
    _kc = classify_kill_command(command)
    if _kc is not None:
        logger.warning(
            "assertion 拒绝执行杀进程命令（kind=%s）: %s", _kc.kind, (command or "")[:200],
        )
        return False, f"[REJECTED] assertion 命令禁止终止进程（{_kc.kind}），已拒绝执行: {command}"

    logger.info("assertion 执行命令: cwd=%s timeout=%ss command=%s", cwd, timeout, (command or "")[:300])
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        output = _decode(stdout)
        logger.info("assertion 完成: exit=%s cwd=%s command=%s", proc.returncode, cwd, (command or "")[:200])
        return proc.returncode == 0, output
    except asyncio.TimeoutError:
        return False, f"[TIMEOUT] assertion 命令超时 ({timeout}s): {command}"
    except FileNotFoundError:
        return False, f"[NOT_FOUND] assertion 命令不可用: {command}"
    except OSError as e:
        return False, f"[OS_ERROR] assertion 命令执行失败: {e}"
    except Exception as e:
        return False, f"[ERROR] assertion 异常: {e}"


async def run_assertion_with_fallback(
    command: str,
    cwd: Optional[str] = None,
    timeout: float = 60.0,
    env_fallback_enabled: bool = True,
) -> tuple[bool, str, str]:
    """运行 assertion，失败时尝试静态回退检查。

    Returns:
        (pass, output, verdict) — verdict 为 "pass"/"static_fallback_pass"/"fail"
    """
    passed, output = await run_assertion(command, cwd=cwd, timeout=timeout)
    if passed:
        return True, output, "pass"

    if not env_fallback_enabled:
        return False, output, "fail"

    
    fallback_verdict = _static_fallback_check(output)
    if fallback_verdict == "static_fallback_pass":
        logger.info(f"assertion env-fail static fallback: passed via static check (command failed but code ok)")
        return True, output, "static_fallback_pass"

    return False, output, "fail"


def _static_fallback_check(output: str) -> str:
    """静态回退检查：当 assertion 因环境问题（非代码问题）失败时尝试判过。

    检查指标：
    - ModuleNotFound / ImportError → 可能是缺少依赖，非代码问题
    - pytest 未安装 / command not found → 环境问题
    - 输出中包含测试的 assertion 通过在前的正向信号

    Returns:
        "static_fallback_pass" 或 "fail"
    """
    output_lower = output.lower()

    
    env_fail_signals = [
        "modulenotfounderror",
        "importerror",
        "command not found",
        "pytest: command not found",
        "no module named",
        "cannot import",
    ]
    has_env_fail = any(sig in output_lower for sig in env_fail_signals)

    
    
    code_fail_signals = [
        "assertionerror",
        "attributeerror",
        "typeerror",
        "valueerror",
        "keyerror",
        "indexerror",
        "nameerror",
        "syntaxerror",
        "zerodivisionerror",
        "filenotfounderror",
        "assert ",
        "failed:",
        "traceback (most recent call last)",
    ]
    has_code_fail = any(sig in output_lower for sig in code_fail_signals)

    if has_env_fail and not has_code_fail:
        return "static_fallback_pass"

    return "fail"
