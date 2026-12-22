"""backend/tools/plan_tools.py — 计划声明/步骤完成工具（v3.65：计划进度展示）。

模型侧约定（host.md + 动态 guidance 双引导）：
- 计划多于 1 步时调 plan 提交步骤 → 前端待办面板展示；
- 每完成一步调 step_done 标记（step_id 取 plan 返回值）；
- 计划修订时重新调 plan 整体更新（全量替换 + 重置完成状态）。

设计（对齐行业 Plan-and-Execute 形态）：
- 纯内部编排状态（不碰文件/命令）：permissions={"read"}，计划权限档（只读）可用；
- 不触发权限确认（不经过 request_external_access）；
- 幂等：step_done 重复标记同一 id 无害；
- 事件：plan_emitted（全量 plan_list）——前端 pipeline store 消费。
"""

import asyncio
import logging

from backend.core.context import fsm_ctx_var, fsm_state_var
from backend.orchestration.schema_check import validate_plan_list
from backend.tools.base import Tool, ToolResult

logger = logging.getLogger(__name__)


def _state_ctx():
    """读取编排上下文（fsm.step 设置）。缺失返回 (None, None)。"""
    return fsm_state_var.get(), fsm_ctx_var.get()


async def _emit_plan_updated(state, ctx) -> None:
    """推送 plan_emitted（全量 plan_list）——前端待办面板数据源。"""
    from backend.orchestration.emit import emit

    try:
        await emit(ctx.websocket, {
            "type": "plan_emitted",
            "conversation_id": state.conv_id,
            "plan_list": list(getattr(state, "plan_list", None) or []),
            "mode": getattr(state, "mode", None),
        })
    except Exception:
        logger.debug("plan_tools: conv=%s plan_emitted 推送失败", getattr(state, "conv_id", "?"))


class PlanTool(Tool):
    """plan：模型声明计划步骤（前端待办面板展示 + step_done 的 id 来源）。"""

    name = "plan"
    description = (
        "声明执行计划（计划多于 1 步时调用）：提交步骤列表后前端待办面板展示，"
        "后续每完成一步调 step_done 标记进度。计划修订时重新调用本工具整体更新"
        "（旧计划被替换）。返回步骤 id 列表供 step_done 引用。\n"
        "注意：修订已验步骤的 step/verifiable/tests 文本（含调换 tests 顺序）会使该步骤"
        "验收记录失效，须重新调用 debug_test；仅步骤重排/改 id/step_key 不影响验收。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "string", "description": "步骤描述（动词开头，具体可执行）"},
                        "step_key": {"type": "string", "description": "步骤稳定身份键（可选；计划修订或重排时用于迁移原验收）"},
                        "verifiable": {"type": "string", "description": "完成标准（可选，用于自检/评审）"},
                        "tests": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "该步骤的测试用例列表（每项写功能描述，如「读取 1MB 文件不超时且返回完整内容」）。"
                                "只填在计划的最后一步验证步骤上（软件开发/系统优化场景）："
                                "实现/交付步骤不填，做完即调 step_done 打钩；"
                                "写作、调研、头脑风暴等无需验证的场景也不填，产出后人工复核。"
                                "末步验证能跑测试时用默认 check_mode=test；"
                                "只能静态核对（读码/lint/类型检查，不跑测试、不编译、不改代码）时"
                                "传 check_mode=static（子会话只读、只报告问题）。"
                                "带 tests 的步骤在 step_done 前必须用 debug_test 逐用例调试通过"
                                "并经静态代码检查复验，否则 step_done 会被拒绝。"
                            ),
                        },
                    },
                    "required": ["step"],
                },
                "description": "计划步骤列表（2~8 步为宜），提交后前端待办面板展示",
            },
        },
        "required": ["steps"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        state, ctx = _state_ctx()
        if state is None or ctx is None:
            return ToolResult(success=False, message="plan 工具缺少编排上下文（fsm step 未设置）")

        steps = kwargs.get("steps")
        if steps is None:
            
            steps = kwargs.get("plan_list")
        if not isinstance(steps, list) or not steps:
            return ToolResult(success=False, message="plan 工具参数 steps 必须是非空数组")

        untrusted_steps = []
        for item in steps:
            if isinstance(item, dict):
                clean = dict(item)
                clean.pop("done", None)
                clean.pop("verification", None)
                untrusted_steps.append(clean)
            else:
                untrusted_steps.append(item)
        plan_list, err = validate_plan_list(untrusted_steps)
        if err:
            return ToolResult(success=False, message=f"计划校验失败：{err}")
        if not plan_list:
            return ToolResult(success=False, message="计划校验失败：步骤不能为空")

        
        from backend.orchestration.verification import merge_plans

        old_plan = list(getattr(state, "plan_list", None) or [])
        plan_list = merge_plans(old_plan, plan_list)
        state.plan_list = plan_list

        plan_suggestions = _compute_suggestions(state, plan_list)
        await _emit_plan_updated(state, ctx)
        logger.info("plan_tools: conv=%s 计划声明 %d 步", state.conv_id, len(plan_list))
        return ToolResult(
            success=True,
            message=f"已声明计划（{len(plan_list)} 步），后续每完成一步调 step_done 标记",
            data={"plan_list": plan_list,
                  "skill_suggestions": [s.to_dict() for s in plan_suggestions]},
        )


def _compute_suggestions(state, plan_list: list) -> list:
    """阶段 8：按计划特征计算 Skill 建议（纯建议数据；失败不影响计划声明）。"""
    try:
        from backend.config import load_config
        from backend.skill_engine.service import get_skill_service
        from backend.skill_engine.suggester import (
            TaskFeatures,
            match_keywords,
            suggest_skills,
            suggestions_enabled,
        )

        active_skill_id = ""
        try:
            inst = get_skill_service().arbiter.active_instance(state.conv_id)
            active_skill_id = inst.skill_id if inst is not None else ""
        except RuntimeError:
            active_skill_id = ""  # 服务未初始化（如单元测试）按无激活技能处理
        step_text = " ".join(str(s.get("step", "")) for s in plan_list
                             if isinstance(s, dict))
        feats = TaskFeatures(step_count=len(plan_list),
                             keywords=match_keywords(step_text))
        return suggest_skills(feats, enabled=suggestions_enabled(load_config()),
                              active_skill_id=active_skill_id)
    except Exception as e:  # 建议是附加数据，任何失败不阻断计划声明
        logger.debug("plan_tools: 建议计算失败（忽略）: %s", e)
        return []


class StepDoneTool(Tool):
    """step_done：模型标记某计划步骤完成（前端待办面板勾选）。

    验收门禁（debug_test 配套，用户拍板 2026-08）：
    步骤带 tests（交付/实现类）时，未满足以下链不得标记完成——
    ① debug_test 已验收（步骤项 .verification 由 DebugTestTool 终态全通过时登记）；
    ② 验收记录同轮新鲜（验收后无新增 apply_patch 写操作，靠 idempotency_map
       快照比对；idempotency_map 每轮清空，跨轮修改由「修改后须重新 debug_test」
       提示词约束兜底）；
    ③ 静态代码检查复验（verify 参数非空：lint/typecheck/读码复核的命令与结论）。
    """

    name = "step_done"
    description = (
        "标记计划步骤已完成（每完成一步立即调用，step_id 取 plan 工具返回列表中的 id；"
        "幂等，重复标记同一 id 无副作用）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "step_id": {"type": "integer", "description": "计划步骤 id（plan 工具返回的 plan_list 中的 id）"},
            "result": {"type": "string", "description": "该步骤完成结果备注（可选，前端展示）"},
            "verify": {
                "type": "string",
                "description": (
                    "静态代码检查复验说明（步骤带 tests 时必填）：debug_test 验收通过后，"
                    "主模型须对改动文件做静态检查（lint/typecheck 命令或读码复核），"
                    "在此填写检查命令/方式与结论（如「python -m ruff check backend/tools/ 退出码 0」或"
                    "「通读 changed_files 复核逻辑无误」）。无复验则本步骤会被拒绝完成。"
                ),
            },
        },
        "required": ["step_id"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        """加锁入口：step_done 为 read 权限工具（并发执行），检查与标记完成必须
        在同一把状态锁内，避免并发竞争（§验收设计 C4）。"""
        state, ctx = _state_ctx()
        if state is None or ctx is None:
            return ToolResult(success=False, message="step_done 工具缺少编排上下文（fsm step 未设置）")
        lock = getattr(state, "_step_done_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            state._step_done_lock = lock
        async with lock:
            return await self._execute_gate(**kwargs)

    async def _execute_gate(self, **kwargs) -> ToolResult:
        state, ctx = _state_ctx()
        if state is None or ctx is None:
            return ToolResult(success=False, message="step_done 工具缺少编排上下文（fsm step 未设置）")

        raw_id = kwargs.get("step_id")
        try:
            step_id = int(raw_id)
        except (TypeError, ValueError):
            return ToolResult(success=False, message=f"step_done 参数 step_id 必须是整数（收到 {raw_id!r}）")

        plan_list = list(getattr(state, "plan_list", None) or [])
        target = next((item for item in plan_list if item.get("id") == step_id), None)
        if target is None:
            ids = ", ".join(str(item.get("id")) for item in plan_list) or "（无）"
            return ToolResult(
                success=False,
                message=f"计划中没有步骤 id={step_id}（当前计划步骤 id：{ids}）；"
                        f"若计划已变化请先调 plan 重新声明",
            )

        tests = list(target.get("tests") or [])
        if tests:
            verif = target.get("verification")
            if not isinstance(verif, dict):
                return ToolResult(
                    success=False,
                    message=(
                        f"步骤 {step_id} 声明了 {len(tests)} 条测试用例但尚无验收记录——"
                        f"请先调用 debug_test（cases 填本步骤 tests 的功能描述，step_id={step_id}）"
                        f"逐用例调试通过，再回来标记完成"
                    ),
                )
            from backend.orchestration.verification import (
                MutationJournal, check_verification_freshness, definition_hash,
            )

            # ① 步骤定义一致性：当前定义哈希必须与验收记录一致
            _rec_hash = verif.get("definition_hash")
            _cur_hash = definition_hash(target)
            if _rec_hash and _rec_hash != _cur_hash:
                return ToolResult(
                    success=False,
                    message=(
                        f"步骤 {step_id} 的定义已变化（tests/描述改动），验收记录失效——"
                        f"请重新调用 debug_test 对修改后的定义验收，再标记完成"
                    ),
                )
            # ② 验收新鲜度（文件指纹 + mutation journal 增量；旧版 patch_keys 记录一次性失效）
            _fresh, _reason, _changed = check_verification_freshness(
                verif,
                workspace=(kwargs.get("__workspace__") or "") or "",
                mutation_seq=int(verif.get("mutation_seq") or 0),
                journal=MutationJournal(),
            )
            if not _fresh:
                verif["status"] = "stale"
                verif["invalidation_reason"] = _reason or "stale"
                verif["changed_paths"] = list(_changed or [])
                _hint = "，且为旧版记录无法自动核验（请重新 debug_test）" if _reason == "legacy_unverifiable" else ""
                return ToolResult(
                    success=False,
                    message=(
                        f"步骤 {step_id} 的 debug_test 验收记录已失效（{_reason}"
                        + (f"，受影响文件：{'、'.join(_changed[:5])}" if _changed else "")
                        + f"）{_hint}——请重新调用 debug_test 对修改后的代码验收，再标记完成"
                    ),
                )
            if not verif.get("verified"):
                verify = (kwargs.get("verify") or "").strip()
                if not verify:
                    return ToolResult(
                        success=False,
                        message=(
                            f"步骤 {step_id} 的 debug_test 验收已通过，但缺少静态代码检查复验——"
                            f"请先对改动文件做静态检查（lint/typecheck 或读码复核），"
                            f"并把检查命令与结论填入 step_done 的 verify 参数后重试"
                        ),
                    )
                verif["verified"] = True
                verif["verify_note"] = verify[:300]
            elif (kwargs.get("verify") or "").strip():
                verif["verify_note"] = (kwargs.get("verify") or "").strip()[:300]
            if not verif.get("verified"):
                return ToolResult(success=False, message="验收状态异常，请重新调用 debug_test 验收")
            current_seq = MutationJournal().max_seq()
            if current_seq != int(verif.get("mutation_seq") or 0):
                _fresh, _reason, _changed = check_verification_freshness(
                    verif,
                    workspace=(kwargs.get("__workspace__") or "") or "",
                    mutation_seq=int(verif.get("mutation_seq") or 0),
                    journal=MutationJournal(),
                )
                if not _fresh:
                    verif["status"] = "stale"
                    verif["invalidation_reason"] = _reason or "stale"
                    verif["changed_paths"] = list(_changed or [])
                    return ToolResult(
                        success=False,
                        message=f"步骤 {step_id} 在完成标记前发生新写入，验收记录已失效（{_reason}）——请重新 debug_test",
                    )

        if not target.get("done"):
            target["done"] = True
            result = (kwargs.get("result") or "").strip()
            if result:
                target["result"] = result[:200]
            await _emit_plan_updated(state, ctx)
            logger.info("plan_tools: conv=%s 步骤 %d 完成", state.conv_id, step_id)
        return ToolResult(
            success=True,
            message=f"步骤 {step_id}「{target.get('step', '')}」已完成",
            data={"plan_list": plan_list},
        )


def register_plan_tools() -> None:
    from backend.tools import tool_registry

    if tool_registry.get("plan") is None:
        tool_registry.register(PlanTool())
    if tool_registry.get("step_done") is None:
        tool_registry.register(StepDoneTool())
