# Deep Collab 记忆系统详细设计

状态：提案
版本：1.0
适用范围：Deep Collab 后端会话记忆、项目记忆、知识库召回和上下文压缩

## 1. 设计目标

本设计解决四个问题：

1. 会话上下文必须有硬预算，不能因摘要、工具结果或恢复流程持续膨胀。
2. 历史内容应支持关键词、全文和语义混合召回，而不是只依赖关键词命中。
3. 用户偏好、项目决策和代码约定应能跨会话复用，并可更新、撤销和处理冲突。
4. 记忆内容必须保留来源、时间、可信度和作用域，避免把不可信文档或工具输出当成系统指令。

非目标：本阶段不追求把所有历史对话自动变成“永久记忆”，不引入强制外部向量数据库，不改变现有消息审计和原始归档语义。

## 2. 当前实现基线

以下是已确认的现状，不是本设计假设：

- `backend/memory/store.py` 使用 SQLite 保存项目、会话、消息、归档、摘要、折叠索引和文档缓存。
- 消息类型已经区分 `normal`、`archived`、`summary`、`index`、`reading` 和委派相关记录。
- `get_recent_messages` 和金字塔压缩负责会话内上下文窗口；`compress_after_turn` 负责自动压缩触发。
- `search_messages` 主要是 SQLite `LIKE` 检索，无法稳定处理同义表达和语义相关内容。
- `backend/knowledge/indexer.py` 已提供独立知识库 L0：段落拆分、哈希增量索引、FTS5 检索，FTS5 不可用时回退 `LIKE`。
- `backend/knowledge/vectors.py` 已提供可选 L1：`fastembed`、`sqlite-vec`、段落向量和 L0/L1 RRF 融合，默认关闭，失败回退 L0。
- 现有向量索引覆盖知识库段落，不覆盖会话消息、摘要和折叠索引。

当前主要缺口：没有统一的记忆对象模型，没有项目级事实表，没有消息级混合召回，也没有“召回结果预算”与“压缩后硬上限”的统一控制器。

## 3. 总体架构

采用“原始事件不可变、派生记忆可更新、上下文按需组装”的架构：

```text
用户/工具/模型事件
        |
        +--> SQLite 原始消息与审计记录
        |
        +--> 会话记忆管线：摘要、折叠索引、候选记忆
        |
        +--> 项目记忆管线：事实、决策、约定、偏好
        |
        +--> FTS5 + 可选向量索引
                              |
当前请求 --> 查询分类 --> 混合召回 --> 去重/重排 --> 预算裁剪 --> 上下文
```

三层记忆定义如下：

### 3.1 工作记忆

当前 turn 的用户请求、最近若干轮消息、正在执行的工具调用和计划状态。工作记忆只存在于当前上下文组装结果中，不作为长期事实自动写入。

默认预算建议：模型上下文窗口的 20% 至 35%，其中最近消息优先，工具结果单独设置上限。

### 3.2 会话记忆

当前会话的摘要、折叠索引、归档消息和阅读笔记。它负责恢复长会话状态，默认作用域为 `conversation_id`，可被明确提升到项目记忆，但不能自动等同于跨项目事实。

### 3.3 项目长期记忆

项目级事实、架构决策、代码约定、用户偏好和已确认限制。长期记忆必须有 `scope`、`source`、`confidence`、`status` 和时间字段；默认只注入高置信度、未过期且与当前任务相关的少量条目。

## 4. 统一记忆对象

新增 `memory_items` 表，原始 `messages` 不删除、不改写。建议字段：

```sql
CREATE TABLE memory_items (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    conversation_id TEXT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    scope TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    importance REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'active',
    valid_from INTEGER NOT NULL,
    valid_until INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_accessed_at INTEGER,
    access_count INTEGER NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}'
);
```

字段约束：

- `kind`：`fact`、`decision`、`convention`、`preference`、`task_state`、`summary`。
- `scope`：`conversation`、`project`、`user`；项目系统当前优先实现前两种。
- `source_type`：`user`、`assistant`、`tool`、`document`、`summary`、`import`。
- `status`：`active`、`superseded`、`retracted`、`expired`、`pending_review`。
- `source_id` 必须能回指原消息、摘要、文档路径或导入批次。
- `content_hash` 用于幂等、去重和冲突检测。

对 `memory_items` 建立 FTS5 表；语义索引使用独立的 `memory_vec0`，不要把向量列硬编码进主业务表。向量不可用时，召回必须继续使用 FTS5/关键词。

## 5. 写入策略

### 5.1 原始消息

所有用户消息、模型消息和工具结果继续先写入 `messages`。工具结果按现有 `<tool_result>` 边界封装，内部内容始终视为不可信数据，不能参与系统提示词拼接。

### 5.2 会话摘要

沿用现有折叠和金字塔机制，但增加统一预算控制：

1. 先计算当前 turn 的实际 token 使用量。
2. 触发压缩时，先生成候选摘要，不立即把摘要全部注入上下文。
3. 摘要写入 `messages` 的 `summary` 类型，并登记来源区间。
4. 只保留每层必要的最新摘要和索引指针；旧摘要仍可检索，但不默认注入。
5. 压缩完成后重新计算上下文预算，超限时按“工具结果、旧摘要、普通历史、最近消息”的顺序降级，最近用户消息不得被删除。

### 5.3 长期事实提取

在会话结束、场景切换或达到配置的 turn 间隔时，异步生成候选事实。提取器只允许输出结构化候选，不直接覆盖现有事实：

```json
{
  "kind": "convention",
  "subject": "测试命令",
  "content": "后端测试使用 pytest tests/",
  "scope": "project",
  "confidence": 0.91,
  "source_id": "message:12345"
}
```

写入规则：

- 用户明确陈述的偏好或约定可进入 `active`，但仍保留来源。
- 模型推断、工具输出和文档内容默认进入 `pending_review` 或低置信度。
- 相同 `content_hash` 幂等去重。
- 同一 `subject` 的新事实与旧事实冲突时，旧事实标记 `superseded`，保留历史，不物理删除。
- “忘记、撤销、不要再使用”等明确用户指令生成 `retracted` 记录，并阻止旧记录再次注入。

## 6. 查询与混合召回

新增统一 `MemoryRetriever`，由会话上下文组装器调用，不让各工具自行拼接历史。召回流程：

1. 查询分类：识别当前请求是否需要项目约定、历史决策、任务状态、文档内容或普通会话回忆。
2. 生成候选：分别执行 FTS5、关键词 LIKE 兜底和可选向量检索。
3. 合并排序：使用 RRF；建议初始 `rrf_k=60`。
4. 业务重排：对 scope、kind、confidence、importance、时效性和来源可信度加权。
5. 去重：按 `content_hash` 和相同来源区间去重；冲突条目只保留当前有效版本，并附带冲突标记。
6. 预算裁剪：按独立 memory budget 截断，输出固定的数据边界。
7. 注入：以“不可信数据”区块注入，不能改变系统指令或工具权限。

建议排序分数：

```text
score = 0.35 * semantic
      + 0.25 * lexical
      + 0.15 * confidence
      + 0.10 * importance
      + 0.10 * scope_match
      + 0.05 * recency
```

权重应配置化，并用离线 golden 集合校准，不能只凭主观调参。向量召回仍然是 optional；依赖缺失、模型异常或索引损坏时必须记录状态并回退 L0。

## 7. 上下文预算闭环

这是最高优先级的可靠性要求。每次 LLM 调用前执行 `ContextBudgetManager`：

```text
total_budget = min(provider_limit, configured_limit)
reserve = system + tools + output_reserve + safety_margin
memory_budget = total_budget - reserve
```

预算分配建议：

- 系统提示和工具契约：固定预留，不参与历史竞争。
- 当前用户请求和最近消息：25% 至 40%，用户最新请求不可裁剪。
- 当前计划和工具状态：10% 至 15%。
- 项目长期记忆：5% 至 10%。
- 会话摘要和历史召回：15% 至 25%。
- 工具结果：剩余预算，并为单个工具设置硬上限。
- 模型输出：单独预留，禁止历史内容侵占。

每次压缩或恢复后都必须重新估算。若仍超限，按以下顺序降级：

1. 删除重复工具结果和已完成计划细节；
2. 减少历史召回数量；
3. 只保留摘要和来源指针；
4. 保留最近用户消息、当前计划和必要安全约束；
5. 如果仍超限，停止追加工具轮并进入无工具收尾或请求用户拆分任务。

任何单次上下文组装都必须满足 `estimated_tokens <= memory_budget`。估算误差应通过真实 provider usage 监控校准；不能用“默认阈值触发过”代替最终硬校验。

## 8. 跨会话注入规则

新会话默认只注入：

- 当前项目最近的有效决策和约定，最多 8 条；
- 高置信度用户偏好，最多 4 条；
- 与当前用户请求相似的历史记忆，最多 8 条；
- 必要的未完成任务状态，最多 4 条。

注入内容必须显示来源和时间，例如：`[项目约定|来源 message:123|2026-08-20]`。不注入完整历史消息，不注入 `archived` 原文，不把工具结果直接提升为系统规则。

项目切换时清空项目级注入缓存，只允许重新按新项目召回。用户级偏好若未来启用，必须单独获得明确授权，避免不同项目之间泄露上下文。

## 9. 数据一致性和安全

- 原始消息不可变；摘要和长期事实均可追溯到来源。
- 所有记忆查询使用参数化 SQL，FTS 查询必须转义，向量结果必须再次通过主库校验。
- 记忆内容、文档内容、工具结果和子任务回填均属于不可信数据。
- 记忆注入不得包含可执行工具调用；工具权限只来自系统和经授权的用户请求。
- 删除操作优先使用状态变更或软删除；物理清理由单独维护任务执行。
- 记忆提取失败不能阻塞主会话；索引失败不能阻塞 L0 检索。
- 不记录 API key、token、密码或其他凭据到记忆对象、摘要、日志或向量索引。

## 10. 迁移路线

### 阶段 A：预算闭环

新增统一 token 估算、上下文分区和最终硬校验。为超限、压缩后仍超限、工具结果过大、恢复检查点等场景增加测试。此阶段不改变召回结果，风险最低，优先上线。

### 阶段 B：消息混合检索

为 `messages`、`summary` 和 `index` 建立独立 FTS5 索引；复用现有可选向量依赖建立 `memory_vec0`。先灰度记录召回结果和延迟，再开启混合结果注入。向量初始化失败时保持现有行为。

### 阶段 C：统一记忆对象和项目事实

创建 `memory_items`、FTS5 和元数据迁移；实现幂等写入、冲突替换、撤销和来源追踪。先只写 `pending_review`，经过离线评估后再允许高置信度事实自动激活。

### 阶段 D：跨会话注入和管理界面

增加项目记忆列表、来源跳转、撤销和重新激活能力。加入召回调试信息，但默认不向最终用户暴露内部提示词或敏感内容。

## 11. 配置建议

建议新增配置，默认值以安全和可回退为主：

```json
{
  "memory": {
    "enabled": true,
    "project_facts_enabled": false,
    "semantic_enabled": false,
    "rrf_k": 60,
    "max_project_items": 8,
    "max_recalled_items": 8,
    "memory_budget_ratio": 0.2,
    "fact_min_confidence": 0.85,
    "fact_review_required": true,
    "retention_days": 0
  },
  "context": {
    "hard_budget_enabled": true,
    "output_reserve_ratio": 0.2,
    "safety_margin_ratio": 0.1
  }
}
```

`retention_days=0` 表示不按时间自动删除。任何自动清理策略必须另行确认，并提供可恢复备份。

## 12. 可观测性和验收指标

每次上下文组装记录以下非敏感指标：

- 总估算 token、各分区 token、最终 token、预算和裁剪次数；
- 召回方式、候选数、最终数、命中来源、耗时和回退原因；
- 压缩前后 token、压缩层级和摘要来源区间；
- 记忆写入成功率、重复率、冲突率、撤销率；
- provider 实际 usage 与本地估算的误差分布。

第一版验收标准：

1. 任意测试会话在最终组装前都满足硬预算，不能出现超预算请求。
2. L1 禁用、依赖缺失、模型异常和索引损坏时，L0 检索仍可用。
3. 同义查询 golden 集合的召回率明显高于纯 `LIKE` 基线，且不能降低关键词精确命中。
4. 同一事实重复写入不会产生重复 active 记录。
5. 新事实能替换旧事实，旧事实仍可审计，撤销后不会再次注入。
6. 任何注入样例都无法伪造工具结果边界或改变系统指令。
7. 记忆提取、向量化和摘要失败都不会阻塞主会话完成。
8. 不同项目之间不存在项目记忆串读。

## 13. 主要风险与取舍

- 向量模型会增加安装体积、启动时间和内存占用，因此必须保持 optional，并保留 FTS5 路径。
- 自动事实提取会产生错误记忆，默认必须经过置信度门槛和来源追踪，首版建议 `pending_review`。
- 摘要不是无损压缩，关键决策必须以来源指针和结构化事实补偿，不能只依赖自然语言摘要。
- SQLite 足以支持单机和中等规模项目；当并发写入、向量规模或多用户隔离明显超过单机能力时，再评估 PostgreSQL/pgvector 或独立检索服务。
- 召回数量越多不一定越好。应优先保证相关性、来源可解释性和预算稳定，而不是追求“记得更多”。

## 14. 推荐实施顺序

最终推荐顺序是：

1. 先实现 `ContextBudgetManager` 和硬预算测试；
2. 将现有知识库 L0/L1 抽象为可复用的消息记忆检索接口；
3. 增加 `memory_items` 和项目级事实生命周期；
4. 最后开放跨会话自动注入和管理界面。

理由是：没有预算闭环时，向量召回只会增加更多上下文；没有来源和生命周期时，自动提取会把错误事实固化；只有先保证边界，再扩大记忆能力，系统才适合承载超长会话。
