# debug_test 链路三处机制改造：评审结论与修订方案

> 状态：设计评审完成，待实施
> 范围：backend/tools/subtask_tool.py、backend/tools/semantic_tasks.py、
> backend/tools/plan_tools.py、backend/orchestration/schema_check.py、
> 新增 backend/orchestration/verification.py；前端（可选）
> 评审基准：专家方案（进度解耦 / 失败续跑 / 验收惰性失效）

## 1. 结论摘要

专家方案的三个方向全部采纳，但实施前必须补上 5 个遗漏项（见 §4），其中
**外层 `asyncio.wait_for(_budget+120)` 硬超时路径不落盘、不可恢复**是当前
「Android 长编译必然失败且无法续跑」的直接根因，优先级最高。

核心原则（沿用专家表述，确认成立）：

- 进度是事件，不是终止条件；
- 失败是可恢复状态，不是新任务入口；
- 验收有效性由步骤定义 + 真实文件内容决定，不由当前轮次的工具调用记录决定。

## 2. 现状核查（均已对源码逐行确认）

### 2.1 进度间隔就是执行预算

| 位置 | 事实 |
|---|---|
| semantic_tasks.py:1257-1260 | `interval_s` 参数定义（默认 180） |
| semantic_tasks.py:1300-1303 | 解析并钳制 [30, 900] |
| semantic_tasks.py:1334-1342 | `SubtaskTool.execute(timeout_s=interval_s)` |
| subtask_tool.py:1510-1514 | `_budget = timeout_s`（缺省回落 guards.subtask_timeout_s=300） |
| subtask_tool.py:1528-1538 | `asyncio.wait_for(_stream_subtask(..., budget_s=_budget), timeout=_budget+120)` |
| subtask_tool.py:737-748 | 循环头检查 `time.monotonic()-_t0 >= budget_s` → 落盘 + 收尾轮 |
| subtask_tool.py:1108-1165 | 收尾轮禁用工具，模型自判 completed/running/blocked |

结论：`interval_s` 语义名为「进度询问间隔」，实为「每 180 秒强制终止一次」。

### 2.2 外层硬超时（专家方案未覆盖）

`subtask_tool.py:1540-1555`：外层 `asyncio.wait_for` 超时后，
`result=""`、`extension=None`、**不调用 `_persist_subtask_state`**，直接走
失败收尾（1695-1712 输出 `[unverified]`）。此时返回的 conv_id/task_id
没有对应 state.json，resume 入口（1288-1297）会以「续跑状态不存在」拒绝。

叠加效应：默认 `interval_s=180` → 外层硬顶 300 秒。command 工具内部超时
虽可到 1800 秒（subtask_tool.py:1002-1012），但编译一超 300 秒即被外层
整体击杀且**不可恢复**——这就是实测「又预算耗尽」的完整链条。

### 2.3 状态落盘只在预算/轮数耗尽时发生

- subtask_tool.py:738（时间耗尽）、1076（轮数耗尽）两处落盘；
- 正常 partial/failed/blocked 返回路径（1680-1718）**不落盘**；
- 因此失败任务的 conv_id/task_id 只是「身份标识」，没有恢复点。

### 2.4 resume 现状

- subtask_tool.py:1288-1297：依赖 `<task_id>.state.json`；
- 1315-1317：resume 次数靠扫描 messages 中的 `_RESUME_MARKER` 计数；
- 1325-1328：保持原 task_id/conv_id（基础已具备，缺的是落盘覆盖面）；
- semantic_tasks.py:1407-1416：失败提示是「再调一次 debug_test」= 新子会话，
  定位上下文全部作废。

### 2.5 验收记录现状

- plan_tools.py:103-105：plan 重声明无条件 `item.pop("verification")` 且
  `done=False`——全部步骤验收作废；
- schema_check.py（validate_plan_list docstring）：明示「不透传 verification」；
- semantic_tasks.py:1127-1158：`_record_verification` 用当前轮
  `idempotency_map` 的 apply_patch 调用键做快照（patch_keys）；
- plan_tools.py:187-201：step_done 用快照差集拦截「验收后又改代码」；
- role_runner.py:1042-1043：`idempotency_map` 每轮清空 → 快照只在同轮有效，
  跨轮修改漏检（门禁既有过严一面：计划重声明全清；也有过松一面：跨轮漏检）。

### 2.6 前端事件消费（已核实）

`src/store/subtasks.ts:107-178` 仅处理 `subtask_start/token/tool_event/
done/timeout/error`；`subtask_extension`、`subtask_progress`、
`subtask_resume` 全部落入 default 分支丢弃。心跳的 UI 展示属可选工作。

## 3. 专家方案逐条评审

### 3.1 进度汇报与执行预算解耦 —— 采纳

参数拆分正确：

| 参数 | 默认 | 钳制 | 职责 |
|---|---:|---:|---|
| `progress_interval_s` | 180 | [30, 900] | 机械心跳推送，不中断任务 |
| `execution_timeout_s` | 1800 | [60, 7200] | 单次连续执行总预算（到期走现有收尾轮） |
| `command_timeout_s` | 1200 | [30, execution_timeout_s] | 单条 command 上限（并入现有 command 双超时封顶） |

- 旧 `interval_s` 映射为 `progress_interval_s`，保留一个版本周期并提示弃用；
- 其他语义工具的 `timeout_s` 不改名，控制改造范围；
- 预算耗尽仍走现有 `_finalize_on_budget_exhausted` 收尾轮（模型自判
  completed/running/blocked），机制复用、改动最小；
- 心跳为机械事件（started_at/iteration/last_tool/last_tool_status/elapsed_s/
  execution_timeout_s/event_seq），不调用 LLM 汇报，不占用预算；
- 心跳生命周期按专家状态机执行：先设 finished_event → 取消心跳任务 →
  await 其完成 → 落盘终态 → 发唯一终态事件 → 返回。终态后禁止再发
  `subtask_progress`；事件带单调 `event_seq`，前端按 `(task_id, event_seq)`
  去重。

### 3.2 失败任务原地续跑 —— 采纳

- 可恢复终态：partial / failed / blocked（授权解除后）/ extension_request /
  进程异常退出（存在有效检查点时）；completed 不可恢复；用户取消默认不可；
- 每工具轮结束 + 各终态返回前落盘检查点（最坏只重做一个未完成的工具调用）；
- 状态文件 schema v2：显式 `resume_count`（替代 `_RESUME_MARKER` 扫描）、
  `original_request`（cases/scope/method/step_ids 为唯一可信源）、
  `status`、`resumable`、`revision`（单调递增，低 revision 禁止覆盖高 revision）；
- 写盘原子性：同目录 tmp + flush + fsync + `os.replace`，进程内 per-task
  `asyncio.Lock`；持久化失败 → 结果标记 `resumable=false` +
  `errors=["checkpoint_persist_failed"]`，不得谎称可恢复；
- resume 输入安全：scope 沿用 original_request（调用方重传不能扩大）、
  `failed_case_ids` 必须是原始 cases 子集、tool_name 一致；同 task 并发
  resume（状态为 running）拒绝 `task_in_progress`；
- 每段 resume 的 max_tool_iters 独立计数（沿用现状：resume 后 iter 从 0 起），
  总次数由显式 `resume_count` 对照 guards.subtask_resume_max（默认 5）控制。

### 3.3 验收记录按步骤与文件指纹惰性失效 —— 采纳

- 步骤定义指纹：`sha256(canonical_json({step, verifiable, tests}))`，
  规范化固定（去首尾空白、`\r\n`→`\n`、不改大小写、tests 保序——
  顺序属于定义，顺序变化视为定义变化，保守失效，代价是可接受的多跑一次）；
- 计划修订匹配：step_key（可选）> 同 id 且定义哈希相同 > 唯一 definition_hash >
  歧义则保守失效（`invalidation_reason=ambiguous_step_match`）；
- 定义不变的步骤保留 done/verification（含重排），定义变化仅该步骤失效，
  新增步骤无验收，删除步骤验收随删——替换 plan_tools.py:103-105 的无条件清空；
- 验收记录结构 v2：definition_hash、files（path/state/sha256/size）、
  watch_roots、mutation_seq、verified、verify_note、completed_at；
- 失效不删除：置 `status=stale` + `invalidation_reason` + `changed_paths`，
  原 task_id/ref 保留可查；
- `patch_keys/idempotency_map` 退出验收新鲜度职责（保留原工具幂等职责）。

## 4. 专家方案遗漏项（评审补充，必须纳入）

1. **外层硬超时修复**（§2.2）：`subtask_tool.py:1528-1538` 的外层
   `wait_for` 改为 `execution_timeout_s + 余量`（仅作最后兜底），且
   1540-1555 的 TimeoutError 路径**先落盘检查点再返回**，结果携带
   resumable=true。这是改动清单里优先级最高的一条。
2. **mutation journal 挂共享写路径**：只记录子会话写工具不够——主模型
   自己的 apply_patch 也要进 journal（在 role_runner 工具分发处挂钩），
   条目带 conv_id + 全局单调 seq。否则「验收后主模型新增文件」在普通
   模式下漏检。fsync 策略折中：追加 + flush，不做每次 fsync（接受极小
   崩溃窗口，性能优先）。
3. **state.json v1 兼容**：现有文件无 schema_version。读取时缺省视为 v1
   （仅支持 extension 续跑的现有语义），v2 启用全终态续跑；损坏/未知
   版本返回稳定错误 `state_corrupt`，不新建子会话冒充恢复。
4. **心跳事件前端消费为可选**：已核实前端丢弃 progress/extension/resume
   事件（§2.6）。后端收益（主模型不再每 180 秒被强制叫醒）不依赖前端；
   前端若做，改动集中在 `src/store/subtasks.ts`（新增 progress/resume/
   extension 处理 + SubtaskStatus 扩展）。
5. **写目标捕获扩展**：当前 tool_events 只记 `args.path`（subtask_tool.py:
   1046），apply_patch 无 path 参数。需用已有的 `_patch_op_targets` /
   `_command_redirect_targets`（subtask_tool.py:245-283 附近，均已存在）
   提取真实写目标，供验收文件指纹收集——不能只信契约回传的 changed_files。

## 5. 边界声明（不可声称做到）

- 普通模式无法发现 IDE/外部工具对**未跟踪文件**的新增（仅已跟踪文件的
  内容变化可经 SHA-256 检出）。需要完整覆盖时用 `fingerprint_mode=
  strict_scope`（对声明源码范围生成目录 manifest，要求显式排除构建目录）；
- 用户明确取消（stop）的子任务默认不可 resume；
- 心跳事件反映的是机械状态（跑了多久、上一步工具状态），不声称业务进度；
- mtime/size 只作「是否需要重算 SHA-256」的性能缓存，不作最终判定。

## 6. 实施顺序（四个变更集，便于定位回归）

### C1：检查点全覆盖 + 失败续跑（含外层硬超时修复）

- subtask_tool.py：`_persist_subtask_state` 升级为 schema v2 原子写；调用点
  扩展到每工具轮结束与全部终态返回前；1540-1555 外层超时路径先落盘；
  resume 读取 v2/v1 兼容 + 显式 resume_count + running 状态并发拒绝；
  返回统一附带 {conv_id, task_id, ref, resumable, resume_reason, resume_count}；
- semantic_tasks.py：debug_test 失败分支提示改为「可带 resume={conv_id,
  task_id} 原地继续；或仅带失败用例新建」；extension 透传逻辑不变。

### C2：机械心跳 + 执行预算解耦

- subtask_tool.py：新增 heartbeat 协程与 finished_event 生命周期；execute
  增加 progress_interval_s / execution_timeout_s / command_timeout_s 参数
  （旧的 timeout_s 仍映射为 execution_timeout_s，兼容其他语义工具）；
  外层 wait_for 兜底改为 execution_timeout_s + 余量；command 封顶并入
  「剩余总预算」取 min；
- semantic_tasks.py：debug_test 参数改名并做 interval_s 兼容映射，
  描述文案同步。

### C3：步骤定义哈希 + 计划差量合并

- schema_check.py：validate_plan_list 支持可选 step_key 透传（verification/
  done 仍不透视，合并交给 PlanTool）；
- plan_tools.py：PlanTool.execute 在写 state.plan_list 前与旧计划做差量
  合并（按 §3.3 匹配优先级），删除无条件 pop verification / done=False；
- 新增 backend/orchestration/verification.py：normalize_step_definition /
  definition_hash / merge_plans 纯函数。

### C4：文件指纹 + mutation journal + step_done 门禁替换

- verification.py：file fingerprint（sha256/missing/dir manifest/符号链接
  逃逸拒绝/Windows normcase）、mutation journal 追加（conv_id + 单调 seq、
  单行 JSON、flush+fsync、进程锁）、验收新鲜度检查；
- journal 挂钩：subtask_tool.py 子会话写工具事件 + role_runner 主会话工具
  分发处（两条路径都进 journal，只记录写工具）；
- semantic_tasks.py：`_record_verification` 改为收集真实写目标（
  `_patch_op_targets` / `_command_redirect_targets` + 契约 changed_files
  取并集）+ 计算 definition_hash + mutation_seq + files 指纹；
- plan_tools.py：step_done 门禁改为 definition_hash 一致 → 文件 SHA-256
  重算 → journal 增量命中 watch_roots 判定；检查与标记完成放在同一把状态锁内；
  失效返回 stale 原因与 changed_paths（不物理删除）。

## 7. 测试矩阵

沿用专家 §8.1-8.3 全部用例，并补充以下（新）：

| # | 用例 | 所属变更集 |
|---|---|---|
| N1 | 外层 wait_for 兜底超时路径：落盘检查点且返回 resumable=true | C1 |
| N2 | 旧版 state.json（无 schema_version）读取行为：按 v1 语义处理或稳定报错 | C1 |
| N3 | 同一 task_id 并发 resume：第二个请求返回 task_in_progress | C1 |
| N4 | mutation journal 记录主会话（role_runner 路径）写工具，seq 全局单调且带 conv_id | C4 |
| N5 | 心跳事件在终态发送后不再出现（迟到心跳被 finished_event 拦截） | C2 |
| N6 | debug_test 传旧 interval_s 参数：按 progress_interval_s 生效且不改变执行预算 | C2 |
| N7 | 计划步骤定义不变仅重排：done/verification 跟随原步骤保留 | C3 |
| N8 | 步骤 tests 顺序变化：该步骤保守失效，其余步骤不受影响 | C3 |
| N9 | 旧版只有 patch_keys 的验收记录：一次性按 legacy_unverifiable 失效 | C4 |
| N10 | 前端（若做）：subtask_progress/resume/extension 事件进 store 且按 event_seq 去重 | 可选 |

现有测试文件落点：tests/test_subtask_extension.py（C1/C2）、
tests/test_semantic_tasks.py（C1/C2/C4）、tests/evolve_core/test_plan_tools.py
（C3/C4）、新增 tests/test_verification_freshness.py（C3/C4 核心纯函数）。

## 8. 前端影响（可选，不影响后端验收）

已核实 `src/store/subtasks.ts:107-178` 仅处理 start/token/tool_event/done/
timeout/error。若要展示进度与 stale 原因：

- `SubtaskStatus` 增加 `extension`（申请延期/可续跑）；
- 新增 `subtask_progress`（进度字段 + event_seq 去重）、`subtask_resume`
  （状态回 running，不新建卡片）、`subtask_extension`（状态置 extension）
  三个 case；
- SubtaskCard 展示心跳运行时长与「可续跑」标记；
- 对应 vitest：src/__tests__ 下新增 subtask-event 用例。

## 9. 修改文件清单

| 文件 | 变更 |
|---|---|
| backend/tools/subtask_tool.py | C1/C2/C4：检查点 v2、心跳、预算解耦、外层超时修复、resume 语义、写目标捕获、journal 挂钩 |
| backend/tools/semantic_tasks.py | C1/C2/C4：debug_test 参数、失败续跑提示、验收记录 v2、真实写目标收集 |
| backend/tools/plan_tools.py | C3/C4：计划差量合并、step_done 门禁替换 |
| backend/orchestration/schema_check.py | C3：step_key 透传 |
| backend/orchestration/verification.py（新增） | C3/C4：定义哈希、文件指纹、journal、新鲜度检查 |
| backend/orchestration/role_runner.py | C4：主会话写工具进 journal（挂钩点，改动 1 处） |
| tests/* | 见 §7 |
| src/store/subtasks.ts（可选） | 心跳/续跑事件消费 |

## 10. 风险提示

- C1 每轮落盘带来 I/O 开销：state.json 体积随消息序列增长，Android 长调试
  可达数 MB。先不做裁剪（resume 依赖完整上下文），上线后观察体积再决定
  是否需要「工具结果只保留截断视图」策略；
- C4 journal 每次写工具追加 + flush：高频写场景有轻微延迟，可接受；
- C3 匹配歧义一律保守失效：模型重写计划措辞会偶发多跑一次 debug_test，
  属预期代价，不做启发式猜测。
