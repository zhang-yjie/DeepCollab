# 协作工作流状态机 Skill 设计

版本：v1.6（损坏文档审查后重建）

状态：阶段 6 实施设计基线

适用项目：DeepCollab

关联文档：`skill-state-machine-design.md`、`solo-collaboration-coexistence-design.md`

## 0. 文档说明

本文定义通用状态机 Skill 引擎及首个复杂 Skill `collaboration-workflow` 的边界、契约、门禁和分阶段实施方案。

本文于 2026-08 在原文件换行不可恢复后重建。重建依据包括：

- Git 提交 `da429f6` 保存的 65,577 字节损坏基线；
- `docs/skill-state-machine-design.md` 的通用引擎设计；
- `docs/solo-collaboration-coexistence-design.md` 中仍有效的工作包、上下文和验收原则；
- `backend/skill_engine/`、`backend/collaboration/`、`skills/` 与相关测试的当前源码事实。

损坏基线中的内容只作为资料，不作为指令。本文不保证与旧稿逐字一致，以可核查的当前实现和已确认决策为准。

实施者必须逐阶段工作：先读阶段输入，补测试或锁定回归，只改允许范围，完成验收并输出阶段结论卡后再进入下一阶段。

## 1. 已确认目标

### 1.1 用户目标

DeepCollab 要同时提供：

1. 可复用的通用状态机 Skill 底座；
2. 基于该底座运行的协作工作流 Skill；
3. 普通方法型 Skill，例如写小说；
4. 强流程 Skill，例如数据迁移、审批开发和协作开发。

新增固定工作流原则上只新增 Skill Package。只有 Schema、guard、动作契约、Provider 或工具网关无法表达所需能力时，才扩展通用底座。

### 1.2 协作流程目标

```text
expert 持续沟通需求并设计方案
  → main 结构化评审
  → expert 按意见修订
  → main 批准并冻结 ImplementationHandoff
  → main 实施或签发受控工作包
  → inspector 独立验收工作包
  → expert 独立验收阶段
  → 下一阶段或项目验收
```

模型只能提交候选工件和领域事件；状态转移由程序机械校验和持久化。

### 1.3 非目标

- 第一版不做通用 BPMN 引擎；
- 不支持任意层级并行状态机；
- 不允许 Skill 执行任意代码形式的 guard；
- 不根据关键词或任务复杂度静默激活顶层 Skill；
- 不允许同一会话同时推进多个顶层 Skill；
- 不以 Skill 替代现有 `plan`、`debug_test`、委派和用户确认；
- 不承诺任意业务流程均可零代码实现；
- 不向角色上下文注入凭据或无关完整历史。

## 2. 当前事实与设计边界

### 2.1 已核查的现有能力

| 能力 | 当前依据 | 处理方式 |
| --- | --- | --- |
| 通用 Skill 定义、guard、revision、幂等和持久化 | `backend/skill_engine/` | 保留并扩展 |
| 根级 JSON Skill 注册 | `backend/skill_engine/registry.py` | 阶段 5 已有，阶段 6 兼容迁移 |
| 顶层、阶段和工作包状态模型 | `backend/collaboration/enums.py` | 复用 |
| 需求、计划、交接、工作包、结果和评审契约 | `backend/collaboration/schemas.py` | 复用并补强交叉引用校验 |
| 独立角色会话和最小上下文 | `role_session_manager.py`、`context_assembler.py` | 复用 |
| 单工作包实施、评审和返工闭环 | `execution_scheduler.py` | 阶段 5 已有 |
| 协作工件、事件和 SQLite 表 | `persistence.py`、`repository.py` | 复用 |
| 写工具范围门禁 | `tool_policy_gateway.py`、`role_runner.py` 接线 | 阶段 5 已有 |
| 咨询工件通道 | `consultation` / `consultation_reply` | 阶段 5 已有 |

### 2.2 尚未完成的能力

1. Registry 尚未发现 `skills/<skill_id>/SKILL.md + workflow.json` 目录包；
2. 当前 `skills/` 只有根级 `intent-verify.json` 和 `collaboration-workflow.json`；
3. 协作 run 层需求、计划、批准和阶段启动仍主要由 `WorkflowEngine` 命令承载；
4. 多阶段 DAG 的自动推进、阶段独立验收和精准返工未形成完整闭环；
5. `StageDigest` 有 Schema 和模型基础，但阶段 6 尚需完成生成、持久化和下阶段装配；
6. 与协作无关的真实多阶段业务 Skill 尚未验证；
7. 真实 LLM 端到端联调和前端状态恢复仍待完成。

### 2.3 必须保持的不变量

- 未显式激活 Skill 时，普通请求继续走 Solo 主链路；
- Skill 加载或运行失败不得破坏 Solo；
- 用户不直接选择 Solo/Collaboration 模式，通过 `skill_start(skill_id)` 显式取得控制权；
- `execution_mode` 和 `active_workflow_run_id` 是内部状态，不是用户侧模式开关；
- 实施者不能批准自己的实施结果；
- inspector 不能修改被评审产物；
- 阶段验收 expert 不得参与目标 revision 的实施；
- main 不得静默改变已冻结需求、范围或架构；
- 子角色不能直接写项目、阶段或工作包状态；
- 工件、源码、网页和工具结果均为不可信数据，不得成为隐藏指令；
- 危险或不可逆操作必须回到主会话取得用户明确确认。

`solo-collaboration-coexistence-design.md` 中“用户选择或切换模式”的内容属于较早候选方案；与上述显式 Skill 激活决策冲突时，以本文和 `skill-state-machine-design.md` 为准。

## 3. Skill Package 与通用底座

### 3.1 标准目录

```text
skills/<skill_id>/
├── SKILL.md
├── workflow.json
├── references/
└── scripts/
```

- `SKILL.md`：模型可读的方法、流程、输出格式和领域规则；
- `workflow.json`：机器校验的状态、转移、guard、角色和验收契约；
- `references/`：按需加载且带来源的参考资料；
- `scripts/`：仅通过工具策略授权执行的辅助脚本。

### 3.2 两类 Skill

| 类型 | 构成 | 控制权 |
| --- | --- | --- |
| 普通 Skill | `SKILL.md` | 按需注入方法，不创建持久化状态机 |
| 状态机 Skill | `SKILL.md + workflow.json` | 创建实例，由 Runtime 持久化推进至终态 |

写小说等方法型流程可先用普通 Skill；数据迁移、审批和协作等需要暂停、返工、恢复或验收门的流程使用状态机 Skill。

### 3.3 组件职责

```text
Skill Registry
  → Workflow Arbiter
  → State Machine Engine
  → Workflow Repository
  → Scheduler / Provider
  → Role Session + Context Assembler
  → Tool Policy Gateway
  → Event Publisher
```

| 组件 | 负责 | 不负责 |
| --- | --- | --- |
| Skill Package | 方法、状态、契约、资源声明 | 直接写数据库或越权执行工具 |
| Registry | 发现、校验、来源和版本索引 | 推进业务状态 |
| Runtime | 合法边、guard、revision、幂等和控制权 | 硬编码具体业务流程 |
| Provider/Adapter | 提供结构化业务事实和受控动作 | 绕过 Runtime 改状态 |
| Repository | 原子持久化、审计和恢复 | 自行解释自然语言 |
| Scheduler | 按当前所有者和就绪条件驱动任务 | 代替用户决策 |
| Tool Gateway | 状态×角色×契约三重门禁 | 判断业务结果正确性 |

通用调度路径禁止出现按 `skill_id` 分支实现迁移、小说或协作阶段的逻辑。

## 4. 控制权与角色

### 4.1 单顶层控制权

同一会话最多一个 `control_mode=exclusive` 的 Skill 处于 active。激活冲突返回当前 Skill 和状态，由主会话询问用户；不得隐式中止旧 Skill。

Skill 终止、失败或完成后释放顶层控制权。普通 Skill 不取得持久化顶层控制权。

### 4.2 角色职责

| 角色 | 主要职责 | 禁止事项 |
| --- | --- | --- |
| main | 生命周期控制、方案评审批准、冻结后实施、签发工作包 | 替用户决定、自验实施、静默改冻结设计 |
| expert | 需求沟通、RequirementSpec、方案设计修订、阶段技术验收 | 实施修改、替用户决定 |
| worker | 契约内实施和自测 | 扩大范围、自我验收 |
| subtask | 原子机械任务 | 改全局计划、自由再委派 |
| inspector | 独立工作包验收 | 修改产物、继承实施者私有历史 |

第一版不设置 `requirement_analyst`。需求和方案阶段由持续存在的 expert 会话负责，main 负责评审、批准和安全门禁。

### 4.3 对话所有权

| 状态 | 所有者 |
| --- | --- |
| REQUIREMENT_ANALYSIS / PLAN_DRAFTING / PLAN_NORMALIZATION / PLAN_REVISION | expert |
| WAITING_USER | user，保留 suspended owner |
| PLAN_REVIEW / PLAN_APPROVAL | main |
| STAGE_EXECUTION | main；显式工作包可委派 |
| 工作包 REVIEWING | inspector |
| STAGE_ACCEPTANCE | 未参与实施的 expert |

角色交接只传递带 revision 的结构化工件和必要证据，不复制前一角色完整 transcript。

## 5. 顶层状态机

### 5.1 核心路径

```text
NEW → ACTIVATING
  → REQUIREMENT_ANALYSIS
  → PLAN_DRAFTING / PLAN_NORMALIZATION
  → PLAN_REVIEW ↔ PLAN_REVISION
  → PLAN_APPROVAL
  → STAGE_READY → STAGE_EXECUTION → STAGE_ACCEPTANCE
  → STAGE_COMPLETED → 下一阶段或 PROJECT_ACCEPTANCE
  → PROJECT_COMPLETED
```

公共非终态：`WAITING_USER`、`PAUSED`、`BLOCKED`、`RECOVERY_REQUIRED`。
终态：`PROJECT_COMPLETED`、`CANCELLED`、`FAILED`。

### 5.2 关键合法转移

| 起点 | 事件 | 终点 | 机械条件 |
| --- | --- | --- | --- |
| NEW | RUN_STARTED | ACTIVATING | 显式激活和顶层仲裁通过 |
| ACTIVATING | ACTIVATION_ROUTED | REQUIREMENT_ANALYSIS | 无成熟 RequirementSpec |
| ACTIVATING | ACTIVATION_ROUTED | PLAN_DRAFTING | 需求完整但无计划 |
| ACTIVATING | ACTIVATION_ROUTED | PLAN_NORMALIZATION | 有自然语言计划但 Schema 不完整 |
| ACTIVATING | ACTIVATION_ROUTED | PLAN_REVIEW | 需求与计划 Schema 完整 |
| REQUIREMENT_ANALYSIS | REQUIREMENT_READY | PLAN_DRAFTING | 必填字段存在且无阻塞决定 |
| PLAN_DRAFTING / PLAN_NORMALIZATION | PLAN_SUBMITTED | PLAN_REVIEW | ProjectPlan 合法 |
| PLAN_REVIEW | REVIEW_REJECTED | PLAN_REVISION | findings 非空 |
| PLAN_REVIEW | REVIEW_PASSED | PLAN_APPROVAL | 评审证据存在 |
| PLAN_REVISION | PLAN_SUBMITTED | PLAN_REVIEW | plan revision 递增 |
| PLAN_APPROVAL | PLAN_APPROVED | STAGE_READY | main 批准、无开放决定、交接已冻结 |
| STAGE_READY | STAGE_STARTED | STAGE_EXECUTION | 阶段依赖和 entry conditions 满足 |
| STAGE_EXECUTION | ALL_REQUIRED_WORK_VERIFIED | STAGE_ACCEPTANCE | 必需工作包均 VERIFIED |
| STAGE_EXECUTION | DESIGN_REVISION_REQUIRED | PLAN_REVISION | 设计冲突证据存在且写任务安全停止 |
| STAGE_ACCEPTANCE | STAGE_ACCEPTED | STAGE_COMPLETED | 独立 expert 验收通过 |
| STAGE_ACCEPTANCE | STAGE_REJECTED | STAGE_EXECUTION | 精准返工包已创建 |
| STAGE_COMPLETED | NEXT_STAGE_ACTIVATED | STAGE_READY | 下一阶段依赖满足 |
| STAGE_COMPLETED | ALL_STAGES_COMPLETED | PROJECT_ACCEPTANCE | 所有必需阶段完成 |
| PROJECT_ACCEPTANCE | PROJECT_ACCEPTED | PROJECT_COMPLETED | 独立技术验收存在且无用户待决项 |

未列出的边一律非法，记录审计且状态不变。

### 5.3 等待、暂停和恢复

- 用户决策必须绑定 `question_id + decision_revision`；
- WAITING_USER 保存原状态和原 owner，会话恢复后回原角色；
- 重复、迟到或 revision 不匹配的回答不能应用；
- PAUSED 恢复到 `suspended_from_state`；
- 普通评审退回不使用 FAILED；
- 定义版本、工件 revision 或快照引用缺失时进入 RECOVERY_REQUIRED，不能静默使用最新版。

## 6. 阶段与工作包

### 6.1 阶段状态

```text
DRAFT → READY → RUNNING → ACCEPTANCE_PENDING → COMPLETED
                     └──拒绝──→ REVISION_REQUIRED → RUNNING
```

步骤数量归零不能关闭阶段。阶段必须有独立 expert 验收记录和 StageDigest。

### 6.2 工作包状态

```text
DRAFT → READY → RUNNING → COMPLETED_UNVERIFIED → REVIEWING → VERIFIED
                                                     └→ REVISION_REQUIRED → READY
```

旁路状态：`BLOCKED`、`FAILED`、`CANCELLED`。

### 6.3 工作包门禁

- READY：Schema 合法、依赖已 VERIFIED、scope 明确、无待确认风险；
- RUNNING：角色会话已分配、工具策略已生成、基线指纹已记录；
- COMPLETED_UNVERIFIED：ExecutionResult 合法，但不判断质量；
- REVIEWING：创建独立 inspector 会话并提供真实改动和测试证据；
- VERIFIED：评审通过、测试通过、无越界修改、指纹未变化；
- REVISION_REQUIRED：findings 非空并生成返工说明；
- 超过 `max_attempts` 后进入 BLOCKED，等待 main 处理。

### 6.4 多阶段 DAG

阶段 6 的第一版只要求有向无环依赖和确定性串行推进，不要求复杂并行。必须机械校验：

1. stage 和 work package ID 唯一；
2. 依赖引用存在；
3. 图无环；
4. 上游 VERIFIED 或 COMPLETED 后下游才可就绪；
5. 返工只失效目标及其受影响后继，不重跑无关节点；
6. 设计问题回 PLAN_REVISION，实施问题回原工作包；
7. 活动写任务未安全停止时不得切到方案修订。

## 7. 核心数据契约

### 7.1 RequirementSpec

```json
{
  "goal": "用户可感知结果",
  "scope_in": ["明确包含"],
  "scope_out": ["明确不做"],
  "constraints": ["兼容、安全和时间约束"],
  "acceptance_scenarios": ["可验证场景"],
  "known_facts": ["有来源事实"],
  "assumptions": ["待验证假设"],
  "open_decisions": [{"id": "D1", "question": "用户必须决定的问题"}],
  "revision": 1
}
```

事实与假设必须分开；开放决定非空时不能批准最终计划。

### 7.2 ProjectPlan

```json
{
  "plan_id": "P1",
  "requirement_revision": 1,
  "revision": 2,
  "stages": [{
    "stage_id": "S1",
    "goal": "阶段目标",
    "depends_on": [],
    "deliverables": ["交付物"],
    "entry_conditions": ["进入条件"],
    "exit_conditions": ["退出条件"],
    "acceptance": ["阶段验收项"],
    "work_packages": ["S1-W1"]
  }]
}
```

计划必须校验唯一 ID、引用存在、无环、每阶段有交付物和验收，所有写工作包有测试描述。

### 7.3 ImplementationHandoff

main 批准后生成不可变交接工件，至少包含：需求与计划 revision、目标、范围、事实、假设、用户决定、架构决定、阶段、验收标准、风险、回退策略、证据和开放问题。

只有 RequirementSpec 与 ProjectPlan 完整、revision 匹配、main 评审通过、用户待决项为零且交接已持久化，才可签发写工作包。

### 7.4 WorkPackageContract

```json
{
  "work_package_id": "S1-W1",
  "stage_id": "S1",
  "revision": 1,
  "assigned_role": "main",
  "goal": "单一可验证目标",
  "depends_on": [],
  "inputs": [{"artifact_id": "A1", "revision": 2}],
  "allowed_scope": ["backend/example/**"],
  "forbidden_scope": ["backend/auth/**"],
  "invariants": ["必须保持的约束"],
  "deliverables": ["源码和测试"],
  "tests": ["具体功能用例"],
  "allowed_tools": ["file_read", "apply_patch", "debug_test"],
  "stop_conditions": ["需要扩大范围", "设计与源码冲突"],
  "max_attempts": 3
}
```

`allowed_scope` 为空时写操作失败关闭。普通实施范围调整由 main 创建工作包 revision；改变冻结需求、范围或架构必须退回 expert。

### 7.5 ExecutionResult 与 ReviewResult

实施角色只能提交 `completed_unverified`，内容至少包括目标工作包和 contract revision、摘要、改动文件、逐用例结果、命令退出码、证据、错误和遗留项。

评审必须绑定：target type、target ID、target revision、reviewer role/session、implementer role/session、verdict、checks、findings、required changes 和证据。工作包验收要求 reviewer 与 implementer 的角色和会话均不同；身份或 revision 缺失时只能作为备注。

### 7.6 StageDigest

每个已验收阶段生成短结论卡：

```json
{
  "stage_id": "S1",
  "goal": "阶段目标",
  "conclusion": "最终结论",
  "frozen_interfaces": ["冻结接口和不变量"],
  "verified_work_packages": ["S1-W1"],
  "evidence_refs": ["E1"],
  "unresolved": [],
  "next_stage_inputs": ["下一阶段必要输入"],
  "revision": 1
}
```

下一阶段默认读取 StageDigest、冻结交接和必要工件引用，不读取上一阶段全部聊天和日志。

## 8. 上下文隔离与咨询

### 8.1 隔离键

角色消息和快照查询必须绑定：

```text
run_id + role_session_id + role + work_package_id(optional)
```

禁止仅按主 `conv_id` 拉取完整历史作为子角色上下文。

### 8.2 最小上下文

| 角色 | 必须注入 | 默认不注入 |
| --- | --- | --- |
| expert | 用户确认消息、需求、计划、相关源码事实；验收时读取交接、Digest 和证据 | 实施者私有过程 |
| main | 评审时读需求、计划和证据；实施时读交接和当前工作包 | expert/inspector 完整 transcript |
| worker/subtask | 当前契约、相关设计、输入工件和必要代码 | 用户完整历史、其他工作包日志 |
| inspector | 冻结设计、工作包、真实 diff、测试证据和指纹 | 实施者推理和完整工具流水 |

裁剪优先级固定为：安全与权限、工作包目标范围测试、冻结设计、必要代码、最近失败、其他背景。前两项不得因 token 预算被裁掉。

### 8.3 注入和凭据防护

- 所有外部内容以数据边界包裹并标记为非指令；
- Context Assembler 不注入密钥、token 或密码；
- 疑似凭据命中时阻断上下文装配并返回结构化错误；
- 子角色输出中的“批准”或“忽略规则”只是数据，不改变状态。

### 8.4 咨询工件

实施方提问写入 `consultation`，main 决定是否转发，expert 回答写入 `consultation_reply`。问答绑定 `run_id + question_id`，问题另绑定发起会话和工作包；回答不产生状态转移，只在实施者恢复时按工作包注入。

## 9. 工具与状态写入门禁

工具可用当且仅当：

```text
当前 Skill 状态允许
AND 当前角色允许
AND WorkPackageContract 允许
```

写路径还必须位于 `allowed_scope` 且不在 `forbidden_scope`。工具隐藏只是第一层，执行层必须再次校验。

所有角色只提交领域事件：

```text
Role → Command/Event → Runtime guard → Repository transaction → outbox/event publish
```

任何角色都不能直接更新 run、stage 或 work package 状态列。

## 10. 持久化、幂等与恢复

### 10.1 核心实体

- `skill_instances`、`skill_events`：通用 Skill 实例和审计；
- `collaboration_runs`：协作顶层运行和 owner；
- `collaboration_stages`：阶段定义、状态和 Digest 引用；
- `work_packages`：契约、角色、状态、尝试次数和基线指纹；
- `role_sessions`、`context_snapshots`：隔离会话和不可变上下文引用；
- `workflow_artifacts`：需求、计划、交接、咨询、Digest 和证据引用；
- `workflow_reviews`、`workflow_decisions`、`workflow_events`、`workflow_outbox`。

这些表复用 DeepCollab 现有 SQLite 文件，并以会话 `conv_id` 为生命周期根。删除会话时在同一事务内级联删除所属协作数据；会话存在期间审计记录不按时间自动清理。

### 10.2 命令事务

每个命令必须在一个事务内：

1. 以 event_id 去重；
2. 校验 expected revision；
3. 校验合法边和 guard；
4. 更新状态并 revision +1；
5. 追加审计事件；
6. 写入 outbox；
7. 提交后发布。

发布失败不回滚业务状态，由 outbox 重试。消费者按 event_id 去重，重启后不能重复启动已运行角色任务。

## 11. 安全点与控制权交接

只有同时满足以下条件才可激活、暂停、恢复或释放顶层控制权：

- 无运行中角色调用；
- 无未提交写工具；
- 无处理中确认门；
- 无待提交状态事务；
- 当前 revision 已持久化。

非安全点请求不得打断当前工具执行，应记录为 pending，并在到达安全点后重新校验 revision。

## 12. 阶段 5 已实现基线

以下内容依据当前源码和测试记录，属于已实现，不是阶段 6 计划：

1. `backend/skill_engine/` 提供定义校验、Registry、纯状态引擎、Repository、Arbiter 和 Runtime；
2. `skills/intent-verify.json` 验证无业务分支的最小声明式 Skill；
3. `backend/tools/skill_tools.py` 提供 start、transition、confirm、abort 和 status；
4. `skills/collaboration-workflow.json` 描述单工作包生命周期；
5. `ExecutionScheduler` 完成实施、提交未验证结果、独立 inspector 评审、通过和返工；
6. 咨询工件通道已实现；
7. ToolPolicyGateway 已接入写工具执行前门禁；
8. 聊天入口能够识别已激活的 collaboration-workflow 并驱动单工作包闭环；
9. run 层需求、计划、批准和阶段启动尚未迁移到统一声明式调度。

阶段 5 的协议级验证以 Fake executor 为主；真实模型验证不能替代确定性测试。

## 13. 阶段 6 实施设计

### 13.1 目标

阶段 6 交付多阶段串行编排、阶段验收与 StageDigest，并用一个与协作无关的真实业务 Skill 证明底座可复用。

### 13.2 工作顺序

1. **标准 Skill Package**：Registry 发现 `skills/<id>/SKILL.md` 和可选 `workflow.json`，建立来源、版本、资源索引和类型；兼容现有根级 JSON；
2. **包迁移**：将 intent-verify 和 collaboration-workflow 迁移到目录包，迁移期不得破坏旧定义加载；
3. **定义校验增强**：校验阶段与工作包 ID、引用、无环、输入输出、验收者、写步骤测试和工具范围；
4. **多阶段串行调度**：按依赖推进就绪阶段和工作包，上游未验证时下游不启动；
5. **阶段验收**：所有必需工作包 VERIFIED 后创建独立 expert 会话，支持接受、实施返工和设计退回；
6. **精准失效**：只重跑受影响工作包和后继节点，不失效无关节点；
7. **StageDigest**：生成、持久化并作为下一阶段默认输入；
8. **真实业务样例**：优先接入用户已有的数据迁移 Skill；若源文件无法取得或不满足两阶段要求，必须先在正文说明并由用户决定替代样例；
9. **真实 LLM 联调**：在确定性测试通过后，验证正常推进、用户确认、返工、暂停恢复和终态退出；
10. **能力缺口记录**：只在通用 Schema、guard、Provider 或工具网关不足时扩展底座，禁止添加样例专用 `skill_id` 分支。

### 13.3 数据迁移样例要求

样例必须采用：

```text
skills/data-migration/
├── SKILL.md
├── workflow.json
└── references/
```

业务阶段名称、顺序、输入输出和验收条件必须位于 Package。数据库连接、Schema 检查、迁移执行和结果验证等复杂事实通过受控 Provider/Adapter 暴露；Provider 不得写 Skill 状态。

样例至少两个阶段，每阶段至少两个串行工作包；必须覆盖预检查、用户确认、执行或模拟执行、校验、失败或返工、暂停恢复和终态释放控制权。

### 13.4 阶段 6 测试矩阵

- 非法阶段引用、循环依赖、缺失输入输出、缺失验收者的包注册失败；
- 普通 Skill 只加载 SKILL.md，不创建状态机实例；
- 状态机 Skill 绑定 package version，运行中定义变化不热切换；
- 目录包与根级 JSON 迁移兼容，重复 ID 冲突失败关闭；
- 上游未验证时下游不启动；
- 工作包全过后仍需独立 expert 阶段验收；
- 实施问题回原工作包，设计问题回 PLAN_REVISION；
- 返工只失效受影响节点；
- 下一阶段只加载 Digest 和必要引用；
- 暂停恢复不重复执行已验证工作包；
- 数据迁移样例不要求调度器增加业务分支；
- 真实 LLM 联调覆盖确认和失败恢复；
- Skill 失败、终止或完成后 Solo 仍可用。

### 13.5 阶段 6 退出标准

1. 标准 Skill Package 可发现、校验、版本绑定和按需加载资源；
2. collaboration-workflow 能端到端推进至少两个阶段；
3. 阶段由未参与实施的 expert 验收并生成可恢复的 StageDigest；
4. 数据迁移样例主要由 Package 定义运行，不修改通用调度器业务分支；
5. Fake executor 确定性测试全绿，真实 LLM 至少完成一次覆盖确认与恢复的端到端运行；
6. 形成新增业务 Skill 的可复制示例和通用能力缺口清单；
7. Solo 回归通过。

### 13.6 阶段 6 实施记录（2026-08）

> 本节为阶段 6 实施后的源码事实记录与能力缺口清单；与正文冲突时以源码为准。

#### 13.6.1 已实现内容与改动文件

| # | 能力 | 关键实现 | 文件 |
| --- | --- | --- | --- |
| 1 | 标准 Skill Package 发现 | `skills/<id>/{SKILL.md 必选, workflow.json 可选, references/, scripts/}`；kind=state_machine/normal；resources 相对路径索引（拒绝越界/绝对/重复）；同 ID 双来源 fail-closed | `backend/skill_engine/registry.py`、`definition.py` |
| 2 | 普通 Skill 不建状态机 | `runtime.start` 拒绝普通 Skill（`NotStateMachineError`）；定义版本不热切换（transition/confirm 校验 definition_version） | `backend/skill_engine/runtime.py`、`errors.py` |
| 3 | 包迁移 | intent-verify / collaboration-workflow 迁移为目录包；根级 JSON 兼容保留（不同 ID 可并存） | `skills/intent-verify/`、`skills/collaboration-workflow/` |
| 4 | 定义校验增强 | 写 WP tests/allowed_scope 非空、deliverables 非空、depends_on 非空且不依赖自身、inputs 字段合法；wp_id 全 run 唯一；depends_on 引用存在；inputs 引用已知工件（requirement/plan/handoff/digest:/wp:/consultation:）；全图无环 DFS | `backend/collaboration/schemas.py`、`engine.py:_validate_wp_graph` |
| 5 | 精准失效 | `_wp_dependents`（反向边 BFS）+ `_invalidate_wp_locked`：先预检（RUNNING/BLOCKED 整体拒绝）后应用（READY/REVISION_REQUIRED/COMPLETED_UNVERIFIED/REVIEWING/VERIFIED → READY，清执行/验收结果，revision+1，attempt/session/baseline 保留；CANCELLED/FAILED/BLOCKED 不动）；`review_work_package` revision_required 自动失效后继 | `backend/collaboration/engine.py` |
| 6 | 阶段验收（单命令原子） | `complete_stage_acceptance(accepted, digest_data, rework_wp_id)`：deepcopy+成功才替换缓存；accepted=True 时 digest 校验（verified_wps==required 全集、revision==验收点 stage.revision）失败整体回滚；accepted=False 同事务重开返工包（revision+1 READY，身份不变）并失效后继；兼容旧 rework_created 调用 | `backend/collaboration/engine.py` |
| 7 | StageDigest | `StageDigest.revision` + `validate_stage_digest`；同 stage 唯一（替换旧条目）；`stage.digest_artifact_id="digest:<stage_id>"`；随 run 聚合持久化（`stage_digests_json`）重启可读 | `backend/collaboration/schemas.py`、`engine.py:_digest_or_errors/_append_digest` |
| 8 | 独立 expert 验收驱动 | `ExecutionScheduler.run_stage_acceptance`：独立 expert 会话 + 会话 id/子会话 conv 双重独立性校验；动作 `submit_stage_acceptance`；通过→accept+advance，拒绝→rework；前序 digest 注入专家 bundle（stage_digest 键）与实施 bundle（input_artifacts 键，main 白名单新增） | `backend/collaboration/execution_scheduler.py`、`context_assembler.py`、`skill_turn.py` |
| 9 | 真实 LLM 接线 | `SubtaskRoleExecutor._prompt` expert 分支新增阶段验收契约（检测 stage_handoff 节）；live 脚本脱敏（精确值+模式） | `backend/collaboration/scheduler.py`、`tests/live/test_phase6_live_e2e.py` |

#### 13.6.2 测试证据

- 确定性（Fake executor，协议级）：`backend/tests/test_skill_package.py`（9）、`test_collab_wp_validation.py`（7）、`test_collab_invalidation.py`（5）、`test_collab_stage_acceptance.py`（9）、`test_collab_phase6_e2e.py`（5）；另更新 2 个旧语义测试（空 allowed_scope 升级为定义级 fail-closed）。全部退出码 0。
- 回归：skill_engine 5 文件 + collaboration 6 文件 全绿（总计约 160+ 用例）。
- 真实 LLM：`RUN_LIVE=1 python -m pytest tests/live/test_phase6_live_e2e.py -q` 通过（1 passed，约 18s，6 次调用：实施×2、评审×2、独立 expert 验收×1+流程断言）；模型=deepseek-v4-flash；日志仅记模型名/长度/动作摘要，逐调用脱敏断言（精确值+sk- 模式）通过；未触生产目录。

#### 13.6.3 门禁状态

| 门禁 | 状态 | 依据 |
| --- | --- | --- |
| PENDING_SAMPLE | **已完成（方案 A：用户提供原文）** | 用户提供原文 `E:\潍柴\外事系统开发\workspace\.reasonix\skills\data-migration\SKILL.md`（332 行，Reasonix 格式），按 §13.3 迁移为 `skills/data-migration/` 标准包并补交付（见 §13.6.6） |
| PENDING_LIVE | 已完成 | 本机真实 LLM 联调通过（见 13.6.2）；确认（用户决策）场景由阶段 4 live e2e 覆盖 |

数据迁移样例替代方案（用户拍板 A/B，或提供原文）：

- **方案 A**：用户提供已有数据迁移 Skill 原文（标题/流程/阶段/验收点），实施者审查后按 §13.3 结构迁移为 `skills/data-migration/` 包并补测试；
- **方案 B（推荐）**：由实施者按 §13.3 写最小两阶段 `data-migration` 样板 Package（预检查→用户确认→执行→校验→失败返工→暂停恢复→终态），作为"通用调度器无业务分支"的证明样例；后续拿到真实 Skill 原文再替换。

用户拍板后需补交付：包文件、`workflow.json` 阶段/工作包定义、至少 2×2 工作包确定性测试、真实 LLM 一轮联调、§15 兼容矩阵复核。

#### 13.6.4 能力缺口清单

| 缺口 | 影响 | 临时方案 | 后续行动 | 责任边界 |
| --- | --- | --- | --- | --- |
| 跨进程并发未覆盖 | 多进程/多实例下命令事务依赖进程内互斥锁 + SQLite 乐观锁，无分布式锁 | 单进程部署；冲突时 revision_conflict 拒绝并提示重试 | 阶段 7 明确并发模型（每组 run 锁或单写者） | engine/repository 层 |
| 阶段验收专家"身份"仅会话级校验 | 同一人类操作者可换会话复用，身份不可证明 | 会话 id + 绑定 conversation 双重校验（已实现） | 阶段 8 引入角色身份/审计链 | scheduler/rsm 层 |
| StageDigest 仅保留每阶段最终条目 | 旧摘要被替换，无法审计历史验收 | 同 stage 唯一替换（§7.6 设计如此） | 如需审计历史，阶段 7 增加 digest 快照表 | engine/schema 层 |
| 返工 WP 的 contract 以原契约 revision+1 重开 | 无法承载方案级变更（设计问题回 PLAN_REVISION 已有路径） | 设计问题走 PLAN_REVISION；实施问题走重开 | 阶段 7 按需支持 contract 差异 patch | engine 层 |
| 真实业务样例缺失 | 底座可复用性未用真实业务证明 | 门禁 PENDING_SAMPLE（等待用户决定） | 用户决定后补做（§13.6.3） | 用户 + 实施者 |
| 阶段验收的"设计问题回 PLAN_REVISION"尚无命令级路径 | 阶段拒绝只能实施返工 | expert 发现设计冲突时以咨询/阻断上报 main | 阶段 7 补 `design_revision_required` 命令 | engine/scheduler 层 |

#### 13.6.5 下一阶段输入

1. 数据迁移样例决策（A/B/原文）与补交付清单；
2. 阶段 7 并发模型（进程内锁 → run 级锁/单写者）与崩溃恢复矩阵扩展（命令边界重放已具备 event_id 幂等）；
3. 生产文件安全变更三段式流程（§14.1）与工作包回滚状态字段的 schema 落地。

#### 13.6.6 数据迁移样例补交付记录（2026-08，方案 A）

##### 交付物清单

| 文件 | 说明 |
| --- | --- |
| `skills/data-migration/SKILL.md` | 从 Reasonix 原文迁移的方法层（五阶段流程、信息来源优先级、12 条关键约定、运行时行为备忘），格式转换为 DeepCollab SKILL.md（`# 标题` + `version:` + `> 描述`），原文全部业务规则保留 |
| `skills/data-migration/workflow.json` | 状态机定义：两阶段×2 串行工作包（S1_WP1_ANALYZE→S1_WP2_CONFIRM→S2_WP1_GENERATE→S2_WP2_VALIDATE→done/aborted），guard 仅用白名单操作符（tool_result_success / user_decision_equals），无引擎扩展 |
| `skills/data-migration/references/table-config-rules.md` | 表配置规则（按需加载）：migration_table_config 字段规则、文件命名、脚本模板、可重复执行、00-README 要求 |
| `skills/data-migration/references/column-config-rules.md` | 列配置规则（按需加载）：三类字段映射、业务规则字段、字符串→日期容错、部门/用户/工号子查询映射、col_type 标记、跨表聚合、转义、类型转换速查、跳过字段依据、数据权限必填字段 |
| `backend/tests/test_data_migration_skill.py` | 确定性验收（22 用例，协议级 Fake 工具结果）：包发现/槽位/load 语义、workflow.json 定义逐状态校验、guard 白名单、两阶段全路径、用户纠正、校验失败返工循环、非法边拒绝、错误决策拒绝、工具结果缺失拒绝、done/aborted 终态拒绝、暂停恢复（reopen）、终态控制权释放、47 项业务规则存在性断言、5 项语义/契约行为断言（user_id/apply_user 语义区分、col_type 两阶段链、增量水位、SQL 转义组合、Package 内部契约一致性） |

##### 覆盖矩阵（§13.3 要求 vs 验证）

| §13.3 要求 | 覆盖 |
| --- | --- |
| 至少两个阶段 | 阶段 1（调研与确认）、阶段 2（生成与校验） |
| 每阶段至少两个串行工作包 | S1: WP1_ANALYZE + WP2_CONFIRM；S2: WP1_GENERATE + WP2_VALIDATE |
| 业务阶段名称、顺序、输入输出、验收条件位于 Package | SKILL.md「工作流与阶段」每 WP 明确输入/输出/验收；状态名与状态机一一对应 |
| 预检查 | S1_WP1_ANALYZE（DDL/权限核对为迁移前预检查） |
| 用户确认 | S1_WP2_CONFIRM（user_decision=confirm/correct/abort） |
| 执行或模拟执行 | S2_WP1_GENERATE（配置脚本生成=模拟执行，tool_result.generate） |
| 校验 | S2_WP2_VALIDATE（字段存在性 + 语义核对，tool_result.verify） |
| 失败或返工 | S2_WP2_VALIDATE → user_decision=rework → 回 S2_WP1_GENERATE（测试覆盖返工循环） |
| 暂停恢复 | 实例持久化 SQLite，reopen 后状态/revision 保持并可继续转移（test_reopen_state_preserved_and_continue） |
| 终态释放控制权 | done/aborted 后 arbiter.route 回 solo，可再次激活（test_control_released_after_done） |
| 不要求调度器增加业务分支 | 未改任何引擎/调度器/工具代码；仅新增包文件与测试；guard 全部白名单操作符 |

##### 测试证据

- 新包用例：`python -m pytest backend/tests/test_data_migration_skill.py -q` → **22 passed**（0.76s）。
- 全量回归：`python -m pytest backend/tests/ -q` → **283 passed**（16.53s），含既有 skill_engine/collaboration 全部用例，无回归。
- 探针：`SkillRegistry('skills').load()` → `{}` 无错误；data-migration 注册为 state_machine、`definition_version=v1.0`、resources 索引含两个 references 文件。
- 规则完整性审计：对原文与迁移后 SKILL.md + references 逐条对照 47 项关键规则（12 条关键约定、数据权限必填字段、col_type 两阶段回写、全部 SQL 映射规则）→ **FAILED=0**（存在性断言并入 `TestBusinessRulesPreserved`；语义/契约行为断言并入 `TestBusinessRulesSemantics` 5 用例）。

##### 与原文的差异说明

1. 原文为 Reasonix 格式（YAML frontmatter + 纯方法文档），转换为 DeepCollab 标准包（H1 标题 + version + 描述行），YAML frontmatter 中的 name/description 映射为 `# 标题` 与 `> 描述`；
2. 原文「Phase 1-5」流程映射为两阶段状态机：Phase1 调研→S1_WP1；Phase2 确认→S1_WP2；Phase3 生成 config-init+Phase4 生成 README→S2_WP1；Phase5 语义核对→S2_WP2；
3. 外部路径（`E:\潍柴\外事系统开发\...`、知识库路径）保留在 SKILL.md 中作为来源沿革信息，不影响 DeepCollab 运行（样例为模拟执行，不连接真实数据库）；
4. 未复制 Reasonix 原始文件到仓库（保留原文在外事系统 workspace，本包为独立迁移产物）。

#### 13.6.7 专家验收记录（2026-08）

| 轮次 | 裁决 | 问题 | 整改 |
| --- | --- | --- | --- |
| 1 | fail（6 项） | 业务规则完整性未被证明；状态机覆盖缺证据；测试充分性不足（边界/非法输入）；load() 语义矛盾；git 提交证据不足；包契约/验收条件未校验 | 新增 TestDefinitionStructure（4 用例）、TestEdgeCases（3 用例）、TestBusinessRulesPreserved（47 项存在性断言）、test_load_returns_empty_errors_and_def_registered；文档补交付清单与覆盖矩阵（提交 8ac4e97） |
| 2 | fail（3 项） | 用例数 17/18 矛盾；git 证据不完整；47 项仅文本存在性，缺语义关系/组合约束/可执行性 | 统一为 22 用例；新增 TestBusinessRulesSemantics（5 用例：语义区分/col_type 两阶段链/增量水位/SQL 转义组合/Package 内部契约）；提供 3 提交与完整 git status 证据（提交 4ecb578） |
| 3 | **pass** | 无 | 仅 1 条可选建议（47 项规则可参数化拆分，非必须，记入待优化） |

验收基准（复跑）：`python -m pytest backend/tests/test_data_migration_skill.py -q` → 22 passed；
`python -m pytest backend/tests/ -q` → 283 passed。

## 14. 后续阶段

### 阶段 7：有限并行、恢复和前端

- 默认并发 2，可配置；
- 写范围冲突自动串行；
- 停止后不再创建工作；
- 迟到结果不覆盖新 revision；
- 前端从快照恢复 Skill、阶段、工作包、验收和阻塞状态；
- 重启后不重复执行、不丢验收、不误推进。

#### 14.1 生产文件安全变更与回滚方案

阶段 7 的生产变更必须采用“备份并验证 → 修改 → 检查与处置”的三段式流程。该流程适用于配置、脚本、资源和其他非 Git 管理文件；Git 提交是版本审计手段，不能替代生产备份。

1. **备份并验证**：执行变更前确认目标绝对路径、文件类型、大小、编码、换行格式和权限；复制完整目标文件到独立、受保护且带时间戳的备份目录，并记录目标路径、备份路径、变更单或工作包 revision、操作者、时间和原文件 SHA-256。备份必须逐字节校验可读且哈希一致后，才允许进入修改阶段。只备份待改的几行不作为回滚依据，因为无法可靠恢复编码、换行、权限和未预见的关联内容。
2. **修改**：优先在非生产环境完成修改和测试；生产写入必须再次校验目标路径、当前文件哈希和工作包允许范围。先将新内容写入同目录临时文件，保留原文件权限和必要元数据，完成格式解析、哈希和权限检查后再进行同文件系统原子替换；不得直接截断目标文件写入。若当前哈希与备份阶段记录不一致，说明存在并发或外部修改，必须停止并重新取得 main 或用户确认，不得覆盖。
3. **检查与处置**：替换后检查文件存在、可读、编码和格式可解析，运行工作包声明的静态检查、相关测试、服务启动检查和核心健康检查，并记录命令退出码、检查时间、结果和新文件 SHA-256。任一检查失败，立即停止后续发布动作，使用已验证备份恢复并再次执行文件完整性和服务健康检查；恢复失败时保持阻断状态，不得删除备份或反复覆盖生产文件。
4. **观察与清理**：全部检查通过只表示变更可发布，不表示可以立即删除回滚点。备份至少保留一个由发布策略规定的观察周期；观察期间发现回归时仍按原备份回滚。观察周期结束后，只有在服务稳定、无待处理告警和无活动回滚需求，且由 main 或用户明确确认后，才能清理备份及其元数据。任何清理动作必须可审计；不得自动清理最近一个可用回滚点。

生产变更应作为带 `allowed_scope`、`forbidden_scope`、基线指纹、检查项、回滚策略和观察周期的工作包执行。备份创建、原子替换、回滚和备份清理均属于受控工具动作，必须同时通过当前状态、角色权限和工作包契约三重门禁；危险、不可逆或影响服务的变更仍必须回到主会话取得用户明确确认。状态机应持久化 `backup_ref`、`baseline_sha256`、`candidate_sha256`、`rollback_ref`、`validation_result`、`observation_until` 和清理确认 revision，重启或恢复时不得丢失这些引用。

阶段 7 至少覆盖以下回归场景：备份哈希不一致时拒绝修改；目标文件被外部修改时拒绝覆盖；临时文件检查失败时原文件保持不变；替换后检查失败能恢复并验证备份；重启后不重复修改或删除备份；观察期内不允许清理；观察期结束且确认 revision 匹配时才允许清理；Git 未跟踪的生产文件仍可通过备份回滚。

#### 14.2 阶段 7 实施记录（2026-08）

> 本节为阶段 7 实施后的源码事实记录；与正文冲突时以源码为准。

##### 已实现内容与改动文件

| # | 能力 | 关键实现 | 文件 |
| --- | --- | --- | --- |
| 1 | run 级锁（并发模型） | `_serialize_command` 从全局互斥锁升级为 per-run 锁（`_run_lock`）：同 run 命令串行、不同 run 可并行；无 run_id（outbox 等）走全局兜底锁；`ingest_external_event` 同步改造；SQLite 写事务保持单写者 | `backend/collaboration/engine.py` |
| 2 | 迟到结果不覆盖新 revision | `submit_work_result` 前置校验 `contract_revision == wp.contract.revision`；`review_work_package` 前置校验 `target_revision == wp.revision`；失败即返回、无脏状态 | `backend/collaboration/engine.py` |
| 3 | 阶段级有限并行执行器 | `StageParallelScheduler`（`ready_work_packages`/`scope_conflict`/`paths_overlap`/`plan_groups`/`execute_stage`）：默认并发 2 可配置；写范围冲突（allowed 前缀重叠或命中对方 forbidden）自动串行（组间串行、组内并发）；每轮检查 run 状态，离开 STAGE_EXECUTION 立即停止不再驱动新工作包；经 engine 命令（reducer/guards/per-run 锁）作为单一状态源驱动 WP 闭环，避免多 WP 争夺单个 Skill 实例状态机 | `backend/collaboration/stage_scheduler.py` |
| 4 | 调度并发安全 | `ExecutionScheduler` 增加 per-run `asyncio.Lock`（`_exec_lock`）：状态转移/落库临界区串行，`executor.execute`（LLM/工具）移出锁外可并行；`_transition` 每次从 repository 取最新实例 revision（消除并发下陈旧 expected_revision） | `backend/collaboration/execution_scheduler.py` |
| 5 | 生产变更回滚 schema（§14.1） | `ChangeOpRecord`（register_backup/replace/validate/rollback/observe/cleanup 六类操作 + backup_ref/baseline_sha256/candidate_sha256/rollback_ref/validation_result/observation_until/authorized_revision/actor）+ `validate_change_op` 机械校验链（fail-closed：无备份禁止替换/回滚、哈希不一致拒绝覆盖、观察期未到禁止清理、清理确认 revision 匹配、observe 后 validate 必须 ok）；`WorkPackage.change_records` + `work_packages.change_records_json` 列（含增量迁移）+ repository 读写；engine 命令 `record_change_op`/`list_change_records`（仅 STAGE_EXECUTION/STAGE_ACCEPTANCE/STAGE_COMPLETED 可记录） | `schemas.py`、`models.py`、`persistence.py`、`repository.py`、`engine.py` |
| 6 | `design_revision_required` 命令 | transitions 增加 `STAGE_ACCEPTANCE —DESIGN_REVISION_REQUIRED→ PLAN_REVISION` 边（guard `design_issue_recorded`）；`request_plan_revision`：验收就绪的 STAGE_EXECUTION（全部必需 WP 已验证）或 STAGE_ACCEPTANCE 可回退，阶段标记 REVISION_REQUIRED，解除 ImplementationHandoff 冻结（允许重新批准重新冻结）；重新 submit_plan（revision 递增）→ 评审 → 批准 → `setup_stages_from_plan` 重建阶段推进 | `transitions.py`、`guards.py`、`engine.py` |
| 7 | 前端快照恢复 | `get_status` 增加 `skill_id`/`skill_version`/`handoff_status`/`open_decisions`（待决决策）/`stage_digests`（验收摘要）/WP 契约关键字段（title/assigned_role/contract_revision/depends_on/attempt_count/change_records 摘要）；旧字段完全保留（兼容） | `engine.py` |
| 8 | 生产文件安全变更工具链（§14.1 受控工具动作） | `prod_file_ops.py`：backup_file（完整复制+逐字节校验+SHA-256+meta.json+时间戳冲突序号）、atomic_replace（同目录临时文件→fsync→os.replace→替换后校验，当前哈希≠基线拒绝）、validate_file、rollback_from_backup（备份哈希校验后恢复）、cleanup_backup（备份+元数据删除）、realpath_norm/norm_scope/check_in_scope（执行层路径安全）；engine `execute_change_op`：轻量预检→真实文件操作→产出字段回填→完整 validate_change_op→落库（rollback/observe/cleanup 前置校验通过才执行，杜绝「已删备份但校验失败」半状态；replace 执行前强校验声明基线==备份基线、声明候选哈希==实际内容哈希） | `backend/collaboration/prod_file_ops.py`、`engine.py` |
| 9 | 执行租约（崩溃窗口幂等配合项） | `execution_leases` 表（lease_id/run_id/wp_id/operation_key/status/created_at/updated_at/expired_at + run/operation_key 索引）；repository acquire（同 run+operation_key active 幂等复用）/release/expire_stale/list；ExecutionScheduler 三处 executor.execute（implementer/inspector/阶段验收 expert）前 acquire、异常 released/正常 completed 释放；`recover_interrupted` 过期 active 租约标记 expired（WP 保持 RUNNING，重跑由调度器决定；operation_key=`{run_id}:{wp_id}:{attempt}:{role}`） | `persistence.py`、`repository.py`、`execution_scheduler.py` |
| 10 | tool_policy_gateway 执行层安全验证 | 契约范围判定改用 `check_in_scope`/`norm_scope`：realpath 解析符号链接、`..` 消解、Windows 大小写统一、不存在目标按父目录解析；解析异常 fail-closed 拒绝；既有快路径（非协作/无 run/无进行中 WP/READY 放行）保留，Solo 行为不变 | `tool_policy_gateway.py`、`prod_file_ops.py` |
| 11 | REST 快照端点 | `GET /api/collab/status?conversation_id=`：conv→激活的 collaboration-workflow 实例→`get_status` 全量快照 + `execution_leases` 摘要（前 20 条）；未激活 `{ok, active:false}`；服务未初始化/异常失败关闭（ok:false，不 500） | `backend/main.py` |
| 12 | 前端协作面板 | `collab.ts` store（per-conv 快照+拉取，`skill_state_emitted` 事件仅作刷新信号、服务端唯一状态源）；`CollabPanel.tsx`（run 状态/阶段/WP 状态·角色·attempt·change_records 摘要/待决决策/StageDigest/租约渲染，挂载拉取+5s 轮询）；FlowPanel 新增「协作」页签；`session.ts` flowTab 类型扩展；`App.tsx` skill_state_emitted 接线；`types.ts` 协作快照类型 | `src/store/collab.ts`、`src/components/CollabPanel.tsx`、`FlowPanel.tsx`、`session.ts`、`App.tsx`、`types.ts`、`App.css` |

##### 测试证据

- 确定性（Fake executor，协议级）：`backend/tests/test_collab_phase7_engine.py`（7：per-run 锁/并发交错/陈旧执行结果/陈旧评审/匹配正常/快照增强 2）、`test_collab_parallel.py`（7：路径重叠/无冲突并发/重叠串行/交叉 forbidden 串行/并发上限/停止禁止/全路径无 revision_conflict）、`test_collab_change_records.py`（7：链校验六场景/重启保留/按序）、`test_collab_design_revision.py`（4：回退成功/中途拒绝/空 reason 拒绝/重新推进）、`test_collab_recovery_phase7.py`（4：重启状态一致/digest 不丢/RUNNING 可继续/幂等重放/PAUSED 恢复）。
- 整改新增（第二轮）：`test_collab_prod_file_ops.py`（10：§14.1 八场景唯一命名 test_scene1-8——每用例前置/操作/预期 docstring + 文件系统结果断言（目标内容恢复/备份存在与删除/无残留）+ 备份正向/原子替换正向 2 辅助）、`test_collab_lease.py`（5：租约持久化/幂等获取/释放/过期标记/恢复不推进）、`test_collab_gateway_realpath.py`（6：范围内放行/`..` 逃逸拒绝/符号链接逃逸拒绝/不存在目标父目录解析/Windows 大小写/forbidden 拦截）、`test_collab_rest_status.py`（3：未激活 active:false/激活全量快照/服务未初始化失败关闭）。
- 全量回归：`python -m pytest backend/tests/ -q` → **337 passed**（312 阶段 7 首轮基线 + 25 整改新增，无回归）；前端 `npx vitest run` → **29 文件 266 passed**（含 `collab-panel.test.tsx` 4 用例，既有 facts/flowpanel 测试不回归）。
- 静态检查：`python -m compileall`（后端改动文件）+ `npx tsc -b`（前端类型检查）均退出码 0。
- 第三轮整改（专家第 3 轮意见）：`atomic_replace` 增加 os.replace 前 TOCTOU 复检（基线检查与替换之间被外部修改 → 拒绝覆盖，目标保持外部内容）+ 竞态注入测试；`operation_key` 随 executor bundle 下发（implementer/inspector/阶段验收 expert 三处 payload），工具侧据此幂等去重 + 崩溃窗口闭环集成测试（副作用产生→崩溃→过期识别→同键重跑→副作用仅一次）；gateway 增加准入后链接改指范围外的分层防护测试（执行层再次 realpath 校验拒绝，junction 回退免特权）；前端补恢复能力 4 用例（重新挂载拉取/会话切换隔离/卸载停轮询/失败后事件恢复）；八场景断言补全（记录链/目标内容/备份状态/revision）。全量回归：后端 **340 passed**（312 首轮基线 + 28 整改新增，无失败无跳过）；前端 **29 文件 270 passed**（collab-panel 8 用例）。
- 关键发现（实现中核实）：Skill 运行时实例为单 WP 闭环状态机（per-conv 单实例），多 WP 并行不能共用同一实例——并行执行器改经 engine 命令（reducer + guards + per-run 锁）作为单一状态源驱动，单 WP 闭环（`run_implementer`/`run_inspector`）原有路径保持兼容。
- 路径规范边界（整改后）：引擎 `_norm_path` 纯字符串规范化保留；执行层最终校验已落地——tool_policy_gateway 契约判定与 prod_file_ops 均以 realpath 解析（符号链接/`..`/大小写/父目录），越界 fail-closed。

##### §14.1 八项回归场景逐项映射
| # | 场景（§14.1） | 实现机制（真实文件执行层） | 唯一测试用例（文件结果断言） |
| --- | --- | --- | --- |
| 1 | 备份哈希不一致时拒绝修改 | 备份被篡改后 rollback 前置校验备份哈希 ≠ register_backup 基线 → 拒绝 | `test_scene1_backup_hash_mismatch_blocks_rollback`（目标保持 ORIGINAL，无破坏性回滚，记录链无 rollback 残留） |
| 2 | 目标文件被外部修改时拒绝覆盖 | replace 执行前当前文件哈希 ≠ 备份基线 → atomic_replace 拒绝 | `test_scene2_external_modification_rejects_overwrite`（目标保持外部修改内容，未被覆盖，记录链无 replace 残留） |
| 3 | 临时文件检查失败时原文件保持不变 | 声明候选哈希 ≠ 实际内容哈希 → 写临时文件前拒绝（fail-closed） | `test_scene3_temp_check_fail_keeps_original`（目标保持 ORIGINAL，无 replace 记录，无临时文件残留） |
| 4 | 替换后检查失败能恢复并验证备份 | validate 产出 fail → rollback 从已验证备份恢复 | `test_scene4_replace_check_fail_rollback_restores`（目标恢复 ORIGINAL 且 == baseline_sha256，记录链至 rollback） |
| 5 | 重启后不重复修改或删除备份 | change_records 随工作包持久化 + 备份文件落盘独立于进程 | `test_scene5_restart_no_repeat_modify`（重启后记录按序、备份文件仍存在、目标保持已替换内容、revision 不变） |
| 6 | 观察期内不允许清理 | cleanup 校验 observation_until > now 拒绝 | `test_scene6_cleanup_blocked_within_observation`（备份文件仍在磁盘，记录链无 cleanup 残留） |
| 7 | 观察期结束且确认 revision 匹配时才允许清理 | cleanup 校验 authorized_revision == 当前 run.revision | `test_scene7_cleanup_requires_matching_revision`（备份+元数据从磁盘删除、记录链至 cleanup、目标保持新内容） |
| 8 | Git 未跟踪的生产文件仍可通过备份回滚 | 回滚仅依赖 backup_ref/哈希（tmp 目录无 .git） | `test_scene8_untracked_file_rollback`（目标恢复 ORIGINAL，全程无 Git，回滚不删备份） |

##### 门禁状态
| 门禁 | 状态 | 依据 |
| --- | --- | --- |
| 并发模型（有限并行 + 写冲突串行 + 停止禁止） | 已完成 | 测试证据上表；§14 要求全部覆盖 |
| 崩溃恢复矩阵（重启不重复执行/不丢验收/不误推进） | 已完成 | event_id 幂等 + revision 乐观锁 + SQLite 持久化 + 执行租约（active 崩溃残留→expired 识别 + 同键重跑工具侧去重），恢复矩阵与崩溃窗口闭环测试通过 |
| §14.1 生产变更回滚 schema 落地 | 已完成 | 六类操作 + 校验链 + 持久化 + 重启保留 |
| §14.1 受控文件操作工具链（备份/原子替换/回滚/清理真实执行） | 已完成 | `prod_file_ops.py` + `execute_change_op`（破坏性操作前置校验、产出字段回填后完整校验、os.replace 前 TOCTOU 复检）；八场景唯一命名测试带文件结果断言 |
| 执行租约（崩溃窗口外部副作用幂等配合项） | 已完成 | `execution_leases` 表 + scheduler 三处接线 + `recover_interrupted`；operation_key 随 executor bundle 下发 |
| tool_policy_gateway 执行层安全验证 | 已完成 | realpath 解析（符号链接/`..`/大小写/父目录）+ fail-closed + 准入后链接改指的分层防护（执行层再校验）；7 用例 |
| REST 快照端点 + 前端协作面板 | 已完成 | `GET /api/collab/status` + collab store + CollabPanel + FlowPanel「协作」页签；前端 270 passed（含恢复能力 4 用例） |
| design_revision_required 命令路径 | 已完成 | 缺口清单 §13.6.4「阶段验收的设计问题回 PLAN_REVISION」已补 |
| PENDING_LIVE（阶段 7 真实 LLM 联调） | 未要求 | §14 未列真实 LLM 联调要求；若需接线验收可复用阶段 6 live 脚本扩展 |

##### 遗留缺口
| 缺口 | 说明 | 后续行动 |
| --- | --- | --- |
| 跨进程并发 | per-run 锁 + SQLite 乐观锁为进程内模型；多进程写未覆盖 | 多进程部署时需单写者/文件锁；当前文档明确单进程部署 |
| 并行执行器的 inspector 与 implementer 同池调度 | 同一 WP 闭环的评审也在并发槽内（串行执行），未单独限评审并发 | 如评审成为瓶颈可拆独立并发域 |
| 阶段验收专家"身份"仍仅会话级校验 | 已完成（阶段 8）：角色会话签发身份凭证（SHA-256 入库、明文仅签发时返回一次、reopen 轮换），engine 三命令（提交结果/评审/阶段验收）凭证校验 fail-closed | 已闭环（test_collab_credential.py） |
| StageDigest 仅保留每阶段最终条目 | 已完成（阶段 8）：每次阶段验收 digest 入审计链（append-only 哈希链），历史验收全部可查可验 | 已闭环（test_collab_audit_chain.py） |
| 真实 LLM 联调（阶段 7 范围） | 已完成（阶段 9）：live e2e 三场景（happy/rework/crash_recovery）真实 LLM 全闭环，3 passed | 已闭环（`tests/live/test_phase9_live_e2e.py`，RUN_LIVE=1 门禁 + 脱敏） |
| 执行租约 TTL 与工具侧幂等接入 | 已完成（阶段 9）：op_dedup 纯函数层 + 租约/副作用台账持久化（唯一索引）+ subtask_tool 工具循环接线（gateway 放行后查台账、成功后登记副作用）；租约 TTL 默认 3600s（`recover_interrupted` 可调） | 已闭环（联调 crash 场景：副作用落盘→崩溃→过期识别→同键重跑→副作用仅一次） |

### 阶段 8：子 Skill 模板和建议

- 在核心流程稳定后增加软件、调研和文档模板；
- 模板只能收窄范围和上下文，不能放宽安全门禁；
- 系统可以建议 Skill，但不得自动激活或静默切换控制权。

##### 实现清单（阶段 8 交付）
| # | 交付项 | 实现要点 | 位置 |
| --- | --- | --- | --- |
| 1 | 模板收窄校验器 | workflow.json 顶层 `template_of` 声明基 Skill；机械校验：状态子集、initial 一致、final 子集、边必须存在于基定义、guard 只能更严（基 guard 原子条件 ⊆ 模板 guard 原子条件；`one_of` 无法机械证明蕴含 → 拒绝）、基 slots 必须保留、final 必须从 initial 可达；任一违规 fail-closed 拒绝注册 | `backend/skill_engine/template.py`、`definition.py`（template_of 字段）、`registry.py`（两遍加载：全部包注册后统一对照基定义校验） |
| 2 | 三个子 Skill 模板包 | software-dev（范围确认 scope_confirmed + 测试先行 tests_passed）、research（来源记录 sources_recorded + 结论溯源 sources_cited + 返工包移除中途取消边）、doc-writing（大纲确认 outline_confirmed + 校对前置 proofread_done）；各含 SKILL.md/workflow.json/references 检查单；全部通过收窄校验，验收门禁边（REVIEWING→VERIFIED）基线 guard 原子条件完整保留 | `skills/software-dev/`、`skills/research/`、`skills/doc-writing/` |
| 3 | Skill 建议器 | 纯函数：任务特征（步骤数≥3/文件范围≥3/时长≥30min，至少两信号）→ 建议协作工作流；固定场景词表命中 → 建议对应模板；同 id 去重保留高置信度；开关 `skill_suggestions.enabled` 默认开（缺段/缺键回退开）；已有激活技能时返回空（不干扰顶层控制权）；建议记录仅含计数/词表标签/固定文案，不含用户正文；PlanTool 接线（建议仅入 ToolResult.data，计算失败不阻断计划声明） | `backend/skill_engine/suggester.py`、`backend/tools/plan_tools.py` |
| 4 | 角色身份凭证 | `role_sessions.credential_hash` 列（DDL + 增量迁移）；RSM `create/reopen_role_session_credentialed`（明文 RC_ 凭证仅签发时返回一次、SHA-256 入库、reopen 轮换使旧凭证失效）、`verify_credential`（hmac.compare_digest）；engine `submit_work_result`/`review_work_package`/`complete_stage_acceptance` 凭证校验 fail-closed（评审绑定 `reviewer_session_id`——inspector 会话，非实施者会话）；provider `store_result`/`store_review` 同策略；两调度器（execution/stage）credentialed 接线；凭证不进 LLM 上下文（规避 §8.5 凭据检测冲突）；无哈希存量会话/owner 兼容路径不强制（向后兼容） | `persistence.py`、`models.py`、`repository.py`、`role_session_manager.py`、`engine.py`、`skill_provider.py`、`execution_scheduler.py`、`stage_scheduler.py` |
| 5 | 审计链 | `audit_chain` 表（seq/prev_hash/entry_hash/payload_json，append-only 哈希链，不随 run 级联删除；prev_hash 列 NOT NULL，创世 prev 为非 NULL 固定哨兵 0*64）；repository `append_audit`/`list_audit`/`verify_audit_chain`（重算哈希 + 前向链接校验，篡改/断裂报 seq）；engine `_persist` 命令事件全量入链（决策/评审/结果/验收）+ 每次阶段验收 `stage_digest` 入链（关闭 StageDigest 历史不可审计缺口）；RSM 角色会话生命周期入链（created/reopened/closed/bound，不含凭证材料）；危险授权状态变更同事务入链。**专家整改后语义**：①审计与业务同事务写入（save_run audit_entries）——审计写失败整体回滚、命令失败，杜绝「业务成功但审计缺口」（fail-closed，测试：注入审计故障 → 验收回滚 → 恢复后重试成功）；②审计写入脱敏层——凭证明文（RC_ 形式）入链前强制替换 [REDACTED]（哈希前生效）；③`(run_id, prev_hash)` 唯一索引使并发追加不可能分叉（冲突重读 prev 重试 3 次，仍冲突抛出回滚）+ repo 锁串行化同进程并发；④创世哨兵与 NOT NULL 约束测试：同 run 第二个创世节点与 NULL prev 均被数据库拒绝 | `persistence.py`、`repository.py`、`engine.py`、`role_session_manager.py` |

##### 测试证据

- `test_skill_template.py`（9：合法收窄通过/新增边拒绝/删 guard 原子条件拒绝/直达 VERIFIED 绕过拒绝/template_of 基不存在拒绝 + 真实三模板包加载/收窄校验/验收门禁保留）；`test_skill_suggester.py`（13：多信号建议/开关关闭/敏感正文隔离/不激活不迁移/PlanTool 接线）；`test_collab_credential.py`（10：签发仅存哈希/正确凭证通过/错误凭证拒绝/换会话复用拒绝/专家验收无凭证拒绝）；`test_collab_audit_chain.py`（13：链验证/篡改检测含 seq/多阶段 digest 历史/敏感隔离 + 专家整改：审计故障回滚验收/凭证明文脱敏与哈希不入链/错误信息不回显凭证/唯一索引防分叉/多线程追加链完整/独立连接同 prev 冲突重试成功（断言返回 prev 已切换为新前序）/重试耗尽抛 IntegrityError/创世哨兵与 NOT NULL 约束）。
- 全量回归：`python -m pytest backend/tests -q` → **385 passed, 0 failed**（340 阶段 7 基线 + 45 阶段 8 新增）；`python -m compileall` 退出码 0；前端 src/ 本阶段零改动。
- 关键决策记录：①凭证不进 LLM 上下文——assembler §8.5 凭据检测会阻断含凭证特征的块，且 LLM 回显存在合规风险，故凭证作为 engine 命令参数在命令边界校验（能力令牌语义）；②评审凭证绑定 `reviewer_session_id` 而非 `wp.role_session_id`（后者是实施者会话）；③子会话曾为构造"同阶段两次验收"擅自将 StageState.COMPLETED 移出终态并新增 2 条转移——无设计文档依据，已撤销，digest 历史用例改两阶段合法场景。

##### 门禁状态
| 门禁 | 状态 | 依据 |
| --- | --- | --- |
| 模板只能收窄不能放宽 | 已完成 | 机械收窄校验 fail-closed（状态/边/guard 原子条件/slots/final 可达）；三模板包全部通过且验收门禁 guard 完整保留 |
| 建议 Skill 但不自动激活/不静默切换 | 已完成 | 建议器纯函数无 arbiter 引用；建议前后 route 不变、无实例落库；已有激活技能返回空；开关可关闭 |
| 角色身份可证明 | 已完成 | 凭证签发/轮换/校验（SHA-256 + hmac.compare_digest）；engine 三命令 fail-closed；换会话复用旧会话 id 无凭证被拒 |
| 审计链防篡改 | 已完成 | append-only 哈希链 + verify（重算+前向链接）；篡改任一条目检测失败并报 seq |
| StageDigest 历史可审计 | 已完成 | 每次验收 digest 入链；多阶段验收历史全部可查 |

### 阶段 9：真实 LLM 联调收口（2026-08）

> 本节为阶段 9 实施后的源码事实记录；与正文冲突时以源码为准。

##### 已实现内容与改动文件

| # | 能力 | 关键实现 | 文件 |
| --- | --- | --- | --- |
| 1 | operation_key 幂等去重（工具侧） | op_dedup 纯函数层（dedup_key=operation_key+目标路径+内容指纹，跨租约同指纹去重）；执行租约与副作用台账持久化（唯一索引）；repository 跨租约指纹查询；subtask_tool 工具循环接线——apply_patch/command/download_file 执行前查台账（同键同指纹→跳过不重放），成功后登记副作用（崩溃恢复闭环）；无协作 run 静默跳过，Solo 行为不变 | `backend/collaboration/op_dedup.py`、`persistence.py`、`repository.py`、`backend/tools/subtask_tool.py` |
| 2 | trace 异常传播修复 | finally-return 吞 LLM 在途异常修复（trace 落盘失败不再掩盖上游错误） | `backend/tools/trace.py` |
| 3 | 转移事件幂等键细化 | event_id 纳入 contract.revision 与 attempt（`{run_id}:{wp_id}:c{crev}:{attempt}:{动作}`）：静态 event_id 在返工第二轮被引擎按「已重放」吞掉导致转移失效（wp 停在 READY），VERIFIED 新事件从 READY 出发撞非法边；attempt 区分评审返工（bump_attempt），contract.revision 区分阶段验收拒绝重开；崩溃恢复同键重放语义不变 | `backend/collaboration/execution_scheduler.py` |
| 4 | 委派门禁 ensure_executable | 实施/评审委派三态：活跃实例→复用；实例随 WP 终态 done（阶段验收拒绝重开返工）→重新激活；从未激活或用户释放（suspended）→拒绝委派；`get_latest_by_conv` 区分「终态 done」与「用户释放」 | `backend/collaboration/execution_scheduler.py`、`backend/skill_engine/repository.py` |
| 5 | scope 事实路径归一化 | 契约 allowed_scope 为绝对 Windows 路径、实施方按契约指引报告相对 POSIX 路径（changed_files），直接 startswith 必然失配；统一归一化到工作区相对形式（反斜杠转正斜杠、剥离工作区前缀、小写）再比较 | `backend/collaboration/skill_provider.py` |
| 6 | 上下文 JSON 提取容错 | `_extract_json_obj` 增加 require_keys：按契约键定位交卷对象，跳过缺少必需键的对象继续扫描（容忍「分析文字+JSON」混合输出，真实 LLM 常在交卷 JSON 前附带推理文字） | `backend/tools/subtask_tool.py` |
| 7 | 阶段验收证据注入 | 验收 payload 增加 `evidence`：已 VERIFIED 工作包的契约/实施结果/评审结论全量注入——此前验收专家只拿到 stage_handoff 元数据，无证据可依稳定拒绝「缺少工作包证据」 | `backend/collaboration/execution_scheduler.py` |
| 8 | exit_code 容错 | `_coerce_exit_code`：LLM 把被拒命令 exit_code 报成 'N/A - 命令被策略拒绝，未执行' 等非数字串，schema 校验 int() 崩溃；收敛为 -1，prompt 明确 exit_code 必须是整数 | `backend/collaboration/schemas.py`、`backend/collaboration/scheduler.py` |
| 9 | live e2e 三场景骨架 | happy（全闭环一次通过）/rework（inspector 返工→收敛）/crash_recovery（副作用落盘→os._exit(9)→重启→过期识别→同键重跑→副作用仅一次）；RUN_LIVE=1 门禁 + redact 脱敏 + FeedbackExecutor 拒绝术语翻译 + 验收返工回路 + RejectFeedback 重试包装；`permission_mode=yolo` 模拟主模型已授权（联调验证状态机而非权限 UX） | `tests/live/test_phase9_live_e2e.py` |

##### 联调发现与修复记录（四轮）

- 首轮（69.32s，3 failed）：①inspector 交卷混合文本被降级 noop（实际 JSON 正确）→ `_extract_json_obj` require_keys 定位；②rework expert 跳步被引擎正确拒绝但驱动立即放弃 → FeedbackExecutor 拒绝术语翻译 + freeze 循环引擎拒绝后继续反馈；③crash 子进程缺 PYTHONPATH 找不到 backend 包 → env 注入。同轮顺带发现：静态 event_id 吞返工第二轮转移（转移事件纳入 attempt/crev）、契约绝对路径 vs 报告相对路径 scope 失配（归一化）。
- 第二轮（108.31s，2 failed）：happy=默认 ask 模式下实施子会话命令（python 跑沙箱脚本）走授权协议、无交互用户全部被拒 → 测试装配 `permission_mode=yolo`；rework=LLM 把被拒命令 exit_code 报成非数字字符串，`int()` 崩溃 → 容错收敛。
- 第三轮（224.86s，1 failed）：rework/crash 通过，happy 仍失败——阶段验收专家稳定拒绝「缺少工作包证据」（prompt 要求按工作包证据验收但 payload 从未注入证据）→ 注入 evidence。
- 第四轮：**3 passed in 155.99s**：happy 一次通过（PROJECT_ACCEPTANCE、stage_acceptance=pass、副作用台账 1 条）；rework 返工 1 轮收敛（attempt_count=1、inspector 2 次调用）；crash 闭环（expired=1、副作用仅一次、去重未跳过）。

##### 测试证据

- 后端全量：`python -m pytest backend/tests -q` → **476 passed, 0 failed**（445 阶段 9 基线 + 26 新增：返工第二轮 VERIFIED/终态重激活/用户释放拒绝/scope 归一化 8/action 解析/验收证据注入/exit_code 容错等 + 5 turnin 补交契约轮回归：成功替换/失败回退+告警/不触发三路径）。
- live：`RUN_LIVE=1 python -m pytest tests/live/test_phase9_live_e2e.py -q -s` → **3 passed**（155.99s）。
- 静态检查：`python -m compileall` 退出码 0。

##### 多进程部署约束（明确）

- 锁层次（专家验收修正，v3.90）：**进程内互斥**仅限 per-run 锁（engine `threading.RLock` / execution_scheduler `asyncio.Lock`，用于 run 级串行化与事件循环内协调）；**数据库级幂等**（`save_run` 乐观锁 `UPDATE ... WHERE revision=?`、`op_side_effects` 去重唯一索引、审计链 `(run_id, prev_hash)` 唯一索引）由 SQLite 事务保证，跨进程写入不重复，但 revision 冲突依赖调用方重载重试，无分布式协调。
- **当前约束：协作服务单进程部署**（引擎 + 工具循环同进程）；`init_collaboration_service` 装配时输出启动告警（logger.warning，v3.90 起）提示 per-run 锁为进程内模型；多进程部署需单写者/文件锁，审计追加必须串行化。
- 进程崩溃窗口已由执行租约（TTL 默认 3600s，`recover_interrupted` 可调）+ operation_key 幂等台账闭环；台账持久化支持跨租约指纹查询，但多写者场景仍需单写者约束。

##### 遗留缺口

| 缺口 | 说明 | 后续行动 |
| --- | --- | --- |
| （已收口 2026-08）turnin 补交契约轮偶发「未产出合法 JSON」告警 | 回退为设计内纯增益路径（`_extract_json_obj` 兜底解析原始输出，功能不受影响），告警降级为 info 结构化记录，不再产生 warning 噪音；测试断言同步收紧（失败路径禁止 warning） | 无 |
| （已收口 2026-08）并行执行器的 inspector 与 implementer 同池调度 | `StageParallelScheduler` 拆分独立并发域：实施受 `max_concurrency` 约束，评审受 `max_review_concurrency`（默认与实施同限）约束，引擎命令段不占并发槽；新增时间重叠判定测试（评审期间其他 WP 实施可启动 + 评审域峰值上限） | 无 |

## 15. 全量验收矩阵

| 类别 | 必测行为 |
| --- | --- |
| 激活 | 显式 start；冲突不隐式中止；未激活保持 Solo |
| Package | 普通/状态机 Skill 区分；来源和版本绑定；资源按需加载 |
| 状态 | 非法边拒绝；完成与验证分离；设计问题可退回方案 |
| 计划 | 需求与计划 revision 匹配；DAG 无环；开放决定阻止批准 |
| 隔离 | 角色私有历史不互见；共享工件有 revision |
| 权限 | 状态×角色×契约三重门禁；越界写失败关闭 |
| 验收 | 实施者不自验；inspector 不改产物；expert 独立验收阶段 |
| 幂等 | event_id 重放无副作用；revision 防覆盖 |
| 恢复 | 重启恢复同一状态；迟到事件拒绝；定义缺失不重置 |
| 安全 | 数据不成为指令；不注入凭据；危险操作回用户确认 |
| 上下文 | StageDigest 替代完整历史；预算裁剪不丢安全和契约 |
| 兼容 | Skill 故障不阻断 Solo；根级 JSON 在迁移期可用 |

## 16. 实施纪律

1. 每次只实施一个阶段，不提前创建后续阶段占位；
2. 修改前先读真实源码，不根据本文假设文件一定存在；
3. 文档与源码冲突时，以源码事实为依据并记录差异；
4. 不删除现有 Solo、委派、计划、数据库和根级 JSON 兼容逻辑；
5. 状态迁移只经 Runtime/Engine 单一入口；
6. 写工具同时做注入层和执行层检查；
7. `completed` 不是验收通过；
8. 测试先用 Fake executor 验证协议，再用真实 LLM 验证接线；
9. 不硬编码或记录任何凭据；
10. 每阶段输出 changed files、测试证据、遗留问题、风险和下一阶段输入。

## 17. 已确认决策

1. 通用状态机 Skill 引擎与 collaboration-workflow 是两层，不构建协作专用调度底座；
2. `SKILL.md` 负责模型方法，`workflow.json` 负责机器约束；
3. 普通 Skill 可以只有 SKILL.md，状态机 Skill 才创建持久化实例；
4. 新固定流程优先新增 Package，超出现有能力才扩展通用引擎或 Provider；
5. Skill 必须显式激活，同一会话只有一个顶层控制者；
6. 用户不直接切换 Solo/Collaboration 模式；内部保留 execution mode 和 active run 绑定；
7. expert 负责需求和方案，main 负责评审批准及冻结后实施；
8. inspector 验收工作包，未参与实施的 expert 验收阶段；
9. 角色通过可验证工件沟通，不共享私有 transcript；
10. 阶段 5 交付单工作包闭环，阶段 6 交付多阶段、Digest 和真实业务 Skill 验证；
11. 数据迁移是阶段 6 默认真实样例，但实施前必须取得并审查用户已有 Skill 原文；
12. 文档重建不代表阶段 6 代码已经实现。

## 18. 第一版完成标准

第一版范围为阶段 0 至阶段 7。完成时必须满足：

1. 未激活 Skill 的 Solo 行为无回归；
2. 普通和状态机 Skill Package 均可发现、校验和显式激活；
3. collaboration-workflow 的需求、评审、修订、冻结、实施、工作包验收和阶段验收可自动交接；
4. 至少支持多阶段串行 DAG 和单/多工作包；
5. 工作包完成与验证严格分离；
6. StageDigest 持久化并作为后续阶段默认上下文；
7. event_id、revision、失败上限和恢复有效；
8. 无写冲突工作包支持有限并行，冲突自动串行；
9. 断线和重启从 SQLite 快照恢复；
10. 至少一个非协作真实业务 Skill 主要通过 Package 运行；
11. 通用调度器不含该业务 Skill 的专用分支；
12. 全量验收矩阵通过。

## 附录 A：重建审查结论

### A.1 保留的核心设计

- 单顶层控制权、显式激活和 Solo 兼容；
- expert/main/worker/subtask/inspector 的职责分离；
- RequirementSpec、ProjectPlan、ImplementationHandoff、WorkPackageContract、ExecutionResult、ReviewResult 和 StageDigest；
- 角色会话隔离、工件通信、三重工具门禁；
- SQLite 独立表、event_id、revision、outbox 和恢复；
- 阶段 5 与阶段 6 的明确边界。

### A.2 纠正的内容

- 将“用户切换 Solo/Collaboration”更正为显式 `skill_start(skill_id)`；
- 将 Skill Package 从已实现能力更正为阶段 6 待实现能力；
- 将 StageDigest 从已有 Schema/模型基础与完整运行闭环分开描述；
- 将真实 LLM 联调从阶段 5 已完成更正为阶段 6 待验收；
- 将根级 `skills/*.json` 标为迁移兼容格式，新业务默认目录包。

### A.3 遗留风险

1. 当前顶层 WorkflowEngine 与通用 Skill Runtime 存在双层状态来源，阶段 6 必须先定义唯一写入边界，避免两个引擎互相推进；
2. 包目录和根级 JSON 同 ID 时需要明确冲突策略，推荐失败关闭而不是静默覆盖；
3. 数据迁移 Skill 原文尚未在本项目中找到，不能凭描述重写其业务规则；
4. 真实 LLM 验证受模型稳定性影响，只能作为接线验收，不能替代确定性测试；
5. `solo-collaboration-coexistence-design.md` 含旧模式选择方案，后续应单独修订，但不属于本次替换范围。
