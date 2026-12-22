---
name: contract-task-envelope
version: 1
description: 通用语义任务的结构化结果与证据契约
---

输出恰好一个 JSON（不要任何其他文本）。直接复制模板并替换值：

```json
{"status":"completed|partial|failed|blocked","summary":"结果摘要","artifacts":[{"path":"产物路径","kind":"file|report|screenshot|log"}],"changed_files":[{"path":"文件路径","change":"created|modified|deleted","verified":true}],"evidence":[{"kind":"file|command|test|device","detail":"可核查事实","source":"文件行号、命令退出码或报告路径"}],"errors":[],"next_action":""}
```

不得把计划或尝试当作完成。`completed` 必须至少有一条 evidence 且 errors 为空。涉及写入时逐项列出 changed_files，并在写后重读核查。失败和阻塞也要保留已完成产物与证据。不得返回密钥、token、密码或完整敏感日志。
