"""orchestration/schema_check.py — 交接物 schema 校验（7.5-8，§5.1/§12#43）。

轻量自研校验（按项目「0 外部依赖」哲学，不引入 pydantic）：
plan_list / verdict / test_list 反序列化即校验——
结构（列表/对象）、必填键、类型、取值枚举、id 引用完整性。

约定：每个函数返回 (规范化结果, 错误信息)；错误信息为空 = 通过。
调用方负责「重试 1 次 → 仍失败拒绝 + 反向提示发起方修订」（评审 P1-7）。
"""

from typing import Any


def validate_plan_list(lst: Any) -> tuple[list, str]:
    """plan_list 校验与规范化：列表 + 每项 {id:int, step:非空, verifiable, tests}。

    字符串项 → {id, step, verifiable:""}；dict 缺 step/title → 拒绝该项。
    tests 为可选字符串数组（该步骤的测试用例功能描述，debug_test 验收门禁用）；
    verification/done 仍不透视（旧验收记录由 PlanTool 差量合并迁移，见
    backend/orchestration/verification.py merge_plans）；step_key 可选透传
    作为步骤身份锚点（由显式声明者提供，合并时最高优先匹配）。
    """
    if not isinstance(lst, list):
        return [], "plan_list 必须是数组"
    out: list[dict] = []
    for i, item in enumerate(lst):
        if isinstance(item, str):
            if not item.strip():
                return [], f"plan_list[{i}] 为空字符串"
            out.append({"id": i + 1, "step": item, "verifiable": "", "tests": [], "done": False})
            continue
        if not isinstance(item, dict):
            return [], f"plan_list[{i}] 必须是字符串或对象（收到 {type(item).__name__}）"
        step = item.get("step") or item.get("title") or ""
        if not str(step).strip():
            return [], f"plan_list[{i}] 缺少 step/title"
        try:
            pid = int(item.get("id", i + 1))
        except (TypeError, ValueError):
            pid = i + 1
        item_out = {
            "id": pid,
            "step": str(step).strip(),
            "verifiable": str(item.get("verifiable", "") or "").strip(),
            "tests": _norm_str_list(item.get("tests")),
            "done": bool(item.get("done", False)),
        }
        _step_key = str(item.get("step_key", "") or "").strip()
        if _step_key:
            item_out["step_key"] = _step_key
        out.append(item_out)
    return out, ""


def _norm_str_list(value: Any) -> list[str]:
    """tests 字段归一化：字符串 → 单元素列表；非字符串元素过滤；缺省 → []。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def validate_test_list(lst: Any) -> tuple[list, str]:
    """test_list 校验：数组 + 每项可机械执行（command 非空，§7.2）。

    字符串项 → {name, command}；dict 无 command/cmd → 拒绝该项。
    """
    if not isinstance(lst, list):
        return [], "test_list 必须是数组"
    if not lst:
        return [], "test_list 不能为空数组"
    out: list[dict] = []
    for i, item in enumerate(lst):
        if isinstance(item, str):
            if not item.strip():
                return [], f"test_list[{i}] 为空"
            out.append({"name": item[:60], "command": item})
            continue
        if not isinstance(item, dict):
            return [], f"test_list[{i}] 必须是字符串或对象"
        cmd = item.get("command") or item.get("cmd") or ""
        if not str(cmd).strip():
            return [], f"test_list[{i}] 缺少 command（不可机械执行）"
        name = item.get("name") or item.get("step") or (str(cmd)[:60])
        out.append({"name": str(name), "command": str(cmd)})
    return out, ""


def validate_verdict(parsed: dict) -> tuple[dict, str]:
    """verdict 校验：verdict ∈ {pass, fail} + fail 时 issues 非空（§7.1/§12#43）。

    fail 且 issues 为空 = 无证据的否定结论 → 拒绝（防「verdict 格式漂移无人拦」）。
    """
    if not isinstance(parsed, dict):
        return {}, "verdict 必须是对象"
    verdict = str(parsed.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "fail"):
        return {}, f"verdict 取值非法: {verdict!r}（必须是 pass/fail）"
    issues = parsed.get("issues") or []
    if verdict == "fail" and not issues:
        return {}, "verdict=fail 但 issues 为空——负向结论必须附证据"
    if not isinstance(issues, list):
        issues = [issues]
    suggestions = parsed.get("suggestions") or []
    if not isinstance(suggestions, list):
        suggestions = [suggestions]
    return {
        "verdict": verdict,
        "issues": [str(x) for x in issues],
        "suggestions": [str(x) for x in suggestions],
    }, ""
