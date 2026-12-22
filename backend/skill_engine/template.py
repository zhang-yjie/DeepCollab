"""skill_engine/template.py — 子 Skill 模板收窄校验（阶段 8）。

设计约束（§阶段 8）：模板只能收窄范围和上下文，不能放宽安全门禁。
模板包 workflow.json 顶层声明 "template_of": "<基 Skill id>"，加载后对照基
定义机械校验收窄性，任一违规 fail-closed（拒绝注册模板）：
- 模板状态集 ⊆ 基状态集；initial 与基一致；final ⊆ 基 final；
- 模板每条边 (from, to) 必须存在于基定义（不能新增绕过路径）；
- guard 只能更严：基边无 guard 时模板可加 guard；基边有 guard 时模板
  guard 展开为原子条件合取后必须包含基 guard 全部原子条件
  （one_of / 非法结构无法机械证明蕴含 → 拒绝）；
- 模板必须保留基全部 slots（可新增）；final 状态必须从 initial 可达。
"""

from __future__ import annotations

from typing import Any

from backend.skill_engine.definition import SkillDefinition


def _hashable(v: Any) -> Any:
    if isinstance(v, list):
        return tuple(_hashable(x) for x in v)
    if isinstance(v, dict):
        return tuple(sorted((k, _hashable(x)) for k, x in v.items()))
    return v


def _guard_atoms(expr: Any, errors: list[str], path: str) -> frozenset[tuple]:
    """把 guard 表达式展开为原子条件集合（仅支持 all 合取嵌套）。

    含 one_of 或结构非法时写入 errors（蕴含关系无法机械证明，调用方 fail-closed）。
    """
    atoms: set[tuple] = set()

    def walk(node: Any, p: str) -> None:
        if not isinstance(node, dict) or len(node) != 1:
            errors.append(f"{path}: guard 节点 {p} 非法（必须是单操作符对象）")
            return
        op, args = next(iter(node.items()))
        if op == "all":
            if not isinstance(args, list) or not args:
                errors.append(f"{path}: guard {p}.all 必须是非空数组")
                return
            for i, sub in enumerate(args):
                walk(sub, f"{p}.all[{i}]")
        elif op == "one_of":
            errors.append(f"{path}: guard {p} 含 one_of，蕴含关系无法机械证明（拒绝）")
        else:
            atoms.add((op, _hashable(args)))

    walk(expr, path)
    return frozenset(atoms)


def validate_template_narrowing(template: SkillDefinition,
                                base: SkillDefinition) -> list[str]:
    """校验 template 是 base 的收窄。返回错误列表，空列表 = 通过。"""
    errors: list[str] = []
    if base.kind != "state_machine" or not base.states:
        return [f"基 Skill {base.skill_id!r} 不是状态机定义，无法作为收窄基线"]

    extra_states = sorted(set(template.states) - set(base.states))
    if extra_states:
        errors.append(f"模板状态超出基定义（放宽，拒绝）: {extra_states}")
    if template.initial != base.initial:
        errors.append(f"模板 initial {template.initial!r} 与基 {base.initial!r} "
                      f"不一致（拒绝）")
    extra_final = sorted(template.final_states() - base.final_states())
    if extra_final:
        errors.append(f"模板 final 状态超出基定义（拒绝）: {extra_final}")

    base_slots = {str(s.get("name", "")) for s in base.slots}
    tpl_slots = {str(s.get("name", "")) for s in template.slots}
    missing_slots = sorted(base_slots - tpl_slots)
    if missing_slots:
        errors.append(f"模板删除了基 slots（拒绝）: {missing_slots}")

    for sname, sdef in sorted(template.states.items()):
        base_state = base.states.get(sname)
        if base_state is None:
            continue
        base_edges: dict[str, list[Any]] = {}
        for t in base_state.transitions:
            base_edges.setdefault(t.to, []).append(t.guard)
        if any(len(g) > 1 for g in base_edges.values()):
            errors.append(f"基状态 {sname} 存在重复目标边，无法机械校验（拒绝）")
            continue
        tpl_targets = [t.to for t in sdef.transitions]
        if len(tpl_targets) != len(set(tpl_targets)):
            errors.append(f"模板状态 {sname} 存在重复目标边（拒绝）")
            continue
        for t in sdef.transitions:
            if t.to not in base_edges:
                errors.append(f"模板边 {sname}→{t.to} 不在基定义中（放宽，拒绝）")
                continue
            bguard = base_edges[t.to][0]
            if bguard is None:
                continue  # 基无 guard，模板加 guard = 收窄
            if t.guard is None:
                errors.append(f"模板边 {sname}→{t.to} 丢弃了基 guard（放宽，拒绝）")
                continue
            t_errs: list[str] = []
            t_atoms = _guard_atoms(t.guard, t_errs, f"模板边 {sname}→{t.to}")
            b_atoms = _guard_atoms(bguard, t_errs, f"基边 {sname}→{t.to}")
            errors.extend(t_errs)
            if not t_errs:
                missing = b_atoms - t_atoms
                if missing:
                    errors.append(
                        f"模板边 {sname}→{t.to} guard 弱于基定义，"
                        f"缺失原子条件: {sorted(str(a) for a in missing)}")

    reach: set[str] = set()
    if template.initial in template.states:
        stack = [template.initial]
        while stack:
            cur = stack.pop()
            if cur in reach:
                continue
            reach.add(cur)
            for t in template.states[cur].transitions:
                if t.to in template.states:
                    stack.append(t.to)
    unreachable_finals = sorted(template.final_states() - reach)
    if unreachable_finals:
        errors.append(f"模板 final 状态从 initial 不可达（模板不可完成，拒绝）: "
                      f"{unreachable_finals}")
    return errors
