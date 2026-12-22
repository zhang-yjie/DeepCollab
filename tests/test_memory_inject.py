# -*- coding: utf-8 -*-
"""_inject_memory_notes 项目事实注入测试（记忆系统设计阶段 D 验证）。

覆盖 fsm._inject_memory_notes 的项目事实段（缓存键 project_facts_md）：
1. 事实正常注入（含 content 与「来源」标注）；
2. get_active_memory_items 抛异常时函数不抛、且不注入项目事实段；
3. 不同 project_id 事实隔离（turn 级缓存需在两次调用间重置）。

全部使用 fake memory 对象，不碰真实数据库。
"""

from backend.core.context import reset_turn_state
from backend.orchestration.fsm import FsmContext, _inject_memory_notes
from backend.orchestration.state import PipelineState


class FakeMemory:
    """最小 fake memory：仅实现 _inject_memory_notes 用到的两个方法。"""

    def __init__(self, project_by_conv=None, facts_by_project=None, raise_on_items=False):
        self.project_by_conv = project_by_conv or {}
        self.facts_by_project = facts_by_project or {}
        self.raise_on_items = raise_on_items
        self.items_calls = []

    def get_project_by_conversation(self, conv_id):
        return self.project_by_conv.get(conv_id)

    def get_active_memory_items(self, project_id, kind=None, limit=8):
        self.items_calls.append(project_id)
        if self.raise_on_items:
            raise RuntimeError("get_active_memory_items boom")
        return self.facts_by_project.get(project_id, [])


def _make_ctx(memory, conv_id="c1", project_info=None, config=None):
    """构造最小 FsmContext：其余字段按 dataclass 默认值（None/空）。"""
    return FsmContext(
        websocket=None,
        memory=memory,
        llm_manager=None,
        config=config or {},
        conv_id=conv_id,
        project_info=project_info,
    )


def _make_state(conv_id="c1"):
    """最小 PipelineState：仅必填字段 conv_id，其余走 dataclass 默认值。"""
    return PipelineState(conv_id=conv_id)


def _fact(content, source_type="user", source_id="message:1", created_at=1700000000, kind="convention"):
    """单条记忆项 dict（content/source_type/source_id/created_at/kind 全字段）。"""
    return {
        "content": content,
        "source_type": source_type,
        "source_id": source_id,
        "created_at": created_at,
        "kind": kind,
    }


def test_facts_injected():
    """项目事实正常注入：返回列表中存在含事实 content 且含「来源」标注的文本。"""
    reset_turn_state()
    mem = FakeMemory(
        project_by_conv={"c1": {"id": "proj-1"}},
        facts_by_project={
            "proj-1": [
                _fact("项目使用 pytest 跑测试", source_id="message:11"),
                _fact("后端技术栈是 Python", source_id="message:12", kind="decision"),
            ]
        },
    )
    ctx = _make_ctx(mem, conv_id="c1", project_info={"id": "proj-1"})
    out = _inject_memory_notes(_make_state(), ctx)

    assert isinstance(out, list)
    assert any("项目使用 pytest 跑测试" in s and "来源" in s for s in out)
    assert any("后端技术栈是 Python" in s for s in out)
    assert any("项目事实" in s for s in out)
    assert mem.items_calls == ["proj-1"]


def test_facts_exception_safe():
    """get_active_memory_items 抛异常：函数不抛，且返回长度与仅项目记忆+偏好时一致。"""
    reset_turn_state()
    mem = FakeMemory(
        project_by_conv={"c1": {"id": "proj-1"}},
        raise_on_items=True,
    )
    ctx = _make_ctx(
        mem,
        conv_id="c1",
        project_info={"id": "proj-1"},
        config={"preferences": {"language": "zh", "notes": "用户偏好备注"}},
    )
    out = _inject_memory_notes(_make_state(), ctx)

    # 基线 = 仅项目记忆（无文件，0 条）+ 偏好（1 条）→ 长度 1，且不含项目事实段
    assert len(out) == 1
    assert "用户偏好" in out[0]
    assert not any("项目事实" in s for s in out)


def test_project_isolation():
    """不同 project_id 只注入对应项目的事实（两次调用间重置 turn 缓存）。"""
    mem = FakeMemory(
        facts_by_project={
            "p1": [_fact("p1 独有事实：使用 Django", source_id="message:21")],
            "p2": [_fact("p2 独有事实：使用 FastAPI", source_id="message:31")],
        },
    )

    reset_turn_state()
    out1 = _inject_memory_notes(_make_state(), _make_ctx(mem, conv_id="c1", project_info={"id": "p1"}))
    assert any("p1 独有事实" in s for s in out1)
    assert not any("p2 独有事实" in s for s in out1)

    reset_turn_state()
    out2 = _inject_memory_notes(_make_state(), _make_ctx(mem, conv_id="c1", project_info={"id": "p2"}))
    assert any("p2 独有事实" in s for s in out2)
    assert not any("p1 独有事实" in s for s in out2)

    # 缓存键按 turn 重置：同一 fake 上两次调用确实按 project_id 分流
    assert mem.items_calls == ["p1", "p2"]


class FakeMemoryGlobal(FakeMemory):
    """在 FakeMemory 基础上提供 get_active_global_memory_items（全局事实注入测试）。"""

    def __init__(self, *args, global_items=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.global_items = global_items or []

    def get_active_global_memory_items(self, limit=8):
        return self.global_items


def test_global_facts_injected_with_project_facts():
    """记忆对象提供 get_active_global_memory_items 时：项目事实 + 全局事实合并注入。"""
    reset_turn_state()
    mem = FakeMemoryGlobal(
        project_by_conv={"c1": {"id": "proj-1"}},
        facts_by_project={"proj-1": [_fact("项目事实A", source_id="message:11")]},
        global_items=[_fact("全局事实B", source_id="message:99", kind="preference")],
    )
    ctx = _make_ctx(mem, conv_id="c1", project_info={"id": "proj-1"})
    out = _inject_memory_notes(_make_state(), ctx)
    assert any("项目事实A" in s for s in out)
    assert any("全局事实B" in s for s in out)
    # 项目事实仍按原路径调用一次（不因全局扩展改变既有调用序列）
    assert mem.items_calls == ["proj-1"]


def test_no_global_method_degrades_gracefully():
    """记忆对象无 get_active_global_memory_items（旧 FakeMemory）：项目事实照常注入、不炸。"""
    reset_turn_state()
    mem = FakeMemory(
        project_by_conv={"c1": {"id": "p1"}},
        facts_by_project={"p1": [_fact("仅项目事实", source_id="message:21")]},
    )
    ctx = _make_ctx(mem, conv_id="c1", project_info={"id": "p1"})
    out = _inject_memory_notes(_make_state(), ctx)
    assert any("仅项目事实" in s for s in out)
