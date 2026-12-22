# -*- coding: utf-8 -*-
"""全局记忆（global.md）注入测试：与项目记忆同层、空内容 0 注入、截断、turn 级缓存。

全部使用临时路径 + config.global_memory_path 显式覆盖，不读开发机真实 home 目录。
"""

import os
import tempfile

from backend.core.context import reset_turn_state
from backend.memory.files import resolve_project_memory_path, save_memory_file
from backend.orchestration.fsm import GLOBAL_MEMORY_LIMIT, FsmContext, _inject_memory_notes
from backend.orchestration.state import PipelineState


class FakeMemory:
    """最小 fake memory：仅实现 _inject_memory_notes 用到的两个方法。"""

    def get_project_by_conversation(self, conv_id):
        return None

    def get_active_memory_items(self, project_id, kind=None, limit=8):
        return []


def _make_ctx(global_path=None, workspace="", project_info=None):
    cfg = {"global_memory_path": global_path} if global_path else {}
    return FsmContext(
        websocket=None,
        memory=FakeMemory(),
        llm_manager=None,
        config=cfg,
        conv_id="c1",
        workspace=workspace,
        project_info=project_info,
    )


def _make_state():
    return PipelineState(conv_id="c1")


def test_global_memory_injected_before_project_memory():
    """global.md 与 project.md 均有内容 → 两条都注入，且全局记忆排在项目记忆之前。"""
    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem1_")
    gpath = os.path.join(tmp, "global.md")
    save_memory_file(gpath, "跨项目事实：用户偏好中文回复")
    ws = os.path.join(tmp, "ws")
    os.makedirs(ws)
    save_memory_file(resolve_project_memory_path({}, ws), "# 项目记忆\n\n本项目用 FastAPI")

    out = _inject_memory_notes(_make_state(), _make_ctx(global_path=gpath, workspace=ws))

    assert any(s.startswith("## 全局记忆") and "跨项目事实" in s for s in out)
    assert any(s.startswith("## 项目记忆") and "本项目用 FastAPI" in s for s in out)
    gi = next(i for i, s in enumerate(out) if s.startswith("## 全局记忆"))
    pi = next(i for i, s in enumerate(out) if s.startswith("## 项目记忆"))
    assert gi < pi, "全局记忆应排在项目记忆之前（同层动态区）"


def test_missing_global_memory_not_injected():
    """文件不存在 → 不注入全局记忆段。"""
    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem2_")
    out = _inject_memory_notes(_make_state(), _make_ctx(global_path=os.path.join(tmp, "nope.md")))

    assert not any("## 全局记忆" in s for s in out)
    assert out == []


def test_blank_global_memory_not_injected():
    """文件存在但只有空白字符 → 不注入。"""
    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem3_")
    gpath = os.path.join(tmp, "global.md")
    save_memory_file(gpath, "   \n\n  ")

    out = _inject_memory_notes(_make_state(), _make_ctx(global_path=gpath))

    assert not any("## 全局记忆" in s for s in out)


def test_global_memory_truncated():
    """超 GLOBAL_MEMORY_LIMIT → 截断并注明。"""
    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem4_")
    gpath = os.path.join(tmp, "global.md")
    full = "事实" * 2000
    save_memory_file(gpath, full)

    out = _inject_memory_notes(_make_state(), _make_ctx(global_path=gpath))

    seg = next(s for s in out if s.startswith("## 全局记忆"))
    assert "全局记忆已截断" in seg
    body = seg.split("\n", 1)[1]
    assert len(body) > GLOBAL_MEMORY_LIMIT
    assert len(body) < len(full)


def test_global_memory_read_once_per_turn(monkeypatch):
    """同一 turn 内多次注入只读一次全局记忆文件；跨 turn 重新读取。"""
    import backend.memory.files as files_mod

    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem5_")
    gpath = os.path.join(tmp, "global.md")
    save_memory_file(gpath, "全局缓存事实")
    ctx = _make_ctx(global_path=gpath)

    reads = {"n": 0}
    orig_load = files_mod.load_memory_file

    def _counted(p):
        if p == gpath:
            reads["n"] += 1
        return orig_load(p)

    monkeypatch.setattr(files_mod, "load_memory_file", _counted)
    state = _make_state()
    out1 = _inject_memory_notes(state, ctx)
    out2 = _inject_memory_notes(state, ctx)

    assert any("全局缓存事实" in s for s in out1)
    assert out1 == out2
    assert reads["n"] == 1, f"同 turn 全局记忆应只读一次，实际 {reads['n']}"

    reset_turn_state()
    _inject_memory_notes(state, ctx)
    assert reads["n"] == 2, "跨 turn 应重新读取全局记忆文件"


def test_default_path_used_when_not_configured(monkeypatch):
    """未配置 global_memory_path → 读取默认路径上的文件。"""
    import backend.memory.files as files_mod

    reset_turn_state()
    tmp = tempfile.mkdtemp(prefix="dc_gmem6_")
    default = os.path.join(tmp, "global.md")
    save_memory_file(default, "默认路径全局事实")
    monkeypatch.setattr(files_mod, "_default_global_memory_path", lambda: default)

    out = _inject_memory_notes(_make_state(), _make_ctx(global_path=None))

    assert any("默认路径全局事实" in s for s in out)
