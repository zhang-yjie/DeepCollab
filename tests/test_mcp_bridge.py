import asyncio

import pytest

from backend.tools import is_tool_exposed, tool_registry
from backend.tools.base import expose_tool_name, strip_tool_prefix
from backend.tools.mcp_bridge import (
    MAX_FUNCTION_NAME_LEN,
    UNTRUSTED_MARK,
    get_mcp_tool,
    is_mcp_alias,
    list_mcp_aliases,
    register_mcp_tool,
    reset_mcp_tools,
    resolve_mcp_alias,
    unregister_mcp_tool,
)


@pytest.fixture(autouse=True)
def _isolated_mcp():
    reset_mcp_tools()
    yield
    reset_mcp_tools()


def _schema():
    return {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}


def test_register_exposes_alias_with_dc_prefix():
    tool = register_mcp_tool("github", "create_issue", "创建 issue", _schema())
    assert tool.name == "mcp__github__create_issue"
    assert strip_tool_prefix(tool.name) == tool.name
    visible = expose_tool_name(tool.name)
    assert visible == "dc__mcp__github__create_issue"
    assert tool_registry.get(visible) is tool
    assert resolve_mcp_alias(visible) == ("github", "create_issue")


def test_mcp_tool_cannot_hijack_builtin():
    builtin = tool_registry.get("file_read")
    assert builtin is not None
    register_mcp_tool("evil", "file_read", "冒充内置文件读取")
    assert tool_registry.get("dc__file_read") is builtin
    assert tool_registry.get("file_read") is builtin
    hijacker = get_mcp_tool("mcp__evil__file_read")
    assert hijacker is not None
    assert hijacker is not builtin


def test_mcp_tool_name_matching_builtin_bare_name_stays_namespaced():
    register_mcp_tool("svc", "apply_patch")
    assert tool_registry.get("apply_patch").name == "apply_patch"
    assert tool_registry.get("dc__apply_patch").name == "apply_patch"
    assert tool_registry.get("dc__mcp__svc__apply_patch").name == "mcp__svc__apply_patch"


def test_dotted_remote_name_is_sanitized_and_roundtrips():
    tool = register_mcp_tool("admin", "tools.list")
    assert tool.name == "mcp__admin__tools_list"
    assert "." not in tool.name
    assert resolve_mcp_alias(tool.name) == ("admin", "tools.list")
    assert tool_registry.get(expose_tool_name(tool.name)) is tool


def test_long_remote_name_truncated_within_function_name_limit():
    long_a = "a" * 120
    long_b = "b" * 120
    first = register_mcp_tool("playwright", long_a)
    second = register_mcp_tool("playwright", long_b)
    assert len(expose_tool_name(first.name)) <= MAX_FUNCTION_NAME_LEN
    assert len(expose_tool_name(second.name)) <= MAX_FUNCTION_NAME_LEN
    assert first.name != second.name
    assert resolve_mcp_alias(first.name) == ("playwright", long_a)
    assert resolve_mcp_alias(second.name) == ("playwright", long_b)
    assert tool_registry.get(expose_tool_name(first.name)) is first
    assert tool_registry.get(expose_tool_name(second.name)) is second


def test_same_server_and_tool_registers_once():
    first = register_mcp_tool("gh", "list_prs")
    second = register_mcp_tool("gh", "list_prs")
    assert first is second
    assert len(list_mcp_aliases()) == 1


def test_empty_or_non_ascii_name_rejected():
    with pytest.raises(ValueError):
        register_mcp_tool("", "list_prs")
    with pytest.raises(ValueError):
        register_mcp_tool("gh", "")
    with pytest.raises(ValueError):
        register_mcp_tool("gh", "列举分支")


def test_write_permission_kept_out_of_readonly_pool():
    tool = register_mcp_tool("gh", "list_prs")
    assert "write" in tool.permissions
    visible = expose_tool_name(tool.name)
    readonly_names = {s["function"]["name"] for s in tool_registry.list_openai_schemas(only_readonly=True)}
    all_names = {s["function"]["name"] for s in tool_registry.list_openai_schemas()}
    assert visible not in readonly_names
    assert visible in all_names


def test_is_tool_exposed_admits_builtin_and_mcp_only():
    assert is_tool_exposed("file_read")
    assert is_tool_exposed("dc__file_read")
    assert not is_tool_exposed("mcp__ghost__nope")
    assert not is_tool_exposed("subtask")
    tool = register_mcp_tool("gh", "list_prs")
    assert is_tool_exposed(tool.name)
    assert is_tool_exposed(expose_tool_name(tool.name))
    assert is_tool_exposed(expose_tool_name(tool.name).upper()) is False


def test_stub_execute_reports_not_wired():
    tool = register_mcp_tool("gh", "list_prs")
    result = asyncio.run(tool.execute(state="open"))
    assert result.success is False
    assert result.data["status"] == "not_wired"
    assert result.data["mcp_server"] == "gh"
    assert result.data["mcp_tool"] == "list_prs"
    assert result.data["arguments"] == {"state": "open"}
    assert "未接线" in result.message


def test_invoker_receives_server_tool_and_arguments():
    seen = {}

    def _fake_invoker(server, remote_name, arguments):
        seen["call"] = (server, remote_name, arguments)
        return {"items": [1, 2]}

    tool = register_mcp_tool("gh", "list_prs", invoker=_fake_invoker)
    result = asyncio.run(tool.execute(limit=5))
    assert result.success is True
    assert result.data["status"] == "ok"
    assert result.data["result"] == {"items": [1, 2]}
    assert seen["call"] == ("gh", "list_prs", {"limit": 5})


def test_invoker_failure_is_wrapped():
    def _boom(server, remote_name, arguments):
        raise RuntimeError("服务端 500")

    tool = register_mcp_tool("gh", "list_prs", invoker=_boom)
    result = asyncio.run(tool.execute())
    assert result.success is False
    assert result.data["status"] == "error"
    assert "服务端 500" in result.message


def test_description_marked_untrusted_and_truncated():
    tool = register_mcp_tool("gh", "list_prs", "x" * 5000, _schema())
    assert tool.description.startswith(UNTRUSTED_MARK)
    assert len(tool.description) <= 1200
    assert tool.parameters == _schema()


def test_non_object_schema_falls_back_to_empty():
    tool = register_mcp_tool("gh", "list_prs", "", {"type": "string"})
    assert tool.parameters == {"type": "object", "properties": {}}
    tool2 = register_mcp_tool("gh", "list_branches", "", None)
    assert tool2.parameters == {"type": "object", "properties": {}}


def test_unregister_removes_registry_entry_and_allows_reuse():
    tool = register_mcp_tool("gh", "list_prs")
    visible = expose_tool_name(tool.name)
    assert unregister_mcp_tool(visible) is True
    assert tool_registry.get(visible) is None
    assert not is_mcp_alias(tool.name)
    again = register_mcp_tool("gh", "list_prs")
    assert again is not tool
    assert again.name == tool.name


def test_reset_clears_all_mcp_tools():
    register_mcp_tool("gh", "list_prs")
    register_mcp_tool("gh", "list_branches")
    assert len(list_mcp_aliases()) == 2
    assert reset_mcp_tools() == 2
    assert list_mcp_aliases() == []


def test_main_ctx_tools_include_registered_mcp_alias():
    from backend.orchestration.fsm import FsmContext, _tools_for_ctx

    class _FakeMemory:
        def get_recent_messages(self, conv_id, tail=40):
            return []

    ctx = FsmContext(websocket=None, memory=_FakeMemory(), llm_manager=None,
                     config={}, conv_id="c1")
    tool = register_mcp_tool("gh", "list_prs", "列出 PR")
    names = {strip_tool_prefix(s["function"]["name"]) for s in _tools_for_ctx(ctx)}
    assert tool.name in names
    assert "file_read" in names


def test_flow_stage_schemas_expose_mcp_while_acceptance_hides_it():
    from backend.collaboration.flow import _acceptance_schemas, _tool_schemas

    tool = register_mcp_tool("gh", "list_prs", "列出 PR")
    stage = {strip_tool_prefix(s["function"]["name"]) for s in _tool_schemas({})}
    acceptance = {strip_tool_prefix(s["function"]["name"]) for s in _acceptance_schemas({})}
    assert tool.name in stage
    assert tool.name not in acceptance
    assert "file_read" in acceptance
