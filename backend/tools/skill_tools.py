"""backend/tools/skill_tools.py — 技能控制工具（§4.5）。"""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from backend.core.context import fsm_state_var, ws_var
from backend.orchestration.emit import emit
from backend.tools.base import Tool, ToolResult

logger = logging.getLogger(__name__)


def _conv_id(kwargs: dict) -> Optional[str]:
    cid = kwargs.get("conversation_id")
    if cid:
        return str(cid)
    state = fsm_state_var.get()
    return getattr(state, "conv_id", None) if state is not None else None


def _runtime():
    from backend.skill_engine.service import get_skill_service
    return get_skill_service().runtime


def _inst_id(kwargs: dict) -> Optional[str]:
    return kwargs.get("instance_id") or None


async def _notify_terminal(instance_id: str) -> None:
    try:
        from backend.skill_engine.service import get_skill_service
        svc = get_skill_service()
        if svc.repository is None:
            return
        inst = svc.repository.get_instance(instance_id)
        if inst is None or inst.status not in ("done", "aborted"):
            return
        d = svc.registry.get(inst.skill_id)
        name = getattr(d, "name", "") or inst.skill_id
        if inst.status == "aborted":
            content = f"技能「{name}」已中止，流程未走完，已回到普通对话。"
        else:
            content = f"技能「{name}」流程已结束。"
        await emit(ws_var.get(), {
            "type": "assistant_message",
            "conversation_id": inst.conversation_id,
            "role": "main",
            "speaker": "main",
            "content": content,
        })
    except Exception as e:
        logger.warning("技能终态通知推送失败（instance=%s）: %s", instance_id, e)


class SkillStartTool(Tool):
    name = "skill_start"
    description = (
        "显式激活技能（skill_id 必须在技能注册表；激活后才取得顶层控制权，"
        "未激活 Skill 时保持 Solo）。返回实例与初始状态。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string", "description": "技能 ID（collaboration-workflow 等）"},
            "slots": {"type": "object", "description": "初始槽位（可选）"},
            "conversation_id": {"type": "string", "description": "会话 ID（可选；缺省取当前编排上下文）"},
        },
        "required": ["skill_id"],
    }
    permissions = {"read"}
    idempotent = False

    async def execute(self, **kwargs) -> ToolResult:
        conv = _conv_id(kwargs)
        skill_id = kwargs.get("skill_id")
        if not conv:
            return ToolResult(success=False, message="skill_start 缺少 conversation_id")
        if not skill_id:
            return ToolResult(success=False, message="skill_start 缺少 skill_id")
        try:
            inst = _runtime().start(conv, str(skill_id), kwargs.get("slots") or {})
            return ToolResult(
                success=True,
                message=f"技能 {skill_id} 已激活（实例 {inst.instance_id}，状态 {inst.state}）",
                data={"instance_id": inst.instance_id, "skill_id": skill_id,
                      "state": inst.state, "revision": inst.revision,
                      "definition_version": inst.definition_version},
            )
        except Exception as e:
            return ToolResult(success=False, message=f"技能激活失败: {e}")


class SkillTransitionTool(Tool):
    name = "skill_transition"
    description = (
        "请求技能状态转移（event_id 幂等 + expected_revision 乐观锁 + 合法边 + guard 门控）。"
        "event_id 缺省自动生成；risky 转移需先 skill_confirm 两阶段确认。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "instance_id": {"type": "string", "description": "技能实例 ID"},
            "to": {"type": "string", "description": "目标状态"},
            "event_id": {"type": "string", "description": "事件幂等键（可选，缺省自动生成）"},
            "payload": {"type": "object", "description": "事件负载（tool_result / user_decision 等）"},
            "facts": {"type": "object", "description": "事实上下文（槽位外的事实字段）"},
            "user_decision": {"type": "string", "description": "用户明确决定（confirm / abort / correct …）"},
            "expected_revision": {"type": "integer", "description": "期望实例 revision（乐观锁）"},
        },
        "required": ["instance_id", "to"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        inst_id = _inst_id(kwargs)
        to = kwargs.get("to")
        if not inst_id or not to:
            return ToolResult(success=False, message="skill_transition 需要 instance_id 与 to")
        try:
            r = _runtime().transition(
                instance_id=str(inst_id),
                event_id=str(kwargs.get("event_id") or uuid.uuid4().hex),
                to=str(to),
                payload=kwargs.get("payload") or {},
                facts=kwargs.get("facts") or {},
                user_decision=kwargs.get("user_decision"),
                expected_revision=kwargs.get("expected_revision"),
            )
            if r.get("ok") and r.get("status") in ("done", "aborted"):
                from backend.core import temp_manifest

                temp_manifest.purge_run_temp_ws(str(inst_id))
                await _notify_terminal(str(inst_id))
            return ToolResult(success=bool(r.get("ok")), message=r.get("reason") or (
                f"状态转移{'成功' if r.get('ok') else '被拒绝'}: {r}"), data=r)
        except Exception as e:
            return ToolResult(success=False, message=f"状态转移失败: {e}")


class SkillConfirmTool(Tool):
    name = "skill_confirm"
    description = "两阶段确认回复（approved / rejected），仅对 transition_pending 实例生效。"
    parameters = {
        "type": "object",
        "properties": {
            "instance_id": {"type": "string"},
            "decision": {"type": "string", "enum": ["approved", "rejected"]},
            "event_id": {"type": "string", "description": "事件幂等键（可选，缺省自动生成）"},
        },
        "required": ["instance_id", "decision"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        inst_id = _inst_id(kwargs)
        decision = kwargs.get("decision")
        if not inst_id or decision not in ("approved", "rejected"):
            return ToolResult(success=False, message="skill_confirm 需要 instance_id 与 decision(approved/rejected)")
        try:
            r = _runtime().confirm(
                instance_id=str(inst_id),
                event_id=str(kwargs.get("event_id") or uuid.uuid4().hex),
                decision=str(decision),
            )
            if r.get("ok") and r.get("status") in ("done", "aborted"):
                await _notify_terminal(str(inst_id))
            return ToolResult(success=bool(r.get("ok")), message=r.get("reason") or str(r), data=r)
        except Exception as e:
            return ToolResult(success=False, message=f"确认失败: {e}")


class SkillAbortTool(Tool):
    name = "skill_abort"
    description = "中止技能实例（记录原因；终态实例拒绝）。"
    parameters = {
        "type": "object",
        "properties": {
            "instance_id": {"type": "string"},
            "reason": {"type": "string", "description": "中止原因（可选）"},
            "event_id": {"type": "string", "description": "事件幂等键（可选，缺省自动生成）"},
        },
        "required": ["instance_id"],
    }
    permissions = {"read"}
    idempotent = False

    async def execute(self, **kwargs) -> ToolResult:
        inst_id = _inst_id(kwargs)
        if not inst_id:
            return ToolResult(success=False, message="skill_abort 缺少 instance_id")
        try:
            r = _runtime().abort(
                instance_id=str(inst_id),
                event_id=str(kwargs.get("event_id") or uuid.uuid4().hex),
                reason=str(kwargs.get("reason") or ""),
            )
            if r.get("ok") and r.get("status") == "aborted":
                from backend.core import temp_manifest

                temp_manifest.purge_run_temp_ws(str(inst_id))
                await _notify_terminal(str(inst_id))
            return ToolResult(success=bool(r.get("ok")), message=r.get("reason") or str(r), data=r)
        except Exception as e:
            return ToolResult(success=False, message=f"中止失败: {e}")


class SkillStatusTool(Tool):
    name = "skill_status"
    description = "只读当前技能/状态/槽位（前端快照恢复用）。"
    parameters = {
        "type": "object",
        "properties": {
            "conversation_id": {"type": "string", "description": "会话 ID（可选；缺省取当前编排上下文）"},
        },
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        conv = _conv_id(kwargs)
        if not conv:
            return ToolResult(success=False, message="skill_status 缺少 conversation_id")
        try:
            r = _runtime().status(str(conv))
            return ToolResult(success=True, message="" if r.get("active") else "当前无激活技能", data=r)
        except Exception as e:
            return ToolResult(success=False, message=f"状态查询失败: {e}")


class SkillConsultTool(Tool):
    name = "skill_consult"
    description = (
        "在当前技能实例内创建咨询（v1 §7）：caller 等待 answer_role 回答，"
        "回答经聊天或本工具回写；不创建新顶层 Skill，不释放控制权。"
        "仅当 Skill 包声明 consultation.enabled=true 时可用。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "instance_id": {"type": "string", "description": "技能实例 ID"},
            "question": {"type": "string", "description": "咨询问题（≤4000 字符）"},
            "answer_role": {"type": "string", "description": "回答角色（可选；缺省用包声明 answer_role）"},
            "caller_role": {"type": "string", "description": "发起角色（可选；缺省用当前阶段角色）"},
            "event_id": {"type": "string", "description": "幂等键（可选，缺省自动生成；即 consultation_id）"},
        },
        "required": ["instance_id", "question"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        inst_id = _inst_id(kwargs)
        question = str(kwargs.get("question") or "").strip()
        if not inst_id or not question:
            return ToolResult(success=False, message="skill_consult 需要 instance_id 与 question")
        try:
            r = _runtime().create_consultation(
                instance_id=str(inst_id),
                event_id=str(kwargs.get("event_id") or uuid.uuid4().hex),
                question=question,
                answer_role=str(kwargs.get("answer_role") or ""),
                caller_role=str(kwargs.get("caller_role") or ""),
            )
            return ToolResult(success=bool(r.get("ok")),
                              message=r.get("error") or (
                                  "咨询已创建，等待回答" if r.get("ok") else str(r)),
                              data=r)
        except Exception as e:
            return ToolResult(success=False, message=f"创建咨询失败: {e}")


class SkillListTool(Tool):
    name = "skill_list"
    description = (
        "列出全部已注册技能（含内置与用户技能），返回 skill_id、显示名、描述、"
        "触发词与禁用态。当用户以显示名称指代技能（如『修改《小说创作采访与规划》"
        "这个技能』）而需要准确 skill_id 时，先用本工具按显示名反查 ID，"
        "禁止凭显示名猜测 skill_id。"
    )
    parameters = {"type": "object", "properties": {}}
    permissions = {"read"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        try:
            from backend.skill_engine.service import get_skill_service
            r = get_skill_service().list_skills()
        except Exception as e:
            return ToolResult(success=False, message=f"技能清单查询失败: {e}")
        if not r.get("ok"):
            return ToolResult(success=False, message=str(r.get("error") or r))
        skills = [
            {k: s[k] for k in ("id", "name", "description", "version",
                               "kind", "origin", "disabled", "triggers")}
            for s in r.get("skills", [])
        ]
        lines = "\n".join(
            f"- {s['id']}｜{s['name']}｜{s.get('kind', '')}｜"
            f"{'已禁用' if s.get('disabled') else '可用'}｜{s.get('description', '')}"
            for s in skills
        )
        return ToolResult(
            success=True,
            message=f"共 {len(skills)} 个技能（格式：skill_id｜显示名｜类型｜状态｜描述）:\n{lines}",
            data={"skills": skills, "load_errors": r.get("load_errors", [])},
        )


class SkillGetTool(Tool):
    name = "skill_get"
    description = (
        "查询单个技能包详情：显示名、版本、描述、触发词、协作流程阶段表"
        "（阶段/类型/执行角色/验收角色/停靠）与任务验收声明。"
        "skill_id 必须准确（先用 skill_list 按显示名反查，禁止凭显示名猜测）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string", "description": "技能包 ID"},
        },
        "required": ["skill_id"],
    }
    permissions = {"read"}
    idempotent = True

    async def execute(self, skill_id: str = "", **kwargs) -> ToolResult:
        from backend.skill_engine.service import get_skill_service

        try:
            svc = get_skill_service()
        except Exception as e:
            return ToolResult(success=False, message=f"技能服务不可用: {e}")
        d = svc.registry.get(skill_id)
        if d is None:
            return ToolResult(success=False, message=f"未知技能: {skill_id}")
        info = {"skill_id": d.skill_id, "name": d.name, "version": d.version,
                "description": d.description, "triggers": list(d.triggers),
                "turn_handler": d.turn_handler, "package_dir": d.package_dir,
                "origin": svc.registry.origin(skill_id)}
        fa = getattr(d, "final_accept", None)
        if fa is not None:
            info["final_accept"] = {"role": getattr(fa, "role", ""),
                                    "exit": getattr(fa, "exit", "")}
        lines = [f"{k}: {v}" for k, v in info.items()]
        if (d.turn_handler or "") == "collaboration":
            from backend.collaboration.flow import parse_flow

            stages, _body, err = parse_flow(d)
            if err:
                lines.append(f"flow 解析错误: {err}")
            else:
                lines.append("flow 阶段表:")
                for s in stages:
                    lines.append(
                        f"  - {s.id}｜{s.title}｜{s.stage_type}｜"
                        f"执行:{s.role}｜验收:{s.accept_role}｜"
                        f"停靠:{'是' if s.pause else '否'}")
        return ToolResult(success=True, message="\n".join(lines), data=info)


class SkillCreateTool(Tool):
    name = "skill_create"
    description = (
        "创建用户技能包（把已完成的工作沉淀为可复用技能）：模型只提交语义字段，"
        "宿主负责生成 SKILL.md front matter 与 workflow.json、校验、落盘并注册生效。"
        "workflow 为可选状态机定义（initial/states/slots），guard 操作符白名单："
        "all/one_of/slot_present/slot_equals/turns_gte/user_decision_equals/"
        "tool_result_success/confirmation_approved；workflow 中的 "
        "id/name/version/description 由宿主注入，无需重复填写。"
        "同名包已存在时拒绝覆盖（需用户确认后先删除旧包再创建）；"
        "创建成功后即可用 skill_start 激活。若声明 flow（协作流程型技能），"
        "必须同时提交 turn_handler: collaboration 与 final_accept，roles 需声明参与角色；"
        "流程由 run_flow_turn 按阶段表驱动，阶段可声明 accept_role（验收角色，缺省 expert）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string",
                         "description": "包 ID：小写字母开头，仅小写字母/数字/连字符，2-64 字符"},
            "name": {"type": "string", "description": "显示名"},
            "description": {"type": "string",
                            "description": "一句话描述（模型日后据此判断是否调用该技能）"},
            "instructions": {"type": "string",
                             "description": "Markdown 操作手册正文：何时启动、各阶段做什么、"
                                            "失败如何纠正、停止条件"},
            "version": {"type": "string", "description": "版本号（可选，默认 1.0）"},
            "workflow": {"type": "object",
                         "description": "状态机定义（可选）：{initial, states: {状态名: "
                                        "{final?, allowed_transitions: [{to, guard?, risky?}]}}, "
                                        "slots: [{name, label, type, required?}]}"},
            "triggers": {"type": "array", "items": {"type": "string"},
                         "maxItems": 1,
                         "description": "触发词（可选，最多一个，/关键词 形式）："
                                        "用户消息与触发词完全相等时激活；"
                                        "多个触发词会被拒绝"},
            "roles": {"type": "object",
                      "description": "角色声明（可选）：{角色名: {label?, capabilities?}}"},
            "stages": {"type": "object",
                       "description": "阶段声明（可选）：{阶段名: {role?, context?}}，"
                                      "context 取 shared_main 或 isolated"},
            "default_role": {"type": "string", "description": "默认角色（可选，需在 roles 中声明）"},
            "default_context": {"type": "string",
                                "description": "默认上下文策略（可选：shared_main 或 isolated）"},
            "turn_handler": {"type": "string",
                             "description": "turn 处理器名（可选，不超过 64 字符且无空白）"},
            "flow": {"type": "array",
                     "description": "协作流程型技能阶段表（可选，声明即联动 "
                                    "turn_handler: collaboration）：[{id, title, "
                                    "type: plan|task, role, accept_role?, content?, exit?}]。"
                                    "accept_role 缺省用 expert；需在 roles 中声明"},
            "final_accept": {"type": "object",
                             "description": "任务验收声明（协作流程型技能可选）："
                                            "{role?: 验收角色(缺省 expert), exit: 验收标准}"},
        },
        "required": ["skill_id", "name", "description", "instructions"],
    }
    permissions = {"write"}
    idempotent = False

    async def execute(self, **kwargs) -> ToolResult:
        try:
            from backend.skill_engine.service import get_skill_service
            r = get_skill_service().create_user_skill(kwargs)
        except Exception as e:
            return ToolResult(success=False, message=f"技能创建失败: {e}")
        if not r.get("ok"):
            msg = r.get("message") or str(r)
            if r.get("errors"):
                msg += "；错误明细: " + "; ".join(str(e) for e in r["errors"])
            return ToolResult(success=False, message=msg, data=r)
        msg = f"技能包 {r['id']} 已创建并注册: {r['path']}"
        if r.get("warnings"):
            msg += f"；触发词冲突警告: {r['warnings']}"
        return ToolResult(success=True, message=msg, data=r)


class SkillUpdateTool(Tool):
    name = "skill_update"
    description = (
        "修改已有用户技能包（PATCH 语义：省略的字段保留现值，显式传入才替换该字段；"
        "workflow 传 null 表示移除工作流降级为普通技能，triggers 传空数组清除）。"
        "宿主负责校验、落盘并重新注册，注册失败自动回滚为修改前内容。"
        "内置技能只读；存在活跃实例时拒绝修改（先 skill_abort）；"
        "version 省略沿用当前版本号。修改成功即刻生效。声明或修改 flow 时"
        "（协作流程型技能）确保 turn_handler: collaboration 且 roles 含 expert 等参与角色，"
        "否则校验失败（fail-closed）；必要时需同步修改对应工具/引擎行为。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string",
                         "description": "要修改的包 ID（必须已是注册的用户技能）"},
            "name": {"type": "string", "description": "显示名（可选，省略保留现值）"},
            "description": {"type": "string",
                            "description": "一句话描述（可选，省略保留现值）"},
            "instructions": {"type": "string",
                             "description": "Markdown 操作手册正文（可选，省略保留现值；"
                                            "包被手工改动无法解析时必须显式提供）"},
            "version": {"type": "string", "description": "版本号（可选，省略沿用当前）"},
            "workflow": {"type": "object",
                         "description": "状态机定义（可选；省略保留现有，传 null 移除）"},
            "triggers": {"type": "array", "items": {"type": "string"},
                         "maxItems": 1,
                         "description": "触发词（可选，最多一个；省略保留现有，"
                                        "传空数组清除；多个触发词会被拒绝）"},
            "roles": {"type": "object",
                      "description": "角色声明（可选；省略保留现有，传 null 清除）"},
            "stages": {"type": "object",
                       "description": "阶段声明（可选；省略保留现有，传 null 清除）"},
            "default_role": {"type": "string",
                             "description": "默认角色（可选；省略保留现有，传空串清除）"},
            "default_context": {"type": "string",
                                "description": "默认上下文策略（可选；省略保留现有，传空串清除）"},
            "turn_handler": {"type": "string",
                             "description": "turn 处理器名（可选；省略保留现有，传空串清除）"},
            "flow": {"type": "array",
                     "description": "协作流程型技能阶段表（可选；省略保留现有，"
                                     "传空数组清除）：[{id, title, type: plan|task, role, "
                                     "accept_role?, content?, exit?}]"},
            "final_accept": {"type": "object",
                             "description": "任务验收声明（可选；省略保留现有，"
                                            "传空对象清除）：{role?, exit}"},
        },
        "required": ["skill_id"],
    }
    permissions = {"write"}
    idempotent = False

    async def execute(self, **kwargs) -> ToolResult:
        try:
            from backend.skill_engine.service import get_skill_service
            r = get_skill_service().update_user_skill(kwargs)
        except Exception as e:
            return ToolResult(success=False, message=f"技能修改失败: {e}")
        if not r.get("ok"):
            msg = r.get("message") or str(r)
            if r.get("errors"):
                msg += "；错误明细: " + "; ".join(str(e) for e in r["errors"])
            return ToolResult(success=False, message=msg, data=r)
        msg = f"技能包 {r['id']} 已修改并重新注册: {r['path']}"
        if r.get("warnings"):
            msg += f"；触发词冲突警告: {r['warnings']}"
        return ToolResult(success=True, message=msg, data=r)


class SkillDeleteTool(Tool):
    name = "skill_delete"
    description = (
        "删除指定用户技能包（删除后不可恢复；内置技能只读；"
        "存在活跃实例时拒绝，需先 skill_abort）。"
        "执行前必须获得用户明确确认。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string", "description": "技能包 ID"},
        },
        "required": ["skill_id"],
    }
    permissions = {"write"}
    idempotent = False

    async def execute(self, skill_id: str = "", **kwargs) -> ToolResult:
        from backend.skill_engine.service import get_skill_service

        try:
            r = get_skill_service().delete_user_skill(skill_id)
        except Exception as e:
            return ToolResult(success=False, message=f"技能删除失败: {e}")
        if not r.get("ok"):
            return ToolResult(success=False,
                              message=str(r.get("message") or r), data=r)
        return ToolResult(success=True, message=f"技能包 {skill_id} 已删除",
                          data=r)


def register_skill_tools() -> None:
    from backend.tools import tool_registry

    for tool in (SkillListTool(), SkillStartTool(), SkillTransitionTool(),
                 SkillConfirmTool(), SkillAbortTool(), SkillStatusTool(),
                 SkillConsultTool(), SkillGetTool(), SkillCreateTool(),
                 SkillUpdateTool(), SkillDeleteTool()):
        if tool_registry.get(tool.name) is None:
            tool_registry.register(tool)
