"""backend/core/env_info.py — 运行环境信息块（主对话/子任务共用，v3.26）。

历史背景：子任务（subtask_tool.py）有「## 运行环境」注入，主对话（fsm.py
build_messages）没有——主对话 LLM 不知道操作系统/shell，用户问 git 超时、
命令兼容性等问题时会反问 OS（明明本机就是 Windows）。v3.26 抽公共函数统一
两处注入，防环境描述漂移。

职责边界：build_env_block 只输出环境事实（workspace/os/shell）；工具指引与
权限约束属于场景语义（主对话全量工具 + 授权模式、子任务只读命令），由调用方
自行附加。
"""

import platform


def build_env_block(workspace: str = "", include_shell: bool = True) -> str:
    """运行环境块：工作区绝对路径 + 操作系统 + 命令执行环境。

    workspace 为空时省略工作区行（仍返回 OS/shell——这两项恒定存在）。
    include_shell=False（协作模式主模型无 command 工具）时省略命令环境行，
    避免注入主模型不可用工具的指引。
    """
    os_name = platform.system() or "未知"
    shell_name = "cmd.exe" if os_name == "Windows" else "bash"
    parts = ["## 运行环境"]
    if workspace:
        parts.append(f"工作区绝对路径: {workspace}")
    parts.append(f"操作系统: {os_name}")
    if include_shell:
        parts.append(f"命令执行环境: {shell_name}（PowerShell cmdlet 在 command 工具中不可用）")
    return "\n".join(parts)
