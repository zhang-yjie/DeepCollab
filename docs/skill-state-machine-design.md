# 状态机技能（Skill State Machine）设计

版本：v0.4（补充 Skill Package 分层）｜状态：实施设计基线

## 一、背景与问题定义

Deep Collab v3.63 退役了旧 skill 机制（`resolve_session_skill` 删除，`scene_router.py:11`）。
退役原因是旧技能本质是**纯文本注入**：一段提示词 + 关键词触发，没有状态、没有门控、
不可恢复、不可展示进度。认知引导退化为 `cognitive_hints` / `expertise/*.md` 静态文本。

本设计的目标是把「技能」重新定义为**可执行状态机**：

- 技能有明确状态（未激活 / 运行中 / 等待确认 / 已完成 / 已中止）
- 状态间转移受**合法边校验 + 结构化 guard 机械求值**约束（模型只能走合法路径，不能跳步/乱序）
- 状态可持久化（独立表，跨 turn、崩溃后恢复）
- 前端可看到技能当前状态、进度、槽位填充情况
- 触发不依赖模型自觉（三层启用权，见 §五）

非目标：不做通用 BPMN 工作流引擎；不替换 plan / delegate / fsm 现有机制。

### 1.1 通用引擎定位与演进边界

“不做通用 BPMN 引擎”不等于只实现单个固定 Skill。本设计要求提供可复用的声明式状态机 Skill 引擎：注册、合法边、guard、revision、幂等、持久化、激活仲裁和恢复属于通用能力；具体业务阶段、角色、输入输出和验收条件属于 `skills/<skill_id>.json`。

`intent-verify` 是最小基础样例，`collaboration-workflow` 是首个复杂 Skill。后续数据迁移、审批开发等固定流程应优先通过新增定义文件实现；只有 Schema、guard、动作契约或工具门禁无法表达需求时，才扩展引擎。不得在通用调度路径中用 `skill_id` 条件分支硬编码业务流程。

Skill 只在用户或模型显式调用 `skill_start(skill_id)` 后取得顶层控制权。未激活 Skill 的普通请求保持现有 Solo 路由；Skill 加载、恢复或运行失败只影响对应实例，不得阻断 Solo 主链路。

本设计借鉴 Reasonix/opencode 已验证的 Skill 包思想，但不把状态机退化为提示词：Skill 的发现、按需加载、资源组织和工具权限属于包运行时；状态、转移、guard、持久化、恢复和审计仍由本设计的状态机引擎机械负责。

### 1.2 Skill Package 分层

Skill 的交付单元是目录，而不是只能包含一个 JSON 文件。目录中的文件分为模型指导层和机器约束层：

```text
skills/<skill_id>/
├── SKILL.md              模型可读的方法、规则、流程和输出要求
├── workflow.json         可选；状态机状态、转移、guard 和契约
├── references/           可选；按需读取的参考资料
└── scripts/              可选；受工具策略约束的辅助脚本
```

- `SKILL.md` 是普通 Skill 的最小定义，描述如何完成任务，但本身不能改变状态或授予权限。
- `workflow.json` 存在时，该包才是状态机 Skill；它必须通过注册校验，并由 Runtime 创建可恢复实例。
- `references/` 和 `scripts/` 只能通过受控资源读取和工具策略访问，不能绕过状态机或写入未授权范围。
- 包元数据应包含 `id`、`name`、`version`、`description`、来源和能力声明；实例绑定版本，运行中不得热切换。

普通 Skill 与状态机 Skill 的控制权差异如下：

| 类型 | 文件 | 激活后行为 | 持久化控制权 |
| --- | --- | --- | --- |
| 普通 Skill | `SKILL.md` | 按需加载并注入当前上下文，工具仍由现有 Solo 链路执行 | 无状态机实例 |
| 状态机 Skill | `SKILL.md` + `workflow.json` | 创建实例，模型只能提交事件，Runtime 校验并推进合法状态 | 有，直到 done/aborted |

因此，写小说等方法型 Skill 可以先采用普通包；数据迁移、审批开发和协作开发等需要确认、返工、恢复或验收门的固定流程采用状态机包。两者都必须显式激活，不得因文件被发现或关键词命中而自动取得顶层控制权。

### 1.3 通用 Runtime 与业务 Provider 边界

通用 Runtime 只处理包注册、实例生命周期、合法转移、guard 求值、事件幂等、revision、持久化、恢复、控制权仲裁和工具门禁；不得出现 `if skill_id == ...` 的业务流程分支。Skill 文件负责业务状态、阶段顺序、输入输出、角色和验收条件。

当流程需要读取复杂业务事实或执行受控副作用时，通过 Provider/Adapter 提供结构化事实和已声明动作；Provider 不得直接修改 Skill 状态，也不得绕过 Repository、ToolPolicyGateway 或用户确认。若现有定义、guard、契约或 Provider 接口无法表达需求，必须先记录通用能力缺口并评审引擎扩展，不能把该业务特例硬编码进调度器。

“通过编写 Skill 文件实现工作流”的准确边界是：固定流程的状态、分支、确认、工具约束和验收条件原则上只新增 Skill Package；复杂业务数据接入和新的运行能力仍可能需要通用 Provider 或引擎扩展，不承诺任意工作流零代码实现。

### 1.4 专家评审结论（v0.2 修订依据）

评审结论：**有条件通过**——方向与价值认可（技能=可执行状态机、转移门控、触发不依赖模型自觉），
但 v0.1 存在四项 **P0 级修订方向**，未落实前不得进入实施：

1. **持久化边界**：技能状态并入 checkpoint meta 导致耦合、膨胀、无审计。改为独立
   `skill_instances` + `skill_events` 表（SQLite）；checkpoint journal 仅记录本 turn
   技能转移事件用于崩溃恢复；终态（done / aborted）保留审计记录不删除。
2. **guard / 触发规则非结构化**：v0.1 的 guard 是自然语言字符串（「required 槽位全部填满」、
   「执行完成」），无法机械求值、无法测试，模型可自行决定成立与否。必须改白名单结构化
   操作符、运行时机械求值；LLM 只能提事件与槽位候选值，不能决定 guard 成立。
3. **幂等与并发缺失**：无 event_id / revision，重复转移或并发写会覆盖状态；新技能激活
   隐式中止旧技能不符合「不隐式改变用户状态」原则。需 event_id 幂等 + revision 防覆盖 +
   激活冲突显式交用户选择。
4. **M1 范围过大**：YAML 依赖、层级/并行/子技能、force 自动激活、通用状态机图前端、
   经验沉淀全塞进 M1。按专家收缩：JSON 定义、扁平 FSM、仅 intent-verify、手动 + skill_start、
   force dry-run、SQLite、线性卡片、无经验沉淀。

P1 修订（两阶段确认、版本绑定、终态审计保留、验收标准列全 11 条）随 v0.2 一并落实。

## 二、与现有机制的关系

| 现有机制 | 形态 | 与本设计的关系 |
| --- | --- | --- |
| `plan` / `step_done`（plan_tools.py） | 线性列表 + 完成标记，无状态转移 | 技能**内部步骤**仍可复用 plan 展示子进度；技能本身是图不是列表 |
| `request_confirm` gate（fsm.py） | 高风险操作强制用户确认 | 技能 risky 转移的两阶段确认复用同一确认通道（§六） |
| checkpoint（checkpoint.py） | meta 双缓冲 + journal（本 turn LLM 轮 + 工具结果） | **技能状态存独立表（skill_instances + skill_events，SQLite）；checkpoint journal 仅记录本 turn 技能转移事件用于崩溃恢复**，不并入 meta |
| `delegate` / subtask | 子会话执行 | 技能步骤的动作可以是委派（动作描述里声明） |
| `expertise` / `cognitive_hints` | 静态文本注入 | 技能激活后**额外**注入状态上下文，不替代静态引导 |
| `emit`（emit.py）+ 前端 store | `plan_emitted` 事件模式 | 新增 `skill_state_emitted` 事件，同模式消费（§4.6） |

## 三、工作流定义格式（声明式 JSON）

状态机定义是**数据**，不是代码：作为 Skill Package 的 `workflow.json`，启动时加载校验。为兼容阶段5已交付的定义文件，迁移完成前仍允许注册表读取 `skills/<skill_id>.json`；新 Skill 默认使用目录包格式。
M1 采用 JSON（不引入 YAML 依赖；YAML vs JSON 留待 M1 实测后再定，见 §十二）。

```json
{
  "id": "intent-verify",
  "name": "意图核实",
  "version": "1.0",
  "description": "在目标/对象/约束/边界不齐或冲突时，按固定流程向用户核实意图",
  "triggers": {
    "force_when": {
      "all": [
        { "operation_in": ["delete", "overwrite", "move", "pay", "purchase", "permission", "security_policy", "production", "migration"] },
        { "one_of": ["scope_unknown", "target_unknown"] }
      ]
    },
    "suggest": { "description": "槽位（goal/object/constraint/boundary）缺失或用户需求多义时调用 skill_start" },
    "manual": true
  },
  "slots": [
    { "name": "goal", "label": "目标", "type": "string", "required": true, "question": "你希望最终达到什么结果？" },
    { "name": "object", "label": "对象", "type": "string", "required": true, "question": "这次要处理的具体对象是什么（文件/模块/配置/流程）？" },
    { "name": "constraint", "label": "约束", "type": "string", "required": false, "question": "有哪些必须满足的约束（时间/范围/兼容性/安全）？" },
    { "name": "boundary", "label": "边界", "type": "string", "required": false, "question": "哪些明确不做 / 不允许改动？" }
  ],
  "states": {
    "collecting": {
      "prompt": "当前技能：意图核实（阶段：收集）。已确认：{slots_filled}。缺失槽位：{slots_missing}。规则：每轮最多提 1 个问题，优先 required 槽位。",
      "allowed_transitions": [
        { "to": "verifying", "guard": { "all": [ { "slot_present": ["goal", "object"] } ] } },
        { "to": "aborted", "guard": { "user_decision_equals": "abort" } }
      ]
    },
    "verifying": {
      "prompt": "当前技能：意图核实（阶段：确认）。用一段话复述理解（目标/对象/约束/边界），请用户确认或纠正。",
      "allowed_transitions": [
        { "to": "executing", "guard": { "user_decision_equals": "confirm" }, "risky": true },
        { "to": "collecting", "guard": { "user_decision_equals": "correct" } },
        { "to": "aborted", "guard": { "user_decision_equals": "abort" } }
      ]
    },
    "executing": {
      "prompt": "意图已确认，按确认结果执行。技能保持挂起状态，执行完毕由工具结果驱动回记录。",
      "allowed_transitions": [
        { "to": "done", "guard": { "tool_result_success": { "operation_id": "execute" } } }
      ]
    },
    "aborted": { "final": true },
    "done": { "final": true }
  },
  "initial": "collecting",
  "exit_conditions": [
    "required 槽位全部填满 → 立即进入 verifying",
    "用户明确说『别问了 / 直接做 / 不用确认』",
    "单轮追问未获得任何新信息（用户重复表达）",
    "用户反问 → 先回答用户问题，暂停澄清",
    "澄清轮数 ≥ 3 且仍有缺失 → 带假设进入 verifying，标注 unverified"
  ],
  "record_template": {
    "trigger": "触发场景一句话",
    "questions": ["本轮提出的问题"],
    "answers": ["用户回答"],
    "result": "最终理解正确/偏差及纠正过程",
    "lesson": "可复用的教训（什么表达易误解、该问什么）"
  }
}
```

### 3.1 Guard 结构化操作符白名单

| 操作符 | 语义 |
| --- | --- |
| `slot_present(name)` | 槽位已填充 |
| `slot_equals(name, value)` | 槽位等于给定值 |
| `turns_gte(n)` | 澄清轮数 ≥ n |
| `user_decision_equals(value)` | 用户明确决定等于 value（abort / confirm / correct…） |
| `tool_result_success(operation_id)` | 指定操作的工具结果成功 |
| `confirmation_approved` | 两阶段确认获批 |
| 组合 `all([...])` / `one_of([...])` | 与 / 或 |

**机械求值原则**：guard 由系统在运行时机械求值（只读当前实例状态 + 事件数据），
**LLM 只能提事件与槽位候选值，不能决定 guard 成立与否**；guard 不满足即拒绝转移，
状态不变（失败闭合）。转移请求必须携带事件（event_id + 候选值），guard 与事件解耦。

### 3.2 触发规则结构化

- v0.1 的 `triggers.force`（关键词 + 自然语言规则）改为 `force_when`：
  `all(operation_in, one_of(scope_unknown / target_unknown))` 结构化表达式，系统机械求值。
- 关键词仅用于生成**候选信号**（供 dry-run 与提示使用），不直接触发激活。
- `scope_unknown` / `target_unknown` 由意图解析（结构化信号）给出，非模型自由声明。

状态机图（意图核实技能，扁平 FSM，M1 无层级 / 并行 / 子技能）：

```text
collecting ──(slot_present goal+object)──▶ verifying ──(confirm, risky)──▶ executing ──(tool_result_success)──▶ done
    │                        │  ▲                    │
    └──(user_decision=abort)──▶ aborted ◀──(correct)──┘
```

## 四、运行时设计（backend）

分层架构（单向依赖，职责清晰）：

```text
SkillDefinition（JSON 定义，注册时校验）
  → SkillRegistry（加载 / 校验 / 查询：get / list / match_force_rules）
  → SkillEngine（reduce + evaluate_guard，纯函数无外部副作用）
  → SkillRepository（skill_instances + skill_events，SQLite 原子事务）
  → skill_state_emitted（事件，前端消费）
```

### 4.1 SkillDefinition 与 SkillRegistry

- 启动时扫描 Skill Package 目录中的 `workflow.json`，并在迁移兼容期扫描根目录 `skills/*.json`；参照 `schema_check.validate_plan_list` 的失败闭合模式做结构校验：
  - 必须有 `initial`、至少一个 `final` 状态；每个非 final 状态必须有 `allowed_transitions`
  - 转移目标必须存在于 `states`；guard 仅允许白名单操作符与白名单字段引用（`slots.*`、`user.*`、`turns`、`tool_result.*`）
  - 校验失败：该技能拒绝注册并记日志，不影响其他技能（fail-closed，不静默跳过）
- 注册表提供 `get(skill_id)` / `list()` / `match_force_rules(text) -> skill_id | None`，并返回包来源、版本、资源索引和是否启用状态机的信息。

### 4.2 SkillEngine（纯函数，无外部副作用）

- `reduce(instance, event) -> new_instance`：纯状态推进，不读写外部存储、不发事件
- `evaluate_guard(guard, ctx) -> bool`：机械求值结构化 guard
- 副作用（落库 / 发事件）由调用方在事务内完成——便于单测、便于审计、便于并发控制

### 4.3 SkillRepository（SQLite 持久化）

技能状态存独立表（**不再并入 checkpoint meta**）：

`skill_instances`：

| 列 | 说明 |
| --- | --- |
| instance_id | 实例唯一 ID（主键） |
| skill_id | 技能 ID |
| definition_version | 实例启动时绑定的定义版本（§七） |
| state | 当前状态 |
| slots | 槽位 JSON |
| revision | 乐观锁版本号（每次提交 +1） |
| last_event_id | 最近消费事件 ID（幂等去重锚点） |
| status | active / transition_pending / suspended / done / aborted |
| created_at / updated_at | 创建 / 更新时间 |

`skill_events`（追加式审计，终态保留不删除）：

| 列 | 说明 |
| --- | --- |
| event_id | 事件唯一 ID（幂等键） |
| instance_id | 所属实例 |
| from / to | 转移起止状态 |
| guard_result | guard 求值结果（pass / fail + 原因） |
| payload 摘要 | 事件负载摘要（不存完整敏感内容） |
| ts | 时间戳 |

- 写路径：`SkillRepository` 在**单个 SQLite 事务**内完成「校验 revision → 更新 instance →
  追加 event」，原子提交，失败回滚。
- checkpoint journal 仅在本 turn 记录技能转移事件（event_id + 摘要），供崩溃恢复定位
  「本 turn 是否已处理某事件」；技能全量状态从 `skill_instances` 表还原。
- 终态（done / aborted）实例与事件记录保留，不删除（审计 + M3 经验沉淀取数）。

### 4.4 状态注入

技能 active 后，`build_messages` 在 system 消息后追加一段「技能上下文」：
当前技能名 / 当前状态 / 已填槽位 / 缺失槽位 / 合法转移目标列表 / 状态 prompt 模板。
模型看到的不是整本技能书，只有**当前状态**的指令——与旧 skill「全文注入」的本质区别，
也天然防止模型自行跳步。

### 4.5 工具集

| 工具 | 作用 | 权限 |
| --- | --- | --- |
| `skill_start(skill_id, slots?)` | 模型自主激活技能（含初始槽位参数） | read |
| `skill_transition({event_id, to, payload, expected_revision})` | 请求状态转移（幂等 + 乐观锁 + 合法边 + guard 门控，详见 §六） | read |
| `skill_confirm(decision)` | 两阶段确认回复（approved / rejected） | read |
| `skill_abort(reason)` | 中止技能（记录原因，emit 事件） | read |
| `skill_status()` | 只读当前技能/状态/槽位（前端快照恢复用） | read |

工具挂到 `tool_registry`（同 plan_tools 模式），`permissions={"read"}`——技能本身不改文件，
执行动作仍走既有工具。

### 4.6 事件

```json
{
  "type": "skill_state_emitted",
  "conversation_id": "...",
  "skill": {"id": "intent-verify", "name": "意图核实"},
  "instance_id": "...",
  "event_id": "...",
  "revision": 3,
  "state": "verifying",
  "slots": {"goal": "...", "object": "...", "constraint": "", "boundary": ""},
  "transitions": ["executing", "collecting", "aborted"],
  "turns": 2
}
```

前端 pipeline store 消费（同 `plan_emitted` 模式）。

## 五、触发（三层启用权）

1. **硬规则强制（force_when，系统机械求值）**：turn 开始时对用户输入跑结构化求值
   （`all(operation_in, one_of(scope_unknown / target_unknown))`）。
   **M1：命中先 dry-run——记录『本应触发』并 emit 提示，不自动激活**（避免误报打扰，
   由用户 / 模型决定是否 `skill_start`）；关键词仅生成候选信号，不直接触发。
2. **模型自主**：模型调 `skill_start(skill_id)` 显式请求激活。激活本身是**可观测动作**
   （走工具事件），不是提示词里的隐性自觉——漏用可审计、可统计。
3. **用户手动**：`PUT /api/conversations/{conv_id}/skill {skill_id}` 或前端按钮。

**激活冲突**：新技能激活时若已有 active 技能 → 返回 `skill_already_active`
（附当前技能与状态），由**用户选择**：继续（新技能排队）/ 暂停（旧技能挂起）/ 中止（旧技能终止），
**不隐式中止旧技能**。

## 六、转移与事件

`skill_transition({event_id, to, payload, expected_revision})` 处理流程：

1. **幂等**：event_id 已存在于 skill_events → 直接返回已有结果，不重复处理
2. **乐观锁**：expected_revision ≠ 当前 revision → 拒绝（返回当前 revision，客户端重读后重试）
3. **合法边校验**：to 不在 allowed_transitions → 拒绝（附合法目标列表），状态不变
4. **guard 机械求值**：不满足 → 拒绝（附失败原因），状态不变
5. **risky 目标走两阶段确认**：`source → transition_pending → wait_confirm`（`request_confirm` 通道）
   - approved → 提交目标状态（事务落库 + emit）
   - rejected → 回 source 或 aborted
   - 持久化 `pending_transition`（id / from / to / payload 摘要 / revision），跨 turn 不丢
6. 非 risky 且 guard 通过 → 直接提交

**executing → done 的 guard 必须绑定 `tool_result_success(operation_id)`**：
具体操作（operation_id）的工具结果成功才允许前进到 done，**禁止自然语言『执行完成』**。

**审计**：skill_events 追加式，任何转移（含被拒绝的 guard / 非法边 / revision 冲突）都留痕；
终态记录保留，不删除。崩溃恢复：技能全量状态从 skill_instances 还原；checkpoint journal
仅用于定位本 turn 已处理事件（event_id 去重），不承载技能状态本身。

## 七、版本管理

- 实例启动时绑定 `definition_version`（写入 skill_instances.definition_version）。
- 定义更新：旧定义版本**保留到该版本实例全部终止**；新实例用新定义。
- 实例无法加载其绑定的定义版本 → 进 `suspended_definition_missing`（挂起并提示用户），
  **不自动从 initial 重跑**（不静默重置）。
- 定义迁移机制 M1 不做（suspended_definition_missing 兜底），后续再议。

## 八、展示层设计（frontend）

- **M1 仅线性卡片**：技能名 + 当前状态徽标 + 槽位进度（已填 ✓ / 缺失空），
  **不画通用状态机图**（不引入图表库）。
- 每次 `skill_state_emitted` 更新卡片（按 cardId 定位，同 plan 卡片机制），不新增消息。
- **断线重连快照恢复**：前端重连后调 `skill_status` / API 拉取实例快照恢复卡片，
  不依赖消息流补发。
- 入口：设置面板查看已注册技能列表；会话内用户可手动启用 / 中止。

## 九、经验沉淀（M3）

独立 `skill_lessons` 表：

| 列 | 说明 |
| --- | --- |
| user_id / skill_id | 归属 |
| trigger | 触发场景摘要（结构化，限长） |
| questions / answers | 本轮提问与回答（限长） |
| result | 最终理解结果（正确 / 偏差 + 纠正） |
| lesson | 可复用教训 |
| source | 来源标记（对话 / 人工） |
| confidence | 置信度 |
| expires_at | 失效时间（支持删除与失效） |

**治理规则（六条）**：

1. 结构化摘要存储（不存原始冗长对话）
2. **不存凭据**（密钥 / token / 密码等一律剥离）
3. **用户纠正优先**（用户纠正 > 机器教训）
4. **注入限长 + 来源标记 + 净化**（注入 ≤600 字符，标记来源，防提示注入）
5. **支持删除与失效**（显式删除 / expires_at 过期失效）
6. 落库与注入均留审计

消费方：同技能再次激活时注入「历史教训」片段（最近 N 条，≤600 字符）。
**M1 仅预留事件数据**（skill_events 可回溯），不实现沉淀逻辑；M3 落地。

## 十、实施分期

| 期 | 内容 | 验收 |
| --- | --- | --- |
| M1 | JSON 工作流定义（不引入 YAML 依赖）、扁平 FSM（无层级 / 并行 / 子技能）、仅 intent-verify 技能、仅手动 + skill_start 触发、force 命中 dry-run 不自动激活、SQLite skill_instances + skill_events、前端仅线性卡片（不画通用状态机图）、无经验沉淀 | §十一 11 条 |
| M2 | 前端卡片完善（终止折叠摘要、手动启停、快照恢复打磨） | vitest 组件测试 + 手动走通「意图核实」全流程 |
| M3 | 经验沉淀（skill_lessons 表 + 治理规则 + 再激活注入） | 端到端：两次相同误解场景，第二次提问命中教训 |

M1 完成即可以 `intent-verify` 技能跑真实对话验证流程价值；M2 / M3 可并行。

## 十一、验收标准（专家 11 条）

1. **非法边拒绝**：转移目标不在 allowed_transitions → 拒绝且状态不变
2. **guard 拒绝**：结构化 guard 机械求值不满足 → 拒绝且状态不变
3. **event_id 幂等**：重复 event_id 返回已有结果，不重复处理
4. **revision 防覆盖**：expected_revision 不匹配 → 拒绝（乐观锁）
5. **重启跨 turn 恢复**：实例状态从 skill_instances 还原；checkpoint journal 仅辅助定位本 turn 事件
6. **拒绝确认不进目标**：risky 转移被 rejected → 不进目标状态（回 source 或 aborted）
7. **版本变化不静默重置**：定义更新不导致旧实例自动从 initial 重跑（suspended_definition_missing）
8. **工具失败不进 done**：executing→done 必须有 tool_result_success(operation_id) 通过，工具失败不前进
9. **断线重连快照恢复**：前端重连后从快照恢复技能卡片
10. **普通对话不触发**：无命中信号时不激活技能（无打扰）
11. **风险判定差异化**：「删除数组重复项」（低风险、对象明确）不激活；「删除范围不明文件」
    （高风险、target_unknown）激活——按结构化信号（operation_in × scope/target）判定，非关键词一刀切

## 十二、决策点

1. **经验落库位置：已定独立 `skill_lessons` 表**（原「memory 表 vs 独立表」决策点关闭，M3 实施）
2. **YAML vs JSON**：M1 用 JSON（不引入 YAML 依赖）；Skill Package 采用 `SKILL.md + workflow.json`，M1 实测后再定是否支持 YAML
3. **定义版本迁移机制**：M1 不做（suspended_definition_missing 兜底），后续再议
