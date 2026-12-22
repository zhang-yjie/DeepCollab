---
name: contract-plan-review
version: 1
description: plan_review 工具回传契约（裁决 JSON 示例模板）
---

输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的评审结论**：

```json
{"verdict": "fail",
 "issues": [
   {"issue": "步骤 3「训练模型」没有验证点，无法判断完成", "evidence": "计划中该步骤无 verifiable 描述"},
   {"issue": "未考虑黄色渐变背景与猫眼同色的问题", "evidence": "需求明确要求抠图干净，计划只字未提颜色重叠风险"}
 ],
 "suggestions": ["步骤 3 补可验证的验收标准", "增加颜色重叠的预处理方案"]}
```

通过时的模板：
```json
{"verdict": "pass", "issues": [], "suggestions": ["可选：增加超时重试"]}
```

约束：否定结论必须说明核查依据；只关注需求是否被满足、步骤是否可独立验证、风险是否被识别。
