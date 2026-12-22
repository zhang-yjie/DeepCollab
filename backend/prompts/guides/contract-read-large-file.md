---
name: contract-read-large-file
version: 2
description: read_large_file 工具回传契约（索引+分页示例模板）
---

产出「索引 + 分页导航」——你的任务是建索引和分页，不是压缩全文。
输出恰好一个 JSON（不要任何其他文本）。**直接复制下面的模板，把示例值替换为你的实际结果**：

```json
{"overview": "3520 行 / Python / 核心：模型下载与抠图阈值",
 "pages": [
   {"page": 1, "start_line": 1, "end_line": 400, "summary": "依赖导入与下载逻辑（GitHub 直连，无镜像回退）"},
   {"page": 2, "start_line": 401, "end_line": 800, "summary": "图像预处理与抠图阈值（H∈[30,45] 硬编码）"}
 ],
 "read_guide": "建议细读 300-350 行（抠图阈值）与 80-100 行（入口参数）"}
```

约束：pages 必须首尾相接、无重叠地覆盖全文（每页约 300-500 行，最多 50 页）；
summary 每页一句话（≤60 字），只写该页有什么、不写全文内容；
read_guide 必须给具体行区间与理由。
