# 协作流程型技能 SKILL.md 编写规范

> 适用对象：声明阶段表、多角色分工、分段验收、停靠推进的协作流程型技能
> （如「协作分工」）。本文档给出编写规范与模板，agent 创建/修改此类技能时
> 依据本文档生成 SKILL.md，加载时按第 8 节校验。

## 1. 定位与总原则

- 编排者是 SKILL.md 文件本身：有哪些阶段、每阶段干什么、哪个角色执行、
  验收标准与验收角色、是否停靠等待，全部由文件声明与正文文本定义。
  agent 是执行者：读取文件、维护当前阶段状态、按文件调度，自身不新增编排逻辑。
- 与普通技能（如 data-migration，纯正文手册）的区别：协作流程型技能
  声明 `flow` 阶段表、多角色执行、按阶段验收、阶段间停靠。
- 全程 solo：整个工作流是主链内的一段进行中状态，无模式切换。
- 正文是语义权威（给执行角色看的自然语言手册），front matter 是结构化声明
  （供引擎调度与面板展示），两者必须一致。

## 2. 文件结构

```text
SKILL.md
├── front matter：--- YAML ---
│   ├── 包元数据：schema_version / name / description / version
│   ├── 触发与角色：triggers / default_role / default_context / roles / turn_handler
│   ├── 阶段表：flow（列表，按序执行）
│   └── 任务验收：final_accept
└── 正文：Markdown 自然语言手册（目标/触发方式/角色说明/各阶段细则/
    停靠与推进/角色与验收规则/信息源优先级/关键约定）
```

## 3. front matter 字段规格

### 3.1 包元数据

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `schema_version` | string | 是 | 固定 `skill-package.v1` |
| `name` | string | 是 | 技能显示名 |
| `description` | string | 是 | 一句话描述（触发识别与面板展示用） |
| `version` | string | 否 | 默认 `1.0` |

### 3.2 触发与角色

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `triggers` | string[] | 是 | 触发关键词，如 `["开始写小说"]` → 用户输入 `/开始写小说` 触发 |
| `default_role` | string | 否 | 缺省 `main`；必须在 `roles` 中声明 |
| `default_context` | string | 否 | `shared_main`（阶段共享主上下文，缺省）/ `isolated` |
| `turn_handler` | string | 是 | 协作流程型固定 `collaboration` |
| `roles` | map | 建议 | 角色声明，形如 `main: {label: 大哥}`；无需子任务隔离时可不声明能力 |

`roles` 至少声明 `expert`（专家）：验收缺省兜底依赖它（见第 4 节）。

### 3.3 阶段表 flow

`flow` 为列表，按声明顺序执行。每项字段：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 阶段唯一标识，不可与其它项重复 |
| `title` | string | 是 | 阶段标题 |
| `type` | string | 否 | `plan` / `task`，缺省 `task`。`plan`=需求分析与计划制定，**可产出实际文档**（需求报告、设计文档落盘）；`task`=落实任务。`type` 只声明阶段性质，**不隐含工具只读限制** |
| `role` | string | 否 | 本阶段执行角色，缺省 `default_role` |
| `accept_role` | string | 否 | 本阶段验收角色（可选声明）；未声明时缺省用「专家」（专家验收） |
| `content` | string | 建议 | 本阶段任务内容（简明描述）；细则写正文对应小节 |
| `exit` | string | 建议 | 本阶段验收标准（可验证，与正文「验收标准」一致） |

### 3.4 任务验收 final_accept

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `role` | string | 否 | 全部阶段完成后的验收角色（文件配置的验收执行角色）；未声明时缺省用「专家」 |
| `exit` | string | 是 | 任务验收标准（可验证） |

## 4. 角色与验收解析规则

执行、验收各环节的角色选择优先级：

| 环节 | 优先级 | 缺省兜底 |
|---|---|---|
| 执行角色 | 用户指定（@某角色）> `flow[].role` > 会话当前激活角色 | `default_role` |
| 阶段验收角色 | 使用 `flow[].accept_role`（文件里写的角色，独立配置） | 「专家」 |
| 任务验收角色 | 使用 `final_accept.role`（文件配置的验收执行角色） | 缺省用「专家」 |

「专家」指 `roles` 中名为 `expert` 的角色。技能无需验收环节时（极少见），
作者可省略 `accept_role`/`final_accept.role`，由兜底规则处理。
提示词与报告中的角色显示名优先取设置里配置的角色名（`config.roles.<key>.name`），
未配置时回退默认中文名；@提及解析同样认配置的自定义名。

## 5. 停靠规则（由文件文本定义）

- 停靠点（默认，作者可按需增删）：计划开始执行前停靠一次（汇报流程如何执行、
  需要用户提供什么，等待确认）；每个阶段验收通过后停靠一次。
- 是否停靠、停靠点设置完全由正文「停靠与推进」定义，引擎不硬编码，也不预设或覆盖。
- 停靠期间语义（正文固定语句）：
  - 用户回复「继续」→ 进入下一阶段；
  - 用户回复其他内容 → 视为对当前阶段的意见/补充输入，按意见执行处理
    （可直接处理，或调度本阶段执行角色/验收角色处理），处理完回到停靠状态，
    **停留在当前阶段，不重新执行整个阶段**。
- 全部阶段完成且任务验收通过 → 输出总成果，流程结束，控制权回到主链（Solo）。

## 6. 阶段类型与工具权限

- `type: plan`：需求分析与计划制定，**允许产出实际文档**（写文件落盘报告/设计文档）。
- `type: task`：落实任务，按计划实施并自测。
- 注意区分：**技能里的计划阶段**与**权限模式的计划阶段（只读）**是两个概念。
  技能计划阶段能否写文件由技能正文约束，与只读权限模式无关。

## 7. 正文结构（模板骨架）

正文是执行角色唯一的行为手册，应写成 data-migration 式的自然语言细则
（信息源优先级、固定规则、禁止事项、产出格式），而非空泛口号。

```markdown
# <技能名>

> 一句话定位：这个技能做什么、产出什么。

## 目标
<要达成的业务目标，2-3 句。>

## 触发方式
用户输入 `/触发词`（每个包固定一个触发词，整条消息恰为该命令）启动本流程。启动后按「停靠与推进」执行。

## 角色
- main（大哥）：<职责：主持流程、汇总、与用户沟通>
- expert（专家）：<职责：专业分析、方案、验收把关>
- worker（临时工）：<职责：实施落地、机械执行>
- inspector（评审员）：<职责：独立核查、结论评审>
（角色与 front matter roles 一一对应；自定义角色在此说明职责）

## 阶段一：<标题>（类型：plan/task；执行角色：<role>；验收角色：<accept_role>）
### 任务内容
<自然语言细则：做什么、怎么判断、参考什么、禁止什么。>
### 验收标准
<可验证标准，与 flow[].exit 一致。>
### 产出
<本阶段交付物：文档/代码/清单等。>

## 阶段二：<标题>（...）
...

## 停靠与推进
<第 5 节的固定语句，作者可按需增删停靠点。>

## 角色与验收规则
<第 4 节的规则陈述。>

## 信息源优先级（按需）
1. <最高优先级来源>
2. ...

## 关键约定
1. 先分析再动手，不编造信息。
2. 信息不足时向用户澄清，不猜测。
3. ...
```

## 8. 校验要点（加载时校验，fail-closed）

1. front matter YAML 可解析；`flow` 存在且为非空列表。
2. 每个 flow 项：`id` 非空且唯一；`title` 非空；`type` 为 `plan`/`task`。
3. `role`/`accept_role` 若声明必须在 `roles` 中；`default_role` 必须在 `roles` 中。
4. `accept_role` 未声明的阶段，要求 `roles` 中已声明 `expert`（缺省兜底依赖）。
5. `final_accept` 存在且 `exit` 非空。
6. `triggers` 非空；`turn_handler` 为 `collaboration`。
7. 正文存在「停靠与推进」「角色与验收规则」小节（存在性校验；内容由作者保证）。

任何一项不满足：加载失败，如实告知技能不可用并给出错误项。

## 9. 示例：协作分工（改造版）

```yaml
---
schema_version: skill-package.v1
name: 协作分工
description: 多角色按阶段分工完成一次开发任务：需求分析、方案计划、实施、独立评审
triggers: ["协作分工"]
default_role: main
default_context: shared_main
turn_handler: collaboration
roles:
  main: {label: 大哥}
  expert: {label: 专家}
  worker: {label: 临时工}
  inspector: {label: 评审员}
flow:
  - id: requirement
    title: 需求分析
    type: plan
    role: expert
    accept_role: expert
    content: 与用户澄清需求并固化为需求规格
    exit: 输出需求规格（目标/范围内/范围外/约束/验收场景），无未决开放问题
  - id: plan
    title: 方案计划
    type: plan
    role: expert
    accept_role: expert
    content: 依据需求规格制定可执行计划，产出计划文档
    exit: 输出计划文档（任务列表、文件范围、完成标准、风险、需拍板决策点）
  - id: implement
    title: 实施
    type: task
    role: worker
    accept_role: expert
    content: 按计划实施并自测，给出验证证据
    exit: 输出实施结果（改动清单、验证证据、未完成项）
  - id: review
    title: 独立评审
    type: task
    role: inspector
    accept_role: expert
    content: 只读核查实施结果，给出结论
    exit: 输出评审结论（pass/revision_required 及证据）
final_accept:
  role: expert
  exit: 全部阶段产出齐备且通过评审，无遗留阻断问题
---
```

正文按第 7 节骨架填写（「停靠与推进」使用第 5 节固定语句）。
