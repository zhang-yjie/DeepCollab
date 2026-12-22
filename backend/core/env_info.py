"""backend/core/env_info.py — 运行环境信息块（主对话/子任务共用，v3.26）。

历史背景：子任务（subtask_tool.py）有「## 运行环境」注入，主对话（fsm.py
build_messages）没有——主对话 LLM 不知道操作系统/shell，用户问 git 超时、
命令兼容性等问题时会反问 OS（明明本机就是 Windows）。v3.26 抽公共函数统一
两处注入，防环境描述漂移。

职责边界：build_env_block 只输出环境事实（workspace/os/shell/技能包目录）；工具指引与
权限约束属于场景语义（主对话全量工具 + 授权模式、子任务只读命令），由调用方
自行附加。
"""

import platform


def build_env_block(workspace: str = "", include_shell: bool = True,
                    temp_dir: str = "") -> str:
    """运行环境块：工作区绝对路径 + 操作系统 + 命令执行环境 + 技能包目录。

    workspace 为空时省略工作区行（仍返回 OS/shell——这两项恒定存在）。
    include_shell=False（协作模式主模型无 command 工具）时省略命令环境行，
    避免注入主模型不可用工具的指引。
    temp_dir 非空时追加本轮临时文件目录与写入规则——中间产物必须落在该目录，
    写工作区根目录/源码目录/系统临时目录会被写入工具直接拒绝。
    """
    os_name = platform.system() or "未知"
    shell_name = "cmd.exe" if os_name == "Windows" else "bash"
    parts = ["## 运行环境"]
    if workspace:
        parts.append(f"工作区绝对路径: {workspace}")
    if temp_dir:
        parts.append(f"本轮临时文件目录: {temp_dir}")
        parts.append(
            "临时文件规则: 中间脚本、中间数据、临时输出、调试产物一律写入本轮临时文件目录"
            "（可在其下按需建子目录），不要写工作区根目录、项目源码目录或系统临时目录——"
            "写到这些位置会被写入工具直接拒绝并提示改写到该目录；"
            "需要交付给用户的成果文件直接写入工作区正常位置，不放进临时目录。"
            "该目录按轮隔离，下一轮开始前自动清空，不要把需要长期保留的东西放在这里。")
    parts.append(f"操作系统: {os_name}")
    if include_shell:
        parts.append(f"命令执行环境: {shell_name}（PowerShell cmdlet 在 command 工具中不可用）")
    try:
        from backend.skill_engine.service import (
            default_skills_dir,
            default_user_skills_dir,
        )
        parts.append(f"内置技能包目录: {default_skills_dir()}")
        parts.append(f"用户技能包目录: {default_user_skills_dir()}")
    except Exception:
        pass
    return "\n".join(parts)
