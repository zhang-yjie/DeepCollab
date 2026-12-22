---
name: contract-install
version: 1
description: install_package 工具回传契约（示例值模板）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的实际结果**：

```json
{"success": true, "installed": "rembg 2.0", "verify": "python -c 'import rembg' 输出 OK", "message": "安装成功，用时 45 秒"}
```

失败示例（安装失败时）：
```json
{"success": false, "installed": "", "verify": "未验证", "message": "pip 超时；可尝试清华镜像 pip install -i https://pypi.tuna.tsinghua.edu.cn/simple"}
```

约束：安装命令必须后台执行（start /b 或写脚本），避免阻塞超时；失败必须给出原因和可尝试的替代方案。
