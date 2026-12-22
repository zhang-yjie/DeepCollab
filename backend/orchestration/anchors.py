"""orchestration/anchors.py — 锚点通道注册表（§4.1/§4.4 五要素抽象）。

锚点通道 = 「模型→系统」能力接口，统一五要素：id / schema / guard / execute / events。
- schema：工具参数定义——注册后自动出现在模型工具列表（description 即说明书）
- guard：护栏检查（计数/深度/权限/频控），不通过直接拒绝（0 token）
- execute：系统机械动作（0 token 优先）
- events：进度/结果事件，遵循 `anchor_<id>_*` 命名
- 回填骨架：{success, summary, guard_info}——模型侧无需特判

实现状态（迭代 2）：
- ✅ delegate（§6.2 委派：专家出计划/临时工执行，深度 ≤2 跳）
- ✅ request_confirm（§4.2 计划确认：用户 gate）
- ⏳ request_review / run_mechanical_tests（迭代 4）

AnchorTool 把已实现锚点桥接为 role_runner 可执行的普通工具——锚点在工具列表里以
工具形态出现，模型直接 tool_calls 调用（§4.4「注册后自动出现在模型工具列表」）。
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


def _expose_name(name: str) -> str:
    from backend.tools.base import expose_tool_name

    return expose_tool_name(name)


@dataclass
class AnchorSpec:
    """单个锚点通道的五要素 + 实现状态。"""

    id: str                                   
    schema: dict                              
    guard: Optional[Callable] = None          
    execute: Optional[Callable] = None        
    events: list = field(default_factory=list)  
    implemented: bool = False                 
    description: str = ""                     

    def get_openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": _expose_name(self.id),
                "description": self.description,
                "parameters": self.schema,
            },
        }


class AnchorRegistry:
    """锚点通道中央注册表。"""

    def __init__(self):
        self._anchors: dict[str, AnchorSpec] = {}

    def register(self, spec: AnchorSpec) -> None:
        self._anchors[spec.id] = spec
        logger.info("anchor registered: %s (implemented=%s)", spec.id, spec.implemented)

    def get(self, anchor_id: str) -> Optional[AnchorSpec]:
        if not anchor_id:
            return None
        spec = self._anchors.get(anchor_id)
        if spec is not None:
            return spec
        from backend.tools.base import strip_tool_prefix

        bare = strip_tool_prefix(anchor_id)
        return self._anchors.get(bare) if bare != anchor_id else None

    def list_ids(self) -> list[str]:
        return list(self._anchors.keys())

    def list_openai_schemas(self) -> list[dict]:
        """已实现通道的 schema（注册后自动出现在模型工具列表，§4.4）。"""
        return [s.get_openai_schema() for s in self._anchors.values() if s.implemented]

    def implemented_ids(self) -> list[str]:
        return [s.id for s in self._anchors.values() if s.implemented]

    async def call(self, anchor_id: str, state, ctx, args: dict) -> dict:
        """执行通道：guard → stats → events → execute → 回填骨架。"""
        spec = self.get(anchor_id)
        if spec is None:
            return {"success": False, "summary": f"未知锚点通道: {anchor_id}", "guard_info": {}}
        anchor_id = spec.id
        if not spec.implemented or spec.execute is None:
            return {
                "success": False,
                "summary": f"锚点通道 {anchor_id} 尚未实现（迭代骨架），请勿调用",
                "guard_info": {},
            }

        from backend.orchestration.emit import emit

        
        stats = getattr(state, "anchor_stats", None)
        if stats is not None:
            stats[anchor_id] = stats.get(anchor_id, 0) + 1

        try:
            await emit(ctx.websocket, {
                "type": f"anchor_{anchor_id}_start",
                "conversation_id": state.conv_id,
            })
        except Exception:
            pass

        
        guard_info: dict = {}
        if spec.guard is not None:
            try:
                ok, reason = await spec.guard(state, ctx, args)
                guard_info = {"ok": ok, "reason": reason}
                if not ok:
                    try:
                        await emit(ctx.websocket, {
                            "type": f"anchor_{anchor_id}_error",
                            "conversation_id": state.conv_id,
                            "guard_reason": reason,
                        })
                    except Exception:
                        pass
                    return {"success": False, "summary": reason, "guard_info": guard_info}
            except Exception as e:
                logger.exception("anchor %s guard failed: %s", anchor_id, e)
                return {"success": False, "summary": f"护栏检查异常: {e}", "guard_info": {"ok": False, "reason": str(e)}}

        try:
            result = await spec.execute(state, ctx, args)
        except Exception as e:
            logger.exception("anchor %s execute failed: %s", anchor_id, e)
            try:
                await emit(ctx.websocket, {
                    "type": f"anchor_{anchor_id}_error",
                    "conversation_id": state.conv_id,
                    "error": str(e)[:200],
                })
            except Exception:
                pass
            return {"success": False, "summary": f"执行异常: {e}", "guard_info": guard_info}

        
        if isinstance(result, dict):
            result.setdefault("success", True)
            result.setdefault("summary", "")
            result.setdefault("guard_info", guard_info)
        try:
            await emit(ctx.websocket, {
                "type": f"anchor_{anchor_id}_done",
                "conversation_id": state.conv_id,
            })
        except Exception:
            pass
        return result


anchor_registry = AnchorRegistry()


class AnchorTool:
    """已实现锚点通道 → role_runner 可执行的普通工具桥接（§4.4）。

    role_runner 工具循环经 tool_registry 调本工具，execute 委托 anchor_registry.call；
    state/ctx 从 fsm step() 设置的 ContextVar（fsm_state_var/fsm_ctx_var）读取。
    鸭子类型（name/description/parameters/get_openai_schema/execute），不继承 Tool
    以避免 anchors ↔ tools 包初始化循环导入。
    """

    def __init__(self, spec: AnchorSpec):
        self._spec = spec
        self.name = spec.id
        self.description = spec.description
        self.parameters = spec.schema
        self.permissions = {"read"}
        self.idempotent = True

    def get_openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": _expose_name(self.name),
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def execute(self, **kwargs) -> Any:
        from backend.tools.base import ToolResult
        from backend.core.context import fsm_state_var, fsm_ctx_var

        state = fsm_state_var.get()
        ctx = fsm_ctx_var.get()
        if state is None or ctx is None:
            return ToolResult(success=False, message="锚点工具缺少编排上下文（fsm step 未设置）")
        
        args = {k: v for k, v in kwargs.items() if not k.startswith("__")}
        result = await anchor_registry.call(self._spec.id, state, ctx, args)
        return ToolResult(
            success=bool(result.get("success")),
            message=result.get("summary", ""),
            data=result,
        )


def register_implemented_anchors_to_tools() -> list:
    """把已实现锚点注册进 tool_registry（模型工具列表可见）。

    在 tools/__init__.py 导入时调用一次；锚点通道与工具一一对应。
    """
    from backend.tools import tool_registry

    added = []
    for spec in anchor_registry._anchors.values():
        if spec.implemented and tool_registry.get(spec.id) is None:
            tool_registry.register(AnchorTool(spec))
            added.append(spec.id)
    return added




_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


async def _guard_not_implemented(state, ctx, args):
    return False, "该锚点通道为迭代骨架，尚未实现"




async def _delegate_guard(state, ctx, args):
    """delegate 锚点护栏（§6.2/§12#17 + 12 号设计 §7.1 委派能力图）：深度 + 角色 + 用途 + goal 非空。

    - 全局嵌套上限 2 跳（depth=委派跳数，大哥=0）；
    - 主链路（subtask_role_var=""）：可委派 expert/worker/inspector；
      **不能委派 subtask（临时工只能被 worker 调，12 号设计 §7.1 能力图）**；
      v3.63：solo 模式限制随模式机制退役删除（模式不再区分）；
    - 子会话内（worker/inspector 子会话）：仅可再委派 1 层，且只能委派临时工
      （subtask）或评审员（inspector，**仅限多模态识图 vision**——12 号设计 §7.1
      原则 1「评审权上收」：验收评审是质量决策，worker 无权让评审员验收自己的活，
      review 用途只由 main 发起；v3.32 能力矩阵的「评审/多模态识图」收窄为仅 vision）；
      临时工/专家为终端，工具层不暴露 delegate（_all_tools_schemas），guard 双保险。
    """
    from backend.orchestration.delegate import delegate_depth_var, subtask_role_var, DEEP_LIMIT
    from backend.core.prompt_registry import role_display_name

    _cfg = getattr(ctx, "config", None)

    def _rn(key: str) -> str:
        return role_display_name(key, _cfg)

    depth = delegate_depth_var.get()
    if depth >= DEEP_LIMIT:
        return False, f"委派嵌套深度超限（{depth} ≥ {DEEP_LIMIT} 跳，§12#17）"
    role = args.get("role") or "expert"
    if role not in ("expert", "worker", "subtask", "inspector"):
        return False, f"未知委派角色 {role}（支持 expert/worker/subtask/inspector）"
    purpose = (args.get("purpose") or "").strip()
    caller_role = subtask_role_var.get()
    if caller_role:
        
        
        if caller_role not in ("worker", "inspector"):
            return False, f"{caller_role} 为终端角色，不可再委派（§12#17）"
        if role not in ("subtask", "inspector"):
            return False, f"子会话内（{_rn('worker')}/{_rn('inspector')}）仅可再委派{_rn('subtask')}（subtask）或{_rn('inspector')}（inspector），不能委派 {role}（§12#17）"
        
        
        
        if role == "inspector" and purpose != "vision":
            if not purpose:
                return False, (f"评审权上收（12 号设计 §7.1 原则 1）：{_rn('worker')}/{_rn('inspector')}委派{_rn('inspector')}仅限多模态识图"
                               "（purpose=\"vision\"）——评审验收只能由"
                               f"{_rn('main')}发起，请传 purpose=\"vision\" 重试")
            return False, (f"评审权上收（12 号设计 §7.1 原则 1）：{_rn('worker')}/{_rn('inspector')}委派{_rn('inspector')}仅限多模态识图"
                           f"（purpose=vision），收到 purpose={purpose!r}——评审验收只能由{_rn('main')}发起")
    elif role == "subtask":
        
        
        
        return False, (f"{_rn('main')}不能直接委派{_rn('subtask')}（能力图：subtask 只能被 worker 调）"
                       f"——请先委派 worker，由{_rn('worker')}子会话内再派{_rn('subtask')}")
    if not (args.get("goal") or "").strip():
        return False, "委派 goal 不能为空"
    
    
    
    
    max_iters = ((getattr(ctx, "config", None) or {}).get("guards", {}) or {}).get(
        "max_delegate_iters", 10)
    stats = getattr(state, "anchor_stats", None) or {}
    if stats.get("delegate", 0) > max_iters:
        logger.warning(
            "delegate guard: conv=%s 委派总次数 %d 超上限 %d → 拒绝",
            getattr(state, "conv_id", "?"), stats.get("delegate", 0), max_iters,
        )
        return False, f"委派总次数已达上限（{max_iters} 次，§6.3），拒绝继续委派——请直接执行或换策略"
    return True, ""


async def _delegate_execute(state, ctx, args):
    from backend.orchestration.delegate import run_delegate

    return await run_delegate(state, ctx, args)


anchor_registry.register(AnchorSpec(
    id="delegate",
    description=(
        "将任务委派给独立子会话（§6.2）：expert={role:expert}出计划（返回需求确认书 + plan_list + assumptions）；"
        "worker={role:worker}执行子任务（多任务并行/体力活分工）；inspector={role:inspector}（**{role:main}**用于评审验收或图片等"
        "多模态识图；{role:worker}/{role:inspector}子会话内仅限多模态识图——评审权上收，12 号设计 §7.1 原则 1）；"
        "subtask={role:subtask}执行原子任务（**仅限 worker/inspector 子会话内委派**，{role:main}不能直接调{role:subtask}）。"
        "子会话上下文独立（§5.2 隔离），摘要回填 ≤600 字符；嵌套深度 ≤2 跳（§12#17）。"
    ),
    schema={
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "委派目标：expert=任务需求说明（含已知约束）；worker/subtask=动词开头的具体行动指令（原子化）；inspector=识图请求（多模态内容处理，子会话内必须 purpose=vision）"},
            "role": {"type": "string", "enum": ["expert", "worker", "subtask", "inspector"], "description": "被委派角色（默认 expert）。可委派 expert 出计划；**不能委派 subtask（{role:subtask}只能被 worker 子会话内调用）**；子会话内（{role:worker}/{role:inspector}）可再委派{role:subtask}（subtask）或{role:inspector}（inspector，**仅限多模态识图，须传 purpose=vision**——评审权上收，原则 1）"},
            "purpose": {"type": "string", "enum": ["plan", "subtask", "review", "vision"], "description": "委派用途（12 号设计 §7.1 用途维度表）：plan=制定计划/评审计划；subtask=大文件/多文件阅读、并行任务；review=评审/验收；vision=多模态识图。缺省按角色推断（expert→plan、worker/subtask→subtask、inspector→review）。**子会话内（{role:worker}/{role:inspector}）委派{role:inspector}仅限 vision**（评审权上收，原则 1）"},
            "known": {"type": "array", "items": {"type": "string"}, "description": "已确认的约束（§5.1 交接包）"},
            "unknown": {"type": "array", "items": {"type": "string"}, "description": "需要确认的点（§5.1 交接包）"},
            "context_brief": {"type": "string", "description": "上下文摘要（≤20000 字符，§5.1）"},
        },
        "required": ["goal"],
    },
    guard=_delegate_guard,
    execute=_delegate_execute,
    events=["anchor_delegate_start", "anchor_delegate_done", "anchor_delegate_error"],
    implemented=True,
))




async def _request_confirm_execute(state, ctx, args):
    from backend.orchestration.emit import emit
    from backend.orchestration.state import Gate

    message = args.get("message") or ""
    state.gate = Gate.WAIT_CONFIRM
    confirm_type = args.get("confirm_type") or "plan"
    requirement = (state.requirement_confirm or {}).get("content") or ""
    try:
        await emit(ctx.websocket, {
            "type": "plan_confirm_request",
            "conversation_id": state.conv_id,
            "message": message,
            "requirement_confirm": requirement,
            "plan_list": getattr(state, "plan_list", []),
            "mode": state.mode,
            "confirm_type": confirm_type,
        })
    except Exception:
        pass
    return {"success": True, "summary": "已向用户发起确认，等待用户响应", "message": message}


anchor_registry.register(AnchorSpec(
    id="request_confirm",
    description=(
        "向用户发起确认（v3.41 确认聊天化：确认内容作为正文消息展示，无独立卡片）："
        "展示需求确认书 + plan_list + 模式告知，进入用户 gate（wait_confirm），"
        "用户响应回注后继续。"
    ),
    schema={
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "展示给用户的确认内容"},
            "confirm_type": {"type": "string", "enum": ["plan", "decision"], "description": "确认类型（默认 plan）"},
        },
        "required": ["message"],
    },
    guard=None,
    execute=_request_confirm_execute,
    events=["anchor_request_confirm_start", "anchor_request_confirm_done", "anchor_request_confirm_error"],
    implemented=False,
))






def build_review_input(state, kind: str, ctx=None) -> str:
    """组装评审输入包：plan → 需求确认书 + plan_text + test_list；
    deliverable → deliverables + test_list。只从 state 结构化字段取，不拼接历史消息（§5.2 隔离）。

    迭代 10（v3.15，详细设计 05 §3.6）：deliverable 评审侧复用——交付物文件路径命中
    会话 reading_notes 时，注入对应消化产物（摘要/要点卡，非执行细节，§4-P2-3 明确可注入）；
    评审一次制不破坏（下钻是评审员内部工具调用，不是新评审）。
    """
    parts = []
    if kind == "plan":
        req = (getattr(state, "requirement_confirm", None) or {}).get("content") or ""
        if req:
            parts.append(f"## 需求确认书\n{req}")
        plan_list = getattr(state, "plan_list", []) or []
        if plan_list:
            parts.append(f"## 计划文本（plan_list）\n{json.dumps(plan_list, ensure_ascii=False, indent=1)}")
    else:  
        deliverables = getattr(state, "deliverables", []) or []
        if deliverables:
            parts.append(f"## 交付物清单\n{json.dumps(deliverables, ensure_ascii=False, indent=1)}")
        _append_review_reading_notes(parts, deliverables, ctx)
    test_list = getattr(state, "test_list", []) or []
    if test_list:
        parts.append(f"## 机械测试列表（test_list）\n{json.dumps(test_list, ensure_ascii=False, indent=1)}")
    return "\n\n".join(parts)


def _append_review_reading_notes(parts: list, deliverables: list, ctx=None) -> None:
    """交付物评审输入包注入 reading_notes（迭代 10 v3.15，详细设计 05 §3.6）。

    匹配：交付物路径（绝对/相对）的 basename 命中任一 reading_notes.file 的 basename。
    注入内容 = 阅读笔记（消化产物），原文/分批过程不回填。
    """
    if ctx is None or not deliverables:
        return
    try:
        notes = ctx.memory.get_reading_notes(ctx.conv_id) or []
    except Exception:
        return
    if not notes:
        return
    import os as _os

    deliver_bases = set()
    for d in deliverables:
        if isinstance(d, str) and d.strip():
            deliver_bases.add(_os.path.basename(d.strip().rstrip("/\\")))
    matched = []
    for item in notes:
        if not isinstance(item, dict):
            continue
        note_file = str(item.get("file") or "")
        if _os.path.basename(note_file) in deliver_bases and (item.get("notes") or "").strip():
            matched.append(
                f"- {note_file}（策略 {item.get('strategy', '')}，{item.get('batches', 1)} 批）：\n{item['notes']}"
            )
    if matched:
        parts.append(
            "## 交付物阅读笔记（reading_notes，大文档消化产物）\n" + "\n\n".join(matched)
        )


_VERDICT_OUTPUT_GUIDE = (
    "\n\n## 输出要求（严格执行）\n"
    "完成评审后，输出且仅输出一个 JSON 对象（不要输出其它内容）：\n"
    '{"verdict": "pass|fail", "issues": ["问题 1", "问题 2"], "suggestions": ["建议 1"]}\n'
    "要求：\n"
    "- verdict 只能是 pass 或 fail（fail 时必须给出 issues）；\n"
    "- issues/suggestions 为字符串数组，具体、可执行；\n"
    "- 不要输出评审推理过程，只输出 JSON 本身。"
)


def parse_verdict(text: str) -> dict:
    """解析评审员 verdict JSON：{verdict, issues, suggestions}。失败返回空结构。"""
    empty = {"verdict": "", "issues": [], "suggestions": []}
    if not text:
        return empty
    candidates = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text):
        candidates.append(m.group(1))
    candidates.append(text)
    for cand in candidates:
        try:
            data = json.loads(cand.strip())
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        verdict = (data.get("verdict") or "").strip().lower()
        if verdict not in ("pass", "fail"):
            continue
        
        from backend.orchestration.schema_check import validate_verdict

        checked, verr = validate_verdict(data)
        if verr:
            continue
        return checked
    return empty


async def _request_review_guard(state, ctx, args):
    """评审护栏（§7.1/§12#16）：kind 合法 + target 非空 + 机械计数（同一 kind+target ≤1 次）。"""
    kind = args.get("kind") or ""
    target = (args.get("target") or "").strip()
    if kind not in ("plan", "deliverable"):
        return False, f"评审类型 {kind} 不合法（支持 plan/deliverable）"
    if not target:
        return False, "评审对象 target 不能为空"
    review_max = ((getattr(ctx, "config", None) or {}).get("guards", {}) or {}).get("review_max_count", 1)
    counter = getattr(state, "review_counter", None) or {}
    key = f"{kind}:{target}"  
    if counter.get(key, 0) >= review_max:
        return False, (
            f"评审一次制（§7.1/§12#16）：{kind}:{target} 已评审过 {counter.get(key, 0)} 次"
            f"（上限 {review_max} 次），再次调用直接拒绝——请基于已有 verdict 修订或继续执行"
        )
    return True, ""


async def _request_review_execute(state, ctx, args):
    """评审执行（§7.3 评审员=子任务）：组装评审输入包 → inspector 子会话 → verdict 落盘。

    评审输入包 = 需求确认书 + plan_text + deliverables + test_list，不含执行过程细节（§5.1）；
    verdict 落盘为唯一证据（plan_review_verdicts / deliver_review_verdict，§14.2），
    机械计数在成功产出 verdict 后 +1（子会话失败不计数，允许重试，§7.1 语义）。
    """

    from backend.orchestration.emit import emit
    from backend.orchestration.delegate import _summary_600

    kind = args.get("kind") or "plan"
    target = (args.get("target") or "").strip()

    input_pack = build_review_input(state, kind, ctx)
    if not input_pack:
        return {"success": False, "summary": f"评审输入包为空（{kind}），请先产出计划/交付物再评审"}

    goal = (
        f"请评审以下内容（评审对象：{target}）：\n\n{input_pack}"
        f"\n\n要求：先通读交付物/计划（大文件可委派临时工读后回摘要，§7.3），"
        f"再给出 verdict。{_VERDICT_OUTPUT_GUIDE}"
    )

    
    from backend.tools.delegation import delegation_service
    tool = delegation_service.subtask_tool()
    result = await tool.execute(
        role="inspector",
        goal=goal,
        __workspace__=getattr(ctx, "workspace", "") or "",
    )
    if not result.success or not (isinstance(result.data, dict) and result.data.get("result")):
        return {
            "success": False,
            "summary": _summary_600(result.message or "评审子会话执行失败"),
            "guard_info": {},
        }

    parsed = parse_verdict(result.data.get("result") or "")
    if not parsed["verdict"]:
        return {
            "success": False,
            "summary": "评审员未返回合法 verdict（JSON 解析失败），可重试评审",
            "guard_info": {},
        }

    
    counter = getattr(state, "review_counter", None)
    if counter is None:
        counter = {}
        state.review_counter = counter
    key = f"{kind}:{target}"
    counter[key] = counter.get(key, 0) + 1

    
    
    verdict_row = {
        "target": target,
        "kind": kind,
        "verdict": parsed["verdict"],
        "issues": parsed["issues"],
        "suggestions": parsed["suggestions"],
    }
    if kind == "plan":
        verdicts = list(getattr(state, "plan_review_verdicts", None) or [])
        verdicts.append(verdict_row)
        state.plan_review_verdicts = verdicts
    else:
        verdicts = list(getattr(state, "deliver_review_verdicts", None) or [])
        verdicts.append(verdict_row)
        state.deliver_review_verdicts = verdicts

    try:
        await emit(ctx.websocket, {
            "type": "review_verdict",
            "conversation_id": state.conv_id,
            "kind": kind,
            "target": target,
            "verdict": parsed["verdict"],
            "issues": parsed["issues"],
            "suggestions": parsed["suggestions"],
        })
    except Exception:
        pass

    summary = _summary_600(
        f"评审完成（{target}）：{parsed['verdict']}"
        + (f"，问题 {len(parsed['issues'])} 项" if parsed["issues"] else "")
    )
    return {
        "success": True,
        "summary": summary,
        "verdict": parsed["verdict"],
        "issues": parsed["issues"],
        "suggestions": parsed["suggestions"],
        "guard_info": {},
    }


anchor_registry.register(AnchorSpec(
    id="request_review",
    schema={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["plan", "deliverable"], "description": "评审类型：plan=计划评审（协作模式专家出计划后）；deliverable=交付物评审（机械测试全过后）"},
            "target": {"type": "string", "description": "评审对象标识（计划文本 / 交付物标识）；同一对象评审恰 1 次，第 2 次调用直接拒绝（§7.1 机械计数）"},
        },
        "required": ["kind", "target"],
    },
    description=(
        "请求评审员（独立子会话）评审计划或交付物（§7.1）：评审一次制——同一交付物 ≤1 次，"
        "第 2 次调用被 0-token 机械拒绝；评审输入包 = 需求确认书 + 计划 + test_list，"
        "不含执行过程细节（§5.1）；verdict 落盘为唯一证据（§14.2）。"
        "计划评审时机：计划确认前；交付物评审时机：机械测试全过后。"
    ),
    guard=_request_review_guard,
    execute=_request_review_execute,
    events=["anchor_request_review_start", "anchor_request_review_done", "anchor_request_review_error"],
    implemented=True,
))



def _normalize_test_list(test_list) -> list[dict]:
    """test_list 条目规范化：[{name, command}]。字符串 → command 本身；dict → name/command/step。"""
    out = []
    for i, item in enumerate(test_list or []):
        if isinstance(item, str):
            out.append({"name": (item[:60] + "…") if len(item) > 60 else item, "command": item})
        elif isinstance(item, dict):
            cmd = item.get("command") or item.get("cmd") or ""
            name = item.get("name") or item.get("step") or (cmd[:60] if cmd else f"test-{i + 1}")
            if cmd:
                out.append({"name": name, "command": cmd})
    return out


async def _tests_guard(state, ctx, args):
    """test_list 缺失兜底（§12#23）+ 超限转确认后的闭环（§12#20）。

    - test_list 缺失 → 拒绝 + 反向提示大哥先 emit；
    - 已超限转用户确认（gate=wait_confirm）后，同轮内模型再调 → 拒绝，
      防 §12#20 转确认后工具循环继续跑测试/重复推确认卡片（review 修复）。
    """
    guards = ((getattr(ctx, "config", None) or {}).get("guards", {}) or {})
    max_loop = guards.get("max_test_loop", 3)
    # v3.77：弹框机制移除——超限即拒绝（不再依赖 wait_confirm gate）
    if (getattr(state, "test_loop_count", 0) or 0) >= max_loop:
        return False, (
            f"机械测试循环已达上限（{max_loop} 次，§12#20）——"
            "请结束本轮（继续修/换策略/终止），不要再次调用本通道"
        )
    test_list = getattr(state, "test_list", None) or []
    if not test_list:
        return False, (
            "test_list 为空：机械测试通道拒绝执行（§7.2/§12#23）——"
            "请大哥先产出 test_list（用户确认后/执行前 emit 一次，探索模式每阶段开始时 emit）再调用本通道"
        )
    return True, ""


async def _tests_execute(state, ctx, args):
    """机械测试（§7.2，0 token）：assertion 逐条执行 → test_result 事件 → test_results 落盘。

    失败计数 test_loop_count+1（全过清零）；超 MAX_TEST_LOOP 仍失败 → 置 gate=wait_confirm
    并推送确认卡片（用户决策：继续修/换策略/终止，§12#20）。
    """
    from backend.orchestration.emit import emit
    from backend.orchestration.assertion import run_assertion_with_fallback
    from backend.orchestration.state import Gate

    guards = ((getattr(ctx, "config", None) or {}).get("guards", {}) or {})
    max_loop = guards.get("max_test_loop", 3)
    workspace = getattr(ctx, "workspace", "") or ""

    items = _normalize_test_list(getattr(state, "test_list", None) or [])
    results = []
    passed_all = True
    for it in items:
        passed, output, _verdict = await run_assertion_with_fallback(it["command"], cwd=workspace or None)
        row = {"name": it["name"], "command": it["command"], "pass": passed, "output": (output or "")[:500]}
        results.append(row)
        passed_all = passed_all and passed
        try:
            await emit(ctx.websocket, {
                "type": "test_result",
                "conversation_id": state.conv_id,
                "name": it["name"],
                "command": it["command"],
                "pass": passed,
                "output": (output or "")[:500],
            })
        except Exception:
            pass

    state.test_results = results
    if passed_all:
        state.test_loop_count = 0
        return {"success": True, "summary": f"机械测试全部通过（{len(results)} 条，0 token）", "results": results}

    state.test_loop_count = (getattr(state, "test_loop_count", 0) or 0) + 1
    fail_n = len([r for r in results if not r["pass"]])
    if state.test_loop_count >= max_loop:
        # v3.77：弹框机制移除——超限不再转 wait_confirm gate，直接返回并提示大哥收尾
        return {
            "success": True,
            "summary": (
                f"机械测试循环已达上限（{max_loop} 次，§12#20）：仍有 {fail_n} 条未通过。"
                "请结束本轮（不要再调用本通道），在正文中向用户说明：继续修 / 换策略 / 终止。"
            ),
            "results": results,
            "test_loop_exceeded": True,
        }
    return {
        "success": False,
        "summary": (
            f"机械测试有 {fail_n} 条未通过（第 {state.test_loop_count}/{max_loop} 轮）"
            "——请修订后重新调用本通道"
        ),
        "results": results,
    }


anchor_registry.register(AnchorSpec(
    id="run_mechanical_tests",
    schema=_EMPTY_SCHEMA,
    description=(
        "机械执行当前 test_list（0 token，assertion fail-closed 白名单，§7.2）："
        "逐条执行并推送 test_result；test_list 缺失时拒绝并提示大哥先 emit（§12#23）；"
        "失败循环上限 MAX_TEST_LOOP=3，超限转用户确认（继续修/换策略/终止，§12#20）。"
    ),
    guard=_tests_guard,
    execute=_tests_execute,
    events=["anchor_run_mechanical_tests_start", "anchor_run_mechanical_tests_done", "anchor_run_mechanical_tests_error"],
    implemented=True,
))


async def _stage_transition_guard(state, ctx, args):
    stage = str((args or {}).get("stage") or "").strip()
    reason = str((args or {}).get("reason") or "").strip()
    if not stage:
        return False, "缺少 stage 参数：传 'next'（推进下一阶段）或要回退到的已完成阶段 id"
    if not reason:
        return False, "缺少 reason 参数：请用一句话说明阶段转移理由"
    if getattr(state, "stage_transition_request", None):
        return False, "本回合已记录一个阶段转移请求，请勿重复调用"
    try:
        from backend.skill_engine.service import get_skill_service
        from backend.collaboration.flow import load_flow_state, parse_flow

        svc = get_skill_service()
        inst = svc.runtime.arbiter.active_instance(state.conv_id)
        if inst is None:
            return False, "当前会话没有进行中的阶段流程，阶段转移请求被拒绝"
        definition = svc.registry.get(inst.skill_id)
        if definition is None:
            return False, f"无法解析技能定义 {inst.skill_id!r}，阶段转移请求被拒绝"
        stages, _body, err = parse_flow(definition)
        if err or not stages:
            return False, f"阶段表解析失败，阶段转移请求被拒绝：{err or '空阶段表'}"
    except Exception as e:
        return False, f"阶段流程上下文解析失败，阶段转移请求被拒绝：{e}"
    if stage == "next":
        return True, ""
    flow = load_flow_state(inst.slots)
    idx = min(flow["stage_index"], len(stages) - 1)
    pos = {s.id: i for i, s in enumerate(stages)}
    if stage not in pos:
        known = "、".join(s.id for s in stages)
        return False, f"未知阶段 id {stage!r}（可选：next，或 {known}）"
    if pos[stage] >= idx:
        return False, (f"阶段 {stage!r} 不是已完成的历史阶段（当前位置第 "
                       f"{idx + 1}/{len(stages)} 个「{stages[idx].title}」），"
                       "推进请传 'next'，回退只能选已完成的阶段")
    return True, ""


async def _stage_transition_execute(state, ctx, args):
    stage = str((args or {}).get("stage") or "").strip()
    reason = str((args or {}).get("reason") or "").strip()
    state.stage_transition_request = {"stage": stage, "reason": reason}
    if stage == "next":
        summary = (f"已记录推进请求（理由：{reason}）。引擎将按完成条件与验收结果裁决，"
                   "通过后自动进入下一阶段。")
    else:
        summary = (f"已记录回退请求（目标阶段 {stage}，理由：{reason}）。"
                   "引擎裁决通过后流程将回退，其后阶段产出标记失效。")
    return {"success": True, "action": "recorded", "stage": stage, "summary": summary}


anchor_registry.register(AnchorSpec(
    id="request_stage_transition",
    schema={
        "type": "object",
        "properties": {
            "stage": {"type": "string",
                      "description": "目标阶段：'next'=推进到下一阶段；或历史某个已完成阶段的 id（回退）"},
            "reason": {"type": "string", "description": "一句话转移理由（路由依据与审计记录）"},
        },
        "required": ["stage", "reason"],
    },
    description=(
        "阶段流转请求（仅阶段流会话有效）：当前阶段内的正常交流不要调用本工具；"
        "仅当判断用户意图是推进下一阶段（stage='next'）或回退到已完成的历史阶段"
        "（stage=该阶段 id）时调用。工具只记录请求，是否转移由引擎按完成条件与"
        "验收结果裁决；被拒绝时按提示继续当前阶段，不要在正文承诺已完成阶段切换。"
    ),
    guard=_stage_transition_guard,
    execute=_stage_transition_execute,
    events=["anchor_request_stage_transition_start",
            "anchor_request_stage_transition_done",
            "anchor_request_stage_transition_error"],
    implemented=True,
))
