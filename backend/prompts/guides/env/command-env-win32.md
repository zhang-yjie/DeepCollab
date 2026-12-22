---
name: command-env-win32
version: 2
description: Windows cmd.exe 命令执行环境引导（按 sys.platform 匹配动态注入；linux/darwin 分支待补）
---

## 命令执行环境（Windows cmd.exe）

- 你的 command 工具在 **cmd.exe**（不是 PowerShell / bash）中执行。
- 基础语法：`dir` 不是 `ls`；`type` 不是 `cat`；`findstr` 不是 `grep`。
- 路径有空格或特殊字符时用双引号包裹：`dir "C:\Program Files"`。
- **`&` 是命令分隔符！** URL 参数中的 `&` 必须用 `^&` 转义，或把整个 URL 包在双引号内。
  错误：`curl https://example.com?a=1&b=2` → 系统会把 `b=2` 当第二条命令。
  正确：`curl "https://example.com?a=1&b=2"`。
- 需要 PowerShell 功能时，显式调用：
  `powershell -NoProfile -Command "<PowerShell 命令>"`。
- 多步操作：用 `&&` 串联（前一步成功才继续），不要用 `;`（cmd 无此语法）。
- 管道 `|`、重定向 `>` `>>` 可用，用法与 Linux 一致。
- 中文输出/路径可能因代码页（GBK）乱码——优先输出英文，或用 `chcp 65001` 切 UTF-8
- **cmd 命令**：`dir/type/findstr` 非 `ls/cat/grep`；无 `tail`；`&` 是分隔符必须转义；路径空格加引号；串联用 `&&`
- **长时间任务（下载/安装/编译等）必须后台执行**，避免阻塞 command 工具超时：
  1) 把命令写进脚本文件（apply_patch），输出重定向到日志；
  2) 用 `start "" /b <脚本>` 后台启动——`start` 立即返回，command 不阻塞；
  3) 需要检查进度时用 `type <日志文件>` 或 `file_read` 读日志。
     示例：`start "" /b powershell -NoProfile -File download.ps1 > download.log 2>&1`
     错误做法：直接 `command` 执行 wget/curl 下载大文件 → 工具超时 → turn 中断。
- **无输出 ≠ 卡死**：stdout/stderr 静默可能是命令仍在运行（编译、安装、部署等），
  不能仅凭无输出判定失败或超时。
- 主动控制超时参数：短时静默命令传 `idle_timeout: 0`（禁用静默超时）或合理调大
  （如 600），同时保留 `timeout` 总时长兜底；长时任务一律走上方后台执行方案。
- 判定命令真卡死的依据：进程状态（`tasklist` / `taskkill`）、退出码、日志是否有
  进展性输出——而不是「是否持续打印内容」。
- 禁止用持续打印无意义内容规避超时：这只会制造「有输出但无进展」的假活，
  使停滞检测失真，正确做法是后台执行 + 读日志判断。

## 杀进程命令安全协议（强制）

- **禁止批量杀进程**：`taskkill /im`、`taskkill /fi`、`pkill`、`killall`、
  `Stop-Process -Name`、`wmic process ... delete` 等按映像名/过滤器/通配匹配的
  命令一律被拒绝，不会请求用户确认，也无法通过清单放行——按名匹配可能误杀
  本应用宿主进程（历史上发生过 `taskkill /fi "imagename eq python.exe"` 杀死
  后端导致前后端断连的事故）。
- **受保护进程无条件禁止终止**（即使清单完整也不放行）：python/pythonw/
  uvicorn/node/electron，以及本应用自身的进程树。终止它们会导致后端宕机。
  需要重启后端时使用应用自身的重启机制，不要手杀进程。
- **确需终止特定进程时的清单协议**：
  1) 先调查：`tasklist /fo csv /nh` 或
     `powershell -NoProfile -Command "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine"`
     查清目标 PID 的映像名与命令行，确认不是受保护进程；
  2) 再提交：command 调用改用 `taskkill /pid <pid>` 形式，并附
     `process_kill_manifest` 参数：
     `[{"pid": <pid>, "image_name": "<映像名>", "reason": "<调查结论与终止理由>"}]`。
  清单 PID 与命令不一致、映像名与实际进程不符、理由为空、PID 不存在都会被拒绝。
- 验收/测试类命令（assertion）一律禁止终止进程。
