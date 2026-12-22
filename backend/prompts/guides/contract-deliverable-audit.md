---
name: contract-deliverable-audit
version: 2
description: deliverable_audit 工具回传契约（已退役：工具由 debug_test 替代，验收归主模型；本契约保留仅供历史子任务 transcript 解读）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的验收结论**：

```json
{"verdict": "fail",
 "issues": [
   {"issue": "cat.png 抠图结果猫眼被误删", "evidence": "file_read 打开 out/cat.png 检查发现眼睛区域为透明"},
   {"issue": "未交付使用说明", "evidence": "file_list 工作区无 README 文件"}
 ],
 "suggestions": ["重跑抠图并保留琥珀色区域", "补充 README.md"]}
```

通过时的模板：
```json
{"verdict": "pass", "issues": [], "suggestions": []}
```

约束：每个交付物必须实际核查（读内容/运行验证命令）；否定结论必须附证据（文件路径/命令输出）。
