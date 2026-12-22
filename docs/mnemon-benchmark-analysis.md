# dsh-mnemon 对照分析：DeepCollab 可借鉴点

状态：分析结论
分析对象：`omdsh-dev/dsh-mnemon`（DSH 插件）与本仓库 `backend/memory`、`backend/orchestration`
结论来源：本仓库源码逐处核对，行号为当前工作区版本

## 1. 比对基准

dsh-mnemon 值得拿来做参照的只有四个机制，其余（插件市场、第三方 Provider、多包拆分）与单体应用无关：

1. 三层记忆按访问模式分开存：常驻小份（每轮注入，硬预算 4 KiB / 10 KiB）、项目文档（注入目录，命中再读全文）、证据库（按需召回有界结果）。
2. `Source / Strategy / View` 三段：Source 拥有数据，Strategy 只产出 ViewSpec 提案（不碰数据、不产生副作用），Core 校验后组装**不可变 View** 并钉在该回合上，读取走 route + ReadGrant 再校验。
3. 写入交给独立后台 task Agent：判价值、去重、蒸馏、给回执；worker 不能调用 forget；每轮只写一层。
4. 硬预算纪律：常驻部分被预算卡死，其余只是目录而非内容。

## 2. DeepCollab 现状（核对结论）

### 2.1 已有且做得不弱

| 能力 | 证据 |
|---|---|
| 统一记忆对象，字段与设计文档 §4 一致（kind/scope/source_type/source_id/confidence/importance/status/valid_from/valid_until/access_count） | `backend/memory/store.py:375-396` |
| 完整生命周期：幂等 upsert、supersede、retract、pending→confirm→reject、全局/项目双 scope | `store.py:3238-3410`、`3455-3475` |
| 常驻层带硬上限：全局 1500 字符、项目 1500 字符、偏好 1000 字符，超限截断并提示可用工具读全文 | `backend/orchestration/fsm.py:409-411`、`445-446`、`464-465`、`485-486` |
| 项目事实注入带来源与日期：`[项目事实|kind=…|来源 …|YYYY-MM-DD]`，项目 8 条 + 全局 8 条 | `fsm.py:495-511`、`backend/memory/facts.py:15-46` |
| 事实提取默认落 pending，用户确认才注入；提取失败不阻塞压缩 | `store.py:3521-3600`、`1921-1923` |
| 金字塔压缩：level=0 块摘要 → `merge_factor` 段合并 → 水位幂等推进 | `store.py:1746-1940` |
| 消息侧 FTS5 全文索引 + LIKE 回退 + 时窗检索 | `store.py:398-420`、`1239-1245`、`1214-1231` |
| 知识库 L0 FTS5 + 可选 L1 向量 + RRF 融合（k=60） | `backend/knowledge/indexer.py:198-256`、`vectors.py:196` |
| 子会话上下文水位两档（warn/seal），到收尾线结构化收尾 | `backend/tools/subtask_tool.py:170-176`、`1802-1838` |

### 2.2 实际缺口

| 缺口 | 证据 | 性质 |
|---|---|---|
| 项目事实注入是**静态排序**，与当前请求无关 | `store.py:3285` `ORDER BY importance DESC, updated_at DESC LIMIT ?` | 相关性缺失 |
| `memory_items` 没有检索能力：只有 `search_memory_items`（LIKE），且**无任何调用点** | `store.py:3615-3630`，全仓检索仅定义处一处 | 已建未接 |
| 设计文档要求的 `memory_items` FTS5 表与 `memory_vec0` 未实现 | `docs/memory-system-design.md` §4 要求，`store.py:398-420` 只建了 `message_fts` | 未实现 |
| 消息级硬预算只在主链路一处执行 | `fsm.py:1913-1915` 是 `enforce_budget` 全仓唯一调用点；`role_runner.py` 只有工具结果截断（`760-796`），无消息级预算 | 覆盖不全 |
| 注入内容不可追溯：`get_memory_details` 无调用点 | `store.py:2963` 仅定义 | 审计缺失 |
| 记忆写入触发点单一：只有压缩时批量提取，用户无法一键「记住这条」 | `store.py:1605`、`1674`、`1921`、`2069`、`2433` 均在压缩路径上 | 触达缺失 |
| 注入逻辑硬编码在 `_inject_memory_notes`，不可插拔 | `fsm.py:414-514` | 可扩展性 |

## 3. 逐项比对

| dsh-mnemon 机制 | DeepCollab | 判定 |
|---|---|---|
| 三层按访问模式分层 | 常驻（记忆文件 + 事实）/ 会话（金字塔摘要 + 折叠索引）/ 证据（search_history、search_knowledge_base）三档已存在 | 已有，结构等价 |
| 常驻层硬预算 | 字符级上限已存在，但口径是固定字符而非 token 比例 | 部分有：口径需统一 |
| 项目文档「目录 + 命中读全文」 | 有 `project_index.md` 位置引导（`fsm.py:524-558`，仅 optimization 会话）与知识库检索；无通用文档目录注入 | 部分有 |
| 证据库按意图自适应召回 | `search_history` 是关键词/时窗召回，未按意图分类 | 没有 |
| 不可变 View + 回合绑定 + ReadGrant | 无。每次 `build_messages` 现场拼，turn 内只有 `memory_notes_cache_var` 缓存（`fsm.py:513`） | 没有 |
| Strategy 提案 / Core 校验分离 | 无，注入逻辑单函数直连 | 没有 |
| Source 可插拔（换 Provider 不迁数据） | 无，记忆后端固定 SQLite | 没有，且不建议做 |
| 后台写入 Agent + 回执 | `fact_extractor`（牛马模型，失败回退临时工）+ pending 行；无回执文案，触发时机是压缩而非用户按键 | 部分有 |
| worker 不能 forget | 提取器只能 `insert_pending_memory`，不能直接 active，也无删除通道 | 已有等价约束 |
| 每轮只写一层 | 无对应约束（提取器只写 memory_items 一层，天然满足） | 等价满足 |

## 4. 值得借鉴的点（按收益/成本排序）

### 4.1 注入改为「按当前请求相关性召回」（收益最高，成本中等）

现状是 `importance DESC, updated_at DESC LIMIT 8`，等于永远注入同一批「最重要」的事实。请求换了主题，注入内容不变。dsh-mnemon 的做法是按意图选召回路径、只给有界结果。

最小落地路径：注入前用当前用户消息对 `memory_items` 做一次检索，把命中的条目提到前面，未命中的用 importance 补位；保留 limit=8 不变。复用已存在的 `search_memory_items` 即可，不必先建向量。

### 4.2 给 `memory_items` 建 FTS5（收益高，成本低）

`message_fts` 的建表与触发器模式可直接照搬（`store.py:398-420`）。这是设计文档 §4 已规划但未做的部分，也是 4.1 落地的配套前提。向量索引（`memory_vec0`）可以继续缓，`message_fts` 的经验说明 FTS5 单条路径已足够。

### 4.3 预算控制器下沉到所有通道（收益高，成本中高）

目前只有 `_run_autonomy` 调 `enforce_budget`。子会话靠水位收尾（`subtask_tool.py:1802`），专家/牛马/评审通道只有工具结果截断。dsh-mnemon 的核心纪律是「每个回合都锁一个受预算约束的视图」，这与通道无关。

落地注意：`enforce_budget` 当前的降级策略会删历史 user/assistant 对（`backend/memory/budget.py:84-125`），对子会话语义不合适——子会话正确的动作是收尾交回，不是丢历史。所以不是简单加一处调用，需要按通道区分降级策略。

### 4.4 注入可审计（收益中，成本低）

`get_memory_details` 已经写好但没有调用点。按回合记录「这一轮注入了哪些记忆项/事实/文件」并随消息展示，成本很低，收益是可解释性——用户能核对自己说的东西到底有没有进上下文。

### 4.5 增加显式「记住这条」（收益中，成本中）

现在只能等压缩时被提取。dsh-mnemon 把这个做成用户按键触发独立后台任务。DeepCollab 已有 `insert_pending_memory` 与确认接口，缺的只是一个入口和触发路径。

## 5. 明确不建议照搬的部分

- **`Source / Strategy / View` 三段抽象**：这套设计的价值在于「第三方可替换、宿主进程内不可信组件隔离」。DeepCollab 是单体 Python 应用，记忆后端只有 SQLite 一种，引入三层抽象只增加间接层。抽象要等服务商数量增长再补。
- **不可变 View + ReadGrant 的租约机制**：安全的边界是「同一进程内的可信代码」，没有真正的外部不可信 Source，租约校验得不到收益。
- **第三方 Memory Provider 接入**：会把对话内容发到外部服务（dsh-mnemon 自己也把这条列为数据出境风险），与本地 SQLite 的定位冲突。
- **四类图（temporal/entity/causal/semantic）**：这是底层 Mnemon 的实现选择，当前记忆量级下 `importance + 时间 + 关键词` 已够用；图结构需要额外的建图与维护成本，收益要在记忆条目上千后才显现。

## 6. 一句话结论

DeepCollab 的记忆栈在「对象模型 + 生命周期 + 压缩 + 写入确认」上已经与 dsh-mnemon 同档，真正的差距在**读取侧**：注入是静态的、记忆项没有检索、预算只覆盖主链路、注入不可追溯。借鉴优先级应为 4.1 → 4.2 → 4.4 → 4.3 → 4.5，架构抽象（Source/Strategy/View）不必要。
