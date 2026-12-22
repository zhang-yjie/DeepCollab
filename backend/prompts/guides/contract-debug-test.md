---
name: contract-debug-test
version: 2
description: debug_test 自测调试回传契约（逐用例通过/失败 + 验证证据）
---

输出恰好一个 JSON（不要任何其他文本）。直接复制模板并替换值：

```json
{"status":"completed|partial|failed|blocked","summary":"总体结论（≤150字）","cases":[{"id":"用例标识（与任务给定用例表一一对应）","description":"功能描述原文","passed":true,"evidence":"验证命令与退出码/关键输出"}],"changed_files":[{"path":"修改过的文件路径","change":"created|modified|deleted"}],"evidence":[{"kind":"command|file","detail":"关键验证事实","source":"命令/退出码/文件行号"}],"errors":[]}
```

约束：
- cases 必须与任务给定的用例表一一对应（不遗漏、不多加）；
- cases[].id 必须使用任务给定的编号原值（如 1、2、3 或 L1/S1，见任务用例表方括号内的标识），
  不得添加「用例」「测试用例」等前后缀或改写；
- passed=true 必须附证据（命令+退出码或关键输出）；
- status=completed 仅当全部用例 passed=true 且 errors 为空；
- 调试失败必须如实报 failed/partial 并写明卡点，不得谎报通过；
- check_mode=static（只读静态核对）时：cases 为核对项，passed=true 表示该项静态核对通过，
  证据必须是静态证据（lint/类型检查命令+退出码，或文件路径+行号+代码摘录）；
  不得声称执行过测试、构建或运行类命令（这类命令会被命令层直接拒绝）；
- 不得返回密钥、token、密码或完整敏感日志。
