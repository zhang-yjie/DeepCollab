# Skill Package Runtime v1 设计方案

版本：v1.0

状态：v1 已实施（P0-P3，见 §12 实施记录）

## 1. 目标与边界

本方案解决四个问题：

1. 用户只需输入 Skill 包声明并展示的触发词，系统即可找到并加载 Skill；用户不需要执行 `skill_start`。
2. Skill 包声明阶段、执行角色、交接包、阶段检查、咨询方式和上下文隔离策略；底座负责结构校验、权限校验、状态推进和审计。
3. 当前角色向其他角色咨询后，咨询结果回到发起咨询的角色和原阶段，不结束顶层 Skill，不切换到 Solo。
4. 新增 Skill 只新增或修改 Skill Package，不因 Skill ID 在业务源码中增加分支。

本方案不把 `SKILL.md` 的自然语言正文当作安全边界。Skill 的角色、阶段责任和上下文策略必须在 `SKILL.md` 的结构化 front matter 中声明；状态转移和 guard 继续在 `workflow.json` 中声明。两者都由底座解析和校验，正文只用于指导角色。

## 2. 现状证据与设计结论

已核对代码得到以下事实：

| 事实 | 代码依据 | 结论 |
| --- | --- | --- |
| 定义目前只有状态、转移、guard、slots 等字段 | `backend/skill_engine/definition.py` 的 `SkillDefinition` | 需要扩展机器定义，不能只写自然语言 |
| Registry 扫描包内 `SKILL.md` 和可选 `workflow.json` | `backend/skill_engine/registry.py` | Skill Package 是正确扩展点 |
| Runtime 负责合法边、guard、幂等、revision、持久化 | `backend/skill_engine/runtime.py` | 现有状态机能力可复用 |
| 设置页当前展示名称、来源、状态，不展示触发词 | `backend/skill_engine/service.py`、`src/components/SettingsPanel.tsx` | 需要将声明返回前端 |
| 协作侧已有 ImplementationHandoff、角色会话和咨询工件 | `backend/collaboration/skill_provider.py`、`backend/collaboration/engine.py` | 可抽成通用 Provider 能力，不能继续由 Skill ID 分支驱动 |
| 当前聊天入口对协作 Skill 有专用判断 | `backend/collaboration/skill_turn.py` | 迁移后必须改为声明式路由，保留兼容入口但只能走同一写路径 |

因此，现有底座是“通用状态机底座”，不是完整的“声明式角色协作底座”。本方案补齐后，协作 Skill 才能只通过包文件定义业务流程。

## 3. Skill Package 结构

```text
skills/<skill_id>/
├── SKILL.md
├── workflow.json
├── references/
└── scripts/
```

`SKILL.md` 必须在文件头用 JSON front matter 声明角色、阶段责任和上下文策略，并在正文说明角色职责、阶段目标、输入输出、交接语义、咨询规则和回答风格。front matter 是机器契约的一部分；正文不授予工具权限、不改变状态、不覆盖 `workflow.json`。

`workflow.json` 是状态机机器约束文件。状态机包顶层必须包含：`schema_version`、`id`、`name`、`version`、`initial`、`states`、`handoffs`、`consultation`；角色和阶段声明以 `SKILL.md` front matter 为权威来源。普通方法型 Skill 如果没有 `workflow.json`，沿用现有兼容行为，不创建状态实例，但仍可使用 front matter 提供默认角色和上下文策略。

### 3.1 SKILL.md 的结构化声明

```markdown
---
schema_version: skill-package.v1
triggers: ["协作分工"]
default_role: main
default_context: shared_main
roles:
  main:
    label: 大哥
    capabilities: [execute, handoff, consult]
  expert:
    label: 专家
    capabilities: [analyze, handoff, consult]
  worker:
    label: 临时工
    capabilities: [execute, answer_consultation]
stages:
  planning:
    role: expert
    context: shared_main
  implementation:
    role: worker
    context: isolated
---

# 协作工作流

正文描述角色如何工作；正文不能覆盖 front matter 的机器规则。
```

front matter 采用受限 YAML 子集还是 JSON，由实现阶段确定；v1 必须选择一种已有解析器支持的格式，禁止用正则从自然语言正文推断规则。字段含义和默认值与下文一致。

### 3.2 workflow.json 的完整声明示例

```json
{
  "schema_version": "skill-package.v1",
  "id": "collaboration-workflow",
  "name": "协作工作流",
  "version": "2.0",
  "description": "声明式协作流程",
  "handoff_schema_version": "handoff.v1",
  "handoffs": [
    {"from": "expert", "to": "main", "stage": "planning", "type": "plan",
     "required": ["goal", "scope", "acceptance"]},
    {"from": "main", "to": "worker", "stage": "implementation", "type": "implementation_handoff",
     "required": ["scope", "acceptance", "baseline_fingerprint"]}
  ],
  "consultation": {
    "enabled": true,
    "allowed_roles": ["main", "expert", "worker"],
    "answer_role": "worker",
    "return": "caller_context",
    "max_depth": 1,
    "timeout_seconds": 1800
  },
  "states": {}
}
```

示例中的 `states` 仍需按现有状态机格式完整定义；角色、阶段和触发词不在此处重复声明，避免两个文件出现双重权威。`handoffs` 中的角色和阶段必须引用 `SKILL.md` front matter 中已声明的标识。

## 4. 角色、阶段与上下文规则

### 4.1 默认值

为兼容“拿来即用”的旧 Skill，规则固定如下：

- 阶段未声明 `role`：使用顶层 `default_role`；顶层也未声明时使用 `main`，其显示名为“大哥”。
- Skill 未声明角色：所有阶段默认由 `main` 执行。
- 阶段未声明 `context`：使用顶层 `default_context`；顶层也未声明时使用 `shared_main`。
- 未声明上下文策略绝不推断为隔离，默认共享主上下文。
- 未声明咨询规则：禁止自动咨询；普通 Skill 不因缺少咨询声明而获得角色调用能力。

默认值必须在 Registry 规范化时写入不可变的 `NormalizedSkillDefinition`，并在实例快照中记录，避免以后修改包导致历史实例语义漂移。

### 4.2 上下文策略

只允许两个枚举值：

- `shared_main`：角色读取主上下文的允许范围；写入仍通过事件和交接包，不允许直接改写历史消息。
- `isolated`：角色只能读取阶段输入、被授权交接包、明确允许的工件和自己的执行上下文；不得读取主上下文中未授权的消息、隐藏提示、其他角色私有上下文。

上下文策略不是提示词，而是 ContextAssembler 的输入约束。运行时必须在创建角色会话和每次读取上下文时校验：阶段存在、角色存在、策略是白名单值、所需工件在授权范围内。校验失败则拒绝动作并记录审计事件，不降级为共享上下文。

### 4.3 角色校验

运行时对每个动作校验：实例当前阶段、声明角色、实际角色会话、角色能力、动作目标和上下文策略。角色不匹配、能力不足、阶段不允许或会话凭证不符时，动作拒绝，状态和工件不变。

## 5. 触发词索引与激活

Registry 加载成功的 Skill 后建立内存索引：`normalized_trigger -> skill_id`。索引由注册、重载、用户技能新增、用户技能删除和禁用状态变化统一重建，不由业务代码维护 Skill ID 分支。

触发规范：

1. 触发词必须是非空字符串，Unicode 规范化后去首尾空白；空字符串拒绝。每个 Skill 包最多声明一个触发词，声明多个时校验拒绝（fail-closed）。
2. 匹配采用完全相等匹配：消息规范化后必须与触发词完全一致（如整条消息恰为 `/协作分工`），不采用子串包含或模糊相似度；默认大小写不敏感，中文不做大小写转换。
3. 同一触发词映射多个 Skill 时 fail-closed：全部冲突，不自动选择。
4. 禁用 Skill 不进入可激活索引；内置 Skill 的触发词只读，自定义 Skill 的触发词随包修改并重载。
5. 消息无命中时保持 Solo；命中后若已有活动实例，按通用冲突策略返回“已有 Skill”，不隐式替换、暂停或中止。
6. 触发词显示在设置-技能页签，并同时显示来源、启用状态和冲突/加载错误。
7. 触发命中只负责选择 Skill；激活仍须校验定义、初始槽位、权限和实例冲突。任何校验失败均不启动。

`skill_start` 保留为内部/模型兼容工具，但不作为用户必须执行的入口；它必须复用同一个 `activate_by_skill_id` 流程，不能绕过触发词索引、禁用和权限校验。

## 6. 交接包协议

交接包是结构化工件，不是 Markdown 文本。每个 `handoffs[]` 必须声明 `from`、`to`、`stage`、`type`、`required`；`type` 必须绑定已注册 Provider 能力和输入 schema。

提交交接包时底座依次校验：当前实例和阶段、来源角色、目标角色、角色能力、字段 schema、必填字段、工件 revision、前置工件、调用凭证和幂等键。校验失败不产生部分写入。

Provider 只允许来自服务端白名单注册表；Skill 包只能引用 provider 名称和 schema 版本，不能加载任意 Python 路径或自行获得工具权限。Provider 必须声明参数 schema、超时、重试、幂等策略和可写工件类型；底座统一执行鉴权和失败映射。

现有 `ImplementationHandoff`、`ProjectPlan`、执行结果和评审结果先通过 Adapter 映射为通用工件；迁移完成前所有旧入口与新入口都调用同一 Runtime/Repository 写路径，禁止双写。

## 7. 咨询与恢复

咨询是顶层 Skill 内部的子流程，不是新顶层 Skill，也不调用 `release()`。创建咨询时持久化 `consultation_id`、caller 实例/阶段/角色/会话、answer role、上下文策略、输入工件 revision 和 `return_context`。

状态流转为：

```text
caller_active → consultation_pending → consultation_answered → caller_resumed
```

咨询回答成功后，底座验证回答角色、问题 revision、幂等键和输出 schema，将回复工件写入原实例，再恢复 `return_context`。因此“临时工回答后用户把答案告诉大哥”仍在同一个 Skill、同一个运行实例和同一个阶段内继续，不走 Solo。

固定规则：

- `max_depth` 防止无限嵌套；达到上限拒绝新咨询。
- 重复回答使用 `consultation_id` 幂等返回，不生成第二份回复。
- 超时进入 `consultation_timeout`，保留 caller 上下文并通知 caller，不能静默推进。
- 回答失败进入 `consultation_failed`，允许按声明的 retry_policy 重试，否则回 caller 等待处理。
- 取消只取消咨询，不取消顶层 Skill。
- 多条用户消息按实例 revision 串行化；旧 revision 消息拒绝并返回最新快照。
- caller 已到 final 或定义版本缺失时，不恢复执行，只保留咨询和审计记录并提示用户。

## 8. 持久化与生命周期

现有 `skill_instances` 和 `skill_events` 继续作为状态机主记录，并增加规范化定义版本、当前 stage、current role、context policy、handoff refs 和 consultation refs。新增通用表或等价 JSON 工件记录必须满足：实例、状态事件、交接/咨询工件在同一事务中提交；事件使用唯一幂等键；使用 revision 防并发覆盖；崩溃后从数据库恢复，不从初始状态重跑。

`final` 只表示该状态机不再接受普通状态转移，实例和审计记录保留。它不是 `release`，不是删除，也不是咨询期间的角色切换。final 后允许只读状态、工件和审计；任何继续推进、创建交接或新咨询都拒绝并返回 `instance_terminal`。

`suspended` 仅表示显式挂起，不能作为咨询实现；恢复必须携带原实例 ID、定义版本和 revision。任何失败闭合路径都不得隐式转 Solo 后继续执行 Skill 动作。

## 9. 配置校验与失败闭合

Registry 注册阶段拒绝以下包：schema 版本未知、重复角色、阶段角色不存在、context 非白名单、交接方向不存在、必填字段格式错误、咨询角色不存在、max_depth/timeout 非法、多触发词、触发词冲突、Provider 未注册或状态转移引用不存在。

校验错误只影响该包，不影响其他 Skill；设置页显示完整错误。运行时拒绝以下请求：越权角色、越过阶段、上下文策略不匹配、交接包缺字段、过期 revision、重复但结果不一致的幂等键、未授权工件读取、终态推进和咨询错误恢复。拒绝必须有结构化错误码和审计事件，且状态、工件、索引不产生半成功结果。

## 10. 实施分期与验收

### P0：契约与索引

- 扩展 `SkillDefinition` 和 Registry，解析并规范化 schema、角色、阶段、默认值、触发词。
- 增加 trigger index、设置页展示和自定义包重载同步。
- 验收：输入“协作分工”唯一命中协作 Skill；无命中走 Solo；冲突拒绝；禁用不可命中；内置只读；重载/删除后索引无旧项；旧包默认角色为 `main`、默认上下文为 `shared_main`。

### P1：通用角色与交接

- 增加 RoleRouter、ContextAssembler 约束和 HandoffValidator；Provider 通过白名单 Adapter 接入。
- 验收：每个阶段只能由声明角色执行；非法角色、非法阶段、缺字段、旧 revision 均拒绝且无部分写入；isolated 不可读未授权主上下文；shared_main 可读声明范围；新建测试 Skill 不修改业务源码即可运行。

### P2：咨询与恢复

- 增加 ConsultationRecord、return_context、超时/取消/重试/嵌套限制和聊天入口统一路由。
- 验收：大哥咨询临时工后仍是同一实例；回答只写一份；用户补充后恢复大哥原阶段；超时、失败、并发旧消息和 final 冲突均有确定错误码和审计；全过程不调用 `release()`，不切 Solo。

### P3：协作迁移与回归

- 将 `collaboration-workflow` 的业务字段放入包声明；旧 `skill_turn` 仅作兼容适配，不再按 Skill ID 决策；统一单写路径。
- 验收：现有协作测试全部通过；旧实例可读；旧 handoff/consultation 可映射；双入口同一事件只执行一次；删除用户包仍遵守活跃实例保护。

## 11. 明确不做的事情

- 不解析自然语言来决定角色权限、上下文隔离或交接包是否合格。
- 不在通用底座写 `if skill_id == ...` 的业务流程分支。
- 不让咨询创建新顶层 Skill，不用 `release()` 实现角色切换。
- 不让 final 删除实例、事件或工件。
- 不允许 Skill 包引用任意代码、任意 Provider 或绕过工具策略。

本方案完成后，新增 Skill 的最小交付物是 `SKILL.md + workflow.json`；只有需要新的、尚未注册的外部业务能力时，才新增一次通用 Provider/Adapter，不为单个 Skill 增加专用路由分支。

## 12. 实施记录（v1 已实施，含实现期决定）

以下决定在实现期确定，作为本设计的补充规范：

1. **front matter 格式**：采用 YAML（`---` 界定，pyyaml 已在依赖中）；解析失败 fail-closed 拒绝整个包。
2. **阶段与状态映射**：`stages` 在 front matter 声明；workflow.json 的每个状态可用 `"stage": "<阶段名>"` 显式归属；未声明时阶段名即状态名（自动阶段）；两者都未命中时回退 `default_role` / `default_context`。
3. **交接包 stage 语义**：`stage` = 提交交接包时所在阶段。提交校验依次为：类型已声明 → 当前阶段 == stage → from_role == 声明 from → 当前阶段角色 == from_role → to_role 已声明 → required 字段齐全。因此 implementation_handoff / review_request 声明在 `coordination` 阶段（大哥提交），execution_result 在 `implementation`（临时工提交），review_result 在 `review`（评审员提交）。
4. **跨技能触发词冲突（对 §9 的偏差）**：冲突的两个包各自合法，仍正常注册（可经 `skill_start` 激活）；冲突词不进入匹配索引，匹配时返回 `trigger_conflict` 并在设置页 `trigger_conflicts` 展示。理由：跨包冲突不应使两个独立合法的包整体加载失败；fail-closed 语义在激活侧完整保留。
5. **咨询 v1 简化**：同一实例同时最多一个 pending 咨询（`max_depth` 语义退化为 1，嵌套咨询拒绝 `consultation_pending_exists`）；`consultation_id = event_id`（幂等键）；超时经 `expire_consultations` 惰性扫描（`timeout_seconds=0` 永不超时）；caller 已终态时回答仅记录（`resumed=false, reason=instance_terminal`）。
6. **顺带修复的潜在缺陷**：`SkillRepository` 原无 public `insert_event`，`runtime._audit` 的审计事件一直被静默丢弃；已补该方法，拒绝/咨询/超时审计事件现可落库。
7. **路由入口**：新增 `resolve_chat_turn`（路由 + 触发词激活 + turn_handler/pending_consultation 解析）；原 `route_chat_turn` 保留为只读兼容入口。main.py 启动时注册 `collaboration` 轮次处理器，聊天块不再含 `skill_id` 硬编码分支。
8. **实施状态**：P0/P1/P2 通用底座与 P3 包声明迁移、声明式路由已完成并有测试覆盖（`test_skill_triggers.py`、`test_skill_roles_handoffs.py`、`test_skill_consultation.py`、`test_skill_turn_handler.py`）；协作执行器（ExecutionScheduler）内部尚未消费 roles/handoffs/consultation 校验 API，作为后续接入点。
