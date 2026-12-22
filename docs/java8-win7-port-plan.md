# CollabLite — Java 8 + Win7 便携版协作助手开发计划

> 用途：以 DeepCollab 为蓝本，重做一个可在 Windows 7 SP1 上解压即用的多角色 AI 协作桌面应用。
> 本文档是后续分期开发的唯一依据，实施中如有偏离需先改本文档。

## 1. 目标与边界

### 1.1 交付形态

解压 zip → 双击启动 → 桌面窗口打开 → 与 DeepSeek 对话完成多角色协作任务。目标机不需要预装 Java、Python、Node。

### 1.2 目标环境（已确认）

| 项 | 值 |
|---|---|
| 操作系统 | Windows 7 旗舰版 SP1 x64（技术员 Ghost 纯净版 201703） |
| CPU / 内存 | i5-7400 3.00GHz / 8GB |
| 位数支持 | 仅 64 位（不做 32 位） |

### 1.3 明确不做

- 对账（reconcile）、指标（metrics/cost 报表）、图片 / 视频 / 语音生成：一律不实现
- 任何未实现的入口一律从界面隐藏，不留点了没反应的按钮
- 权限：只有 yolo 一种模式（不实现 confirm 审批流，但保留权限字段以便日后扩展）
- 模型：只有 DeepSeek 一家（apiKey / baseUrl / model 可配，不接其他 provider）

### 1.4 技术硬约束

- Electron 22 是最后一个支持 Win7/8 的版本（23 起官方不再支持），Chromium 权威 108
- 前端构建目标必须降到 chrome108：`vite build --target chrome108`，禁 ES2022+ 语法与顶层 await
- Java 8（JRE 8u4xx x64）内置打包，采用 Temurin 8
- 后端不得使用 Java 9+ API（模块、var、List.of、HttpClient、CompletableFuture 的 later 方法等）

## 2. 技术选型

| 层 | 选型 | 版本 | 理由 |
|---|---|---|---|
| JDK / JRE | Eclipse Temurin | 8u512-b09 x64，zip 包 `OpenJDK8U-jre_x64_windows_hotspot_8u512b09.zip`（38MB） | Win7 兼容；Adoptium 官方 8u 最新（2026-11-05 发布），已核实 |
| 内嵌 HTTP + WS | Jetty | 9.4.58.v20250814 | Java 8 基线 + 内嵌 WebSocket + Win7 可用；9.4 线最后一个补丁版 |
| JSON | Jackson | 2.13.5 | Java 8 兼容、API 稳定 |
| SQLite | sqlite-jdbc | 3.36.0.3 | Maven Central 已核实存在；内置 Windows x64 native，更新版本 native 有 Win10 依赖风险 |
| 调 DeepSeek（SSE） | OkHttp | 3.14.9 | 体积小、无 Kotlin 依赖、支持流式读取 |
| 构建 | Maven | 3.9.2（本机已有） | shade 插件打 fat jar |
| 前端 | React 18 + Vite 5 | 沿用 collab | 直接复用 collab 的界面与交互，构建目标降到 chrome108 |
| 桌面壳 | Electron | 22.3.27（npm 已核实存在） | Win7 最后可用版本，Chromium 108 |
| 包管理（前端） | npm | 本机已有 | 离线安装需先在有网机器跑一遍 |
| 后端测试 | JUnit Jupiter + surefire | 5.10.2 / 3.2.5 | JUnit 5 线上限基线为 Java 8（JUnit 6 要求 Java 17，已核实不可用）；surefire 3.2.5 官方要求 JDK 1.8 / Maven 3.6.3 |
| 前端测试 | vitest + jsdom | 2.1.9 / 24.1.3 | 与 collab 完全一致，测试文件随前端原样迁入 |
| 打包编排 | bat + Node 脚本 | 本机已有 | 照抄 collab 六步结构；不引入 Python 依赖（打包机必装 Node） |

## 3. 目录结构

新项目独立目录 `E:\personel\superguy\CollabLite`（已确认），与 DeepCollab 互不影响。

```
CollabLite/
  pom.xml
  src/main/java/com/collab/            Java 后端源码
    Main.java                          启动入口（找空闲端口 → 起 Jetty → 通知壳）
    http/                              REST 路由 + WS 端点
    llm/                               DeepSeek 客户端（SSE 流式）
    fsm/                               编排状态机（PipelineState / turn 循环）
    role/                              五角色 + 提示词拼装
    skill/                             技能包解析、注册表、状态机、协作流程驱动
    tools/                             工具实现与注册表
    memory/                            会话、消息、压缩、记忆
    prompt/                            提示词片段加载与组装
  src/main/resources/
    skills/collaboration-workflow/      内置技能：协作分工
    skills/experience-summary/          内置技能：经验总结
    prompts/core/                       system-core / security-core / language-core
    prompts/expertise/super-assistant.md 内置唯一场景：超级助手
    prompts/personas/host.md            主持人风格
  web/                                  前端（从 collab src 迁入并裁剪）
  shell/                                Electron 22 壳（main.cjs + preload）
  src/test/java/com/collab/             后端测试（golden/ 金标集 + live/ 真实 API）
  docs/                                 本计划与设计文档
  scripts/
    package.bat                         打包入口：金标测试 → 前端测试 → 打 zip（照抄 collab）
    package_portable.mjs                便携打包六步（Node 实现，结构照抄 package_portable.py）
    run_golden.bat                      金标集 + 受影响用例
    run_ci.bat                          一键 CI 六步
    check_event_types.mjs               门禁：Java 事件常量 vs web/src/types.ts
    check_key_leak.mjs                  门禁：data/logs 里 sk- 明文与 api_key 明文
  release/                              打包产物（zip）
```

## 4. 模块映射表（Python → Java）

按 collab 现有职责 1:1 对应，不做重新设计。

| collab 模块 | 行数量级 | Java 对应 | 迁入分期 |
|---|---|---|---|
| `backend/main.py`（71 REST + 1 WS） | 4470 | `http/Routes.java` + `http/WsChat.java`（只保留裁剪后端点） | M0-M3 |
| `backend/llm/client.py` | 约 1500 | `llm/DeepSeekClient.java`（SSE 解析、重试、退避） | M1 |
| `backend/orchestration/fsm.py` | 2134 | `fsm/Pipeline.java` + `fsm/TurnLoop.java` | M1-M3 |
| `backend/orchestration/role_runner.py` | 2974 | `role/RoleRunner.java`（含全部抗异常机制） | M1-M3 |
| `backend/orchestration/assertion.py` / `verification.py` | 约 800 | `fsm/AssertionGate.java`（系统优化验收链） | M5 |
| `backend/orchestration/context_usage.py` | 约 600 | `memory/ContextUsage.java` | M4 |
| `backend/memory/store.py` | 3746 | `memory/MessageStore.java` + `memory/FoldCompressor.java` | M1-M4 |
| `backend/memory/{facts,fact_extractor,experience,budget,files}.py` | 约 2000 | `memory/Facts.java` / `Experience.java` / `MemoryBudget.java` | M4 |
| `backend/core/injected_blocks.py` | 40 | `memory/InjectedBlocks.java`（原样搬正则） | M4 |
| `backend/core/prompt_registry.py` | 290 | `prompt/PromptRegistry.java` | M1 |
| `backend/skill_engine/definition.py` | 约 1000 | `skill/Definition.java`（含 fail-closed 校验） | M2 |
| `backend/skill_engine/{registry,engine,runtime,state_store}.py` | 约 1800 | `skill/SkillRegistry.java` / `SkillMachine.java` | M2 |
| `backend/collaboration/flow.py` | 约 900 | `skill/FlowDriver.java`（阶段表驱动 + 验收 + 停靠） | M2 |
| `backend/collaboration/turn_handler.py` / `skill_turn.py` | 约 400 | `skill/SkillTurnHandler.java` | M2 |
| `backend/tools/*.py` | 约 7000 | `tools/*Tool.java`（按 10 章清单分期） | M3 |
| `backend/orchestration/delegate.py` / `subtask_tool.py` | 约 4000 | `tools/SubtaskTool.java` + `subtask/SubtaskSession.java` | M5 |
| `src/*`（前端 27970 行） | — | `web/`（原样迁入，裁剪 P2 功能入口） | M0-M5 |

## 5. 数据模型（SQLite）

只建实际用到的表，字段名与 collab 保持一致以便将来导数据。

| 表 | 关键字段 |
|---|---|
| `conversations` | id, title, project_id, expertise(场景), active_role, last_compress_id, compress_consecutive, created_at, updated_at |
| `messages` | id, conversation_id, role, content, msg_type(normal/summary/reading), reasoning_content, source, speaker, created_at |
| `messages_fts` | FTS 虚表（content 索引），供 search_history 用 |
| `projects` | id, name, workspace, created_at |
| `project_facts` | id, project_id, kind(fact/pref), content, source, created_at |
| `memory_items` | id, conversation_id, kind, content, status(pending/confirmed/rejected), created_at |
| `skill_instances` | id, skill_id, conversation_id, state, revision, slots(JSON), created_at, updated_at |
| `subtasks` | id, conversation_id, task_id, state(JSON), created_at |
| `kv` | key, value（配置、local_token、索引状态） |

## 6. 协议（裁剪版）

### 6.1 REST（只保留实际用到的）

| 分组 | 端点 |
|---|---|
| 健康 | `GET /api/health`（免 token） |
| 配置 | `GET /api/config`、`PUT /api/config`、`POST /api/config/test`（测 DeepSeek 连通） |
| 项目 | `GET/POST/PUT/DELETE /api/projects`、`GET/PUT /api/project-memory` |
| 会话 | `GET/POST /api/conversations`、`PUT /api/conversations/{id}`、`DELETE /api/conversations/{id}`、`GET /api/conversations/{id}/messages`、`GET /api/conversations/{id}/messages/index`、`DELETE /api/conversations/{id}/context` |
| 角色 | `GET/PUT /api/role-overrides` |
| 技能 | `GET /api/skills`、`POST /api/skills/reload`、`POST /api/skills`（新建自定义）、`PUT /api/skills/{id}`、`DELETE /api/skills/{id}`、`GET /api/skills/flow-status` |
| 记忆 | `GET/POST/PUT/DELETE /api/memory-items`、`POST /api/memory-items/{id}/confirm`、`POST .../reject` |
| 上下文 | `GET /api/context-usage` |
| 协作 | `GET /api/collab/status`、`POST /api/collab/retry`、`POST /api/collab/cancel` |
| 系统优化 | `POST /api/optimize-session`（派生分析会话）、`POST /api/optimize/new`（新建空白优化会话）、`GET /api/optimize/reports`（列表） |
| 文件 | `POST /api/uploads/{conv_id}/{filename}`、`GET /api/uploads/{conv_id}/{filename}` |

鉴权沿用 collab：本地 `local_token` 文件，除 `/api/health` 外全部校验 `X-Local-Token`，不符返回 403。

### 6.2 WebSocket `/ws/chat`

上行：`chat`、`stop`、`resume`、`side_chat`、`side_chat_stop`、`manual_fold`、`experience_reshape`、`set_role`、`reset_role`、`steer`、`steer_interrupt`、`ping`
下行事件（保留 40 类，去掉 evolve / metrics / cost / image 相关）：`start`、`token`、`reasoning`、`reasoning_start`、`reasoning_end`、`role_switch`、`collaborators_changed`、`done`、`error`、`plan_emitted`、`plan_confirm_request`、`plan_confirmed`、`tool_event`、`test_list_emitted`、`test_result`、`review_verdict`、`anchor_request_review_start`、`subtask_*` 全族、`skill_state_emitted`、`compress_done`、`degenerate_retry`、`pipeline_recovered`、`auto_resume`、`scene_updated`、`conversation_title`、`steer_consumed`、`side_chat_*`、`manual_fold_result`、`experience_reshape_result`、`busy`、`clarify_question`、`permission_prompt`（yolo 下不触发，保留字段）

每帧带 `_seq` 与 `_epoch`，供断线后 `GET /api/ws/replay` 补拉。

## 7. 内置资产

### 7.1 内置技能一：协作分工（`skills/collaboration-workflow`）

原样搬 collab 的 SKILL.md（version 4.2），五个阶段：

| 阶段 | 标题 | type | 执行角色 | 验收角色 |
|---|---|---|---|---|
| requirement | 需求收集与分析 | plan | expert | 不验收 |
| plan | 制定计划 | plan | expert | 不验收 |
| design_doc | 生成设计文档 | plan | expert | 不验收 |
| implement | 任务实施 | task | main | expert |
| summary | 总结 | task | main | expert |

`final_accept`：由 expert 验收。front matter 必带 `turn_handler: collaboration`、`triggers: ["/协作分工"]`，正文必须含「停靠与推进」「角色与验收规则」两个小节（校验时 fail-closed）。

### 7.2 内置技能二：经验总结（`skills/experience-summary`）

原样搬 collab 的 SKILL.md（version 1.1）+ `workflow.json`（work → review → done）。依赖工具：`experience_draft`（save/list/load/promote/discard）、`search_history`、`file_read`、`apply_patch`、`skill_transition`。

### 7.3 内置场景：超级助手（唯一）

collab 的场景在 `backend/prompts/expertise/*.md`（现有 7 个）。本应用只内置一个 `super-assistant.md`，把编程、写作、办公、调研的通用能力合并成一份场景提示词；用户可在设置里新增自己的场景（走同一套 markdown + front matter 机制）。

### 7.4 system prompt 拼装顺序（照抄）

`system-core → security-core → language-core → expertise(场景) → persona(角色人格)`

来源 `backend/core/prompt_registry.py:192-237`，缓存键必须保留 tag 顺序（不能排序）。

角色显示名唯一权威源：`config.roles[key].name`，缺省 `main=大哥 / expert=专家 / worker=牛马 / subtask=临时工 / inspector=评审员`；提示词里的 `{role:main}`、`{role_roster}` 占位符在拼装时替换。

### 7.5 系统优化会话（用户点名要做，注意它不是技能包）

collab 的 `skills/` 目录只有协作分工与经验总结两个包（已核实），**「系统优化」是会话标记 `conversations.skill = "optimization"`，不是技能包**。构成如下：

| 能力 | collab 实现 |
|---|---|
| 从既有会话派生分析会话 | `POST /api/optimize-session`（`backend/main.py:1688-1733`）：校验会话存在且有对话内容 → 主模型读消息生成对话分析报告（`backend/evolution/analyze.py` 的 `analyze_conversation`，带预算熔断）→ 新建标题「系统优化：<原会话标题>」的会话，绑 `expertise=programming` + `skill=optimization`，报告作为首条 assistant 消息 |
| 新建空白优化会话 | `POST /api/optimize/new`（`main.py:1736-1761`）：侧栏「系统优化」菜单「+」，同样绑 programming + optimization，标题「系统优化」 |
| 优化会话列表 | `GET /api/optimize/reports`（`main.py:1764-1791`）：筛 `skill=optimization`，按 `updated_at` 倒序 |
| 工作区固定 | `skill=optimization` 会话的工作区固定为系统自身代码目录（`main.py:1353-1368`，`repo_root()`），不跟随业务项目工作区，避免改自身源码时反复授权；`project_info` 仍返回所属项目 |
| 源码索引注入 | 只对 `skill=optimization` 会话注入系统源码索引位置（`backend/orchestration/fsm.py:530-551`；索引文件 `data_dir/project_index.md`，启动时按 git 状态重建） |

Java 版落地要点：

- 会话表 `skill` 列（见 5 章）取 `optimization`
- 分析报告走 M1 的 DeepSeek 客户端非流式一次性调用 + 预算熔断（对应 `analyze_conversation`）
- `fsm/Pipeline.java` 解析 ctx.workspace 时先判 `skill=optimization`，命中则替换为仓库根
- 前端侧栏「系统优化」一级菜单保留（含「+」与历史下拉），不隐藏

## 8. 抗异常机制（用户点名的重点，逐条照搬）

全在 `backend/orchestration/role_runner.py`，Java 侧建 `role/LeakGuard.java`，正则原样翻译。

### 8.1 工具调用漏成正文（最高优先级）

**判定** `isUnexecutedToolcallXml(text)`：先归一化再匹配，任一命中即算泄漏。

归一化 `normalizeLeakMarkup`：`U+FF5C(｜)` 删除、`U+FF1C(＜)→<`、`U+FF1E(＞)→>`；剥离紧贴 `<` 的 DSML 装饰前缀 `<[~\-_|\s]{0,8}dsml[~\-_|\s]{0,16}(?=\w)`（替换为 `<`，带 `/` 则替换为 `</`）；`</?calls>` 还原成 `<tool_calls>` / `</tool_calls>`。

命中正则（全部忽略大小写，作用于归一化后文本）：

| 规则 | 正则 |
|---|---|
| 包裹标签 | `<[to][^>\n]{0,12}alls?>` |
| DSML 变体 | `<[~\-_]{0,8}dsml[~\-_]{0,8}\s{0,16}(tool_calls\|invoke)\b` |
| 裸 invoke/parameter | `<invoke\s+name="\w+"\s*>\|<parameter\s+name="\w+"\s+string="(?:true\|false)"` |
| 模糊前缀（竖线污染后字母缺失） | `<（invoke\|nvoke\|voke\|oke）\s+name="\w+"\|<（parameter\|arameter\|rameter\|ameter\|meter）\s+name="\w+"\s+string="(?:true\|false)"` |
| Qwen 方言 | `<{1,2}(?:function\|parameter)\s*=\s*"?[\w.-]+"?\s*>` |

**流式 hold** `leakPrefixStart(text)`：本帧末尾 64 字内找 `<`/`＜`，取其后 96 字归一化，若以任一泄漏前缀开头（或前缀以其开头），该位置之前的正文才推给前端，尾部悬停到下一帧 —— 防止残缺标签先流到界面。

**修复链**（顺序不可变）：

1. `parseXmlToolcalls` 提取结构化调用：`<invoke name="X">` + `<parameter name="Y" string="true|false">V</parameter>`，参数值先 `json.loads`（失败保留原文）。闭合标记 `complete=true`，未闭合（输出被截断）标记 `complete=false`
2. 全部 `complete=true` → 直接当 tool_calls 执行，正文置空（防 XML 落库）
3. 有 `complete=false` → **不执行**（命令可能半截），追加 system 提示回显模型重发，带 tools 补一轮
4. 连续泄漏计数 `xml_leak_rounds` 达上限 → 换硬提示（禁止再输出标签，必须用结构化 tool_calls）
5. 补轮仍泄漏/仍不完整 → 抛 `ToolProtocolError`，**绝不当正文交付**
6. 收尾轮（空转守卫/轮数上限/tokens 熔断触发）：关思考（`reasoning_effort=none`）带工具重试一次，成功则放行执行；失败则净化
7. 净化 `sanitizeUnexecutedToolcall`：从第一个泄漏标签起点截断，保留其前正文；正文为空用兜底文案；再追加固定提示「本轮回复检测到模型尝试调用工具但输出异常，工具未执行。如需继续，请回复重试或补充说明。」
8. 无工具轮仍泄漏 → 直接 `ToolProtocolError("无工具轮仍返回 DSML/XML 工具调用")`

### 8.2 纯思考泄漏（只出 reasoning 没正文）

判据：`reasoning` 非空且正文为空。重试上限 6 次，第 1 次立即、其后 2s 起 8s 封顶 ±20% 抖动；每次注入「检测到本轮仅输出思考而未产出正文，请直接输出最终答案正文」。6 次仍失败 → 明确告知用户「模型本轮仅进行了思考，未产出正文或行动；已自动重试 6 次仍未恢复。请重发消息或补充说明后重试。」（不静默以空文本收尾）

### 8.3 内容退化（同一片段反复吐）

双条件缺一不可：窗口末 3000 字，`zlib 压缩比 ≤ 0.08` 且 `64 字滑窗去重率 ≤ 0.20`；长度不足 2000 字不判。命中即作废该次输出并重试（上限 2 次，第二次关思考），仍退化则追加说明。单看压缩比会误杀长 JSON/表格，故必须叠加去重率。

### 8.4 空转与重复调用

同一工具 + 同一参数连续调用达 `max_repeat_tool_calls`（默认 3）→ 拦截不执行，注入提示要求换策略（例外：带 `resume` 的续跑调用上限对齐 `subtask_resume_max`=5）。连续工具失败计数、工具轮数上限（`max_tool_iters`，默认 2500）同样照搬。

### 8.5 流中断

半截 tool_calls 一律丢弃（参数可能不完整），正文末尾追加「流输出中断，请稍后重试」。

### 8.6 协议完整性

每轮校验 assistant.tool_calls 与 tool 结果一一对应：缺 id、id 重复、悬空结果、结果重复、缺结果都视为协议错误。

## 9. 上下文裁剪与记忆注入（照抄）

### 9.1 折叠压缩三条铁律

1. 用户原话（`role=user` 且 `msg_type=normal`）**永不压缩**
2. 已有摘要（`msg_type=summary`）**不再二次折叠**
3. 最近的 N 轮 assistant/tool 原文保留；其余进折叠区

其余进折叠区的消息由摘要模型压缩成一条 `msg_type=summary` 的 system 消息，旧摘要按新摘要合并后删除；`conversations.last_compress_id` 记录进度。压缩触发参数：`context_compress.turns`（每次折叠轮数）、`ratio`（目标占用比）、`max_tokens`（预算）；压缩后仍超 `max_tokens*ratio` 则 `turns -= 1` 再折一轮。token 估算沿用「按字符数折算」，不引入分词库（Win7 上离线可用性优先）。

折叠同时产出一份折叠索引（tags + sections，含每条 section 的关键词与消息 id），供模型需要时回查原文；索引解析失败则回退启发式生成。

### 9.2 记忆注入

- 项目事实 / 用户偏好以文字块注入 system prompt，每条带 `kind` 与来源
- 每轮对话注入时间上下文 `<sys_msg>` 块（当前时间、时区）
- 工具结果超长按上限截断后注入，占位说明写明原长度

### 9.3 注入块剥离（必须做，否则注入内容会被当正文回显）

`backend/core/injected_blocks.py` 原样搬：

```
<sys_msg>...</sys_msg>                        整块删除（含未闭合到文末）
【协作角色「X」发言...】                       整行删除（1~40 字角色名）
【历史消息：用户当时对「X」说...】             整行删除（1~40 字角色名）
```

代码围栏 ``` 与行内 `code` 内的内容不剥离（先按围栏切分，偶数段才处理）。

## 10. 工具清单

| 分期 | 工具 |
|---|---|
| M1 | `current_time`、`file_read`、`file_list`、`file_tree`、`glob`、`grep`、`search_history` |
| M2 | `skill_list`、`skill_start`、`skill_transition`、`skill_confirm`、`skill_abort`、`skill_status`、`skill_consult`、`skill_get`、`skill_create`、`skill_update`、`skill_delete`、`experience_draft` |
| M3 | `apply_patch`、`command`、`plan`、`step_done`、`declare_deliverables`、`cleanup_temp`、`read_large_file`、`explore`、`debug_test`、`run_mechanical_tests` |
| M5 | `subtask`（临时工委派）、`vision`（可选，缺凭据时剔除） |
| 不做 | `image_generate`、`video_generate`、`knowledge_search`、`web_search`、`code_nav`、进化类工具 |

权限只有 yolo：命令执行不做二次确认，但保留危险命令黑名单（批量杀进程、生产目录改写）的硬拦截，与 collab 安全底线一致。

## 11. 分期里程碑

### M0 骨架跑通（约 3~5 天）

- Maven 工程（`--release 8`）、Jetty 启动、SQLite 建表、`/api/health`、local_token 生成
- 测试与打包骨架同批建好（见 15 章）：JUnit 5 + surefire、`@Tag("golden")` 三个金标用例（health/startup/session_crud）、`run_ci.bat` 六步、`package.bat` 三步
- Electron 22 壳：等后端端口就绪 → 开窗口 → 加载本地页面；`startBackend()` 改为启内置 JRE 跑 fat jar
- 前端从 collab 迁入，跑通空白界面 + 主题，构建目标 `chrome108`
- 产出：`package.bat` 全绿 → `release/CollabLite-portable-win-x64.zip` → 解压双击出窗口，界面样式与 collab 一致

### M1 单角色对话闭环（约 5~7 天）

- 配置读写（apiKey / baseUrl / model / 角色显示名 / 偏好）
- DeepSeek SSE 流式：正文、reasoning、tool_calls 三段拆分；空响应/超时/429 重试与退避
- 会话与消息持久化、标题自动生成、历史加载、WS 断线补拉
- 抗异常 8.2（纯思考）、8.3（退化）、8.5（流中断）先落地

### M2 五角色 + 技能体系（约 7~10 天）

- 五角色切换、@角色解析、角色显示名自定义、chinese_think 开关
- 技能包解析（SKILL.md front matter + workflow.json），fail-closed 校验规则全套
- 技能状态机（guard 8 个操作符白名单）
- 协作分工流程驱动：阶段表、角色指派、专家验收、停靠与推进、最终验收
- 经验总结技能跑通（草稿 → 转正 → 索引重建）
- 场景自定义（内置超级助手 + 用户新增）

### M3 工具调用与编排（约 10~14 天）

- 工具注册表、schema 生成、并行调用、结果截断
- `apply_patch`（解析 + 快照 + 冲突拒绝）、`command`（超时/静默/停滞三重守卫 + 危险命令拦截）、`plan`/`step_done` 门禁、`declare_deliverables`、`cleanup_temp`
- 抗异常 8.1（工具调用泄漏全套）、8.4（空转/重复）、8.6（协议校验）
- 系统优化会话（见 7.5）：派生分析报告、空白优化会话、优化会话列表、工作区锁定自身源码、源码索引注入
- 系统优化验收链：`test_list` → `run_mechanical_tests` → `debug_test` → 静态检查复验 → `step_done`

### M4 上下文与记忆（约 5~7 天）

- 折叠压缩三条铁律 + 折叠索引 + 手动折叠
- 记忆注入、注入块剥离、事实提取（压缩后钩子）、记忆条目确认/拒绝
- 上下文占用查询接口与前端展示

### M5 委派、打磨与打包（约 7~10 天）

- 临时工委派（子会话、进度心跳、范围守卫、断点续跑）
- 侧聊、steer 打断、会话重开恢复
- Win7 实机全流程验证、zip 体积与启动速度优化（测试随每期同批补齐，末期不补测试债）

## 12. 验收标准

| 里程碑 | 验收方式 |
|---|---|
| M0 | Win7 实机解压 zip 双击启动，窗口 3 秒内出现，`/api/health` 返回 ok；`package.bat` 三步全绿产出 zip，`run_ci.bat` 六步全绿 |
| M1 | 连续 20 轮对话无正文丢失；断网重连后消息不重复不丢；10 万字长会话可加载 |
| M2 | `/协作分工` 五阶段走完并产出设计文档；专家验收不通过能停在当前阶段；`/exp` 能写经验条目并重建索引 |
| M3 | 构造 DSML/XML 泄漏样本 8 类全部能修复或明确报错，绝不把 XML 当正文；`apply_patch`/`command` 改动可回滚 |
| M4 | 长会话触发折叠后，用户原话完整保留、摘要不重复折叠；注入块不出现在消息列表 |
| M5 | Win7 上完整跑一遍协作分工任务（含委派），解压即用，无外部依赖提示 |

每期先在开发机（JDK 21 交叉编译 `--release 8`）跑通，再到 Win7 实机验证。Win7 上没有 JDK 与调试器，日志必须落文件。

## 13. 风险清单

| 风险 | 影响 | 对策 |
|---|---|---|
| Electron 22 安全面旧 | 中 | 只加载本地 http://127.0.0.1，关 nodeIntegration，开 contextIsolation，禁外部导航 |
| Win7 缺 VC++ 运行库 | 高 | 内置 vc_redist 或检测后提示；Electron 22 官方要求 VC++ 2015-2019 |
| Ghost 版 Win7 精简组件 | 中 | 实机早期验证（M0 就上机），不用 TLS1.2 之外的新 API |
| SQLite native 库兼容 | 中 | 锁定 3.36.0.3，M0 就在 Win7 上验证读写 |
| Java 8 缺新 API | 中 | 统一用 Guava 风格自写工具类，禁止 Stream.toList/List.of/HttpClient |
| 前端降到 chrome108 有语法不兼容 | 中 | 构建后检查产物；必要时引 core-js |
| DeepSeek 流式不稳定 | 中 | 复用 collab 的重试/退避/熔断策略 |
| 中文 GBK 路径乱码 | 中 | 全部 IO 显式 UTF-8，启动时 `chcp 65001`，日志编码固定 |
| 工期被全量等价拖长 | 高 | 严格按 11 章分期交付，每期可独立使用，不做半成品跨期叠加 |

## 14. 决策记录

### 14.1 已确认（2026-02，用户拍板）

| 事项 | 结论 |
|---|---|
| 目标系统 | Win7 旗舰版 SP1 x64（技术员 Ghost 纯净版 201703）/ i5-7400 / 8GB，仅 64 位，见用户提供的系统信息截图 |
| 桌面壳 | 采用 Electron 22（不用 Chromium 便携版，不用 JavaFX WebView） |
| 分期方式 | 按 11 章里程碑分期交付，每期可独立使用 |
| 内置技能 | 协作分工 + 经验总结，两个都要（见 7.1 / 7.2） |
| 权限模式 | 只有 yolo，不做 confirm 审批流（见 1.3） |
| 上下文裁剪 / 记忆注入 | 直接照抄 collab（见 9 章） |
| 工具调用漏成正文 | 必须解决，方案照抄 collab（见 8.1，这是最高优先级） |
| 系统优化会话 | 要做：侧栏入口 + 派生分析报告 + 工作区锁自身源码 + 源码索引注入（见 7.5；注意它是会话标记，不是技能包） |
| 验收链（`test_list` → `run_mechanical_tests` → `debug_test` → 静态检查 → `step_done`） | 要做（见 10 章 M3、11 章 M3） |
| 对账 / 指标 / 图片视频语音生成 | 不实现 |
| 未实现功能的界面入口 | 一律隐藏，不留点了没反应的按钮 |
| 前端迁移方式 | 先裁掉 P2 功能入口再迁入，不做全量原样搬 |
| 自定义场景编辑入口 | 跟 collab 一样在设置面板里写 markdown（符合「操作照抄 collab」） |
| JDK 8 下载 | 已授权自行下载（Temurin 8u512-b09 x64），用于打包内置 JRE |
| 测试与打包机制 | 照抄 collab：金标集不跑全量、双门禁脚本、`package.bat` 三步、便携打包六步（见 15 章） |
| 项目（workspace）概念 | 保留。会话挂在项目下、项目绑定工作目录，与 collab 一致；系统优化会话的工作区仍锁死系统自身源码 |
| 项目名与包名 | 目录 `E:\personel\superguy\CollabLite`，Maven `groupId=com.collab`、`artifactId=collablite`、`version=0.1.0`，Java 包根 `com.collab` |
| 五角色出厂默认名 | 天才程序猿（main）/ 砖家（expert）/ 牛马（worker）/ 临时工（subtask）/ 美食家（inspector），沿用用户现用显示名；设置面板可改，显示名与角色 key 解耦 |

### 14.2 仍待确认

无。M0 开工条件已全部满足。

## 15. 测试与打包机制（照抄 collab）

> 用户拍板：测试和打包机制也直接抄 collab。本章先记 collab 现状（带行号，改时对照），再给 Java 版逐项映射与唯一偏离说明。

### 15.1 collab 现状

**测试三层**

| 层 | 实现 | 位置 |
|---|---|---|
| 后端框架 | pytest；`pythonpath=.`、`testpaths=tests`、marker `evolve_core`（金标集）/ `evolve_generated`（AI 增量，用完即弃） | `pytest.ini` |
| 后端用例 | 133 个 `test_*.py` + 金标集 `tests/evolve_core/` 17 个 + `tests/live/`（真实 API e2e，CI 排除） | `tests/` |
| 前端框架 | vitest 2.1.9 + jsdom，include `src/**/*.test.{ts,tsx}` | `vitest.config.ts` |
| 前端用例 | `src/__tests__/` 约 90 个 + `src/store/*.test.ts` 10 个 | `src/` |

测试基建集中在 `tests/conftest.py`：`FakeWs`（记录 `send_json` 事件的假 WS）、`make_env`（临时 data_dir 的内存 store）、`api_headers`（带 `X-Local-Token`）、autouse fixture 把全局记忆路径重定向到临时文件（避免受开发机 `~/.deepcollab/memory/global.md` 影响）。

**金标集策略**（`scripts/run_golden_cycle.py:1-20`）

- 不跑全量；每次改动验证 = 金标集（`tests/evolve_core/`，永久）+ 受影响用例
- 所有用例永久保留在仓库，不做自动删除
- 执行核心与生产管线共用同一套 pytest 解析逻辑，不依赖 AI 记忆
- 退出码 0 = 全通过，1 = 有失败

**两道门禁脚本**

| 脚本 | 规则 |
|---|---|
| `scripts/check_event_types.py` | 后端 `emit(websocket, {"type": "xxx"})` 的每个类型必须在 `src/types.ts` 有同名 `type: 'xxx'` 定义（AST 精确提取，避免工具 schema 的 `type` 字段误报）；反向不强制（前端→服务端的 chat/stop 允许后端无 emit） |
| `scripts/check_key_leak.py` | 扫 data 目录：命中 `sk-[A-Za-z0-9_-]{13,}` 或非掩码 `"api_key": "<8 字以上明文>"` 即失败；豁免 `config.json` / `config.json.bak` / `config.json.tmp` 与源码、夹具目录 |

**一键 CI**（`scripts/run_ci.ps1`）

七步串行，任一失败记 `$failed`、最终 exit 1：事件类型同步 → 密钥泄漏 → `pytest tests/ --ignore=tests/live -q` → `npx vitest run` → `npx tsc -b` → `npx vite build` → 从 pytest 产物解析通过数写入 `docs/ci-status.md`（废除文档手写数字）。`.github/workflows/ci.yml` 拆 backend / frontend 两个 job（ubuntu-latest，Python 3.13 / Node 20），推 master/main 与 PR 触发。

**打包入口**（`scripts/package.bat`）

三步串行，每步 `if errorlevel 1 goto :fail`，失败即中止并打印 `packaging aborted`：

1. `python scripts/run_golden_cycle.py`（金标测试）
2. `npm test -- --run`（前端测试）
3. `python scripts/package_portable.py --out-dir D:\soft\deepCollab`（打 zip）

结尾交互式询问是否 `git add -A && git commit`（空回车跳过）。

**便携打包六步**（`scripts/package_portable.py`）

| 步 | 做法 |
|---|---|
| 1 构建 | `npm run build`（tsc -b + vite build） |
| 2 导出干净源码 | `git ls-files` 跟踪 + 未跟踪文件，叠三层过滤：顶层白名单 `PACKAGED_TOP`、目录黑名单 `EXCLUDE_TOP`（`.git` / `.reasonix` / `.sandbox` / `.trash` / `checkpoints` / `logs` / `node_modules` / `__pycache__` / `.pytest_cache` / `.tmp` / `_repro` / `.deepcollab`）、开发残留（`_` 前缀 / `tmp_` 前缀 / `.log` 后缀 / 测试输出名，`__init__.py` 豁免）；技能白名单 `PACKAGED_SKILLS` 只放 `collaboration-workflow` + `experience-summary` |
| 3 桌面壳 | 拷 `node_modules/electron/dist`，locales 只留 `en-US.pak` / `zh-CN.pak` |
| 4 运行时 | 下载 python embed-amd64 zip（缓存 `scripts/.portable/cache`），改写 `._pth` 加 `import site`，拷 `.venv/Lib/site-packages` |
| 5 启动脚本 | 生成 `run.bat`（GBK 编码，`SUPERGUY_DATA_DIR=%~dp0data`，`start electron.exe app --prod --self-managed-backend`）+ `deepCollab.vbs`（无黑框启动、首次启动在桌面建带图标快捷方式、`data/shortcut.created` 标记防重复）+ 拷 `app.ico` |
| 6 压缩 | 排除 `data/`，`ZIP_DEFLATED` level 6，打印解压体积与 zip 体积；构建目录 `build-YYYYmmdd-HHMMSS`，目录被占用时改名兜底 |

**启动链路**（`electron/main.cjs:519-556`）：壳带 `--self-managed-backend` 启动时自行 spawn 后端（打包版优先 `app/python/python.exe`，否则回退 PATH 的 python）→ 轮询 `/api/health`（带 local_token）→ 健康后开窗口；后端 stdout/stderr 追加写 `logs/backend.log`。

### 15.2 映射到 Java 版

| collab | Java 版 | 说明 |
|---|---|---|
| pytest + markers | JUnit Jupiter 5.10.2 + `@Tag("golden")` + surefire 3.2.5 | 默认 `mvn test` 跑 `src/test/java` 全量（排除 `live/`）；`mvn test -Dgroups=golden` 只跑金标集 |
| `tests/conftest.py` | `src/test/java/com/collab/TestSupport.java` | 手写 FakeWebSocket / 临时 data 目录 / 内存 SQLite / 带 local_token 的 HTTP Client。不引 mock 框架（collab 也是手写 Fake） |
| `scripts/run_golden_cycle.py` | `scripts/run_golden.bat` | 内部 `mvn -q test -Dgroups=golden`，语义不变：金标集 + 受影响用例，退出码 0/1 |
| vitest + jsdom | 原样保留 | 前端与其测试一起迁入，`npm test` 命令名不变 |
| `check_event_types.py` | `scripts/check_event_types.mjs` | Java 侧事件名统一集中在 `http/EventTypes.java` 常量里，门禁从该文件提取并与 `web/src/types.ts` 比对；事件名没进常量类就扫不到 → 门禁失败（比 AST 简单且同样是强约束） |
| `check_key_leak.py` | `scripts/check_key_leak.mjs` | 规则一致：`sk-[A-Za-z0-9_-]{13,}`、非掩码 `"api_key"`；扫 `data/` 与 `logs/`，豁免 `config.json*` |
| `run_ci.ps1` | `scripts/run_ci.bat` | 六步：事件同步 → 密钥泄漏 → `mvn -q test` → `npm test -- --run` → `npx tsc -b` → `npx vite build`，任一失败 exit 1 |
| `package.bat` | `scripts/package.bat` | 三步不变：金标测试 → 前端测试 → 打 zip；`if errorlevel 1 goto :fail` 保留 |
| `package_portable.py` | `scripts/package_portable.mjs` | **唯一偏离**：改用 Node 实现（打包机必装 Node，不必为打包再装 Python）；六步顺序、三层过滤规则、技能白名单、zip 选项、vbs 快捷方式标记全部照抄 |
| 步 4 便携 Python | 内置 JRE 8 | 解压 Temurin `OpenJDK8U-jre_x64_windows_hotspot_8u512b09.zip` 到 `app/runtime/`，缓存在 `scripts/.portable/cache` 只下一次 |
| `main.cjs:519` spawn python | spawn `runtime\bin\java.exe -jar app\backend.jar` | 优先内置 JRE，找不到再回退 PATH 里的 java |

### 15.3 Java 版金标集（10 个，从 `tests/evolve_core/` 1:1 对应）

| collab 金标用例 | Java 用例 | 守什么 |
|---|---|---|
| test_health | HealthTest | `/api/health` 免 token 返回 ok |
| test_startup | StartupTest | 启动建表、data 目录、local_token 生成 |
| test_session_crud | SessionCrudTest | 会话增删改查 |
| test_config_persistence | ConfigPersistenceTest | 配置读写落盘 |
| test_ws_handshake | WsHandshakeTest | `/ws/chat` 握手 + token 校验 |
| test_plan_tools | PlanToolsTest | plan / step_done 门禁 |
| test_rollback | RollbackTest | apply_patch 快照回滚 |
| test_clear_context | ClearContextTest | 清空上下文不动用户原话 |
| test_whitelist | WhitelistTest | 命令危险黑名单拦截 |
| test_turn_duration_persist | TurnDurationTest | 轮次耗时落库 |

不迁：`test_evolve_*` / `test_optimize_new_api` 等演化与优化管线用例（对应功能不在本产品范围）。

### 15.4 产品包结构（与 collab 同构）

```
CollabLite/
  app/                干净源码 + web/dist + backend.jar
  app/runtime/        内置 JRE 8（对应 collab 的 app/python/）
  electron/           Electron 22 运行时（locales 只留 en-US / zh-CN）
  data/               用户数据（首次启动创建，打包时排除）
  logs/               后端日志 backend.log
  run.bat             双击启动
  CollabLite.vbs      无黑框启动器 + 首次建桌面快捷方式（data/shortcut.created 防重复）
  app.ico
```

产物 `release/CollabLite-portable-win-x64.zip`；升级方式 = 解压覆盖（与 collab 一致）。

### 15.5 施工顺序

- 测试与打包不放到最后：M0 就建好 JUnit + surefire + 金标用例 + `package.bat` 三步 + `run_ci.bat`，M0 验收即产出可解压运行的 zip
- 每期新增功能同批补金标用例；M5 只做压测、Win7 实机验证与体积优化，不补测试债

## 16. 参考源码索引（照抄答案的入口）

### 16.1 源码位置与读取方式

本文档所有“照抄 collab”“原样搬”的实现，参考源码都在：

```
E:\personel\superguy\DeepCollab
```

- 该目录不在本工程工作区内，但**读取不受限**：file_read 支持绝对路径，可直接读；大文件（如 `role_runner.py` 2974 行）先用 read_large_file 取分页索引，再按行区间精确读。
- grep / glob 的 path 只能相对工作区，查 collab 源码改用命令：
  `findstr /s /n /c:"关键字" "E:\personel\superguy\DeepCollab\backend\*.py"`
- **只读参考，禁止修改**该目录下任何文件（它是正在运行的开发环境）。

### 16.2 按里程碑列出的必读文件

| 期 | 参考文件（相对 `E:\personel\superguy\DeepCollab`） | 抄什么 |
|---|---|---|
| M0 | `scripts/package.bat`、`scripts/package_portable.py`、`scripts/run_ci.ps1`、`scripts/run_golden_cycle.py`、`scripts/check_event_types.py`、`scripts/check_key_leak.py` | 打包三步、便携打包六步、CI 七步、双门禁脚本、金标集策略（详见 15 章） |
| M0 | `pytest.ini`、`vitest.config.ts`、`tests/conftest.py` | 测试配置形态、FakeWs 夹具、临时 data 目录隔离 |
| M0 | `electron/main.cjs`、`electron/preload.cjs`、`package.json` | 壳启动、后端自启与健康轮询、preload 暴露面（ElectronAPI 共 15 个方法，见 `src/electron.d.ts`） |
| M1 | `backend/main.py`（4470 行） | REST 端点、`/ws/chat` 消息分发、per-conv 锁、local_token 中间件 |
| M1 | `backend/llm/client.py` | SSE 流式解析、重试与退避、超时、`session_headers` |
| M1 | `backend/orchestration/fsm.py`、`backend/orchestration/role_runner.py` | step 分发、角色轮次循环、全部抗异常机制 |
| M1 | `backend/core/prompt_registry.py`、`backend/core/context.py` | 系统提示拼装与缓存、请求上下文 8 项 |
| M1 | `src/types.ts`、`src/App.tsx`、`src/App.css`、`src/api.ts`、`src/store/messages.ts`（1280 行） | 前端样式与交互 1:1 复刻、事件类型定义、消息流序合并 |
| M2 | `skills/collaboration-workflow/SKILL.md`（该包只有 SKILL.md，无 workflow.json） | 协作分工五阶段全文 |
| M2 | `skills/experience-summary/SKILL.md` + `workflow.json` | 经验总结提示词与 work→review→done 状态机 |
| M2 | `backend/skill_engine/definition.py`、`engine.py`、`service.py`、`repository.py`、`registry.py` | 技能解析、fail-closed 校验、实例生命周期、仓储 |
| M2 | `backend/collaboration/flow.py`、`backend/collaboration/turn_handler.py`、`skill_turn.py` | 阶段表驱动、专家验收、停靠推进 |
| M2 | `backend/prompts/expertise/*.md`（7 个）、`backend/prompts/personas/host.md`、`side-chat.md` | 场景提示词写法、主持人风格 |
| M3 | `backend/tools/facade.py`、`base.py`、`file_tools.py`、`command_tools.py`、`apply_patch_tool.py`、`search_tools.py`、`code_nav_tools.py`、`plan_tools.py`、`reading_tool.py`、`current_time_tool.py`、`snapshot_tools.py` | 工具注册与各工具实现（含危险命令黑名单、快照回滚） |
| M3 | `backend/orchestration/context_usage.py`、`project_index.py` | 上下文用量统计、源码索引重建 |
| M3 | `backend/tools/skill_tools.py`、`backend/skill_engine/state_machine_turn.py` | 技能类工具、状态机轮次 |
| M4 | `backend/memory/store.py`（3746 行）、`files.py`、`summarizer.py`、`facts.py`、`fact_extractor.py`、`budget.py` | 消息存储、折叠压缩、记忆注入、事实候选提取 |
| M4 | `backend/core/injected_blocks.py`（40 行） | 注入块剥离正则（全文照搬） |
| M5 | `backend/tools/subtask_tool.py`（3440 行）、`semantic_tasks.py`（2412 行）、`delegation.py`、`backend/orchestration/delegate.py`、`delegation.py` | 临时工委派、语义任务检索 |
| M5 | `backend/orchestration/assertion.py`、`verification.py`、`checkpoint.py`、`confirms.py` | 验收链、检查点、确认机制 |
| M5 | `backend/orchestration/side_chat.py`、`anchors.py`、`budget.py`、`process_guard.py`、`event_bus.py` | 侧聊、锚点通道、预算熔断、进程守卫、事件总线 |

### 16.3 五个必须逐行对照的“答案文件”

这五处是按本文档实现时最易走样的地方，实现前必须打开参考文件核对：

1. **工具调用泄漏正文**（§8.1）→ `backend/orchestration/role_runner.py`。本文档已抄下归一化规则、5 类命中正则与 8 步修复链的顺序，`role_runner.py` 用于核对边界情况（残缺标签、跨块切断、无工具轮泄漏）。
2. **注入块剥离**（§9）→ `backend/core/injected_blocks.py`，全文 40 行，正则逐字符照搬，不要改写。
3. **流式 hold 与半截标签**（§8.1）→ `role_runner.py` 的 hold 缓冲逻辑 + `src/store/messages.ts` 的前端流序合并，两端必须一致，否则界面先闪出残缺标签。
4. **折叠压缩与记忆注入**（§9）→ `backend/memory/store.py` 的 `reset_fold`、折叠提示词、折叠索引；`backend/memory/files.py` 的记忆文件路径规则。
5. **事件同源门禁**（§15.2）→ `scripts/check_event_types.py` 的提取思路。Java 侧不跑 AST，改为所有事件名集中在 `http/EventTypes.java` 常量类，门禁用脚本从该文件提取并与 `web/src/types.ts` 比对——事件名没进常量类就扫不到，门禁直接失败。
