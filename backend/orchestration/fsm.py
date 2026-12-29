"""orchestration/fsm.py — Deep Collab 编排层：模式记录 + 锚点通道（§4.1）。

迭代 2（M2 前半）：计划模式调用链端到端（§4.2 计划链）：
- 判①（规则路由器 + 入口守卫机械强制 §3.2/§3.4）：executor_only → solo；
  plan_* → 进计划流程（v3.28 起判档改移植 DeepSeek-Reasonix DecidePlannerRoute，
  不再问 LLM 步骤数——原判①.5 步骤数询问实测 max_tokens=512 思考模式吃满恒回退 solo）
- 计划模式：大哥调 delegate 锚点（role=expert）→ 专家子会话产出计划（§5.1 交接包）
  → 判② 机械确认（§3.3，0 LLM）→ request_confirm 用户 gate
- 用户确认 → 大哥执行 plan_list → 汇报；用户修改 → 带意见重新出计划
- solo：大哥思考-行动-观察 工具循环（可自主委派，§6.1 规则）

流程顺序由模型自决 + skill 引导（§4.1/§12#13），代码只保留机械护栏与用户 gate。
"""

import copy as _copy
import json
import logging
import os
import re
import time
import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional

from backend.orchestration.emit import emit
from backend.orchestration import draft_registry

from backend.orchestration.confirms import get_confirm_handler, register_confirm_handler

from backend.orchestration.state import PipelineState, Gate, compute_collaborators
from backend.orchestration.store import PipelineStore
from backend.orchestration.handlers.analyze import (
    entry_guard,
    extract_plan_list,
    role_has_vision,
)
from backend.core.context import fsm_state_var, fsm_ctx_var
from backend.core.prompt_registry import get_registry, role_display_name
from backend.memory.facts import format_project_facts

logger = logging.getLogger(__name__)




@dataclass
class FsmContext:
    """step() 的上下文参数（由 main.py 构造）。"""

    websocket: Any                                      
    memory: Any                                         
    llm_manager: Any                                    
    config: dict                                        
    conv_id: str                                        
    user_message: str = ""                              
    images: list = field(default_factory=list)          
    files: list = field(default_factory=list)           
    workspace: str = ""                                 
    project_info: Optional[dict] = None                 
    reasoning_effort: str = ""                          
    image_desc: str = ""                                
    skill_definition: Any = None
    skill_instructions: str = ""
    skill_state: str = ""
    skill_instance_id: str = ""
    skill_inline: bool = False
    skill_inline_trigger: str = ""
    skill_inline_request: str = ""
    user_addressee: str = ""
    
    recovered_journal: list = field(default_factory=list)   
    checkpoint_recovered: bool = False                  
    steer_force_done: bool = False                      


@dataclass
class RoleContext:
    """单角色调用的凭证上下文（role_runner 消费）。"""

    role: str
    model: str
    api_key: str
    base_url: str
    api_format: str = "chat_completions"
    provider_id: str = ""          
    reasoning_effort: str = ""


def build_role_context(role: str, ctx: FsmContext, effort: str = "") -> RoleContext:
    """从 config.roles[role] + providers 解析凭证（§2.2 roles schema）。

    思考档位优先级：显式 effort > 会话级角色覆盖（role_overrides，协作面板按会话
    调档位）> 角色配置 roles[role].reasoning_effort（设置面板角色行）> 默认 "high"。
    模型/供应商优先级：会话级角色覆盖 > config.roles[role]（v3.72 会话绑定）。
    """
    from backend.llm.client import reasoning_effort_supported
    from backend.llm.providers import resolve_provider_credentials

    roles = (ctx.config or {}).get("roles", {}) or {}
    role_cfg = roles.get(role) or roles.get("main") or {}
    
    overrides = {}
    try:
        from backend.core.context import load_role_overrides

        overrides = load_role_overrides(ctx.memory, ctx.conv_id) or {}
    except Exception:
        overrides = {}
    conv_ov = overrides.get(role) or {}
    provider_id = str(conv_ov.get("provider_id") or "").strip() or str(role_cfg.get("provider_id", "deepseek"))
    model = str(conv_ov.get("model") or "").strip() or str(role_cfg.get("model", "deepseek-v4-flash"))
    model, api_key, base_url, api_format = resolve_provider_credentials(
        (ctx.config or {}).get("providers", []),
        provider_id,
        model,
        fallback_api_key="",
        fallback_base_url="https://api.deepseek.com/v1",
        fallback_api_format="chat_completions",
    )
    
    
    if not effort:
        effort = str(conv_ov.get("reasoning_effort") or "")
    if not effort:
        effort = str(role_cfg.get("reasoning_effort") or "")
    if not effort:
        from backend.llm.client import _find_model_reasoning_cfg
        rc_cfg = _find_model_reasoning_cfg((ctx.config or {}).get("providers"), provider_id, model)
        effort = (rc_cfg or {}).get("default") or "high"
    
    if effort and not reasoning_effort_supported(
        provider_id, model, effort, api_format,
        providers=(ctx.config or {}).get("providers"),
    ):
        logger.warning(
            "§14.7 role=%s provider=%s model=%s reasoning_effort=%r 不生效"
            "（该组合不传思考参数，见 llm/client.py _build_reasoning_kwargs），"
            "请按 opencode 源码适配或改用模型原生参数",
            role, provider_id, model, effort,
        )
    return RoleContext(
        role=role,
        model=model,
        api_key=api_key,
        base_url=base_url,
        api_format=api_format,
        provider_id=provider_id,
        reasoning_effort=effort,
    )


def _reasoning_roundtrip(cfg: dict | None = None) -> str:
    """思维链回传策略（v3.19 §6.2，config context.reasoning_roundtrip）：
    "tools_only"（默认）/ "full"。非法值回退 "tools_only"。"""
    rt = ((cfg or {}).get("context") or {}).get("reasoning_roundtrip", "tools_only")
    return "full" if str(rt) == "full" else "tools_only"




def _annotate_user_addressee(content: str, addressee: str, config: dict | None = None) -> str:
    if not addressee or addressee == "user":
        return content
    name = role_display_name(addressee, config) or addressee
    return f"【历史消息：用户当时对「{name}」说（非你所说，仅供背景参考）】\n{content}"


_ADDRESSEE_NOTE_RE = re.compile(
    r"^【历史消息：用户当时对「[^」]*」说（非你所说，仅供背景参考）】\n"
)


def _strip_addressee_note(content: str) -> str:
    return _ADDRESSEE_NOTE_RE.sub("", content or "", count=1)


_TIME_STAMP_RE = re.compile(r"^<sys_msg><time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}</time></sys_msg>\n")


def _strip_time_stamp(content: str) -> str:
    """剥离历史遗留的时间标签前缀（旧版本注入的 <sys_msg>），供当轮用户消息去重比较。"""
    return _TIME_STAMP_RE.sub("", content or "", count=1)


_IMAGE_NOTE_SUFFIX_RE = re.compile(r"\n\n（该消息附有 \d+ 张图片：[\s\S]*）$")
_IMAGE_DESC_SUFFIX_RE = re.compile(r"\n\n（用户上传了图片，识图结果：[\s\S]*）$")


def _strip_image_notes(content: str) -> str:
    """剥离历史注入的图片附加注释后缀（图片路径提示 / 识图结果），供带图当轮去重比较。

    图片直发（角色开启多模态）时，历史窗口仍会给刚落库的当轮消息追加图片注释——
    该注释与本轮已直发的图片互相矛盾，会让模型误判图片不可见（2026-09-30 现象）。
    剥掉注释后这条重复历史被正确剔除。
    """
    s = _IMAGE_DESC_SUFFIX_RE.sub("", content or "", count=1)
    return _IMAGE_NOTE_SUFFIX_RE.sub("", s, count=1)


def resolve_image_ref(item: str, workspace: str = "") -> str:
    s = str(item or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith("http://") or low.startswith("https://"):
        return s
    if low.startswith("data:"):
        return ""
    if os.path.isabs(s):
        try:
            return os.path.normpath(s) if os.path.isfile(s) else ""
        except OSError:
            return ""
    bases = []
    try:
        from backend.config import get_data_dir, get_uploads_dir

        bases.append(os.path.dirname(get_uploads_dir()))
        bases.append(get_data_dir())
    except Exception:
        pass
    if workspace:
        bases.append(workspace)
    for base in bases:
        if not base:
            continue
        p = os.path.join(base, s)
        try:
            if os.path.isfile(p):
                return os.path.normpath(p)
        except OSError:
            continue
    return ""


def _image_refs(images: list, workspace: str = "") -> list[str]:
    """图片引用解析（历史注释与「最近带图消息」判定共用）：data: → 内嵌标记，其余走路径解析。"""
    refs = []
    for item in images or []:
        s = str(item or "").strip()
        if not s:
            continue
        if s.lower().startswith("data:"):
            refs.append("内嵌图片数据")
            continue
        refs.append(resolve_image_ref(s, workspace) or s)
    return refs


def _image_history_note(images: list, workspace: str = "", msg_id: int | None = None,
                        latest_id: int | None = None) -> str:
    """历史消息图片注释（中性描述 + 最近一条带图消息的取图指引）。

    2026-09-30 用户拍板：历史里多条带图消息并存时，取图指引统一指向**最近一条带图
    消息**的 id，并在文案里显式标注该 id 的身份（避免模型面对多个互不相同的 id 无
    所适从）。latest_id 缺省（该条即最近带图消息 / 调用方未扫描）时回退本条 id，
    连 id 都没有则回退路径/URL 指引。前缀「（该消息附有 N 张图片：」必须保持不变
    ——_IMAGE_NOTE_SUFFIX_RE 依赖它把注释完整剥离（当轮重复历史剔除的前提）。
    """
    refs = _image_refs(images, workspace)
    if not refs:
        return ""
    _target = latest_id or msg_id
    if not _target:
        _tail = "如需查看图片内容请调用 vision_analyze 并传上述路径或 URL）"
    elif _target == msg_id:
        _tail = (f"该消息 id={_target}（最近一条带图消息），"
                 f"如需查看图片内容请调用 vision_analyze 并传 msg_id={_target}）")
    else:
        _tail = (f"如需查看图片内容请调用 vision_analyze 并传 msg_id={_target}"
                 f"，该 id 是最近一条带图消息的 id）")
    return f"（该消息附有 {len(refs)} 张图片：{'；'.join(refs)}。{_tail}"


def _current_image_note(images: list, role: str, cfg: dict | None = None) -> str:
    """当轮用户消息附有图片且当前角色开启多模态时，给一句「有图」肯定陈述（否则空串）。

    图片以 image part 直发（client 转 content 数组），文本层原本没有「本轮有图」的
    肯定信号，叠加历史注释的否定措辞会让模型误判图片不可见（2026-09-30 现象）。
    未开多模态（图片走文本注入）或无图时返回空串——没图就什么都不说。
    """
    if not images or not role_has_vision(cfg, role):
        return ""
    return f"\n\n（本轮随消息附有 {len(images)} 张图片，已直接提供）"


def _tool_anchor_data_dir(ctx) -> str:
    from backend.config import get_data_dir

    return getattr(getattr(ctx, "memory", None), "data_dir", "") or get_data_dir()


def _load_turn_anchors(ctx) -> dict | None:
    try:
        from backend.orchestration.tool_anchors import load_turn_anchors

        conv_id = getattr(ctx, "conv_id", "") or ""
        if not conv_id:
            return None
        return load_turn_anchors(_tool_anchor_data_dir(ctx), conv_id)
    except Exception:
        return None


def _history_messages(state: PipelineState, ctx: FsmContext, viewer_role: str = "main", window: int | None = None) -> list[dict]:
    """历史窗口（§5.2：最近 40 条 + 摘要锚点）→ LLM 消息。

    window（记忆降级阶段 A）：None 时用现有默认 40 条；budget_level 降级时
    由 build_messages 按档位传入更小窗口（40/20/10/5），直接收窄 tail。

    7.5-遗留（§5.3/§12#38）：放行 role='system' 且 msg_type ∈ (summary, delegate,
    pipeline) 的锚点消息（get_recent_messages 已返回，此处不再丢弃）——模型持续
    可见历史摘要与委派摘要（记忆指针语义）；archived 行已被 get_recent_messages
    过滤（v3.18：只可检索、绝不注入）。

    v3.19（§6.3 机制四）：思维链按需回传——`reasoning_roundtrip="tools_only"`
    （默认）时历史 assistant 消息不回传 reasoning_content（历史落库的 assistant
    均为汇报轮/无工具轮，非协议必需）；`"full"` 时全量回传（v3.8 语义）。
    工具轮（带 tool_calls 的轮次）在 role_runner 轮次组装内必传（协议硬要求），
    不落库故不在此处。

    角色归属（speaker 语义，2026-08-10）：落库消息带 speaker（谁说的）。
    注入时按「当前轮视角」标注——speaker 与 viewer_role 相同 = 自己说的，保持
    assistant；其余角色的 assistant 发言 → 内部语义角色 other_assistant + content
    前置【协作角色「X」发言（非你所说）】包裹（API 边界 client._normalize_roles
    归一化为 system）；委派回填 msg_type=delegate（role=system）仅加同款包裹。
    让模型明确区分「自己说的 / 别人说的 / 用户说的 / 系统指令」，而不是把所有
    assistant 历史都当成自己说的。

    时间感知（2026-11-13 起）：注入层不再给消息前置任何时间标签——模型输入保持
    「纯原文 + 角色包裹」。需要知道当前时间（「今天/昨天/上周」、search_history
    的 since/until 换算）时，模型调用 get_current_time 工具按需获取；
    落库时间仍由 messages.created_at 承载，检索结果由 search_history 补 time 字段。

    历史图片注释（2026-09-30 用户拍板）：带图历史消息的注释里，取图指引统一指向
    **最近一条带图消息**的 id（本窗口内最后一条能产出图片引用的 user 消息），并在
    文案中显式标注该 id 的身份——多条带图消息并存时模型无需在多个 id 间抉择。
    """
    tail = window if window is not None else 40
    try:
        recent = ctx.memory.get_recent_messages(ctx.conv_id, tail=tail)
    except Exception:
        recent = []
    full_roundtrip = _reasoning_roundtrip(ctx.config) == "full"
    _ws = getattr(ctx, "workspace", "") or ""
    latest_image_id = None
    for _m in recent:
        if _m.get("role") == "user" and _image_refs(_m.get("images") or [], _ws):
            latest_image_id = _m.get("id")
    _anchor_payload = _load_turn_anchors(ctx)
    _anchor_block = ""
    _last_asst_id = None
    if _anchor_payload:
        for _m in recent:
            if _m.get("role") == "assistant" and (_m.get("content") or "").strip():
                _last_asst_id = _m.get("id")
        if _last_asst_id is None or _last_asst_id != _anchor_payload.get("msg_id"):
            _anchor_payload = None
        else:
            from backend.orchestration.tool_anchors import format_anchor_block

            _anchor_block = format_anchor_block(_anchor_payload)
    out = []
    for m in recent:
        role = m.get("role")
        content = m.get("content") or ""
        _img_note = ""
        if role == "user":
            _img_note = _image_history_note(
                m.get("images") or [], _ws, m.get("id"), latest_image_id)
        if not content and not _img_note:
            continue
        speaker = m.get("speaker") or ""
        if role == "user":
            if _img_note:
                content = f"{content}\n\n{_img_note}" if content else _img_note
            _addr = m.get("addressee") or ""
            if _addr and _addr != viewer_role:
                content = _annotate_user_addressee(content, _addr, ctx.config)
        
        is_other = bool(speaker and speaker != viewer_role and speaker != "user")
        if is_other:
            
            
            _speaker_name = role_display_name(speaker, ctx.config) or speaker
            content = f"【协作角色「{_speaker_name}」发言（非你所说）】\n{content}"
        if role in ("user", "assistant"):
            
            
            out_role = "other_assistant" if (role == "assistant" and is_other) else role
            msg = {"role": out_role, "content": content}
            if role == "assistant" and _anchor_block and m.get("id") == _last_asst_id:
                msg["content"] = f"{content}\n\n{_anchor_block}"
            
            
            if role == "user" and m.get("image_desc"):
                msg["content"] = content + f"\n\n（用户上传了图片，识图结果：{m['image_desc']}）"
            
            if full_roundtrip and role == "assistant" and m.get("reasoning_content"):
                msg["reasoning_content"] = m["reasoning_content"]
            out.append(msg)
        elif role == "system" and m.get("msg_type") in ("summary", "delegate", "pipeline"):
            out.append({"role": "system", "content": content})
        elif role == "tool":
            
            
            
            out.append({"role": "system", "content": m.get("content") or ""})
    return out


def _inject_reading_notes(state: PipelineState, ctx: FsmContext) -> str:
    """reading_notes 常驻注入（v3.74 改：v3.15 按需注入退役）。

    原按需注入（当轮用户消息文件名子串命中才注入）已退役——用户拍板：子串匹配
    无法可靠判定「涉及已读大文档」（代词指代漏注入、短文件名误注入），改为常驻：
    存在阅读笔记即注入全部（独立 system 消息，动态区；空笔记 0 注入）。
    注入内容 = conversations.reading_notes 列（各批产物 append 的合集），
    不计入 get_recent_messages 自动重放（messages 表 reading 行仅供审计/压缩协同）。
    """
    try:
        notes = ctx.memory.get_reading_notes(ctx.conv_id) or []
    except Exception:
        return ""
    if not notes:
        return ""
    parts = []
    for item in notes:
        if not isinstance(item, dict) or not (item.get("notes") or "").strip():
            continue
        parts.append(
            f"[阅读笔记 {item.get('file', '')}（策略 {item.get('strategy', '')}，"
            f"{item.get('batches', 1)} 批）]\n{item['notes']}"
        )
    return "\n\n".join(parts)




PREFERENCES_NOTES_LIMIT = 1000
PROJECT_MEMORY_LIMIT = 1500
GLOBAL_MEMORY_LIMIT = 1500


def _inject_memory_notes(state: PipelineState, ctx: FsmContext) -> list[str]:
    """v3.20（迭代 12，详细设计 07 §4.4/§5.5）：显式记忆注入——全局记忆 → 项目记忆 → 用户偏好。

    三条独立 system 消息（skill 同层动态区，P6 不破坏稳定前缀）：
    - 全局记忆：`~/.deepcollab/memory/global.md`（或 config.global_memory_path），
      跨项目共享 markdown 事实库，≤1500 字符截断；
    - 项目记忆：`<workspace>/.deepcollab/memory/project.md`（或 config.project_memory_path），
      markdown 事实库（目标/约束/技术栈/决策记录/约定），≤1500 字符截断；
    - 用户偏好：config.json `preferences`（language/notes，用户显式设置非推断），
      notes ≤1000 字符截断。
    空内容/文件不存在 → 0 注入。turn 级缓存（memory_notes_cache_var）保证同 turn
    多步 fsm 只读一次 config/文件（对齐 PERF-6 意图）。
    """
    from backend.core.context import memory_notes_cache_var

    cache = memory_notes_cache_var.get()
    if cache is None:
        cache = {}
    out: list[str] = []

    
    global_md = cache.get("global_memory_md")
    if global_md is None:
        global_md = ""
        try:
            from backend.memory.files import load_memory_file, resolve_global_memory_path

            gpath = resolve_global_memory_path(ctx.config or {})
            if gpath:
                gcontent = load_memory_file(gpath)
                if gcontent and gcontent.strip():
                    if len(gcontent) > GLOBAL_MEMORY_LIMIT:
                        gcontent = gcontent[:GLOBAL_MEMORY_LIMIT] + "\n…[全局记忆已截断，可用当前模式可用工具读取全文]"
                    global_md = gcontent
        except Exception:
            global_md = ""
        cache["global_memory_md"] = global_md
    if global_md and global_md.strip():
        out.append(f"## 全局记忆（用户显式维护的跨项目事实库，非推断）\n{global_md}")

    project_md = cache.get("project_memory_md")
    if project_md is None:
        project_md = ""
        try:
            from backend.memory.files import load_memory_file, resolve_project_memory_path

            path = resolve_project_memory_path(ctx.config or {}, ctx.workspace or "")
            if path:
                content = load_memory_file(path)
                if content and content.strip():
                    if len(content) > PROJECT_MEMORY_LIMIT:
                        content = content[:PROJECT_MEMORY_LIMIT] + "\n…[项目记忆已截断，可用当前模式可用工具读取全文]"
                    project_md = content
        except Exception:
            project_md = ""
        cache["project_memory_md"] = project_md
    if project_md and project_md.strip():
        out.append(f"## 项目记忆（用户显式维护的事实库，非推断）\n{project_md}")

    
    prefs_md = cache.get("preferences_md")
    if prefs_md is None:
        prefs_md = ""
        try:
            prefs = (ctx.config or {}).get("preferences") or {}
            parts: list[str] = []
            lang = str(prefs.get("language") or "").strip()
            if lang:
                parts.append(f"语言偏好：{lang}")
            notes = str(prefs.get("notes") or "").strip()
            if notes:
                if len(notes) > PREFERENCES_NOTES_LIMIT:
                    notes = notes[:PREFERENCES_NOTES_LIMIT] + "\n…[用户偏好已截断]"
                parts.append(notes)
            prefs_md = "\n".join(parts)
        except Exception:
            prefs_md = ""
        cache["preferences_md"] = prefs_md
    if prefs_md and prefs_md.strip():
        out.append(f"## 用户偏好（用户显式设置，非推断）\n{prefs_md}")

    facts_md = cache.get("project_facts_md")
    if facts_md is None:
        facts_md = ""
        try:
            project_id = (ctx.project_info or {}).get("id") or (ctx.memory.get_project_by_conversation(ctx.conv_id) or {}).get("id")
            facts_items = []
            if project_id:
                facts_items += ctx.memory.get_active_memory_items(project_id, limit=8)
            get_global = getattr(ctx.memory, "get_active_global_memory_items", None)
            if callable(get_global):
                facts_items += get_global(limit=8)
            facts_md = format_project_facts(facts_items)
        except Exception:
            facts_md = ""
        cache["project_facts_md"] = facts_md
    if facts_md and facts_md.strip():
        out.append(f"## 项目事实（跨会话记忆）\n{facts_md}")

    exp_md = cache.get("experience_index_md")
    if exp_md is None:
        exp_md = ""
        try:
            from backend.memory.experience import load_index

            exp_md = load_index()
        except Exception:
            exp_md = ""
        cache["experience_index_md"] = exp_md
    if exp_md and exp_md.strip():
        out.append(f"## 经验包索引（可复用经验，按 path 用 file_read 查详情）\n{exp_md}")

    memory_notes_cache_var.set(cache)
    return out


def _source_index_path() -> str:
    """系统源码索引路径：data_dir/project_index.md（启动时自动生成，见 project_index.py）。"""
    from backend.orchestration.project_index import get_index_path

    return get_index_path()


def _inject_source_index_hint(ctx: FsmContext) -> str:
    """系统优化会话专用：注入系统自身源码索引的位置引导。

    仅 skill=optimization 的会话注入（这类会话的目标是改动 Deep Collab 自身源码，
    用户拍板：与打开的工作区项目无关，只服务于系统优化会话）。只告知索引文件
    位置 + 引导先读源码结构，不注入全文（省 token）；索引由系统启动时基于 git
    状态自动重建，任何 agent 改动源码后重启即生效。文件缺失/非优化会话 → 0 注入。
    turn 级缓存（memory_notes_cache_var）保证同 turn 多步 fsm 只判定一次。
    """
    from backend.core.context import memory_notes_cache_var

    cache = memory_notes_cache_var.get()
    if cache is None:
        cache = {}
    hint = cache.get("source_index_hint")
    if hint is None:
        hint = ""
        try:
            conv = ctx.memory.get_conversation(ctx.conv_id) if ctx.memory else None
            if conv and conv.get("skill") == "optimization":
                index_path = _source_index_path()
                if os.path.isfile(index_path):
                    hint = (
                        "## 系统源码索引\n"
                        "本会话为「系统优化」会话，目标是 Deep Collab 系统自身的优化与源码改动。\n"
                        "改动系统源码前，请先读取系统源码索引（绝对路径，位于本会话工作区内，直接读取无需授权）：\n"
                        f"`{index_path}`\n"
                        "该索引描述了系统自身的技术栈、目录职责、模块地图、入口命令与关键约定；\n"
                        "读完按索引定位相关模块再动手，避免盲目探索。索引未及时更新时以实际代码为准。"
                    )
        except Exception:
            hint = ""
        cache["source_index_hint"] = hint
        memory_notes_cache_var.set(cache)
    return hint


def _inject_database_hint(ctx: FsmContext) -> str:
    """数据库能力提示（v3.97）：config.databases 存在启用连接时注入连接清单。

    此前提示词里没有任何数据库信息，模型自述「不知道自己能连数据库」，做方案时
    也不会想到 db_query。无启用连接 → 0 注入（不告诉模型不可用的能力）。
    频率档：低频（仅用户在「设置 → 数据库」改动连接时变）。不含口令与用户名。
    """
    try:
        from backend.tools.database_tools import database_prompt_block

        return database_prompt_block(ctx.config or {})
    except Exception:
        return ""








def _inject_doc_front(state: PipelineState, ctx: FsmContext) -> str:
    """v3.19（迭代 11，详细设计 06 §7 机制五）：文档内容分类与前置——active 文档原文注入。

    文档内容 ≠ 对话历史：是**状态**，只随「文件被用户修改」或「任务不再需要」失效。
    - **active**（最近 `doc.mention_window` 轮消息提及该路径，或刚 file_read 过）：
      原文注入前置区（稳定前缀后、动态历史前，进 prompt cache 命中区）；
    - **inactive**（连续 `doc.quiescent_rounds` 轮无任何消息提及）：归档——
      从 doc_cache 移除（原文已在 archived 行内全留可检索 / 源文件可重读）；
    - **失效检测**：注入前校验文件 mtime/size 与缓存一致，被改 → 移除旧内容（stale），
      模型下次提及时重新 file_read；
    - **配额**：≤ `doc.max_files` 个文件 × `doc.max_chars` 字符，超配按最近提及（LRU）淘汰。
    """
    try:
        entries = ctx.memory.get_doc_cache(ctx.conv_id)
    except Exception:
        return ""
    if not entries:
        return ""
    cfg = (ctx.config or {}).get("context") or {}
    doc_cfg = cfg.get("doc") or {}
    try:
        mention_window = int(doc_cfg.get("mention_window", 3) or 3)
        quiescent_rounds = int(doc_cfg.get("quiescent_rounds", 5) or 5)
        max_files = int(doc_cfg.get("max_files", 2) or 2)
        max_chars = int(doc_cfg.get("max_chars", 20000) or 20000)
    except (TypeError, ValueError):
        mention_window, quiescent_rounds, max_files, max_chars = 3, 5, 2, 20000

    
    try:
        window_base = ctx.memory.get_recent_window_base(ctx.conv_id, mention_window)
        window_msgs = ctx.memory.get_messages_since(ctx.conv_id, window_base)
    except Exception:
        window_msgs = []
    window_text = "\n".join((m.get("content") or "") for m in window_msgs)

    active: list[tuple[int, str]] = []  
    for e in entries:
        path = e.get("path") or ""
        if not path or not os.path.isfile(path):
            continue  
        base = os.path.basename(path)
        
        mentioned = bool(base and (base in window_text or path in window_text))
        last_mention = int(e.get("last_mention_id") or 0)
        if mentioned:
            
            latest_id = window_msgs[-1]["id"] if window_msgs else last_mention
            if latest_id > last_mention:
                try:
                    ctx.memory.update_doc_mention(ctx.conv_id, path, latest_id)
                except Exception:
                    pass
                last_mention = latest_id
        
        if last_mention > 0:
            q_base = 0
            try:
                q_base = ctx.memory.get_recent_window_base(ctx.conv_id, quiescent_rounds)
            except Exception:
                pass
            if q_base > 0 and last_mention < q_base:
                try:
                    ctx.memory.remove_doc_cache(ctx.conv_id, path)
                except Exception:
                    pass
                continue
        
        try:
            st = os.stat(path)
            if abs(st.st_mtime - float(e.get("mtime") or 0)) > 1e-6 or st.st_size != int(e.get("size") or 0):
                try:
                    ctx.memory.remove_doc_cache(ctx.conv_id, path)
                except Exception:
                    pass
                continue
        except OSError:
            continue
        
        if last_mention >= window_base or (window_base == 0 and last_mention > 0):
            active.append((last_mention, path))

    if not active:
        return ""
    
    active.sort(key=lambda x: -x[0])
    parts = []
    for _, path in active[:max_files]:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception:
            continue
        if len(content) > max_chars:
            content = content[:max_chars] + "\n…[内容已截断，可用当前模式可用工具读取完整内容]"
        parts.append(f"[active 文档 {path}]\n{content}")
    return "\n\n".join(parts)


def build_messages(
    state: PipelineState,
    ctx: FsmContext,
    *,
    role: str = "main",
    persona: str = "host",
    solo: bool = False,
    budget_level: int = 0,
) -> list[dict]:
    """组装一轮 LLM 消息（v3.75 定稿：按变化频率分层，恒定置顶保 prompt caching）。

    顺序（频率递增）：
    恒定区（会话内 0 变化）：system 恒定前缀（core → security → persona）→
    运行环境块 → 平台命令环境引导 → 优化会话源码索引引导 → 数据库连接提示；
    偶尔变（低频）：认知启发 → 项目记忆+偏好 → 场景指令 → request_confirm 行 →
    执行身份 → reading notes；
    可能变：active 文档原文；
    一定变（每轮）：计划状态 → 历史 → journal 回放 → 当前用户消息。

    原则：变化频率越高的内容越靠后——恒定项在前缀区命中缓存，
    变化项只拖累其自身之后的小段 miss。
    skill 注入层已退役（v3.63：skill 机制删除，认知引导由 cognitive_hints 承载）。

    v3.83（双模式提示词裁剪）：solo=False（协作模式，主模型无 command/apply_patch
    工具）时省略命令环境引导（_inject_platform_env_guide）、apply_patch 参考
    （_inject_apply_patch_reference）与运行环境块的命令环境行（include_shell=False），
    避免注入主模型不可用工具的坏指引；solo=True（@角色/点击锁定）全量注入。

    时间感知（2026-11-13 起）：历史与当轮用户消息都不再携带时间标签，模型需要
    当前时间时调用 get_current_time 工具；当轮用户消息原样进入「用户层」。
    """
    from backend.core.prompt_registry import (
        get_registry,
        role_chinese_think_enabled,
        substitute_role_names,
    )

    msgs = []
    layers = {}  # 层边界标记：layer_name -> (start_index, end_index)，仅用于裁剪计算，不进消息
    registry = get_registry()
    system = registry.assemble_system(
        persona=persona,
        include_language=role_chinese_think_enabled(ctx.config, role),
    )
    if system:
        
        
        system = substitute_role_names(system, ctx.config)
        
        
        
        msgs.append({"role": "system", "content": system})
        layers["system"] = (len(msgs) - 1, len(msgs))
    
    
    
    from backend.core.env_info import build_env_block

    try:
        from backend.core.context import temp_dir_var

        _turn_temp = temp_dir_var.get() or ""
    except Exception:
        _turn_temp = ""
    env = build_env_block(ctx.workspace or "", include_shell=solo,
                          temp_dir=_turn_temp if solo else "")
    if env:
        msgs.append({"role": "system", "content": env})
        layers["env"] = (len(msgs) - 1, len(msgs))
    
    
    env_guide = _inject_platform_env_guide(ctx, solo=solo)
    if env_guide:
        msgs.append({"role": "system", "content": env_guide})
        layers["env_guide"] = (len(msgs) - 1, len(msgs))
    ap_ref = _inject_apply_patch_reference(ctx, solo=solo)
    if ap_ref:
        msgs.append({"role": "system", "content": ap_ref})
        layers["apply_patch"] = (len(msgs) - 1, len(msgs))
    
    
    
    src_hint = _inject_source_index_hint(ctx)
    if src_hint:
        msgs.append({"role": "system", "content": src_hint})
        layers["src_hint"] = (len(msgs) - 1, len(msgs))

    db_hint = _inject_database_hint(ctx)
    if db_hint:
        msgs.append({"role": "system", "content": db_hint})
        layers["database"] = (len(msgs) - 1, len(msgs))
    
    
    
    
    try:
        _hints = ((ctx.config or {}).get("cognitive_hints") or "").strip()
        if _hints:
            msgs.append({"role": "system", "content": _hints})
            layers["cognitive_hints"] = (len(msgs) - 1, len(msgs))
    except Exception:
        pass
    
    
    _mem_injs = _inject_memory_notes(state, ctx)
    for mem_inj in _mem_injs:
        msgs.append({"role": "system", "content": mem_inj})
    if _mem_injs:
        layers["memory"] = (len(msgs) - len(_mem_injs), len(msgs))
    
    
    _scene_prompt = _scene_system_prompt(state, ctx)
    if _scene_prompt:
        msgs.append({"role": "system", "content": f"## 场景指令\n{_scene_prompt}"})
        layers["scene"] = (len(msgs) - 1, len(msgs))

    if getattr(ctx, "skill_instructions", ""):
        skill_context = _skill_context_block(ctx)
        msgs.append({"role": "system", "content": skill_context})
        layers["skill"] = (len(msgs) - 1, len(msgs))
    
    
    
    _rc_line = _inject_request_confirm_line(ctx)
    if _rc_line:
        msgs.append({"role": "system", "content": _rc_line})
        layers["request_confirm"] = (len(msgs) - 1, len(msgs))
    
    _exec_identity = _inject_exec_identity(ctx)
    if _exec_identity:
        msgs.append({"role": "system", "content": _exec_identity})
        layers["exec_identity"] = (len(msgs) - 1, len(msgs))
    
    
    reading_inj = _inject_reading_notes(state, ctx)
    if reading_inj:
        msgs.append({"role": "system", "content": reading_inj})
        layers["reading"] = (len(msgs) - 1, len(msgs))
    
    
    
    doc_inj = _inject_doc_front(state, ctx)
    if doc_inj:
        msgs.append({"role": "system", "content": doc_inj})
        layers["active_docs"] = (len(msgs) - 1, len(msgs))
    
    
    
    
    
    
    
    
    
    plan_list = list(getattr(state, "plan_list", None) or []) if state is not None else []
    if plan_list:
        _plan_lines = []
        for item in plan_list:
            _mark = "✓" if item.get("done") else "·"
            _plan_lines.append(f"{_mark} [{item.get('id')}] {item.get('step', '')}")
        msgs.append({
            "role": "system",
            "content": "## 当前计划状态（step_done 的 step_id 以此为准）\n" + "\n".join(_plan_lines),
        })
        layers["plan"] = (len(msgs) - 1, len(msgs))
    history_msgs = _history_messages(state, ctx, viewer_role=role)
    _cur_user_text = ctx.user_message or ""
    if ctx.user_message:
        _drop_img_note = bool(getattr(ctx, "images", None)) and role_has_vision(ctx.config, role)
        while history_msgs and history_msgs[-1].get("role") == "user":
            _hist_text = _strip_time_stamp(
                _strip_addressee_note(history_msgs[-1].get("content") or ""))
            if _drop_img_note:
                _hist_text = _strip_image_notes(_hist_text)
            if _hist_text != _cur_user_text:
                break
            history_msgs.pop()
    layers["history"] = (len(msgs), len(msgs) + len(history_msgs))
    msgs.extend(history_msgs)
    
    if ctx.recovered_journal:
        msgs.extend(ctx.recovered_journal)
    if ctx.user_message:
        user_msg = {
            "role": "user",
            "content": _cur_user_text,
        }
        
        
        
        
        
        if getattr(ctx, "images", None):
            if role_has_vision(ctx.config, role):
                user_msg["images"] = list(ctx.images)
                user_msg["content"] = user_msg["content"] + _current_image_note(ctx.images, role, ctx.config)
            elif getattr(ctx, "image_desc", None):
                user_msg["content"] = user_msg["content"] + f"\n\n（用户上传了图片，识图结果：{ctx.image_desc}）"
            else:
                user_msg["content"] = user_msg["content"] + "\n\n（用户上传了图片，但当前角色未开启多模态，且未取得识图结果（临时工角色未开启多模态或识图失败）——图片未能识别，请向用户明确说明图片无法识别，并向用户询问图片内容）"
        msgs.append(user_msg)
        layers["user"] = (len(msgs) - 1, len(msgs))
    if budget_level > 0:
        msgs = _apply_budget_cuts(msgs, layers, budget_level)
    return msgs









def _apply_budget_cuts(messages: list, layers: dict, level: int) -> list:
    """分级降级裁剪（v3.84）：budget_level>0 时按层边界裁掉低频/高成本层。

    level=1：历史层只保留最近一半（至少 1 条）、active 文档层每条内容字符截半；
    level=2：删除 active 文档层、历史层只保留最近 10 条、记忆层每条内容截半；
    level=3：历史层只保留最近 5 条、删除 active 文档层、记忆层只保留第一条
    （记忆层为两条时删第二条偏好）。
    用户消息层（最后一条）任何档位不裁剪。
    层缺失（该层未组装）时跳过。倒序处理（从列表尾部往头部），先裁后层再裁前层，
    避免删除前层消息导致后层索引漂移；内容截半只改 content 字段，不产生索引位移。
    """
    if level <= 0 or not layers:
        return messages

    def _truncate_half(start, end):
        end = min(end, len(messages))
        for i in range(start, end):
            msg = messages[i]
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                c = msg["content"]
                messages[i] = {**msg, "content": c[: len(c) // 2]}

    def _delete_range(start, end):
        del messages[start:min(end, len(messages))]

    def _keep_tail(start, end, keep):
        n = end - start
        if n <= keep:
            return
        del messages[start:start + (n - keep)]

    def _keep_head(start, end, keep):
        n = end - start
        if n <= keep:
            return
        del messages[start + keep:end]

    # 倒序处理：先裁靠后的层，再裁靠前的层
    if level == 1:
        hist = layers.get("history")
        if hist:
            _keep_tail(*hist, max(1, (hist[1] - hist[0]) // 2))
        doc = layers.get("active_docs")
        if doc:
            _truncate_half(*doc)
    elif level == 2:
        hist = layers.get("history")
        if hist:
            _keep_tail(*hist, 10)
        doc = layers.get("active_docs")
        if doc:
            _delete_range(*doc)
        mem = layers.get("memory")
        if mem:
            _truncate_half(*mem)
    elif level == 3:
        hist = layers.get("history")
        if hist:
            _keep_tail(*hist, 5)
        doc = layers.get("active_docs")
        if doc:
            _delete_range(*doc)
        mem = layers.get("memory")
        if mem:
            _keep_head(*mem, 1)
    return messages


def _inject_platform_env_guide(ctx: FsmContext, solo: bool = False) -> str:
    """平台命令环境引导（v3.74 从 guidance 拆出，v3.64 引入）——按 sys.platform
    匹配 guides/env/command-env-<platform>.md 注入（0 LLM）。

    v3.83：solo=False（协作模式，主模型无 command 工具）→ 0 注入，避免坏指引。
    频率档：低频（仅 solo 切换时变）。
    文件缺失/平台未匹配 → 0 注入。
    """
    from backend.core.prompt_registry import get_platform_command_guide

    if not solo:
        return ""
    try:
        return get_platform_command_guide()
    except Exception:
        return ""


def _inject_apply_patch_reference(ctx: FsmContext, solo: bool = False) -> str:
    """apply_patch 工具使用参考（v3.81 引入）——模型对新写工具不熟、易写错前缀，
    在主会话恒定区注入 guides/apply-patch-reference.md（Add/Update/Replace/Delete 完整示例）。

    v3.83：solo=False（协作模式，主模型无 apply_patch 工具）→ 0 注入，避免坏指引。
    频率档：低频（仅 solo 切换时变）。文件缺失 → 0 注入。
    """
    from backend.core.prompt_registry import get_guide_content

    if not solo:
        return ""
    try:
        return get_guide_content("apply-patch-reference") or ""
    except Exception:
        return ""


def _inject_request_confirm_line(ctx: FsmContext) -> str:
    """确认引导行（v3.77 弹框机制移除后置空；v3.86 恢复为纯正文确认引导）。

    v3.86：不恢复 request_confirm 工具（保持 MAIN_TOOLSET 白名单不变），
    改为提示词软引导——需要用户拍板时停止继续执行、正文提问等待回复，
    并明确不调任何弹窗/确认工具。注入位置：低频层（_build_messages）。
    """
    return (
        "## 停下来确认（正文提问，无弹窗）\n"
        "- 需要用户拍板的事（方案取舍、范围变更、危险或不可逆操作、"
        "信息不足且无法自查）必须停止继续执行，直接在正文向用户提问并等待回复，"
        "不要替用户做决定\n"
        "- 确认方式只有正文提问，不要调用任何弹窗/确认工具"
    )
def _inject_exec_identity(ctx: FsmContext) -> str:
    """执行身份（v3.73 引入；v3.74 从 guidance 拆出）——set_role/@角色 锁定非 main
    角色（专家/牛马等）时注入「本轮你的名字叫做「角色名」」，main 主持轮 0 注入。

    频率档：偶尔变（仅 set_role 切换时变，锁定期间恒定）。
    host.md 已移除名字占位符，身份由本动态注入承担（不破坏恒定前缀 prompt
    caching）。角色名取 config.roles[key].name（前端设置面板可配置），
    未配置回退默认中文名。
    """
    from backend.core.context import fsm_state_var

    state = fsm_state_var.get()
    exec_role = getattr(state, "active_role", "") if state is not None else ""
    if exec_role and exec_role != "main":
        _role_name = role_display_name(exec_role, ctx.config)
        return f"## 执行身份\n本轮你的名字叫做「{_role_name}」。"
    return ""


def _inline_skill_block(ctx) -> str:
    """普通技能内联注入块（用户触发词手势语义）。

    普通技能不建实例、没有状态机，只在命中触发词的那一轮把 SKILL.md 正文
    直接注入上下文：剥净的请求 + 手册正文 + 硬约束（按手册执行、产物必须
    落盘）。没有这一段，模型只看到一串触发词前缀，会当成普通文本自行发挥。
    """
    request = (getattr(ctx, "skill_inline_request", "")
               or "（用户未附加具体要求，按手册开始执行）")
    trigger = getattr(ctx, "skill_inline_trigger", "") or ""
    name = getattr(ctx.skill_definition, "name", "")
    skill_id = getattr(ctx.skill_definition, "skill_id", "")
    return (
        "## 当前激活技能（必须遵守）\n"
        f"技能：{name}（{skill_id}）\n"
        f"用户本轮用触发词「{trigger}」显式调用该技能，技能手册已随本轮加载，"
        "不需要再用 skill_get 重复读取。\n"
        f"用户本轮请求：{request}\n"
        "执行要求：\n"
        "1. 严格按下面手册规定的步骤与规则执行，不要自行发挥、跳步骤或替换成通用做法；\n"
        "2. 手册要求产出文件时，必须用写盘工具（apply_patch 等）把内容真正写入工作区，"
        "不能只在回复正文里描述；\n"
        "3. 手册步骤未走完时，在正文说明当前进度与下一步，不要声称已完成；\n"
        "4. 后续轮次上下文里若已没有本手册正文，用 skill_get 取该技能的 package_dir，"
        "再 file_read 该目录下的 SKILL.md 重新加载，不要凭记忆猜步骤。\n"
        f"技能操作手册：\n{ctx.skill_instructions}"
    )


def _skill_context_block(ctx) -> str:
    if getattr(ctx, "skill_inline", False):
        return _inline_skill_block(ctx)
    skill = ctx.skill_definition
    allowed = []
    state_def = getattr(skill, "states", {}).get(getattr(ctx, "skill_state", ""))
    if state_def is not None:
        allowed = [t.to for t in state_def.transitions]
    return (
        "## 当前激活技能（必须遵守）\n"
        f"技能：{getattr(skill, 'name', '')}（{getattr(skill, 'skill_id', '')}）\n"
        f"当前状态：{getattr(ctx, 'skill_state', '') or 'intake'}\n"
        f"实例 ID：{getattr(ctx, 'skill_instance_id', '') or '见 skill_status'}\n"
        f"合法下一状态：{', '.join(allowed) or '见 skill_status'}\n"
        "本轮只执行该技能流程，不生成与技能无关的正文；需要推进状态时使用结构化 "
        "skill_transition，不要把工具调用写成文本。\n"
        "目标达成或无法继续时必须收尾：用 skill_transition 转入终态（无法继续时用 "
        "skill_abort 中止），不要让实例停留在中间状态；转入终态后在正文中明确告知用户"
        "流程已结束。\n"
        "技能包把某个状态声明为停靠态（等用户反馈）时，停在该状态等用户回话是正常停留，"
        "不算中间状态。\n"
        "用户明确转向与技能无关的新任务（调研、开发、其他需求）时不要拒绝：先把必要进度"
        "落盘保存，再转入终态结束技能，然后本轮继续处理新任务。\n"
        f"技能操作手册：\n{ctx.skill_instructions}"
    )


def _restore_state_from_journal(state: PipelineState, entries: list[dict]) -> None:
    """P1-2（评审记录 02）：双持久化点原子性——恢复时以 journal 为权威重建 state。

    崩溃窗口「专家 delegate 产出 plan_list、gate 未设」：pipeline_state 表是 step 尾部
    快照（store.save 在 step 尾部），而 delegate 工具结果只写了 journal（role_turn 工具
    循环内、step 尾部 save 前崩溃）→ 表落后于 journal。此处从 journal 的 delegate 工具
    结果解析 plan_list/requirement_confirm 回填 state（若 state 中缺失），
    使恢复后继续原模式（判②→确认 gate）而非重新判档/重复委派。
    """
    if state.plan_list:
        return  
    for e in entries:
        if e.get("role") != "tool" or e.get("name") != "delegate":
            continue
        if not e.get("success") or not e.get("content"):
            continue
        text = (e.get("content") or "")
        if text.startswith("<tool_result>"):
            text = text[len("<tool_result>"):]
        if text.endswith("</tool_result>"):
            text = text[:-len("</tool_result>")]
        text = text.strip()
        try:
            payload = json.loads(text)
        except Exception:
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        plan_list = data.get("plan_list") or []
        if not isinstance(plan_list, list) or not plan_list:
            continue
        from backend.orchestration.handlers.analyze import extract_plan_list  
        normalized = extract_plan_list(json.dumps({"plan_list": plan_list}, ensure_ascii=False))
        if not normalized:
            continue
        state.plan_list = normalized
        rc = data.get("requirement_confirm") or ""
        if rc:
            state.requirement_confirm = {"content": str(rc)}
        logger.info(
            "checkpoint: conv=%s journal 重建 state.plan_list（%d 步，delegate 结果权威）",
            state.conv_id, len(normalized),
        )
        return


def _anon_tool_call_id(used: set[str], counter: list[int]) -> str:
    """缺 id / 重复 id 的 tool_call 合成唯一 id（恢复回放自愈用）。"""
    while True:
        counter[0] += 1
        cid = f"recovered_anon_{counter[0]}"
        if cid not in used:
            used.add(cid)
            return cid


def _replay_messages_from_journal(entries: list[dict], reasoning_full: bool) -> tuple[list[dict], int]:
    """journal → LLM 回放消息（自愈无声明者结果行与缺失/重复的 tool_call_id）。

    journal 窗口截断、丢行或行序错乱时，tool 结果行可能失去声明它的 assistant
    行；原样回放即悬空 tool_call_id，发送前校验（role_runner.validate_tool_message_pairs）
    报协议异常、本轮直接中断（且坏 journal 反复回放 → 消息一直发不出去）。
    模型/网关不回 tool_call id 时声明行 id 为空、结果行 tool_call_id 亦为空，回放后
    校验报「assistant tool_call 缺少 id」；同一 id 被声明两次则报「重复 tool_call_id」。
    此处按顺序重建协议单元：声明缺 id → 合成唯一 id，并与紧随其后 tool_call_id 为空的
    工具结果配对（保住结果内容）；声明 id 重复 → 后续项改名（结果行归首个声明）；
    其余 tool 结果须其声明已在前出现，无声明者/无待配对声明者计数丢弃。
    返回 (messages, dropped)。幂等 map 已按全量 journal 预热（见 _maybe_recover_checkpoint），
    模型重发同 id 工具调用为 0 重执行。
    """
    used: set[str] = set()
    counter = [0]
    declared: set[str] = set()
    anon_queue: list[str] = []
    messages: list[dict] = []
    dropped = 0
    repaired = 0
    for e in entries:
        role = e.get("role")
        if role not in ("assistant", "tool"):
            continue
        if e.get("status") == "pending" and not e.get("content"):
            continue
        if role == "tool":
            call_id = str(e.get("tool_call_id") or "").strip()
            if not call_id:
                if not anon_queue:
                    dropped += 1
                    continue
                call_id = anon_queue.pop(0)
            elif call_id not in declared:
                dropped += 1
                continue
            messages.append({
                "role": "tool", "tool_call_id": call_id, "content": e.get("content", ""),
            })
            continue
        anon_queue.clear()
        fixed: list[dict] = []
        for tc in e.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tc2 = dict(tc)
            cid = str(tc2.get("id") or "").strip()
            if not cid:
                cid = _anon_tool_call_id(used, counter)
                anon_queue.append(cid)
                repaired += 1
            elif cid in declared:
                cid = _anon_tool_call_id(used, counter)
                repaired += 1
            else:
                used.add(cid)
            tc2["id"] = cid
            declared.add(cid)
            fixed.append(tc2)
        msg = {"role": role, "content": e.get("content", "")}
        if e.get("tool_call_id"):
            msg["tool_call_id"] = e["tool_call_id"]
        if fixed:
            msg["tool_calls"] = fixed
        if e.get("reasoning_content") and (reasoning_full or fixed):
            msg["reasoning_content"] = e.get("reasoning_content", "")
        messages.append(msg)
    if repaired:
        logger.warning(
            "checkpoint: journal 回放为 %d 个缺 id/重复 id 的 tool_call 合成唯一 id（防协议校验中断）",
            repaired,
        )
    return messages, dropped


_RECOVER_MISSING_TOOL_CONTENT = json.dumps({
    "success": False,
    "message": "崩溃恢复：该工具调用未取得结果（工具已不可用或重发失败），请重新发起该工具调用",
}, ensure_ascii=False)


def _normalize_recovered_pairs(messages: list[dict]) -> tuple[list[dict], int, int, int]:
    """恢复回放消息的协议单元自愈（恢复链路最后防线，防发送前配对校验中断）。

    _replay_messages_from_journal 只过滤 journal 条目；_resend_in_flight_tools 在
    回放之后追加的结果行绕过该过滤，且「assistant 已声明、结果永久缺失」（工具未
    注册、重发整体异常被外层 except 吞掉）会让 role_runner.validate_tool_message_pairs
    报「缺少 tool 结果」；模型/网关不回 tool_call id 或回重复 id 时，该校验分别报
    「assistant tool_call 缺少 id」与「重复 tool_call_id」——三类都会让坏 journal 反复
    回放、消息一直发不出去。此处对最终回放列表规范化：为缺 id 的声明合成唯一 id、
    为重复 id 的后续声明改名（结果行归首个声明）；丢弃无声明者与重复的 tool 结果行；
    为缺结果的 tool_call_id 在其声明行的结果组末尾补一条失败结果，保留协议单元完整
    （模型可见该工具未完成，可重新发起）。消息以浅拷贝返回，不改写入参。
    返回 (messages, dropped, filled, repaired)。
    """
    if not messages:
        return list(messages), 0, 0, 0

    kept = [dict(m) for m in messages if isinstance(m, dict)]

    declared: list[str] = []
    used: set[str] = set()
    counter = [0]
    repaired = 0
    for m in kept:
        if m.get("role") != "assistant":
            continue
        tcs = m.get("tool_calls")
        if not tcs:
            continue
        fixed: list[dict] = []
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            tc2 = dict(tc)
            cid = str(tc2.get("id") or "").strip()
            if not cid or cid in used:
                cid = _anon_tool_call_id(used, counter)
                repaired += 1
            else:
                used.add(cid)
            tc2["id"] = cid
            if cid not in declared:
                declared.append(cid)
            fixed.append(tc2)
        m["tool_calls"] = fixed
    declared_set = set(declared)

    kept2: list[dict] = []
    seen: set[str] = set()
    dropped = 0
    for m in kept:
        if m.get("role") == "tool":
            cid = str(m.get("tool_call_id") or "").strip()
            if not cid or cid not in declared_set or cid in seen:
                dropped += 1
                continue
            seen.add(cid)
        kept2.append(m)

    missing = [cid for cid in declared if cid not in seen]
    filled = 0
    if missing:
        owner: dict[str, int] = {}
        for idx, m in enumerate(kept2):
            if m.get("role") != "assistant":
                continue
            for tc in m.get("tool_calls") or []:
                cid = str((tc or {}).get("id") or "").strip()
                if cid and cid not in owner:
                    owner[cid] = idx
        for cid in sorted(missing, key=lambda c: owner.get(c, -1), reverse=True):
            idx = owner.get(cid)
            if idx is None:
                continue
            pos = idx + 1
            while pos < len(kept2) and kept2[pos].get("role") == "tool":
                pos += 1
            kept2.insert(pos, {
                "role": "tool", "tool_call_id": cid, "content": _RECOVER_MISSING_TOOL_CONTENT,
            })
            filled += 1
    return kept2, dropped, filled, repaired


# v3.x：崩溃恢复不重发的长时/委派类工具——子会话状态崩溃后已丢失，
# 重发=新建子会话从头跑（debug_test 可达数十分钟），同步阻塞主流程致卡死、重启循环复发。
# 命中即跳过执行、回填失败结果；主模型可重新发起（用例仍在上下文）。
# 新增长时工具务必加入此名单，否则靠 _RESEND_TIMEOUT_S 兜底。
_NON_RESENDABLE_TOOLS = frozenset({
    "debug_test",
    "subtask",
    "batch_subtasks",
    "plan_review",
    "inspect_code",
    "implement_change",
    "run_verification",
    "device_validate",
    "batch_run",
    "read_large_file",
    "batch_fetch",
    "install_package",
    "download_file",
    "vision_analyze",
    "deliverable_audit",
})
_RESEND_TIMEOUT_S = 120


def _resend_total_budget_s(name: str, args: dict, config: dict | None) -> float:
    guards = ((config or {}).get("guards") or {})

    def _gi(key: str, default: int) -> int:
        try:
            value = int(guards.get(key) or default)
        except (TypeError, ValueError):
            value = default
        return value if value > 0 else default

    if name != "command":
        return float(_RESEND_TIMEOUT_S)
    hard = _gi("command_timeout_hard_max_s", 7200)
    total = _gi("command_timeout_s", 1800)
    try:
        requested = int((args or {}).get("timeout") or 0)
    except (TypeError, ValueError):
        requested = 0
    return float(min(requested, hard) if requested > 0 else total)


async def _resend_progress_beat(websocket, conv_id: str, name: str, tool_call_id: str,
                                base_elapsed: float, wait_s: float) -> None:
    waited = 0.0
    try:
        while waited < wait_s:
            await asyncio.sleep(10)
            waited += 10
            if waited >= wait_s:
                return
            try:
                await emit(websocket, {
                    "type": "tool_event", "conversation_id": conv_id, "name": name,
                    "status": "running", "tool_call_id": tool_call_id,
                    "message": (f"崩溃恢复：重发 {name} 中，已运行 {int(base_elapsed + waited)}s"
                                f"（本次重发上限 {int(wait_s)}s）"),
                })
            except Exception:
                return
    except asyncio.CancelledError:
        return


async def _resend_fill_skip(state: PipelineState, ctx: FsmContext, ckpt, name: str,
                            tool_call_id: str, message: str, event_message: str) -> None:
    from backend.orchestration.role_runner import _tool_result_limit, _truncate_tool_result
    from backend.tools.base import ToolResult

    result = ToolResult(success=False, message=message)
    content = _truncate_tool_result(result.to_dict(), _tool_result_limit(ctx.config))
    try:
        ckpt.append_journal({
            "role": "tool", "tool_call_id": tool_call_id, "name": name,
            "content": content, "success": False, "status": "done",
        })
    except Exception as e:
        logger.debug("checkpoint: conv=%s 跳过结果回填失败: %s", ctx.conv_id, e)
    idem = getattr(state, "idempotency_map", None)
    if idem is None:
        idem = state.idempotency_map = {}
    idem[tool_call_id] = {
        "content": content,
        "meta": {"name": name, "success": False, "data": None},
    }
    ctx.recovered_journal.append({"role": "tool", "tool_call_id": tool_call_id, "content": content})
    try:
        await emit(ctx.websocket, {
            "type": "tool_event", "conversation_id": ctx.conv_id, "name": name,
            "status": "error", "tool_call_id": tool_call_id, "message": event_message,
        })
    except Exception:
        pass


async def _resend_in_flight_tools(state: PipelineState, ctx: FsmContext, ckpt, recovery: dict) -> None:
    """P1-1（评审记录 02）：in_flight 工具重发。

    崩溃窗口 = write-ahead 声明已落、工具结果未回填（或 assistant tool_calls 已落、
    工具未执行）。恢复时对 in_flight_list 中的工具**复用同一 tool_call_id 重新执行**：
    - 结果回填 journal（status=done + content）→ 该 id 进入 done_ids，再次崩溃不重发；
    - 幂等 map 预热 → 模型后续同 id 重试 0 重执行（role_runner 幂等去重 §6.3）；
    - recovered_journal 追加结果行 → LLM 上下文完整（assistant tool_calls + tool 结果）。

    失败/未知工具：回填错误结果行（也入 journal），不阻塞恢复主流程。
    """
    inflight = recovery.get("in_flight_list") or []
    if not inflight:
        return
    from backend.orchestration.role_runner import _tool_result_limit, _truncate_tool_result
    from backend.tools import tool_registry
    from backend.tools.base import ToolResult
    
    
    from backend.core.context import set_request_context

    set_request_context(
        ws=ctx.websocket,
        llm_manager=getattr(ctx, "llm_manager", None),
        memory=ctx.memory,
        config=ctx.config,
        parent_conv_id=ctx.conv_id,
        project_id=(ctx.project_info or {}).get("project_id"),
        workspace=ctx.workspace or None,
    )

    for item in inflight:
        from backend.tools.base import strip_tool_prefix

        name = strip_tool_prefix(item.get("tool"))
        tc_id = item.get("tool_call_id")
        if not name or not tc_id:
            continue
        tool = tool_registry.get(name)
        if tool is None:
            logger.warning("checkpoint: conv=%s in_flight 工具 %s 未注册，跳过重发", ctx.conv_id, name)
            continue
        try:
            args = json.loads(item.get("arguments") or "{}")
            if not isinstance(args, dict):
                args = {}
        except Exception:
            args = {}
        try:
            _started_at = float(item.get("started_at") or 0)
        except (TypeError, ValueError):
            _started_at = 0.0
        _elapsed = max(0.0, time.time() - _started_at) if _started_at > 0 else None
        _budget = _resend_total_budget_s(name, args, ctx.config)
        if _elapsed is not None and _elapsed >= _budget:
            logger.warning(
                "checkpoint: conv=%s in_flight 工具 %s 已运行 %.0fs 达上限 %.0fs，判定超时不再重发",
                ctx.conv_id, name, _elapsed, _budget,
            )
            await _resend_fill_skip(
                state, ctx, ckpt, name, tc_id,
                (f"崩溃恢复判定为超时（已运行 {int(_elapsed)}s，上限 {int(_budget)}s），"
                 "不再重发；请重新发起该工具调用"),
                "崩溃恢复：判定超时，不再重发",
            )
            continue
        _wait_s = (float(_RESEND_TIMEOUT_S) if _elapsed is None
                   else max(1.0, min(float(_RESEND_TIMEOUT_S), _budget - _elapsed)))
        # v3.7x：危险命令重发防护——崩溃恢复不重发可能杀掉父进程/系统进程的命令
        # （实测事故：in_flight 为 `taskkill /F /IM python.exe` 时重发会杀死后端自身，
        # 进程被强杀无 traceback，前端随之闪退）。命中黑名单的跳过执行，回填安全结果。
        if name == "command":
            _cmd = str(args.get("command") or "").strip()
            # P-1：改用 process_guard 共享分类器（覆盖 taskkill/pkill/killall/
            # Stop-Process/wmic 等全部进程终止形态，含按 PID 定点终止），保留
            # check_dangerous 通用黑名单与 taskmgr/restart 兜底；崩溃恢复一律
            # 不重发杀进程命令（恢复期无法信任清单协议）。
            from backend.orchestration.process_guard import classify_kill_command
            from backend.orchestration.assertion import check_dangerous as _check_dangerous
            _danger = (
                classify_kill_command(_cmd) is not None
                or _check_dangerous(_cmd) is not None
                or re.search(r"(taskmgr|\brestart\b)", _cmd, re.IGNORECASE)
            )
            if _danger:
                logger.warning(
                    "checkpoint: conv=%s in_flight 命令命中危险模式，跳过重发（%r）",
                    ctx.conv_id, _cmd[:200],
                )
                result = ToolResult(
                    success=False,
                    message="崩溃恢复跳过危险命令重发（该命令可能影响系统进程）",
                )
                content = _truncate_tool_result(
                    result.to_dict(), _tool_result_limit(ctx.config))
                try:
                    ckpt.append_journal({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": name,
                        "content": content,
                        "success": False,
                        "status": "done",
                    })
                except Exception as e:
                    logger.debug("checkpoint: conv=%s 危险命令跳过结果回填失败: %s", ctx.conv_id, e)
                idem = getattr(state, "idempotency_map", None)
                if idem is None:
                    idem = state.idempotency_map = {}
                idem[tc_id] = {
                    "content": content,
                    "meta": {"name": name, "success": False, "data": None},
                }
                ctx.recovered_journal.append({"role": "tool", "tool_call_id": tc_id, "content": content})
                try:
                    await emit(ctx.websocket, {
                        "type": "tool_event", "conversation_id": ctx.conv_id, "name": name,
                        "status": "error", "tool_call_id": tc_id,
                        "message": "崩溃恢复：跳过危险命令重发",
                    })
                except Exception:
                    pass
                continue
        if name in _NON_RESENDABLE_TOOLS:
            logger.warning(
                "checkpoint: conv=%s in_flight 工具 %s 属长时/委派类，跳过重发",
                ctx.conv_id, name,
            )
            result = ToolResult(
                success=False,
                message="崩溃恢复跳过重发（长时/委派类工具，子会话状态已丢失）；请重新发起该工具调用",
            )
            content = _truncate_tool_result(
                result.to_dict(), _tool_result_limit(ctx.config))
            try:
                ckpt.append_journal({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": name,
                    "content": content,
                    "success": False,
                    "status": "done",
                })
            except Exception as e:
                logger.debug("checkpoint: conv=%s 长时工具跳过结果回填失败: %s", ctx.conv_id, e)
            idem = getattr(state, "idempotency_map", None)
            if idem is None:
                idem = state.idempotency_map = {}
            idem[tc_id] = {
                "content": content,
                "meta": {"name": name, "success": False, "data": None},
            }
            ctx.recovered_journal.append({"role": "tool", "tool_call_id": tc_id, "content": content})
            try:
                await emit(ctx.websocket, {
                    "type": "tool_event", "conversation_id": ctx.conv_id, "name": name,
                    "status": "error", "tool_call_id": tc_id,
                    "message": "崩溃恢复：跳过长时/委派类工具重发",
                })
            except Exception:
                pass
            continue
        try:
            await emit(ctx.websocket, {
                "type": "tool_event", "conversation_id": ctx.conv_id, "name": name,
                "status": "running", "tool_call_id": tc_id,
                "message": ("崩溃恢复：重发未完成工具调用（复用同一 tool_call_id）"
                            + (f"，崩溃前已运行 {int(_elapsed)}s" if _elapsed is not None else "")),
            })
        except Exception:
            pass
        _beat = None
        if ctx.websocket is not None and _elapsed is not None and _wait_s >= 20:
            _beat = asyncio.ensure_future(_resend_progress_beat(
                ctx.websocket, ctx.conv_id, name, tc_id, _elapsed, _wait_s))
        try:
            result = await asyncio.wait_for(
                tool.execute(
                    **args,
                    __conv_id__=ctx.conv_id,
                    __workspace__=ctx.workspace or "",
                    __config__=ctx.config or {},
                    __memory__=ctx.memory,
                ),
                timeout=_wait_s,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "checkpoint: conv=%s in_flight 工具 %s 重发超时(%ss)，跳过",
                ctx.conv_id, name, _wait_s,
            )
            result = ToolResult(
                success=False,
                message=f"崩溃恢复重发超时({int(_wait_s)}s)；请重新发起该工具调用",
            )
        except Exception as e:
            result = ToolResult(success=False, message=f"重发执行异常: {e}")
        finally:
            if _beat is not None:
                _beat.cancel()
                try:
                    await asyncio.gather(_beat, return_exceptions=True)
                except asyncio.CancelledError:
                    pass
        content = _truncate_tool_result(
            result.to_dict(), _tool_result_limit(ctx.config))
        
        try:
            ckpt.append_journal({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": name,
                "content": content,
                "success": result.success,
                "status": "done",
            })
        except Exception as e:
            logger.debug("checkpoint: conv=%s in_flight 结果回填失败: %s", ctx.conv_id, e)
        
        idem = getattr(state, "idempotency_map", None)
        if idem is None:
            idem = state.idempotency_map = {}
        idem[tc_id] = {
            "content": content,
            "meta": {"name": name, "success": result.success, "data": None},
        }
        
        ctx.recovered_journal.append({"role": "tool", "tool_call_id": tc_id, "content": content})
        try:
            await emit(ctx.websocket, {
                "type": "tool_event", "conversation_id": ctx.conv_id, "name": name,
                "status": "done" if result.success else "error", "tool_call_id": tc_id,
                "message": "崩溃恢复：未完成工具调用已重发完成" if result.success else "崩溃恢复：工具重发失败",
            })
        except Exception:
            pass
        logger.info(
            "checkpoint: conv=%s in_flight 工具重发完成 name=%s tc=%s success=%s",
            ctx.conv_id, name, tc_id, result.success,
        )


async def _maybe_recover_checkpoint(state: PipelineState, ctx: FsmContext) -> None:
    """7.5-5 崩溃恢复检查（§4.6）：读检查点 meta（running 且未超龄）→ 校验 journal
    → 重建上下文（ctx.recovered_journal 供 build_messages 回放）→ 幂等 map 重建
    （journal 已完成工具结果预热）→ token 续计 → emit pipeline_recovered。"""
    try:
        from backend.orchestration.checkpoint import CheckpointManager
        from backend.config import get_data_dir

        ckpt = CheckpointManager(getattr(ctx.memory, "data_dir", "") or get_data_dir(), ctx.conv_id, ctx.config)
        recovery = ckpt.pending_recovery()
        if recovery is None:
            ctx.checkpoint_recovered = True
            return
        entries = recovery["entries"]
        if entries:
            
            
            
            _restore_state_from_journal(state, entries)
            
            
            
            
            
            
            
            _full_rt = _reasoning_roundtrip(ctx.config) == "full"
            ctx.recovered_journal, _orphan_tool_msgs = _replay_messages_from_journal(entries, _full_rt)
            if _orphan_tool_msgs:
                logger.warning(
                    "checkpoint: conv=%s journal 回放丢弃 %d 条无声明者的 tool 结果行（防悬空 tool_call_id）",
                    ctx.conv_id, _orphan_tool_msgs,
                )
            
            
            for e in entries:
                if e.get("role") == "tool" and e.get("tool_call_id") and e.get("status") != "pending":
                    idem = getattr(state, "idempotency_map", None)
                    if idem is None:
                        idem = state.idempotency_map = {}
                    idem[e["tool_call_id"]] = {
                        "content": e.get("content", ""),
                        "meta": {"name": e.get("name", ""), "success": e.get("success", True), "data": None},
                    }
        
        
        
        
        
        await _resend_in_flight_tools(state, ctx, ckpt, recovery)
        _norm_msgs, _norm_dropped, _norm_filled, _norm_repaired = _normalize_recovered_pairs(ctx.recovered_journal)
        ctx.recovered_journal = _norm_msgs
        if _norm_dropped or _norm_filled or _norm_repaired:
            logger.warning(
                "checkpoint: conv=%s 恢复回放协议单元自愈：丢弃 %d 条孤儿/重复 tool 结果行，"
                "为 %d 个缺结果的 tool_call_id 补失败结果，为 %d 个缺 id/重复 id 的 "
                "tool_call 合成唯一 id（防发送前配对校验中断）",
                ctx.conv_id, _norm_dropped, _norm_filled, _norm_repaired,
            )
        if recovery["token_total"]:
            state.cost_total = max(state.cost_total or 0, float(recovery["token_total"]))
        ctx.checkpoint_recovered = True
        ckpt.mark_recovered(
            recovery,
            "crash_recover" if recovery.get("status") == "running" else "interrupt_resume",
        )
        
        try:
            await emit(ctx.websocket, {
                "type": "pipeline_recovered",
                "conversation_id": ctx.conv_id,
                "recovered": True,
                "recovery_reason": recovery.get("meta", {}).get("recovery_reason"),
                "degraded": recovery["degraded"],
                "in_flight": recovery["in_flight"],
                "journal_entries": len(entries),
                "status": recovery.get("status"),
                "interrupt_reason": recovery.get("interrupt_reason"),
                "entries_truncated": recovery.get("entries_truncated", False),
                "auto_resume": bool(((ctx.config or {}).get("checkpoint") or {}).get("auto_resume", False)),
            })
        except Exception:
            pass
        logger.info(
            "checkpoint: conv=%s 崩溃恢复完成 entries=%d degraded=%s in_flight=%s",
            ctx.conv_id, len(entries), recovery["degraded"], recovery["in_flight"],
        )
    except Exception as e:
        logger.warning("checkpoint: conv=%s 恢复检查失败（不阻塞主流程）: %s", ctx.conv_id, e)
        ctx.checkpoint_recovered = True


async def step(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """单步编排（每用户消息最多被 main.py 循环调用，直到可 break 的等待点）。"""
    _t0 = time.perf_counter()

    
    if not ctx.checkpoint_recovered:
        await _maybe_recover_checkpoint(state, ctx)

    
    
    
    from backend.orchestration.budget import check_budget_status

    budget_status = check_budget_status(state, ctx.config)
    stats = getattr(state, "anchor_stats", None)
    if stats is None:
        stats = state.anchor_stats = {}
    if budget_status in ("notice", "warn", "exceed"):
        _cost_b = getattr(state, "cost_budget", None)
        
        _ratio = round((state.cost_total or 0.0) / _cost_b, 4) if _cost_b else None
        if budget_status == "notice" and not stats.get("budget_notice_60"):
            stats["budget_notice_60"] = True
            await emit(ctx.websocket, {
                "type": "cost_notice",
                "conversation_id": state.conv_id,
                "level": "notice",
                "cost_total": state.cost_total,
                "cost_budget": _cost_b,
                "ratio": _ratio,
                "message": f"本轮成本已达预算 60%（当前 {state.cost_total or 0}），注意控制规模",
            })
        elif budget_status == "warn" and not stats.get("budget_warn_75"):
            stats["budget_warn_75"] = True
            from backend.metrics import count_budget_warn
            count_budget_warn()
            await emit(ctx.websocket, {
                "type": "cost_warning",
                "conversation_id": state.conv_id,
                "level": "warn",
                "cost_total": state.cost_total,
                "cost_budget": _cost_b,
                "ratio": _ratio,
                "message": f"本轮成本已达预算 75%（当前 {state.cost_total or 0}），请留意",
            })
        elif budget_status == "exceed" and not stats.get("budget_exceed_sent"):
            stats["budget_exceed_sent"] = True
            from backend.metrics import count_budget_exceed
            count_budget_exceed()
            await emit(ctx.websocket, {
                "type": "cost_warning",
                "conversation_id": state.conv_id,
                "level": "critical",
                "cost_total": state.cost_total,
                "cost_budget": _cost_b,
                "ratio": _ratio,
                "message": f"本轮成本已超预算上限（当前 {state.cost_total or 0}），请留意",
            })

    
    if state.abort_reason:
        return state

    
    
    
    

    
    _tok_s, _tok_c = fsm_state_var.set(state), fsm_ctx_var.set(ctx)
    try:
        
        if state.gate:
            if state.gate == Gate.WAIT_CONFIRM and ctx.user_message:
                
                
                
                
                
                state = await _handle_confirm_response(state, ctx, store)
            else:
                
                
                try:
                    from backend.orchestration.checkpoint import CheckpointManager
                    from backend.config import get_data_dir

                    CheckpointManager(getattr(ctx.memory, "data_dir", "") or get_data_dir(), ctx.conv_id, ctx.config).finish("done")
                except Exception as e:
                    logger.debug("checkpoint: conv=%s gate 等待归档失败: %s", ctx.conv_id, e)
                return state  
        elif state.mode is None:
            
            
            state = await _first_turn(state, ctx, store)
        else:
            
            
            
            
            
            
            state._first_write_approved = False
            
            
            state = await _run_autonomy(state, ctx, store)
    finally:
        fsm_state_var.reset(_tok_s)
        fsm_ctx_var.reset(_tok_c)

    
    
    store.save(state)
    
    
    if state.gate or state.abort_reason or state.turn_done:
        try:
            from backend.orchestration.checkpoint import CheckpointManager, RESUMABLE_ABORT_REASONS
            from backend.config import get_data_dir

            ckpt = CheckpointManager(getattr(ctx.memory, "data_dir", "") or get_data_dir(), ctx.conv_id, ctx.config)
            _reason = str(state.abort_reason or "")
            _keep = bool(_reason) and _reason in RESUMABLE_ABORT_REASONS and not state.gate
            ckpt.finish(
                "interrupted" if _keep else ("abort" if _reason else "done"),
                reason=_reason or None,
                keep_journal=_keep,
            )
        except Exception as e:
            logger.debug("checkpoint: conv=%s turn 归档失败: %s", ctx.conv_id, e)
    try:
        await emit(ctx.websocket, {
            "type": "pipeline_progress",
            "conversation_id": state.conv_id,
            "mode": state.mode,
            "gate": state.gate,
            "need_split": state.need_split,
        })
    except Exception:
        pass
    logger.info(
        "fsm step: conv=%s mode=%s gate=%s elapsed_ms=%.1f",
        state.conv_id, state.mode, state.gate, (time.perf_counter() - _t0) * 1000,
    )
    return state





async def _first_turn(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """首轮：v3.63 定稿——无模式分档，初始化后直接进自主循环。

    mode 字段保留仅作「会话已初始化」标记（v3.85 固定 solo，前端徽标已移除）。
    entry_guard 仍调用（附件超限/无 vision 主模型等机械兜底，need_split 信号）。

    v3.22：active_role 跨轮保留——set_role 锁定的角色不在本轮重置（新会话默认 main），
    协作对象列表按 active_role 计算；解除锁定走 reset_role（复位 main + 推事件）。
    """
    state.collaborators = compute_collaborators(state.active_role or "main", None)
    state.requirement = ctx.user_message

    
    if ctx.files:
        try:
            await _preload_attachments(state, ctx)
        except Exception as e:
            logger.debug("fsm first_turn: conv=%s 附件预读失败: %s", state.conv_id, e)

    need_split, _guard_reason = entry_guard(
        ctx.user_message, ctx.images, ctx.files, ctx.config,
        role=state.active_role or "main",
    )
    state.need_split = need_split

    state.mode = "solo"
    await emit(ctx.websocket, {
        "type": "mode_decided",
        "conversation_id": state.conv_id,
        "mode": "solo",
        "need_split": need_split,
        "reason": "固定 solo 模式（v3.85 起无模式分档）",
    })
    logger.info("fsm first_turn: conv=%s 首轮 → 自主循环", state.conv_id)
    return await _run_flow_entry(state, ctx, store)



_AT_ROLE_NAME_TO_KEY = {
    "大哥": "main", "专家": "expert", "牛马": "worker",
    "临时工": "subtask", "评审员": "inspector",
}
_AT_ROLE_KEYS = ("main", "expert", "worker", "subtask", "inspector")
_AT_ROLE_RE = re.compile(
    r"^@(" + "|".join(list(_AT_ROLE_NAME_TO_KEY) + list(_AT_ROLE_KEYS)) + r")"
)


def resolve_at_role(text: str, extra_names: dict | None = None) -> tuple[Optional[str], str]:
    """解析用户消息开头的 @角色 指令：命中返回 (role_key, 剥离后的消息文本)，
    否则 (None, 原文本)。剥离：@角色 后紧跟的空白/标点一并移除（纯「@角色」→ 空文本）。

    重名保护：自定义名不得覆盖默认名或已被占用的名字——把某角色改名成「大哥」时
    曾导致 @大哥 被解析成该角色（2026-10 用户报告），冲突项一律跳过（默认名优先）。"""
    if not text:
        return None, text or ""
    name_map = dict(_AT_ROLE_NAME_TO_KEY)
    if extra_names:
        for k, v in extra_names.items():
            s = str(k or "").strip()
            if not s or s in name_map:
                continue
            name_map[s] = v
    if name_map == _AT_ROLE_NAME_TO_KEY:
        m = _AT_ROLE_RE.match(text)
    else:
        alts = sorted({*name_map, *_AT_ROLE_KEYS}, key=len, reverse=True)
        m = re.match(r"^@(" + "|".join(re.escape(a) for a in alts) + r")", text)
    if not m:
        return None, text
    raw = m.group(1)
    role = name_map.get(raw, raw)
    rest = text[m.end():]
    rest = rest.lstrip(" \t\r\n，,：:、;；。.!！?？")
    return role, rest


def resolve_user_addressee(at_role: str, active_role: str, role_locked: bool) -> str:
    if str(at_role or "").strip():
        return str(at_role).strip()
    if role_locked:
        return str(active_role or "").strip()
    return ""




def _tools_for_ctx(ctx, role: str = "main", solo: bool = False) -> list[dict]:
    """v3.85 固定 solo + 工具收敛：所有顶层角色（main/@角色）统一注入
    MAIN_TOOLSET 白名单（机械核心/检索/护栏 + 语义 6 件套），不再区分
    协作/双模式工具集；「计划」权限档（permission_mode=plan）只注入只读子集
    （write/command 权限工具不暴露——模型拿不到写工具即无写权限）。

    v3.88：debug_test 仅软件开发/系统优化场景注入（用户拍板：其余场景不暴露
    ——场景判定 is_code_expertise，无场景/未知场景故障关闭不注入）。

    solo 参数保留仅为兼容旧调用点，不再影响工具集。
    内部机制工具（subtask/batch_subtasks/read_subtask_result/delegate/
    request_review/outline/symbol_detail/read_lines/project_index）保留注册
    供子会话与锚点通道使用，但不在 MAIN_TOOLSET → 顶层模型不可见。
    """
    from backend.core.context import resolve_permission_mode
    from backend.tools import tool_registry, is_tool_exposed
    from backend.tools.base import strip_tool_prefix

    only_readonly = resolve_permission_mode(ctx.config or {}) == "plan"
    schemas = tool_registry.list_openai_schemas(only_readonly=only_readonly)

    def _visible_name(schema: dict) -> str:
        return strip_tool_prefix(schema.get("function", {}).get("name") or "")

    schemas = [s for s in schemas if is_tool_exposed(_visible_name(s))]
    
    
    from backend.agents.scene_router import is_code_expertise

    _tags = []
    try:
        _mem = getattr(ctx, "memory", None)
        if _mem is not None:
            _tags = _mem.get_expertise(getattr(ctx, "conv_id", "") or "") or []
    except Exception:
        _tags = []
    if not any(is_code_expertise(t) for t in _tags):
        schemas = [s for s in schemas if _visible_name(s) != "debug_test"]
    from backend.tools.web_tools import resolve_deepseek_web_credentials

    if not resolve_deepseek_web_credentials(ctx.config or {})[0]:
        schemas = [s for s in schemas if _visible_name(s) != "web_search"]
    from backend.core.prompt_registry import substitute_role_names_deep

    return substitute_role_names_deep(schemas, ctx.config)


def _finalize_interrupted_draft(ctx, exec_role: str, result: dict) -> None:
    """整轮失败收尾（llm_error / 熔断等）：把本轮草稿定稿为 interrupted。

    此前此处只 flush 草稿（消息停在 draft 状态）→ 用户看到的「只有思考没有正文」
    一旦整轮失败，思考即丢失（2026-09-26 生产事故）。改为定稿：已产出的正文与思考
    全部落库，正文为空时用失败提示兜底（流中断口径「流输出中断，请稍后重试」）。
    """
    try:
        entry = draft_registry.get_entry(ctx.conv_id)
        if draft_registry.flush_conv(ctx.conv_id):
            entry = draft_registry.get_entry(ctx.conv_id) or entry
        mid = (entry or {}).get("msg_id")
        _d_text, _d_reason = entry["getter"]() if entry else ("", "")
        _d_text = (_d_text or "").strip()
        _d_reason = (_d_reason or "").strip()
        _body = _d_text or (result.get("error") or "").strip()
        if mid and (_body or _d_reason):
            ctx.memory.finalize_draft_message(
                mid, _body, reasoning_content=_d_reason, msg_type="interrupted"
            )
        elif _body or _d_reason:
            ctx.memory.add_message(
                ctx.conv_id, "assistant", _body,
                msg_type="interrupted", source="direct", speaker=exec_role,
                reasoning_content=_d_reason,
                client_msg_id=draft_registry.turn_client_id(ctx.conv_id),
            )
    except Exception as e:
        logger.warning("fsm abort: conv=%s 中断内容定稿失败: %s", ctx.conv_id, e)
    draft_registry.unregister(ctx.conv_id)


async def _run_autonomy(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """18 号设计细则 1：自主循环——唯一默认执行链（话事人模型自主编排）。

    main 角色全工具循环（工具按当前形态档位过滤，细则 3/6）；系统提示注入
    「话事人」引导（澄清/计划/委派/执行/验证/确认/汇报由模型自主决定）；
    回合收尾沿用 `_finish_turn`（含 A 通道【意图】/【编排】声明消费）。

    - 方法论参考注入（细则 4）：flow skill 降级为方法论索引（可选参考，
      模型自主决定是否 file_read 详情，不强制注入阶段序列）；
    - plan_list 提取保留（待办清单展示数据源，细则 9），但**不再触发 mode
      升级/强制 gate**（v3.85 固定 solo，无模式分档）；
    - v3.85 工具收敛：顶层模型统一 MAIN_TOOLSET（机械核心/检索/护栏 + 语义 6 件套），
      委派/评审/子会话通道为内部机制，不再对顶层模型暴露。
    """
    from backend.orchestration.role_runner import run_role_turn
    from backend.tools import tool_registry
    from backend.memory.budget import ContextBudgetManager, enforce_budget

    
    exec_role = state.active_role or "main"
    
    
    
    solo = True  # v3.85 固定 solo：全量工具 + 完整命令环境引导，不再区分双模式
    
    rc = build_role_context(exec_role, ctx, effort=ctx.reasoning_effort or "")
    msgs = build_messages(state, ctx, role=exec_role, persona="host", solo=solo)
    _budget_mgr = ContextBudgetManager(ctx.config or {})
    if _budget_mgr.enabled:
        msgs = enforce_budget(msgs, _budget_mgr)
    
    tools = _tools_for_ctx(ctx, role=exec_role, solo=solo)
    guards = (ctx.config or {}).get("guards", {}) or {}

    result = await run_role_turn(
        state, ctx, rc, msgs, tools,
        reasoning_effort=rc.reasoning_effort,
        max_tool_iters=guards.get("max_tool_iters", 2500),
    )
    if (result.get("error") or state.abort_reason) and not result.get("force_done"):
        if state.abort_reason == "user" and result.get("stopped"):
            text = (result.get("text") or "").strip()
            entry = draft_registry.get_entry(ctx.conv_id)
            mid = (entry or {}).get("msg_id")
            if text:
                finalized = False
                if mid:
                    try:
                        finalized = ctx.memory.finalize_draft_message(
                            mid, text,
                            reasoning_content=(result.get("reasoning") or "").strip(),
                            msg_type="interrupted",
                        )
                    except Exception as e:
                        logger.warning("fsm abort: conv=%s 草稿定稿失败: %s", ctx.conv_id, e)
                if not finalized:
                    try:
                        ctx.memory.add_message(
                            ctx.conv_id,
                            "assistant",
                            text,
                            msg_type="interrupted",
                            source="direct",
                            speaker=exec_role,
                            reasoning_content=(result.get("reasoning") or "").strip(),
                            client_msg_id=draft_registry.turn_client_id(ctx.conv_id),
                        )
                    except Exception as e:
                        logger.warning("fsm abort: conv=%s 中断内容落库失败: %s", ctx.conv_id, e)
            else:
                try:
                    if draft_registry.flush_conv(ctx.conv_id):
                        entry = draft_registry.get_entry(ctx.conv_id)
                        mid = (entry or {}).get("msg_id")
                        if mid:
                            _d_text, _d_reason = entry["getter"]()
                            ctx.memory.finalize_draft_message(
                                mid, _d_text, reasoning_content=_d_reason, msg_type="interrupted"
                            )
                except Exception as e:
                    logger.warning("fsm abort: conv=%s 思考草稿定稿失败: %s", ctx.conv_id, e)
            draft_registry.unregister(ctx.conv_id)
        else:
            _finalize_interrupted_draft(ctx, exec_role, result)
        return state

    return await _finish_turn(state, ctx, result, speaker=exec_role)











async def _handle_requirement_response(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """需求确认响应（18 号细则 5：模型自主 request_confirm(confirm_type=requirement) 的消费）。

    确认 → requirement_confirmed=True → 重进自主循环（后续澄清/计划/执行由模型自主）；
    补充/修改 → 需求追加后重进自主循环（模型看到补充意见后自主调整）。
    强制需求沟通轮已退役（不再锁定需求环节）。
    """
    msg = (ctx.user_message or "").strip()
    state.gate = None
    state.confirm_kind = "plan"
    if _is_confirm(msg):
        state.requirement_confirmed = True
        await emit(ctx.websocket, {
            "type": "mode_decided",
            "conversation_id": state.conv_id,
            "mode": state.mode,
            "need_split": state.need_split,
            "reason": "用户确认需求 → 进入制定计划",
        })
        logger.info("fsm req: conv=%s 用户确认需求 → 自主循环继续 mode=%s", state.conv_id, state.mode)
        
        return await _run_autonomy(state, ctx, store)

    
    base = state.requirement or ctx.user_message
    state.requirement = f"{base}\n\n用户补充需求：{msg}"
    state.plan_list = []   
    state.requirement_confirm = None
    await emit(ctx.websocket, {
        "type": "mode_decided",
        "conversation_id": state.conv_id,
        "mode": state.mode,
        "need_split": state.need_split,
        "reason": "用户补充需求，重新确认",
    })
    return await _run_autonomy(state, ctx, store)


def _is_confirm(msg: str) -> bool:
    """用户 gate 响应判定：确认 or 修改（M-opt B3 两层规则 + 兜底修改）。

    14 号 §3.1：逻辑已迁移至 backend/orchestration/text_classifier.py
    （TextIntentClassifier.is_confirm，词表配置化 + 规则注册）；本函数为薄委托，
    签名与行为不变（既有测试矩阵即 golden）。
    """
    from backend.orchestration.text_classifier import classifier
    return classifier.is_confirm(msg)


async def _handle_confirm_response(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """用户 gate 响应分发器（P0-3 注册表版，13 号设计 §5.3「策略」模式）。

    原 if/elif 五分支（requirement/stage_plan/stage/budget/plan）拆为独立
    handler 注册进 confirms 注册表；新增确认类型 = 注册一行。

    """
    handler = get_confirm_handler(state.confirm_kind)
    return await handler(state, ctx, store)


async def _handle_plan_confirm(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """确认响应（默认 confirm_kind="plan"；18 号细则 5 自主确认语义）：
    确认 → 重进自主循环（模型继续后续工作）；修改意见 → 追加到需求后重进自主循环。
    同时作为 intent/execute/first_write 等自主确认类型的统一消费 handler。"""
    msg = (ctx.user_message or "").strip()
    state.gate = None
    if _is_confirm(msg):
        
        state.test_loop_count = 0
        await emit(ctx.websocket, {
            "type": "plan_confirmed",
            "conversation_id": state.conv_id,
            "mode": state.mode,
        })
        logger.info("fsm confirm: conv=%s 用户确认 → 自主循环继续 mode=%s", state.conv_id, state.mode)
        return await _run_autonomy(state, ctx, store)

    
    state.gate = None
    state.plan_list = []
    state.requirement_confirm = None
    
    
    stats = getattr(state, "anchor_stats", None)
    if stats:
        stats.pop("last_delegate_goal", None)
    base = state.requirement or ctx.user_message
    state.requirement = f"{base}\n\n用户修改意见：{msg}"
    await emit(ctx.websocket, {
        "type": "mode_decided",
        "conversation_id": state.conv_id,
        "mode": state.mode,
        "need_split": state.need_split,
        "reason": "用户提出修改，重新出计划",
    })
    return await _run_autonomy(state, ctx, store)


async def _handle_first_write_confirm(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """首次写操作兜底确认（confirm_kind="first_write"，18 号细则 5.2 新增）：

    - 确认 → 置 `_first_write_approved` 放行标记 → 重进自主循环
      （该回合后续写操作不再重复确认，T5）；
    - 修改/拒绝 → 意见追加 requirement，不置放行标记，重进自主循环
      （模型看到意见后调整，写操作仍会被兜底确认拦截）。
    """
    msg = (ctx.user_message or "").strip()
    state.gate = None
    if _is_confirm(msg):
        state._first_write_approved = True
        await emit(ctx.websocket, {
            "type": "plan_confirmed",
            "conversation_id": state.conv_id,
            "mode": state.mode,
        })
        logger.info("fsm confirm: conv=%s 首次写确认通过 → 本回合写操作放行", state.conv_id)
        return await _run_autonomy(state, ctx, store)
    base = state.requirement or ctx.user_message
    state.requirement = f"{base}\n\n用户修改意见：{msg}"
    logger.info("fsm confirm: conv=%s 首次写确认被修改 → 调整后重进自主循环", state.conv_id)
    return await _run_autonomy(state, ctx, store)



_CLARIFY_MARKERS = (
    "请确认", "确认一下", "您看", "你看", "是否", "可以吗", "行吗",
    "对吗", "对不对", "麻烦确认", "确认后", "请回复",
)


def _is_full_answer(text: str) -> bool:
    """v3.48 按需澄清：understand 输出是否已是完整回答（vs 简短理解复述/澄清）。

    启发式（模型自判为主，本函数仅兜底防中间态）：
    - 以问句结尾或含征询词 → 澄清征询，非完整回答；
    - 短文本（<120 字）→ 复述/澄清（hard 形态的完整回答通常更长；短答案场景
      走 easy 单阶段直达，不经 understand 确认）；
    - 含 markdown 结构（标题/列表/表格）或较长篇幅（≥300 字）→ 完整回答。
    假阴性代价 = 多一次确认（体验打折，无害）；假阳性代价 = 静默跳过确认
    （状态机不一致）——阈值取向保守。
    """
    t = (text or "").strip()
    if not t:
        return False
    if t.rstrip().endswith(("？", "?")):
        return False
    if any(m in t for m in _CLARIFY_MARKERS):
        return False
    if len(t) < 120:
        return False
    if any(m in t for m in ("\n##", "\n###", "\n- ", "\n1.", "\n* ", "\n|")):
        return True
    return len(t) >= 300


async def _preload_attachments(state: PipelineState, ctx: FsmContext) -> None:
    """understand 阶段前置：自动预读附件文档（步骤 C，用户拍板）。

    对 `ctx.files` 逐个走 file_read 管线（记录 doc_cache + mtime/hash），
    内容经 `_inject_doc_front` 注入后续轮上下文（understand 轮之后 plan/
    execute 阶段可见文档内容）；读取失败仅告警不阻塞。
    """
    files = ctx.files or []
    if not files:
        return
    from backend.tools.file_tools import FileReadTool

    tool = FileReadTool()
    for p in files:
        try:
            r = await tool.execute(p, __memory__=ctx.memory, __conv_id__=state.conv_id, full=True)
            if r.success:
                logger.info("fsm preload: conv=%s 附件预读成功: %s", state.conv_id, p)
            else:
                logger.warning("fsm preload: conv=%s 附件预读失败 %s: %s",
                               state.conv_id, p, r.message)
        except Exception as e:
            logger.debug("fsm preload: conv=%s 附件预读异常 %s: %s", state.conv_id, p, e)


def _scene_system_prompt(state: PipelineState, ctx: FsmContext) -> str:
    """会话绑定场景 → 系统提示词（v3.41：场景选择权交给用户）。

    场景存 conversations.expertise（内置英文标签 / 手动切换可能中文名），
    经 load_scene_prompts 合并视图取 system_prompt（内置/自定义同路径）。
    """
    try:
        expertise = ctx.memory.get_expertise(ctx.conv_id) or []
        if not expertise:
            return ""
        tag = expertise[0]
        from backend.agents.scene_router import load_scene_prompts
        scenes = load_scene_prompts(ctx.config or {})
        
        if tag not in scenes:
            for key, meta in scenes.items():
                if meta.get("name") == tag:
                    return str(meta.get("system_prompt") or "")
            return ""
        return str(scenes.get(tag, {}).get("system_prompt") or "")
    except Exception as e:
        logger.debug("fsm scene: conv=%s 场景提示词注入失败: %s", ctx.conv_id, e)
        return ""


async def _run_flow_entry(state: PipelineState, ctx: FsmContext, store: PipelineStore) -> PipelineState:
    """18 号设计细则 1：执行链统一入口——所有 mode handler 绑定此函数。

    直接走 `_run_autonomy`（自主循环）——不再有 flow_key 路由分支
    （force_flow 路径与 `_run_flow_exec` 阶段机已退役删除，细则 8）；
    首轮形态未锁定不再强制 understand 轮（`_run_understand_only` 已删，
    由模型自主决定首轮是否澄清）。
    """
    return await _run_autonomy(state, ctx, store)






_TEST_LIST_JSON_RE = re.compile(r"\{[\s\S]*\"test_list\"[\s\S]*\}")


def _extract_test_list_from_text(text: str) -> list:
    """从模型文本兜底解析 test_list（§7.2：用户确认后大哥 emit 一次）。

    兼容三种形态（与 extract_plan_list 对称）：
    1. 代码块围栏 ```json ... ```
    2. 独立 JSON：{"test_list": ["pytest ...", {"name":"...", "command":"..."}]}
    3. 文本中嵌入 JSON 片段
    条目规范化为 [{name, command}]（与 anchors._normalize_test_list 一致）。
    失败返回 []（调用方按「未 emit」处理，机械测试通道会拒绝并反向提示）。
    """
    if not text:
        return []
    candidates = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text):
        candidates.append(m.group(1))
    m = _TEST_LIST_JSON_RE.search(text)
    if m:
        candidates.append(m.group(0))
    candidates.append(text)

    for cand in candidates:
        try:
            data = json.loads(cand.strip())
        except Exception:
            continue
        lst = data.get("test_list") if isinstance(data, dict) else data
        if not isinstance(lst, list) or not lst:
            continue
        out = []
        for i, item in enumerate(lst):
            if isinstance(item, str):
                out.append({"name": (item[:60] + "…") if len(item) > 60 else item, "command": item})
            elif isinstance(item, dict):
                cmd = item.get("command") or item.get("cmd") or ""
                name = item.get("name") or item.get("step") or (cmd[:60] if cmd else f"test-{i + 1}")
                if cmd:
                    out.append({"name": name, "command": cmd})
        if out:
            return out
    return []




def _anchor_completion(state: PipelineState) -> dict:
    """汇报时输出锚点完成度（§4.1）。

    v3.59.2（用户拍板 2026-08-13）：「未评审即交付」透明化兜底整套退役——
    unreviewed_delivery/plan_unreviewed 旗标与 marker 前置句、前端补评按钮、
    后端补评锚点（request_supplement_review）全部删除。评审仍由模型按协作
    指引自主调 request_review（不做未评审兜底标注）。
    """
    stats = getattr(state, "anchor_stats", None) or {}
    plan_reviews = getattr(state, "plan_review_verdicts", None) or []
    deliver_reviews = getattr(state, "deliver_review_verdicts", None) or []
    has_test_list = bool(getattr(state, "test_list", None))
    tests_run = stats.get("run_mechanical_tests", 0) > 0
    return {
        "anchors_triggered": stats,
        "plan_reviewed": len(plan_reviews) > 0,
        "deliverable_reviewed": len(deliver_reviews) > 0,
        "tests_run": tests_run,
        "test_list_emitted": has_test_list,
    }




async def _finish_turn(state: PipelineState, ctx: FsmContext, result: dict,
                       *, speaker: str = "main") -> PipelineState:
    """工具循环结束后统一收尾：汇报落库 + done 事件（含锚点完成度，§4.1/§12#24）。

    speaker：发言角色归属（2026-08-10）——默认 main（大哥）。当前多角色场景
    （头脑风暴/指定角色发言）由调用方逐条落库并以空文本收尾（不落库），本参数
    保留供未来需要由 _finish_turn 直接落库的角色轮使用。text 为空时不落库。"""
    
    
    turn_ms = None
    try:
        _t0 = getattr(state, "_turn_t0", None)
        if _t0:
            turn_ms = (time.perf_counter() - _t0) * 1000
            from backend.metrics import record_task_duration

            record_task_duration(turn_ms)
    except Exception:
        pass
    text = (result.get("text") or "").strip()
    stream_interrupted = bool(result.get("stream_interrupted"))
    reasoning = (result.get("reasoning") or "").strip()  

    
    
    
    try:
        from backend.core.context import get_deliverables

        declared = get_deliverables()
        if declared:
            existing = list(getattr(state, "deliverables", None) or [])
            merged = list(existing)
            for d in declared:
                if d not in merged:
                    merged.append(d)
            state.deliverables = merged
    except Exception as e:
        logger.debug("fsm finish: conv=%s 交付物收集失败: %s", ctx.conv_id, e)

    completion = _anchor_completion(state)
    db_msg_id = None
    if text:
        try:
            from backend.core.context import get_generated_images, get_generated_videos

            gen_images = get_generated_images()
            gen_videos = get_generated_videos()
            entry = draft_registry.get_entry(ctx.conv_id)
            mid = (entry or {}).get("msg_id")
            finalized = False
            if mid:
                try:
                    finalized = ctx.memory.finalize_draft_message(
                        mid, text, reasoning_content=reasoning,
                        msg_type="interrupted" if stream_interrupted else "normal",
                        images=gen_images or None,
                        videos=gen_videos or None,
                        turn_duration_ms=int(turn_ms) if turn_ms is not None else None,
                    )
                    if finalized:
                        db_msg_id = mid
                except Exception as e:
                    logger.warning("fsm finish: conv=%s 草稿定稿失败: %s", ctx.conv_id, e)
            if not finalized:
                db_msg_id = ctx.memory.add_message(
                    ctx.conv_id, "assistant", text,
                    msg_type="interrupted" if stream_interrupted else "normal",
                    source="direct", speaker=speaker,
                    reasoning_content=reasoning, images=gen_images or None,
                    videos=gen_videos or None,
                    client_msg_id=draft_registry.turn_client_id(ctx.conv_id),
                    turn_duration_ms=int(turn_ms) if turn_ms is not None else None)
        except Exception as e:
            logger.warning("fsm finish: conv=%s 落库失败: %s", ctx.conv_id, e)
    try:
        from backend.orchestration.tool_anchors import store_turn_anchors

        store_turn_anchors(_tool_anchor_data_dir(ctx), ctx.conv_id, db_msg_id,
                           (result or {}).get("anchors") or [])
    except Exception as e:
        logger.debug("fsm finish: conv=%s 工具锚点落盘失败: %s", ctx.conv_id, e)
    draft_registry.unregister(ctx.conv_id)

    try:
        from backend.core.context import get_generated_images as _ggi

        gen_images_evt = _ggi()
    except Exception:
        gen_images_evt = []
    try:
        from backend.core.context import get_generated_videos as _ggv

        gen_videos_evt = _ggv()
    except Exception:
        gen_videos_evt = []
    try:
        await emit(ctx.websocket, {
            "type": "done",
            "conversation_id": state.conv_id,
            "mode": state.mode,
            "content": text,
            "speaker": speaker,
            "turn_duration_ms": turn_ms,
            "cost_total": state.cost_total,
            "tokens_total": sum(state.tokens_by_role.values()),
            "anchor_completion": completion,
            "images": gen_images_evt,
            "videos": gen_videos_evt,
            "msg_id": db_msg_id,
            "interrupted": stream_interrupted,
        })
    except Exception as e:
        
        
        
        logger.warning(
            "fsm finish: conv=%s done 推送失败（仍落库 turn_done）: %s",
            ctx.conv_id, e,
        )
    logger.info(
        "fsm finish: conv=%s done mode=%s cost=%.4f anchors=%s",
        state.conv_id, state.mode, state.cost_total, completion,
    )
    
    
    
    
    
    
    state.turn_done = True
    return state







register_confirm_handler("requirement", _handle_requirement_response)



register_confirm_handler("plan", _handle_plan_confirm)
register_confirm_handler("intent", _handle_plan_confirm)
register_confirm_handler("execute", _handle_plan_confirm)

register_confirm_handler("first_write", _handle_first_write_confirm)
