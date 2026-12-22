"""v3.85 固定 solo + 工具收敛测试：顶层角色统一 MAIN_TOOLSET 白名单。

- main/worker/expert 等所有顶层角色注入同一白名单（机械核心/检索/护栏 + 语义 6 件套）；
- 内部机制工具（subtask/delegate/batch_subtasks/request_review/read_subtask_result/
  outline/symbol_detail/read_lines/project_index）与退休工具不对顶层模型暴露；
- 「计划」权限档（permission_mode=plan）只注入只读子集（write/command 不暴露）；
- 主模型有 vision 能力时 vision_analyze 仍保留（v3.89：仅在执行层拒绝重复识别本轮已可见图片）；
- v3.88：debug_test 仅软件开发/系统优化场景注入（非代码场景/无场景不注入）。
"""
from types import SimpleNamespace

from backend.orchestration.fsm import _tools_for_ctx
from backend.tools import MAIN_TOOLSET
from backend.tools.base import strip_tool_prefix


class _MemStub:
    def __init__(self, tags):
        self._tags = list(tags or [])

    def get_expertise(self, conv_id):
        return list(self._tags)


def _ctx(config=None, tags=("programming",)):
    base = {"web_search": {"deepseek_enabled": True, "deepseek_api_key": "test-only"}}
    return SimpleNamespace(config={**base, **(config or {})}, memory=_MemStub(tags), conv_id="c1")


def _names(schemas):
    return {strip_tool_prefix(s.get("function", {}).get("name")) for s in schemas}


def test_all_top_roles_share_whitelist():
    for role in ("main", "worker", "expert", "subtask", "inspector"):
        names = _names(_tools_for_ctx(_ctx(), role=role))
        assert names == set(MAIN_TOOLSET), f"{role} 应注入 MAIN_TOOLSET 白名单，差异: {names ^ set(MAIN_TOOLSET)}"


def test_solo_locked_identical_to_default():
    names = _names(_tools_for_ctx(_ctx(), role="main", solo=True))
    assert names == set(MAIN_TOOLSET), "固定 solo：锁定与未锁定工具集一致（无双模式之分）"


def test_internal_and_retired_tools_hidden():
    names = _names(_tools_for_ctx(_ctx(), role="main"))
    for hidden in ("subtask", "delegate", "batch_subtasks", "request_review",
                   "read_subtask_result", "outline", "symbol_detail",
                   "read_lines", "project_index", "read_document",
                   "inspect_code", "implement_change", "run_verification",
                   "device_validate", "batch_run", "batch_fetch"):
        assert hidden not in names, f"内部/退休工具 {hidden} 不应暴露给顶层模型"


def test_plan_mode_readonly_subset():
    names = _names(_tools_for_ctx(_ctx({"permission_mode": "plan"}), role="main"))
    assert "file_read" in names and "web_fetch" in names and "grep" in names
    assert "read_large_file" in names and "plan_review" in names and "vision_analyze" in names
    assert "debug_test" not in names, "plan 档 debug_test 是 write 权限，不应暴露"
    for write in ("apply_patch", "command", "cleanup_temp", "declare_deliverables"):
        assert write not in names, f"plan 档不应暴露写工具 {write}"


def test_yolo_mode_full_whitelist():
    names = _names(_tools_for_ctx(_ctx({"permission_mode": "yolo"}), role="main"))
    assert "apply_patch" in names and "command" in names, "yolo 档应含写工具"
    assert names == set(MAIN_TOOLSET)


def test_retired_ask_mode_falls_back_readonly():
    names = _names(_tools_for_ctx(_ctx({"permission_mode": "ask"}), role="main"))
    assert "apply_patch" not in names and "command" not in names, "存量 ask 应归一到 plan（只读）"


def test_debug_test_injected_in_code_scenes():
    """v3.88：软件开发（programming/软件开发）与系统优化（system-optimization/系统优化）
    两类表示都注入 debug_test。"""
    for tags in (["programming"], ["system-optimization"], ["软件开发"], ["系统优化"]):
        names = _names(_tools_for_ctx(_ctx(tags=tags), role="main"))
        assert "debug_test" in names, f"代码场景 {tags} 应注入 debug_test"


def test_debug_test_hidden_in_non_code_scenes():
    """v3.88：非编程场景/无场景/无法判定（memory 缺失）故障关闭——不注入 debug_test。"""
    for tags in (["writing"], ["文学创作"], ["文档整理"], ["知识问答"], [], None):
        names = _names(_tools_for_ctx(_ctx(tags=tags), role="main"))
        assert "debug_test" not in names, f"非代码场景 {tags} 不应注入 debug_test"
    names = _names(_tools_for_ctx(SimpleNamespace(config={}, conv_id="c1"), role="main"))
    assert "debug_test" not in names, "无 memory 无法判定场景 → 不注入 debug_test（故障关闭）"
