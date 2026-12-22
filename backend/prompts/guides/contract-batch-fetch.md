---
name: contract-batch-fetch
version: 1
description: batch_fetch 工具回传契约（示例值模板）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的实际结果**：

```json
{"results": [
  {"url": "https://example.com/a", "success": true, "summary": "内容要点（≤100字）"},
  {"url": "https://example.com/b", "success": false, "summary": "失败原因（超时/404/被墙）"}
]}
```
