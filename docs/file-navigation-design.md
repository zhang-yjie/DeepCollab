# 文件导航工具详细设计（outline / symbol_detail / read_lines / project_index）

状态：实施中
版本：1.0（v3 方案 + 三轮评审意见落定）
适用范围：Deep Collab 后端文件导航工具改造（`backend/tools/file_tools.py` 家族的导航能力升级）

## 1. 设计目标

1. 主模型按需阅读代码：先看结构（索引），再下钻原文，避免整读大文件撑爆上下文。
2. 上下文预算硬约束：单次 8K token、累计 = 上下文窗口 50%，索引免费；预算做成配置项。
3. 符号提取可验收：recall ≥ 97%（硬门槛，不达标为该语言条件引入 tree-sitter），precision ≥ 90%（软门槛）。
4. 向后兼容：`file_read` 现有行为、调用方（fsm.py、apply_patch_tool.py、reading_tool.py、search_tools.py）完全不动。

非目标：不改 `read_document` 阅读管线、不改 `inspect_code` 调研工具；不一开始引入 tree-sitter（条件引入策略见 §8）；不做跨文件引用查询（grep 已覆盖"谁出现"）。

## 2. 当前实现基线（已验证事实）

- `backend/tools/file_tools.py` 的 `FileReadTool`：小文件全文返回；>25KB 或 >800 行返回结构摘要（`_build_structure_summary`：文件头注释 + 正则顶层 def/class 清单最多 150 条 + 末尾 12 行）；支持 `start_line`/`end_line` 行区间（1-based 含端点）；`full=true` 在大文件上被降级为结构摘要。
- 符号提取仅为单条正则 `_SYMBOL_RE`（`^\s*(?:async\s+def|def|class)\s+...`），只覆盖 Python 顶层定义，无函数体范围、无 confidence、无多语言。
- 预算设施：`backend/orchestration/context_usage.py` 提供 `context_window_for_model(model, cfg)`（窗口查表）与 `estimate_context_used(conv_id, memory)`（会话占用估算）。
- 配置：`backend/data/config.json` 已有 `reading` 段（`direct_chars` 等），新增 `nav` 段仿照。
- 工具注册：`backend/tools/__init__.py` 集中注册，权限档在注册后统一设置（`file_read` 等为 `{"read"}`）。

## 3. 总体架构

```text
模型工具调用
   |  outline / symbol_detail / read_lines / project_index（tools/code_nav_tools.py 工具壳）
   v
backend/code_nav.py（纯逻辑，规避 tools 包循环导入）
   |-- 符号提取器（行级扫描 + 括号/缩进配平，6 语言）
   |-- token 估算（4 字符 ≈ 1 token）
   |-- 预算记账（模块级 {conv_id: tokens}，进程内生命周期）
   |-- 项目索引快照（backend/data/memory/nav_index.json，原子写）
   |-- 路径安全复用 file_tools._resolve_path / _require_access
```

## 4. 操作契约

通用约定：行号 1-based、闭区间；路径为相对工作区或绝对路径；所有错误返回统一结构
`{"code": str, "message": str, "retryable": bool, "details": dict}`（放在 ToolResult.message 内，JSON 文本）。

### 4.1 outline(file, offset=0, limit=200)

文件符号索引（免费，不计入预算）。

请求：`file`（必填）、`offset`（符号序号，0-based，默认 0）、`limit`（默认 200，最大 500）。

返回 data：
```json
{
  "file": "src/a.py",
  "language": "python",
  "total": 42,
  "offset": 0,
  "limit": 200,
  "has_more": false,
  "symbols": [
    {"name": "parse", "kind": "function", "range": [12, 38],
     "confidence": 1.0, "skeleton": "def parse(text: str) -> dict:", "deps": []}
  ]
}
```

符号排序：按起始行号升序；同起始行按名称字典序。嵌套定义（类内方法、函数内函数）作为独立符号列出（不计缩进层级）。

### 4.2 symbol_detail(file, symbol_ref)

单符号详情：符号元数据 + 符号体原文（计入预算）。

请求：`file`（必填）、`symbol_ref`（必填，`{"name": str, "kind": str, "range": [start, end]}` 三元组，来自 outline 返回值）。

返回 data：
```json
{
  "file": "src/a.py", "language": "python",
  "symbol": {"name": "parse", "kind": "function", "range": [12, 38],
             "confidence": 1.0, "skeleton": "def parse(...):", "deps": []},
  "content": "12: def parse(text: str) -> dict:\n13:     ...",
  "truncated": false
}
```

定位规则：按 name + kind + start_line 在 outline 结果中匹配；不唯一时取 range 与请求 range 完全一致者，仍不唯一取第一个并置 `confidence` 为 0.5。未命中返回 `NAV_SYMBOL_NOT_FOUND`。

### 4.3 read_lines(file, start_line, end_line)

原文区间读取（计入预算）。替代 file_read 的行区间模式（file_read 保留兼容）。

请求：`file`（必填）、`start_line`（必填，1-based）、`end_line`（必填，含端点，可大于总行数则截断到末行）。

返回 data：
```json
{
  "file": "src/a.py", "language": "python",
  "total_lines": 1200,
  "start_line": 10, "end_line": 309,
  "truncated": true, "next_start_line": 310,
  "budget": {"used_tokens": 3100, "single_limit": 8000, "cumulative_used": 52000, "cumulative_limit": 64000},
  "lines": "10: ...\n11: ..."
}
```

行内容带行号前缀（`{行号}: {原文}`，与 file_read 现有区间模式一致）。

### 4.4 project_index(dir="")

项目级轻量目录（免费）：文件清单 + 每文件符号数/行数，不展开符号明细。

返回 data：
```json
{
  "dir": "",
  "total_files": 183, "total_symbols": 4200,
  "files": [
    {"path": "backend/main.py", "language": "python", "lines": 900, "symbols": 42},
    {"path": "src/store.ts", "language": "typescript", "lines": 300, "symbols": 15}
  ],
  "skipped": [{"path": "assets/big.bin", "reason": "binary"}],
  "ts": "2026-08-07 12:00:00"
}
```

展开某文件用 `outline`。递归遍历默认排除：`.git`、`node_modules`、`.venv`、`__pycache__`、`dist`、`build`、`.trash`、`.superguy`、`checkpoints`。

## 5. 预算语义

- 单次预算 `nav.budget.single_tokens = 8000`：read_lines / symbol_detail 返回原文的 token 估算（4 字符 ≈ 1 token）超过则截断，置 `truncated=true` + `next_start_line`（下次续读起点）。
- 累计预算 `nav.budget.cumulative_ratio = 0.5`：`cumulative_limit = context_window_for_model(当前模型, config) × 0.5`。本会话内 read_lines/symbol_detail 原文 token 累计超过则返回 `NAV_BUDGET_EXCEEDED`（retryable=false，语义：本会话导航阅读额度已耗尽，改用手动小步读取或搜索定位）。
- 索引免费：outline、project_index 及 outline 中的符号元数据不计费。
- 记账实现：模块级 dict `{conv_id: {"tokens": int}}`，进程内生命周期；压缩/重启后自然重置（预算为软约束，重置可接受）。提供 `reset_nav_budget(conv_id)` 供测试。
- 单次截断不消耗超过预算的部分（截断后按实际返回估算入账）。
- 配置项可调：`config.json` 新增 `nav` 段（见 §7），运行时经 `config_var` 读取。

## 6. 符号提取器规格（v1 行级扫描 + 配平）

### 6.1 支持语言与定义模式

| 语言 | 扩展名 | 提取目标 | 体边界规则 |
|---|---|---|---|
| python | .py | def（含 async）、class、类内方法、函数内函数 | 缩进配平（空行/注释/续行跳过） |
| javascript | .js | function、class、interface（JSDoc 类型）、方法、箭头函数（`name = (...) =>`） | `{}` 括号配平 |
| typescript | .ts/.tsx | function、class、interface、enum、方法、箭头函数 | `{}` 括号配平 |
| go | .go | func（含 receiver 方法）、type X struct、type X interface | `{}` 括号配平 |
| rust | .rs | fn（pub/async）、struct、enum、trait、impl 内方法 | `{}` 括号配平 |
| java | .java | class、interface、enum、方法（含 static/修饰符链） | `{}` 括号配平 |

- 匿名函数/箭头函数表达式（不赋名的 `=>`）、lambda、变量声明、import、type alias 不提取（v1 范围）。
- 嵌套定义（类内方法、函数内函数）提取为独立符号，kind 为 method（类内）或 function（函数内）。
- 定义行匹配但无体（单行 `def x(): pass`、`class X {}` 空体）→ end = 定义行。
- 字符串/注释内的 `{` `}` 不参与配平（跳过 `"..."` `'...'` `` `...` ``、`//` 行注释、`/* */` 块注释）。

### 6.2 输出字段

- `name`：符号名。
- `kind`：function / method / class / struct / interface / enum / trait。
- `range`：[start_line, end_line]，1-based 闭区间，start = 定义行。
- `confidence`：1.0（配平闭合且边界合理）；0.7（EOF 未闭合，end 截断到文件末行）；0.5（定义行匹配但体边界不确定，如裸 `{` 开头或无缩进的类内方法）。
- `skeleton`：定义行原文去缩进，截断 200 字符。
- `deps`：v1 恒为 `[]`（字段保留，后续迭代填充函数体内顶层调用）。

### 6.3 护栏

- 单文件字符数 > 5,000,000：拒绝提取，返回 `NAV_TOO_LARGE`（与 read_document 上限一致，消除 5MB 矛盾）。
- 单文件符号数 > 5,000：停止提取，`NAV_TOO_MANY_SYMBOLS`（防病态生成文件）。
- 二进制/图片（magic bytes）：拒绝，`NAV_BINARY`。

## 7. 配置

`backend/data/config.json` 新增段（默认值）：
```json
"nav": {
  "budget": {"single_tokens": 8000, "cumulative_ratio": 0.5},
  "extractor": {"max_chars": 5000000, "max_symbols": 5000}
}
```

## 8. 验收口径（可判定）

- 真值集：`backend/tests/fixtures/nav/<lang>/` 每语言 20 个真实文件 + 每文件 `<name>.golden.json`（符号清单：name + kind + start_line）。
- golden 规则（标注口径）：命名函数（含 async）、类方法、类、struct、interface、enum、trait；含嵌套定义；不含匿名函数、lambda、变量、import、type alias、属性声明。
- 统计：`recall = 命中 golden 数 / golden 总数`；`precision = 命中数 / 提取器输出总数`；按 name + start_line 匹配（严格匹配）；按语言分别统计。
- 门槛：**recall ≥ 97% 硬门槛**——某语言不达标 → 触发该语言 tree-sitter 条件引入（后续迭代，不在本实施内）；**precision ≥ 90% 软门槛**——不达标记录并人工复核提取规则。
- 验收脚本：`backend/tests/fixtures/nav/run_recall.py`（可独立运行，输出各语言 recall/precision 表 + 未命中明细）。

## 9. 快照协议（project_index 缓存）

- 缓存文件：`backend/data/memory/nav_index.json`（单文件 JSON，全部条目）。
- 条目：`{"path": ..., "language": ..., "lines": n, "symbols": n, "mtime": float, "size": int, "extractor_version": 1}`。
- 增量：每次调用 walk 目录，stat 比对 mtime/size/extractor_version，变化文件重提取，未变化复用缓存。
- 原子写：先写 `<file>.tmp` 再 `os.replace`；JSON 损坏或版本不符 → 整缓存重建，不报错。
- 缓存仅存元数据（符号数/行数），不含符号明细（明细由 outline 实时提取）。

## 10. 安全矩阵

| 风险 | 对策 |
|---|---|
| 路径穿越/越权读取 | 复用 `file_tools._resolve_path`（realpath）+ `_require_access`（工作区内放行、区外授权、拒绝目录硬拒） |
| 二进制/图片伪装文本 | magic bytes 检测拒绝（PNG/JPEG/GIF/BMP/WEBP/PDF 等） |
| 超大文件拖垮解析 | 5MB 字符上限 + 5000 符号上限 |
| 病态括号拖垮配平 | 配平扫描 O(n) 单遍 + EOF 未闭合降级 0.7 截断，不回溯 |
| 缓存注入/损坏 | 缓存仅含元数据、JSON 损坏即重建、路径为 walk 产物非用户输入 |
| 预算绕过 | 记账在工具壳内统一入账，不依赖模型自觉 |

验收方式：测试覆盖路径拒绝、二进制拒绝、超限拒绝、预算耗尽、缓存损坏重建五类用例（§11）。

## 11. 测试计划

`backend/tests/test_code_nav.py`：
1. 契约测试：四操作参数校验、错误结构、分页字段、行号语义（1-based 闭区间）。
2. 预算测试：单次截断（truncated/next_start_line）、累计耗尽（NAV_BUDGET_EXCEEDED）、索引不计费、reset 后可继续。
3. 提取器测试：6 语言各 2-3 个手写样例（嵌套、字符串内括号、未闭合降级、单行体）。
4. 安全测试：工作区外拒绝、二进制拒绝、超 5MB 拒绝、缓存损坏重建。
5. recall 验收：跑真值集，输出各语言 recall/precision（门槛见 §8）。

## 12. 实现期决策记录（评审遗留细节的当场定案）

| 决策点 | 定案 | 理由 |
|---|---|---|
| range 开闭 | 闭区间 [start, end] | 与 file_read 现有 start_line/end_line 含端点语义一致 |
| 行号起点 | 1-based | 与 file_read 一致，避免两套行号体系 |
| 符号分页单位 | 条数 200/批（最大 500） | 符号是离散实体，按条数分页比按行自然 |
| 原文分页单位 | token（单次 8000） | 评审 #8：行数不能证明不截断，token 是真实计费单位 |
| 记账生命周期 | 进程内 dict，压缩/重启重置 | 预算为会话软约束，持久化无收益 |
| 累计上限取值 | 窗口 × 0.5（含全部上下文用途） | 用户拍板：读文件与思考推理各半 |
| 6 语言清单 | python/js/ts/go/rust/java | 覆盖本项目自身（py/ts）与主流后端语言 |
| deps 字段 | v1 恒空 | 避免范围失控，字段入 schema 保契约稳定 |
| 工具形态 | 新增 4 个独立工具，file_read 不动 | 现有调用方（fsm.py 等）零改动，工具名不冲突 |
| 缓存位置 | backend/data/memory/nav_index.json | 系统数据目录，非用户工作区，无污染 |
