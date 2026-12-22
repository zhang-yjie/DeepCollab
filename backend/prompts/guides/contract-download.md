---
name: contract-download
version: 1
description: download_file 工具回传契约（示例值模板）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的实际结果**：

```json
{"success": true, "path": "E:/work/u2net.onnx", "size": 178257920, "verify": "文件存在且大小与源一致", "message": "下载完成，用时 3 分钟"}
```

失败示例（下载失败时）：
```json
{"success": false, "path": "", "size": 0, "verify": "未验证", "message": "GitHub 直连被重置；可尝试镜像 https://hf-mirror.com/..."}
```

约束：下载命令必须后台执行避免阻塞超时；失败必须给出原因和可尝试的镜像/替代源。
