# 协作流程声明式化设计（skill 定义流程，引擎只做状态记录与变更）

## 1. 目标

协作流程（需求→计划→评审→批准→阶段→工作包→验收→交付）的全部规则写在
skill 包文件里；代码只保留通用机制：状态记录、状态变更、持久化、可靠性、
能力库（守卫/命令/角色执行）。修改流程 = 修改 skill 文件，不改代码。

## 2. 现状结论（调研）

流程知识散落在代码中：

| 内容 | 位置 | 性质 |
|---|---|---|
| 状态与事件清单 | backend/collaboration/enums.py | 流程，应入文件 |
| 三张转移表（顶层/阶段/工作包） | backend/collaboration/transitions.py | 流程，应入文件 |
| 守卫实现（30+ 个） | backend/collaboration/guards.py | 能力库，留代码 |
| 纯 reducer | backend/collaboration/reducer.py | 机制，留代码 |
| 驱动循环（状态→动作映射、预算、停靠） | skill_planning.py:drive_turn、scheduler.py:run_until_settled | 流程，应入文件 |
| 角色提示词（4 个角色全文） | scheduler.py:SubtaskRoleExecutor._prompt | 流程，应入文件 |
| 动作→引擎命令映射 | scheduler.py:run_turn if/elif | 流程，应入文件 |
| 引擎命令（submit_requirement 等约 30 个） | backend/collaboration/engine.py | 数据能力，留代码 |
| 聊天入口硬编码 skill_id | backend/collaboration/skill_turn.py | 流程，应入文件 |
| 契作物化规则 | skill_planning.py:materialize_contract | 流程，应入文件 |

已存在且可复用的通用机制：

- skill_engine/definition.py：声明式定义解析（states/transitions/guard DSL/
  roles/stages/handoffs），fail-closed 校验；
- workflow.json 工作包状态机已声明式（states+guards DSL）；
- reducer + 守卫注册表求值器：机制与内容已分离，转移表本体可搬到文件；
- engine.py 基础设施：幂等、乐观锁、outbox、锁、审计、会话管理；
- turn_handler 注册机制。

关键事实：run 层 Transition 结构（from/event/to/guards/suspend_for_user）与
workflow.json 的 allowed_transitions 几乎同构。迁移的本质是搬家，不是重写。

## 3. skill 文件格式设计（schema_version: workflow.v2）

### 3.1 顶层状态机（新增声明，取代 transitions.py 顶层表）

workflow.json 增加 run 层 states 声明，沿用 allowed_transitions 结构，扩展字段：

```json
{
  "schema_version": "workflow.v2",
  "initial": "NEW",
  "states": {
    "REQUIREMENT_ANALYSIS": {
      "action": {"role": "expert", "prompt": "expert.requirement"},
      "allowed_transitions": [
        {"event": "REQUIREMENT_READY", "to": "PLAN_DRAFTING",
         "guards": ["required_requirement_fields_present"]},
        {"event": "USER_DECISION_REQUIRED", "to": "WAITING_USER"}
      ]
    },
    "PLAN_APPROVAL": {
      "wait_user": {
        "question": "计划已通过评审，是否批准并开始实施？",
        "options": ["继续", "修改"],
        "affirmative_event": "PLAN_APPROVED",
        "otherwise": {"event": "USER_OPINION", "inject_as": "user_message"}
      }
    },
    "STAGE_COMPLETED": {
      "pause_after": {
        "message": "阶段 {stage_id} 验收通过。",
        "next_event": "NEXT_STAGE_ACTIVATED"
      }
    },
    "STAGE_EXECUTION": {"machine": "work_package"}
  }
}
```

字段语义：

- action：进入该状态后由哪个角色执行什么（prompt 指向 SKILL.md 具名小节
  `## prompt:expert.requirement`，提示词随 skill 文件可编辑）；
- wait_user：停靠点。状态进入后向用户提问并暂停；恢复时按声明的语义匹配
  （选项匹配沿用 match_user_decision，肯定/否定沿用保守判定）；
- pause_after：软停靠。到达该状态后推送消息并暂停，用户任意回复即注入
  上下文并继续（阶段收尾门）；
- machine：状态内嵌子状态机，声明指向同文件中的命名状态机（work_package
  即现有 workflow.json 的 WP 状态机，整体平移复用）；
- 守卫按名字引用，实现留在引擎守卫库（guards.py 机制不变）。

### 3.2 事件声明（取代 scheduler.run_turn 的 if/elif）

```json
"events": {
  "submit_requirement": {"command": "submit_requirement", "emits": "REQUIREMENT_READY"},
  "submit_plan": {"command": "submit_plan", "emits": "PLAN_SUBMITTED"},
  "submit_review": {"command": "submit_review", "emits": "__REVIEW_VERDICT__"},
  "approve_plan": {"command": "approve_plan", "emits": "PLAN_APPROVED"},
  "request_user_decision": {"command": "request_user_decision", "emits": "USER_DECISION_REQUIRED"},
  "submit_result": {"command": "submit_work_result", "emits": "WP_RESULT_SUBMITTED"}
}
```

角色动作 → 引擎命令 → 事件，全部来自文件。未知动作 fail-closed。

### 3.3 驱动策略声明（取代 12 步预算与硬编码停靠）

```json
"driving": {
  "max_actions_per_turn": 0,
  "stop_at": ["PLAN_APPROVAL", "STAGE_COMPLETED", "PROJECT_ACCEPTANCE", "WAITING_USER"]
}
```

max_actions_per_turn=0 表示不设预算；stop_at 为停靠状态清单（与 wait_user /
pause_after 双重保险）。

### 3.4 角色提示词

SKILL.md 正文增加具名小节（`## prompt:expert.requirement` 等），由引擎按
action.prompt 引用装配。提示词属于流程知识，随文件可改。

## 4. 代码侧改造

### 4.1 通用解释器（新，取代 drive_turn 流程分支）

```
loop:
  state = engine.get_run().status
  if state in definition.stop_at / has wait_user / pause_after: 停靠并返回
  action = definition.states[state].action（无则报错 fail-closed）
  result = 角色执行器执行（prompt 由 definition 提供）
  event = definition.events[result.action]
  engine 执行 command → reducer 按文件转移表变更状态
```

解释器不认识任何具体状态名/动作名——它只读文件。协作流程专属的
Python 分支全部消失。

### 4.2 枚举与转移表处理

- TopLevelState 枚举：状态名改为文件驱动（run.status 存字符串；枚举保留
  终态判定等通用语义或改为文件内 final 声明）；
- transitions.py 三张表：顶层表删除（入文件）；阶段/工作包表随子状态机
  声明入文件；reducer 通用化（读文件表）；
- guards.py / engine.py / persistence / context_assembler：保留为能力库，
  接口不变。

### 4.3 聊天入口

skill_turn.py 去掉 skill_id 硬编码：凡声明 turn_handler: collaboration 且
workflow 为 workflow.v2 的技能，一律走通用解释器。

## 5. 迁移步骤（每步可独立验证、可回退）

1. 扩展 definition.py 支持 workflow.v2（run 状态机/action/events/driving/
   wait_user/pause_after/machine 解析与 fail-closed 校验）+ 单测；
2. 通用解释器落地，Fake executor 单测覆盖按文件推进/停靠/恢复；
3. 协作流程全部声明迁入 skills/collaboration-workflow/workflow.json + SKILL.md
   （含计划批准停靠、阶段收尾停靠、无阶段直通终验收、去预算）；
4. 删除代码侧流程硬编码（transitions 顶层表、drive_turn 分支、角色提示词、
   动作映射、skill_id 硬编码）；
5. 回归：协作测试 + 技能引擎测试全部通过；迁移既有桥接测试为
   改文件改行为验证。

## 6. 使用体验变化（用户视角）

- 一条消息自动推进到底，只在声明的停靠点停：计划批准前、每个阶段收尾后、
  项目验收前、需要你回答问题时；
- 停靠/继续/选项语义由 skill 文件声明，改措辞、改停靠点不再需要改代码；
- 界面展示、子会话隔离、审计、恢复等一切可靠性机制不变。

## 7. 明确不做

- 不改 engine 命令语义与数据模型（submit_requirement 等保持原样）；
- 不改前端展示链路；
- 不把守卫/命令实现搬进文件（它们是能力，不是流程）。

## 8. 实现记录（已落地）

### 8.1 单文件格式（最终形态）

`workflow:` 键置于 SKILL.md front matter；workflow.json 移除（与 front matter
workflow 共存即 fail-closed）。workflow.v2 块声明：

- `machines`：三台状态机——run（流程，根机）、stage、work_package（镜像机）；
  边为 `{event, to, guards: [名], guard: {DSL}}`。guards 按名引用引擎守卫库
  （引擎 WP reducer 消费）；guard DSL 供实例镜像 check_transition 求值（与
  引擎命名守卫同语义双写，镜像边仅兜非法跳转）；
- `instance_machine: work_package`：实例状态机取该机映射为 v1 states
  （含 guard DSL 与 stage 字段），实例 initial 取该机 initial（READY）；
- `events`：角色动作 → 命令名（+ label 进度卡文案）；
- `driving`：max_actions_per_turn（0=不设预算）、stop_at（必须是可停靠状态：
  final/wait_user/pause_after，解析器校验）；
- 状态字段：role+prompt（prompt 指向正文 `## prompt:<name>` 小节）、command、
  machine（+ on_no_instance/on_all_verified）、wait_user（resume=decision/affirm，
  otherwise=inject/stay，affirmative_command、otherwise_command）、pause_after、
  transient、final。

### 8.2 角色解析链（最终形态）

用户显式指定（消息 @角色名/@角色标签）> 状态 role > 所属阶段 role >
会话当前激活角色（run.conversation_owner_role）> 包默认角色。

### 8.3 转移表来源

transitions.py 仅保留机制边（暂停/恢复/取消/阻塞/恢复点/失败/用户决策挂起，
由枚举机械生成）；三张流程表由 skill 文件安装：模块首次使用时自动从仓库
skills/collaboration-workflow/SKILL.md 安装，安装时校验状态名∈枚举、守卫已
注册、__RESUME__ 目标放行；文件错误直接抛错（fail-closed）。
reducer 对 to=WAITING_USER 的边自动挂起（记录 suspended_from_state）。

### 8.4 实例生命周期（关键决策）

- 镜像机终态（工作包 VERIFIED 等）照常置实例 done；下一工作包由
  ensure_executable 重启新实例（initial READY）；
- 跨轮停靠续跑：run_skill_chat_turn 发现无活跃实例时，若最近实例 done 且
  槽位绑定 run 且 run 未到终态（PROJECT_COMPLETED/CANCELLED/FAILED），
  复活新实例继续流程（skill_turn._revive_done_instance）；
- 控制权只在项目完成（accept_project 命令显式 release）/取消/失败后交还主链。

### 8.5 流程从代码移除清单（本次实际删除）

- skill_planning.drive_turn 全状态分支、12 步预算、阶段验收步、动作标签表；
- scheduler.run_until_settled 驱动循环、run_turn 内 if/elif 动作分派、
  四角色写死提示词（改由文件 prompt 小节经 bundle.goal_override 注入）；
- transitions.py 三张写死流程表；skill_turn 的 skill_id 硬编码；
- execution_scheduler.run_stage_acceptance 内写死的 advance_stage
  （验收后推进由文件 STAGE_COMPLETED.advance_stage 声明，阶段收尾停靠生效）；
- 新增引擎能力命令 revise_plan（PLAN_APPROVAL→PLAN_REVISION，事件
  PLAN_REVISION_REQUESTED，边在文件声明）。
