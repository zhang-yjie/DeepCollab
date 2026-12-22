"""backend/skill_engine/service.py — SkillService 门面：注册表/存储/仲裁/运行时装配。

main 启动时 init_skill_service(conn, conn_lock) 完成；工具层经 get_skill_service()
获取运行时；测试可用 reset_skill_service() 重置。

Skill Package Runtime v1 扩展（docs/skill-package-runtime-v1-design.md §5）：
触发词内存索引（normalized_trigger -> skill_id），由加载/重载/启停/删除统一重建；
match_trigger 完全相等匹配；activate_by_trigger 与 skill_start 复用同一激活写路径。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import uuid
from typing import Any, Callable, Optional

import yaml

from backend.skill_engine.definition import (
    SCHEMA_VERSION,
    normalize_package_meta,
    normalize_trigger,
    parse_definition,
    parse_skill_front_matter,
)
from backend.skill_engine.arbiter import SkillArbiter
from backend.skill_engine.errors import (
    NotStateMachineError,
    SkillAlreadyActiveError,
    SkillDisabledError,
)
from backend.skill_engine.registry import SkillRegistry
from backend.skill_engine.registry import cross_validate_meta
from backend.skill_engine.repository import SkillRepository
from backend.skill_engine.runtime import SkillRuntime
from backend.skill_engine.state_store import SkillStateStore


logger = logging.getLogger(__name__)


def default_skills_dir() -> str:
    """仓库根 skills/ 目录（backend/skill_engine 上溯两级）。"""
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "skills",
    )


def default_user_skills_dir() -> str:
    """用户技能目录：<data_dir>/skills（运行时计算，测试可经 env 隔离）。"""
    from backend.config import get_data_dir
    return os.path.join(get_data_dir(), "skills")


def default_skills_state_file() -> str:
    """禁用清单文件：<data_dir>/skills_state.json。"""
    from backend.config import get_data_dir
    return os.path.join(get_data_dir(), "skills_state.json")


def user_package_dir_guard(user_dir: str, skill_id: str,
                           package_dir: str) -> Optional[str]:
    """删除守卫：待删目录必须正是 <user_dir>/<skill_id>（realpath 归一后比对）。

    返回规范化路径；包目录缺失/越界/符号链接指向外部一律返回 None（拒绝删除）。
    """
    if not package_dir or not skill_id or not user_dir:
        return None
    expected = os.path.realpath(os.path.join(user_dir, skill_id))
    actual = os.path.realpath(package_dir)
    if os.path.normcase(actual) != os.path.normcase(expected):
        return None
    return actual


def _is_link(path: str) -> bool:
    """符号链接或目录联接（Windows junction）判定。"""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(path))


_SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9.\-]{1,32}$")


def _render_skill_md(name: str, version: str, description: str,
                     instructions: str, meta: dict) -> str:
    """宿主渲染 SKILL.md：front matter（yaml 生成，防转义错误）+ 注册表可解析的头部。

    注册表从正文首个 `# ` 行取 name、`version:` 行取版本、首个 `> ` 行取描述，
    因此头部三行由宿主按结构化字段固定生成，模型只提供 instructions 正文。
    """
    meta_clean = {k: v for k, v in meta.items() if v not in (None, "", [], {})}
    header = ""
    if meta_clean:
        header = ("---\n"
                  + yaml.safe_dump(meta_clean, allow_unicode=True,
                                   sort_keys=False).rstrip("\n")
                  + "\n---\n\n")
    return header + (f"# {name}\n\nversion: {version}\n\n> {description}\n\n"
                     + instructions.rstrip() + "\n")


def _validate_contract(skill_md: str, wf: dict) -> list[str]:
    """包内契约校验（泛化自 data-migration 契约测试）：workflow.json guard 引用的

    工具结果键（tool_result_success）与用户决策名（user_decision_equals）必须在
    SKILL.md 正文声明——模型据此提交事件，缺声明则运行期无法推进。返回错误列表。
    """
    tool_keys: set[str] = set()
    decisions: set[str] = set()
    for sd in (wf.get("states") or {}).values():
        if not isinstance(sd, dict):
            continue
        for t in (sd.get("allowed_transitions") or []):
            if not isinstance(t, dict):
                continue
            g = t.get("guard") or {}
            if not isinstance(g, dict):
                continue
            if "tool_result_success" in g:
                tool_keys.add(str(g["tool_result_success"]))
            if "user_decision_equals" in g:
                decisions.add(str(g["user_decision_equals"]))
    errors: list[str] = []
    for k in sorted(tool_keys):
        if f"tool_result.{k}" not in skill_md:
            errors.append(
                f"SKILL.md 未声明工具结果键 tool_result.{k}"
                f"（workflow guard 引用了它，正文必须写明何时提交该工具结果）")
    for d in sorted(decisions):
        if d not in skill_md:
            errors.append(
                f"SKILL.md 未声明用户决策 {d}"
                f"（workflow guard 引用了它，正文必须写明该决策名的含义）")
    return errors


def _extract_instructions(body: str) -> str:
    """从 SKILL.md 正文提取 instructions（宿主渲染约定：首个 `> ` 行之后的内容）。

    包被手工改动导致 `> ` 行后无正文时返回空串，调用方应要求显式提供 instructions。
    """
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(">"):
            return "\n".join(lines[i + 1:]).strip("\n").rstrip()
    return ""


def _restore_package_files(skill_md_path: str, wf_path: str, old_md: str,
                           old_wf: Optional[dict], has_old_wf: bool) -> None:
    """回滚辅助：把修改前的 SKILL.md / workflow.json 内容写回（尽力而为）。"""
    try:
        with open(skill_md_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(old_md)
        if has_old_wf:
            with open(wf_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(old_wf, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
        elif os.path.exists(wf_path):
            os.remove(wf_path)
    except OSError as e:
        logger.error("技能包回滚失败（%s）: %s", skill_md_path, e)


class SkillService:
    def __init__(self, root_dir: Optional[str] = None,
                 user_dir: Optional[str] = None, state_file: Optional[str] = None,
                 conn: Any = None, conn_lock: Any = None,
                 publisher: Optional[Callable[[dict], None]] = None) -> None:
        self.registry = SkillRegistry(root_dir or default_skills_dir())
        self.user_dir = user_dir or default_user_skills_dir()
        self.state_store = SkillStateStore(state_file or default_skills_state_file())
        self.manage_lock = threading.RLock()
        self._disabled: set[str] = set()
        self.state_file_error: str = ""
        self.repository = SkillRepository(conn, conn_lock) if conn is not None else None
        self.arbiter = SkillArbiter(self.repository)
        self.runtime = SkillRuntime(self.registry, self.repository, self.arbiter,
                                    publisher=publisher, manage_lock=self.manage_lock,
                                    is_disabled=self._is_disabled)
        self._trigger_index: dict[str, str] = {}
        self._trigger_conflicts: dict[str, list[str]] = {}

    def _is_disabled(self, skill_id: str) -> bool:
        return skill_id in self._disabled

    def _sanitize_disabled(self) -> None:
        """剔除内置技能的禁用记录并写回（内置只读，手工改状态文件不得使其静默失效）。"""
        builtin_ids = {sid for sid in self._disabled
                       if self.registry.origin(sid) == "builtin"}
        if not builtin_ids:
            return
        self._disabled -= builtin_ids
        try:
            self.state_store.save_disabled(self._disabled)
        except OSError as e:
            logger.warning("内置技能禁用记录清洗写盘失败（内存已生效）: %s", e)

    def ensure_schema(self) -> None:
        if self.repository is not None:
            self.repository.ensure_schema()

    def load_definitions(self) -> dict[str, list[str]]:
        """启动装配：读禁用清单 + 扫描内置与用户两目录（同 ID 冲突 fail-closed）。"""
        with self.manage_lock:
            self.registry.reset()
            self._disabled, self.state_file_error = self.state_store.load_disabled()
            errors = self.registry.load(self.registry.root_dir, origin="builtin")
            if self.user_dir and os.path.isdir(self.user_dir):
                errors.update(self.registry.load(self.user_dir, origin="user"))
            self._sanitize_disabled()
            self._rebuild_trigger_index()
            return errors

    def reload(self) -> dict[str, Any]:
        """重扫两目录；内存禁用清单保留（按 id 记忆，技能重现仍禁用）。"""
        with self.manage_lock:
            self.registry.reset()
            errors = self.registry.load(self.registry.root_dir, origin="builtin")
            if self.user_dir and os.path.isdir(self.user_dir):
                errors.update(self.registry.load(self.user_dir, origin="user"))
            self._sanitize_disabled()
            self._rebuild_trigger_index()
            return {"ok": True, "errors": errors}

    # ---------------------------------------------------------------- triggers

    def _rebuild_trigger_index(self) -> None:
        """重建触发词索引：注册/重载/启停/删除后调用；禁用与冲突词不入索引。"""
        conflicts = self.registry.trigger_conflicts()
        index: dict[str, str] = {}
        for d in self.registry.list():
            if d.skill_id in self._disabled:
                continue
            for t in d.triggers:
                nt = normalize_trigger(t)
                if not nt or nt in conflicts:
                    continue
                index[nt] = d.skill_id
        self._trigger_index = index
        self._trigger_conflicts = conflicts

    def match_trigger(self, message: str) -> dict[str, Any]:
        """触发词匹配：/触发词 完全相等，或 /触发词+空白+需求内容；同词多技能 fail-closed。"""
        msg = normalize_trigger(message)
        if not msg:
            return {"matched": False, "reason": "empty_message"}
        sid = self._trigger_index.get(msg)
        if sid is not None:
            return {"matched": True, "skill_id": sid, "trigger": msg}
        for nt, cand_sid in self._trigger_index.items():
            if msg.startswith(nt + " "):
                return {"matched": True, "skill_id": cand_sid, "trigger": nt}
        if msg in self._trigger_conflicts:
            return {"matched": False, "reason": "trigger_conflict",
                    "skills": list(self._trigger_conflicts[msg])}
        return {"matched": False, "reason": "no_match"}

    def activate_by_trigger(self, conversation_id: str, message: str) -> dict[str, Any]:
        """触发词激活：与 skill_start 复用同一 runtime.start 写路径（禁用/冲突/权限同闸）。"""
        with self.manage_lock:
            m = self.match_trigger(message)
            if not m.get("matched"):
                return {"activated": False, "reason": m.get("reason", "no_match"),
                        **({"skills": m["skills"]} if "skills" in m else {})}
            skill_id = str(m["skill_id"])
            try:
                inst = self.runtime.start(conversation_id, skill_id)
            except SkillAlreadyActiveError as e:
                return {"activated": False, "reason": "already_active",
                        "skill_id": skill_id, "instance_id": e.instance_id}
            except SkillDisabledError:
                return {"activated": False, "reason": "disabled", "skill_id": skill_id}
            except NotStateMachineError:
                return {"activated": False, "reason": "normal_skill",
                        "skill_id": skill_id, "trigger": m.get("trigger", "")}
            return {"activated": True, "skill_id": skill_id,
                    "instance_id": inst.instance_id, "state": inst.state,
                    "trigger": m.get("trigger", "")}

    # ------------------------------------------------------------ consultation (v1 §7)

    def active_consultation(self, instance_id: str) -> Optional[dict[str, Any]]:
        """实例当前待决咨询（resolve_chat_turn 消费；无则 None）。"""
        if self.repository is None:
            return None
        rec = self.repository.get_pending_by_instance(instance_id)
        return rec.to_dict() if rec else None

    def expire_consultations(self, conversation_id: str = "") -> list[dict[str, Any]]:
        """超时扫描：pending 且超时 → timeout + 审计；返回被超时的记录。"""
        if self.repository is None:
            return []
        return self.runtime.expire_consultations(conversation_id)

    def answer_pending_consultation_by_conv(self, conversation_id: str,
                                            content: str) -> dict[str, Any]:
        """聊天回答路径：会话活跃实例的待决咨询记入用户回答。

        不调用 release()，不切换 Solo；caller 终态时仅记录并返回 instance_terminal。
        """
        with self.manage_lock:
            if self.repository is None:
                return {"ok": False, "error": "repository_unavailable"}
            inst = self.repository.get_active_by_conv(conversation_id)
            if inst is None:
                return {"ok": False, "error": "no_active_instance"}
            rec = self.repository.get_pending_by_instance(inst.instance_id)
            if rec is None:
                return {"ok": False, "error": "no_pending_consultation"}
            return self.runtime.answer_consultation(
                rec.consultation_id, uuid.uuid4().hex, str(content or ""),
                answer_role=rec.answer_role)

    def list_skills(self) -> dict[str, Any]:
        """技能清单（设置-技能页签）：定义 + 来源 + 禁用态 + 活跃实例数 + 加载错误。"""
        with self.manage_lock:
            items: list[dict[str, Any]] = []
            for d in self.registry.list():
                active = (self.repository.count_active_by_skill(d.skill_id)
                          if self.repository is not None else 0)
                items.append({
                    "id": d.skill_id,
                    "name": d.name,
                    "description": d.description,
                    "version": d.version,
                    "kind": d.kind,
                    "origin": self.registry.origin(d.skill_id) or "builtin",
                    "disabled": d.skill_id in self._disabled,
                    "active_instances": active,
                    "template_of": d.template_of,
                    "triggers": list(d.triggers),
                })
            items.sort(key=lambda x: (x["origin"] != "builtin", str(x["id"])))
            load_errors = [
                {"id": sid, "status": "error", "errors": errs}
                for sid, errs in sorted(self.registry.errors().items())
            ]
            return {"ok": True, "skills": items, "load_errors": load_errors,
                    "trigger_conflicts": [
                        {"trigger": t, "skills": ids}
                        for t, ids in self.registry.trigger_conflicts().items()
                    ],
                    "state_file_error": self.state_file_error,
                    "user_dir": self.user_dir}

    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        """启用/禁用用户技能（内置只读；禁用仅阻止新激活，不影响已激活实例）。"""
        with self.manage_lock:
            if self.registry.get(skill_id) is None:
                if skill_id in self.registry.errors():
                    return {"ok": False, "error": "load_failed",
                            "message": f"技能 {skill_id} 加载失败（冲突或定义错误），不可操作"}
                return {"ok": False, "error": "not_found",
                        "message": f"未知技能 {skill_id}"}
            if self.registry.origin(skill_id) != "user":
                return {"ok": False, "error": "builtin_readonly",
                        "message": "内置技能不允许禁用或启用"}
            if enabled:
                self._disabled.discard(skill_id)
            else:
                self._disabled.add(skill_id)
            try:
                self.state_store.save_disabled(self._disabled)
            except OSError as e:
                return {"ok": False, "error": "state_save_failed",
                        "message": f"禁用状态保存失败: {e}"}
            self._rebuild_trigger_index()
            return {"ok": True, "id": skill_id, "disabled": skill_id in self._disabled}

    def _active_blockers(self, skill_id: str) -> list[dict[str, Any]]:
        """该技能全部活跃/待确认实例明细（跨会话；拒绝信息回传用）。"""
        if self.repository is None:
            return []
        return [{
            "instance_id": i.instance_id,
            "conversation_id": i.conversation_id,
            "state": i.state,
            "status": i.status,
            "updated_at": i.updated_at,
        } for i in self.repository.list_active_by_skill(skill_id)]

    def _active_instances_rejection(self, skill_id: str, action: str) -> dict[str, Any]:
        """修改/删除被活跃实例阻塞时的统一拒绝载荷：计数 + 明细 + 中止指引。"""
        blockers = self._active_blockers(skill_id)
        detail = "; ".join(
            f"{b['instance_id']}(conv={b['conversation_id']}, "
            f"state={b['state']}, status={b['status']})"
            for b in blockers)
        return {"ok": False, "error": "active_instances",
                "message": f"存在 {len(blockers)} 个活跃实例，先中止后再{action}"
                           "（实例可能属于其他会话；按下列 instance_id 调 "
                           f"skill_abort 中止后重试）: {detail}",
                "active_instances": len(blockers),
                "blocking_instances": blockers}

    def delete_user_skill(self, skill_id: str) -> dict[str, Any]:
        """删除用户技能包（内置/未知拒绝；活跃实例存在拒绝；管理锁内复查后删除）。"""
        with self.manage_lock:
            d = self.registry.get(skill_id)
            if d is None:
                if skill_id in self.registry.errors():
                    return {"ok": False, "error": "load_failed",
                            "message": f"技能 {skill_id} 加载失败（冲突或定义错误），不可删除"}
                return {"ok": False, "error": "not_found",
                        "message": f"未知技能 {skill_id}（加载失败的包不提供删除）"}
            if self.registry.origin(skill_id) != "user":
                return {"ok": False, "error": "builtin_readonly",
                        "message": "内置技能不允许删除"}
            if _is_link(d.package_dir):
                return {"ok": False, "error": "symlink_rejected",
                        "message": "技能包目录是符号链接/联接，拒绝删除"}
            real_pkg = user_package_dir_guard(self.user_dir, skill_id, d.package_dir)
            if real_pkg is None:
                return {"ok": False, "error": "package_dir_invalid",
                        "message": "技能包目录校验失败（缺失或越界），拒绝删除"}
            active = (self.repository.count_active_by_skill(skill_id)
                      if self.repository is not None else 0)
            if active:
                return self._active_instances_rejection(skill_id, "删除")
            try:
                shutil.rmtree(real_pkg)
            except OSError as e:
                return {"ok": False, "error": "delete_failed",
                        "message": f"技能包目录删除失败: {e}"}
            self.registry.remove(skill_id)
            self._disabled.discard(skill_id)
            self._rebuild_trigger_index()
            try:
                self.state_store.save_disabled(self._disabled)
            except OSError:
                pass
            return {"ok": True, "id": skill_id}

    def create_user_skill(self, payload: dict) -> dict:
        """结构化创建用户技能包（模型只提交语义字段，宿主负责格式/路径/安全/落盘）。

        流程：字段校验 → 预校验（parse_definition + front matter 规范化 +
        交叉校验 + 包内契约校验，全部通过才写盘）→ 写 SKILL.md / workflow.json
        → reload 注册；注册失败回滚删除本次创建的目录，不残留半成品。
        同名包一律拒绝覆盖。
        """
        payload = payload if isinstance(payload, dict) else {}
        skill_id = str(payload.get("skill_id") or "").strip()
        name = str(payload.get("name") or "").strip()
        description = str(payload.get("description") or "").strip()
        instructions = str(payload.get("instructions") or "").strip()
        version = str(payload.get("version") or "1.0").strip()
        if not _SKILL_ID_RE.match(skill_id):
            return {"ok": False, "error": "invalid_skill_id",
                    "message": "skill_id 非法：需小写字母开头，仅含小写字母/数字/连字符，2-64 字符"}
        if not name or len(name) > 200:
            return {"ok": False, "error": "missing_field",
                    "message": "name 必填且不超过 200 字符"}
        if not description or len(description) > 500:
            return {"ok": False, "error": "missing_field",
                    "message": "description 必填且不超过 500 字符"}
        if not instructions or len(instructions) > 200_000:
            return {"ok": False, "error": "missing_field",
                    "message": "instructions 必填且不超过 200000 字符"}
        if not _VERSION_RE.match(version):
            return {"ok": False, "error": "invalid_version",
                    "message": "version 非法：仅允许字母/数字/点/连字符，不超过 32 字符"}
        workflow = payload.get("workflow")
        if workflow is not None and not isinstance(workflow, dict):
            return {"ok": False, "error": "invalid_workflow",
                    "message": "workflow 必须是对象"}
        triggers = payload.get("triggers") or []
        if not isinstance(triggers, list) or any(not isinstance(t, str) for t in triggers):
            return {"ok": False, "error": "invalid_triggers",
                    "message": "triggers 必须是字符串数组"}
        if len([t for t in triggers if t.strip()]) > 1:
            return {"ok": False, "error": "invalid_triggers",
                    "message": "只能声明一个触发词"}

        meta: dict = {"schema_version": SCHEMA_VERSION,
                      "triggers": [t.strip() for t in triggers if t.strip()]}
        for key in ("roles", "stages"):
            val = payload.get(key)
            if val is not None:
                if not isinstance(val, dict):
                    return {"ok": False, "error": f"invalid_{key}",
                            "message": f"{key} 必须是键值映射"}
                meta[key] = val
        for key in ("flow", "final_accept"):
            val = payload.get(key)
            if val is not None:
                target = "flow" if key == "flow" else "final_accept"
                if not isinstance(val, list if key == "flow" else dict):
                    return {"ok": False, "error": f"invalid_{key}",
                            "message": f"{key} 必须是{'列表' if key == 'flow' else '键值映射'}"}
                meta[target] = val
        for key in ("default_role", "default_context", "turn_handler"):
            val = str(payload.get(key) or "").strip()
            if val:
                meta[key] = val
        skill_md_text = _render_skill_md(name, version, description,
                                         instructions, meta)

        with self.manage_lock:
            if self.registry.get(skill_id) is not None or skill_id in self.registry.errors():
                return {"ok": False, "error": "already_exists",
                        "message": f"技能 {skill_id} 已存在（或同名包加载失败占位），"
                                   f"拒绝覆盖；确认后先删除旧包再创建"}
            user_real = os.path.realpath(self.user_dir)
            target = os.path.join(self.user_dir, skill_id)
            if os.path.exists(target) or _is_link(target):
                return {"ok": False, "error": "already_exists",
                        "message": f"包目录已存在: {target}，拒绝覆盖"}
            if not os.path.normcase(os.path.realpath(target)).startswith(
                    os.path.normcase(user_real + os.sep)):
                return {"ok": False, "error": "path_invalid",
                        "message": "目标路径越出用户技能目录，拒绝写入"}

            errors: list[str] = []
            meta_fields = normalize_package_meta(meta, errors)
            wf: Optional[dict] = None
            if workflow is not None and not errors:
                wf = json.loads(json.dumps(workflow))
                wf["id"] = skill_id
                wf["name"] = name
                wf["version"] = version
                wf["description"] = description
                definition, errs = parse_definition(wf, source="skill_create")
                if definition is None:
                    errors.extend(errs)
                else:
                    errors.extend(cross_validate_meta(definition, meta_fields))
                    errors.extend(_validate_contract(skill_md_text, wf))
            if errors:
                return {"ok": False, "error": "invalid_definition",
                        "message": "定义校验失败（未写入任何文件）", "errors": errors}

            try:
                os.makedirs(self.user_dir, exist_ok=True)
                os.makedirs(target)
                with open(os.path.join(target, "SKILL.md"), "w",
                          encoding="utf-8", newline="\n") as fh:
                    fh.write(skill_md_text)
                if wf is not None:
                    with open(os.path.join(target, "workflow.json"), "w",
                              encoding="utf-8", newline="\n") as fh:
                        json.dump(wf, fh, ensure_ascii=False, indent=2)
                        fh.write("\n")
            except OSError as e:
                shutil.rmtree(target, ignore_errors=True)
                return {"ok": False, "error": "write_failed",
                        "message": f"技能包写入失败: {e}"}

            reload_r = self.reload()
            load_errors = list(reload_r.get("errors", {}).get(skill_id) or [])
            if load_errors or self.registry.get(skill_id) is None:
                shutil.rmtree(target, ignore_errors=True)
                self.reload()
                return {"ok": False, "error": "register_failed",
                        "message": "包已写入但注册失败，已回滚删除本次创建的目录",
                        "errors": load_errors or ["注册后未找到技能定义"]}
            warnings: list[dict] = []
            conflicts = self.registry.trigger_conflicts()
            for t in meta_fields["triggers"]:
                ids = conflicts.get(normalize_trigger(t)) or []
                if skill_id in ids:
                    warnings.append({"trigger": t, "skills": ids})
            return {"ok": True, "id": skill_id, "path": target,
                    "kind": self.registry.get(skill_id).kind,
                    "warnings": warnings}

    def update_user_skill(self, payload: dict) -> dict:
        """结构化修改用户技能包（PATCH 语义：省略的字段保留现值，显式传入才替换）。

        流程：定位现有包（必须已注册且 origin=user）→ 守卫（内置只读/符号链接/
        目录越界/活跃实例，与删除一致）→ 读现有 SKILL.md front matter 与
        workflow.json → 合并字段 → 与 create 相同的预校验（全部通过才写盘）
        → 写 SKILL.md / 写或删 workflow.json → reload；注册失败回滚为修改前
        内容并再 reload，不残留半成品。version 省略沿用当前版本号；
        workflow 传 null 表示移除状态机降级为普通技能。
        """
        payload = payload if isinstance(payload, dict) else {}
        skill_id = str(payload.get("skill_id") or "").strip()
        if not _SKILL_ID_RE.match(skill_id):
            return {"ok": False, "error": "invalid_skill_id",
                    "message": "skill_id 非法：需小写字母开头，仅含小写字母/数字/连字符，2-64 字符"}
        with self.manage_lock:
            d = self.registry.get(skill_id)
            if d is None:
                if skill_id in self.registry.errors():
                    return {"ok": False, "error": "load_failed",
                            "message": f"技能 {skill_id} 加载失败（冲突或定义错误），不可修改"}
                return {"ok": False, "error": "not_found",
                        "message": f"未知技能 {skill_id}"}
            if self.registry.origin(skill_id) != "user":
                return {"ok": False, "error": "builtin_readonly",
                        "message": "内置技能不允许修改"}
            if _is_link(d.package_dir):
                return {"ok": False, "error": "symlink_rejected",
                        "message": "技能包目录是符号链接/联接，拒绝修改"}
            real_pkg = user_package_dir_guard(self.user_dir, skill_id, d.package_dir)
            if real_pkg is None:
                return {"ok": False, "error": "package_dir_invalid",
                        "message": "技能包目录校验失败（缺失或越界），拒绝修改"}
            active = (self.repository.count_active_by_skill(skill_id)
                      if self.repository is not None else 0)
            if active:
                return self._active_instances_rejection(skill_id, "修改")

            skill_md_path = os.path.join(real_pkg, "SKILL.md")
            wf_path = os.path.join(real_pkg, "workflow.json")
            try:
                with open(skill_md_path, "r", encoding="utf-8") as fh:
                    old_md = fh.read()
            except OSError:
                return {"ok": False, "error": "package_invalid",
                        "message": "现有包缺少 SKILL.md，无法增量修改（请删除后重建）"}
            old_meta, old_body, fm_errors = parse_skill_front_matter(old_md)
            if fm_errors:
                return {"ok": False, "error": "package_invalid",
                        "message": f"现有 SKILL.md front matter 解析失败: {fm_errors[0]}"}
            has_old_wf = os.path.exists(wf_path)
            old_wf: Optional[dict] = None
            if has_old_wf:
                try:
                    with open(wf_path, "r", encoding="utf-8") as fh:
                        old_wf = json.load(fh)
                except (OSError, ValueError):
                    return {"ok": False, "error": "package_invalid",
                            "message": "现有 workflow.json 解析失败，无法增量修改（请删除后重建）"}

            # ---- 合并（PATCH：省略=保留现值）----
            name = str(payload.get("name") or "").strip() or d.name
            description = str(payload.get("description") or "").strip() or d.description
            version = str(payload.get("version") or "").strip() or d.version
            instructions = str(payload.get("instructions") or "").strip()
            if not instructions:
                instructions = _extract_instructions(old_body)
                if not instructions:
                    return {"ok": False, "error": "missing_field",
                            "message": "无法从现有包解析 instructions（包可能被手工改动），"
                                       "请在 payload 显式提供 instructions"}
            workflow = payload["workflow"] if "workflow" in payload else old_wf
            if workflow is not None and not isinstance(workflow, dict):
                return {"ok": False, "error": "invalid_workflow",
                        "message": "workflow 必须是对象或 null"}
            triggers = payload["triggers"] if "triggers" in payload \
                else old_meta.get("triggers") or []
            if not isinstance(triggers, list) or any(not isinstance(t, str) for t in triggers):
                return {"ok": False, "error": "invalid_triggers",
                        "message": "triggers 必须是字符串数组"}
            if len([t for t in triggers if t.strip()]) > 1:
                return {"ok": False, "error": "invalid_triggers",
                        "message": "只能声明一个触发词"}
            meta: dict = {"schema_version": SCHEMA_VERSION,
                          "triggers": [t.strip() for t in triggers if t.strip()]}
            for key in ("roles", "stages"):
                val = payload[key] if key in payload else old_meta.get(key)
                if val is not None:
                    if not isinstance(val, dict):
                        return {"ok": False, "error": f"invalid_{key}",
                                "message": f"{key} 必须是键值映射"}
                    meta[key] = val
            for key in ("flow", "final_accept"):
                val = payload[key] if key in payload else old_meta.get(key)
                if val is None:
                    continue
                if not isinstance(val, list if key == "flow" else dict):
                    return {"ok": False, "error": f"invalid_{key}",
                            "message": f"{key} 必须是{'列表' if key == 'flow' else '键值映射'}"}
                if not val:
                    continue
                meta[key] = val
            for key in ("default_role", "default_context", "turn_handler"):
                val = payload[key] if key in payload else old_meta.get(key)
                val = str(val or "").strip()
                if val:
                    meta[key] = val

            # ---- 校验（与 create 同一管线，全部通过才写盘）----
            if not name or len(name) > 200:
                return {"ok": False, "error": "missing_field",
                        "message": "name 必填且不超过 200 字符"}
            if not description or len(description) > 500:
                return {"ok": False, "error": "missing_field",
                        "message": "description 必填且不超过 500 字符"}
            if not instructions or len(instructions) > 200_000:
                return {"ok": False, "error": "missing_field",
                        "message": "instructions 必填且不超过 200000 字符"}
            if not _VERSION_RE.match(version):
                return {"ok": False, "error": "invalid_version",
                        "message": "version 非法：仅允许字母/数字/点/连字符，不超过 32 字符"}
            skill_md_text = _render_skill_md(name, version, description,
                                             instructions, meta)
            errors: list[str] = []
            meta_fields = normalize_package_meta(meta, errors)
            wf: Optional[dict] = None
            if workflow is not None and not errors:
                wf = json.loads(json.dumps(workflow))
                wf["id"] = skill_id
                wf["name"] = name
                wf["version"] = version
                wf["description"] = description
                definition, errs = parse_definition(wf, source="skill_update")
                if definition is None:
                    errors.extend(errs)
                else:
                    errors.extend(cross_validate_meta(definition, meta_fields))
                    errors.extend(_validate_contract(skill_md_text, wf))
            if errors:
                return {"ok": False, "error": "invalid_definition",
                        "message": "定义校验失败（未写入任何文件）", "errors": errors}

            # ---- 写盘（写盘失败/注册失败均回滚为修改前内容）----
            try:
                with open(skill_md_path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(skill_md_text)
                if wf is not None:
                    with open(wf_path, "w", encoding="utf-8", newline="\n") as fh:
                        json.dump(wf, fh, ensure_ascii=False, indent=2)
                        fh.write("\n")
                elif has_old_wf:
                    os.remove(wf_path)
            except OSError as e:
                _restore_package_files(skill_md_path, wf_path, old_md, old_wf, has_old_wf)
                return {"ok": False, "error": "write_failed",
                        "message": f"技能包写入失败: {e}"}

            reload_r = self.reload()
            load_errors = list(reload_r.get("errors", {}).get(skill_id) or [])
            if load_errors or self.registry.get(skill_id) is None:
                _restore_package_files(skill_md_path, wf_path, old_md, old_wf, has_old_wf)
                self.reload()
                return {"ok": False, "error": "register_failed",
                        "message": "包已写入但注册失败，已回滚为修改前内容",
                        "errors": load_errors or ["注册后未找到技能定义"]}
            warnings: list[dict] = []
            conflicts = self.registry.trigger_conflicts()
            for t in meta_fields["triggers"]:
                ids = conflicts.get(normalize_trigger(t)) or []
                if skill_id in ids:
                    warnings.append({"trigger": t, "skills": ids})
            return {"ok": True, "id": skill_id, "path": real_pkg,
                    "kind": self.registry.get(skill_id).kind,
                    "warnings": warnings}


_service: Optional[SkillService] = None


def init_skill_service(conn: Any = None, conn_lock: Any = None,
                       publisher: Optional[Callable[[dict], None]] = None,
                       root_dir: Optional[str] = None,
                       user_dir: Optional[str] = None,
                       state_file: Optional[str] = None) -> SkillService:
    global _service
    _service = SkillService(root_dir=root_dir, user_dir=user_dir,
                            state_file=state_file, conn=conn, conn_lock=conn_lock,
                            publisher=publisher)
    _service.ensure_schema()
    _service.load_definitions()
    return _service


def get_skill_service() -> SkillService:
    if _service is None:
        raise RuntimeError("SkillService 未初始化（main 启动时 init_skill_service）")
    return _service


def reset_skill_service() -> None:
    global _service
    _service = None
