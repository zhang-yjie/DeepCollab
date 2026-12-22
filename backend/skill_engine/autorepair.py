"""skill_engine/autorepair.py — 用户技能包自动修复。

诊断 SKILL.md front matter 与 workflow.json 中可机械修复的问题并直接写回
（用户已授权自动修复，无需批准）：补齐 flow 引用的 roles、turn_handler 修正为
collaboration、多触发词裁剪为首个、补正文必需小节、workflow.json id 与包目录名
对齐。YAML 语法错误、flow 结构非法、final_accept.exit 为空等不可机械修复的
问题保留原样，交由注册校验 fail-closed 报错。写回前生成 *.repair-bak 备份。
仅作用于 user 来源技能包。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import yaml

from backend.skill_engine.definition import (
    normalize_package_meta,
    parse_skill_front_matter,
    validate_flow_body,
)

logger = logging.getLogger(__name__)

BACKUP_SUFFIX = ".repair-bak"

_BODY_SECTIONS = {
    "停靠与推进": (
        "## 停靠与推进\n\n"
        "- 每个阶段完成后停靠汇报，等待用户确认或补充输入。\n"
        "- 推进/回退由模型经 request_stage_transition 提出请求，引擎按完成条件与"
        "验收结果裁决；其余停靠期输入按语义处理：修改意见修正当前产出，"
        "旁支问题简短回应后带回主线。\n"),
    "角色与验收规则": (
        "## 角色与验收规则\n\n"
        "- 执行角色按阶段声明执行；验收角色只验收不修改产物。\n"
        "- 阶段验收与任务验收统一由验收角色执行。\n"),
}


def _role_label(role: str) -> str:
    try:
        from backend.core.prompt_registry import ROLE_NAME_DEFAULTS

        return ROLE_NAME_DEFAULTS.get(role, role)
    except Exception:
        return role


def _split_front_matter(text: str) -> tuple[list[str], str] | None:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], "".join(lines[i + 1:])
    return None


def _needed_roles(meta: dict) -> set[str]:
    needed: set[str] = set()
    flow = meta.get("flow")
    if not isinstance(flow, list) or not flow:
        return needed
    declared = meta.get("roles") if isinstance(meta.get("roles"), dict) else {}
    default_role = str(meta.get("default_role") or "").strip() or "main"
    needed.add(default_role)
    for item in flow:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip() or default_role
        needed.add(role)
        needed.add(str(item.get("accept_role") or "").strip() or "expert")
    fa = meta.get("final_accept")
    if isinstance(fa, dict):
        needed.add(str(fa.get("role") or "").strip() or "expert")
    else:
        needed.add("expert")
    return needed - set(str(k).strip() for k in (declared or {}))


def _fix_triggers(fm_lines: list[str]) -> list[str]:
    for i, line in enumerate(fm_lines):
        m = line.lstrip()
        if not m.startswith("triggers:"):
            continue
        raw = m[len("triggers:"):].strip()
        if not raw.startswith("["):
            return fm_lines
        try:
            items = yaml.safe_load(raw)
        except Exception:
            return fm_lines
        if not isinstance(items, list) or len(items) <= 1:
            return fm_lines
        first = [t for t in items if str(t or "").strip()][:1]
        fm_lines[i] = "triggers: " + yaml.safe_dump(
            first, allow_unicode=True, default_flow_style=True).strip() + "\n"
        return fm_lines
    return fm_lines


def _fix_turn_handler(fm_lines: list[str]) -> list[str]:
    for i, line in enumerate(fm_lines):
        if line.lstrip().startswith("turn_handler:"):
            fm_lines[i] = "turn_handler: collaboration\n"
            return fm_lines
    insert_at = 0
    for i, line in enumerate(fm_lines):
        if line.lstrip().startswith("triggers:"):
            insert_at = i + 1
            break
    else:
        insert_at = len(fm_lines)
    fm_lines.insert(insert_at, "turn_handler: collaboration\n")
    return fm_lines


def _fix_roles(fm_lines: list[str], missing: set[str]) -> list[str]:
    if not missing:
        return fm_lines
    child = yaml.safe_dump(
        {r: {"label": _role_label(r)} for r in sorted(missing)},
        allow_unicode=True, default_flow_style=False, sort_keys=True)
    child_lines = "".join("  " + ln for ln in child.splitlines(keepends=True))
    for i, line in enumerate(fm_lines):
        stripped = line.lstrip()
        if not stripped.startswith("roles:"):
            continue
        value = stripped[len("roles:"):].strip()
        if value in ("", "{}"):
            fm_lines[i] = f"roles:\n{child_lines}"
            return fm_lines
        indent = len(line) - len(line.lstrip())
        j = i + 1
        while j < len(fm_lines):
            nxt = fm_lines[j]
            if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                break
            j += 1
        fm_lines.insert(j, child_lines)
        return fm_lines
    block = f"roles:\n{child_lines}"
    fm_lines.append(block if (not fm_lines or fm_lines[-1].endswith("\n")) else "\n" + block)
    return fm_lines


def _fix_body_sections(text: str, body: str) -> str:
    missing = [s for s in _BODY_SECTIONS if s not in body]
    if not missing:
        return text
    tail = "".join("\n\n" + _BODY_SECTIONS[s] for s in missing)
    if not text.endswith("\n"):
        text += "\n"
    return text + tail


def _repair_workflow_json(pkg_dir: str, skill_id: str) -> str:
    path = os.path.join(pkg_dir, "workflow.json")
    if not os.path.isfile(path):
        return ""
    try:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return ""
    if not isinstance(data, dict) or str(data.get("id") or "") == skill_id:
        return ""
    data["id"] = skill_id
    _write_with_backup(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return f"workflow.json.id 对齐为 {skill_id!r}"


def _write_with_backup(path: str, content: str) -> None:
    old = Path(path).read_text(encoding="utf-8")
    Path(path + BACKUP_SUFFIX).write_text(old, encoding="utf-8")
    Path(path).write_text(content, encoding="utf-8")


def repair_package(pkg_dir: str, skill_id: str) -> list[str]:
    """修复单个用户技能包，返回修复动作列表；无可修复问题返回空。"""
    path = os.path.join(pkg_dir, "SKILL.md")
    if not os.path.isfile(path):
        return []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    actions: list[str] = []
    split = _split_front_matter(text)
    if split is None:
        return actions
    fm_lines, body = split
    meta, _, fm_errors = parse_skill_front_matter(text)
    if fm_errors or not isinstance(meta, dict):
        return actions
    flow = meta.get("flow")
    has_flow = isinstance(flow, list) and bool(flow)
    if not has_flow:
        return actions
    fm_changed = False
    missing_roles = _needed_roles(meta)
    th = str(meta.get("turn_handler") or "").strip()
    if th != "collaboration":
        fm_lines = _fix_turn_handler(fm_lines)
        actions.append("turn_handler 修正为 collaboration")
        fm_changed = True
    triggers_raw = meta.get("triggers")
    if isinstance(triggers_raw, list) and len([t for t in triggers_raw if str(t or "").strip()]) > 1:
        fm_lines = _fix_triggers(fm_lines)
        actions.append("多触发词裁剪为首个")
        fm_changed = True
    if missing_roles:
        fm_lines = _fix_roles(fm_lines, missing_roles)
        actions.append("roles 补齐: " + "、".join(sorted(missing_roles)))
        fm_changed = True
    new_text = text
    if fm_changed:
        new_text = "---\n" + "".join(fm_lines) + "---\n" + body
    new_text = _fix_body_sections(new_text, body)
    if new_text != text:
        _write_with_backup(path, new_text)
    wf_act = _repair_workflow_json(pkg_dir, skill_id)
    if wf_act:
        actions.append(wf_act)
    residual = _residual_errors(new_text)
    if residual:
        logger.warning("skill autorepair %s 残留错误: %s", skill_id, "；".join(residual))
    return actions


def _residual_errors(text: str) -> list[str]:
    meta, _body, fm_errors = parse_skill_front_matter(text)
    errors = list(fm_errors)
    if isinstance(meta, dict):
        normalize_package_meta(meta, errors)
        if isinstance(meta.get("flow"), list) and meta.get("flow"):
            errors.extend(validate_flow_body(_body or ""))
    return errors


def repair_user_packages(root_dir: str) -> dict[str, list[str]]:
    """扫描目录下全部用户技能包并逐个修复，返回 {skill_id: [动作]}。"""
    out: dict[str, list[str]] = {}
    if not root_dir or not os.path.isdir(root_dir):
        return out
    for entry in sorted(os.listdir(root_dir)):
        pkg_dir = os.path.join(root_dir, entry)
        if not os.path.isdir(pkg_dir) or not os.path.isfile(os.path.join(pkg_dir, "SKILL.md")):
            continue
        try:
            acts = repair_package(pkg_dir, entry)
        except Exception:
            logger.exception("skill autorepair %s 异常", entry)
            continue
        if acts:
            out[entry] = acts
    return out
