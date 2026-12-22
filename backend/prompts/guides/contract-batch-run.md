---
name: contract-batch-run
version: 1
description: batch_run 工具回传契约（示例值模板，模型直接复制替换值）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的实际结果**：

```json
{"results": [
  {"task": "任务原文", "success": true, "message": "结果摘要（≤80字）", "evidence": "验证方式（如退出码 0/文件存在）"},
  {"task": "任务原文", "success": false, "message": "失败原因", "evidence": "报错关键行"}
]}
```
