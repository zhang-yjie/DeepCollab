import asyncio
import os
import sys
import tempfile
import time
from unittest import mock

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import context as ctx  # noqa: E402
from backend.core import temp_manifest  # noqa: E402
from backend.tools import command_tools  # noqa: E402
from backend.tools.command_tools import CommandTool  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    data = tempfile.mkdtemp(prefix="dc_cmd_data_")
    ws = tempfile.mkdtemp(prefix="dc_cmd_ws_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", data)
    temp_manifest._seen.clear()
    ctx.set_request_context(ws=ws, parent_conv_id="conv-cmd", workspace=ws, config={})
    ctx.cancel_event_var.set(None)
    ctx.reset_turn_state()
    yield ws
    temp_manifest._seen.clear()


def _run_tool(command):
    tool = CommandTool()

    async def go():
        with mock.patch(
            "backend.core.context.request_external_access",
            new=mock.AsyncMock(return_value=True),
        ):
            r = await tool.execute(command=command, timeout=30, idle_timeout=15)
            return r, set(ctx.get_temp_files())

    return asyncio.run(go())


def _manifest_paths():
    return {
        os.path.normcase(p)
        for p in temp_manifest.read_paths("conv-cmd", kind=temp_manifest.KIND_TEMP)
    }


def test_new_file_registered(env):
    r, temps = _run_tool("echo hello > out.txt")
    assert r.success, r.message
    target = os.path.join(env, "out.txt")
    assert os.path.isfile(target)
    assert os.path.normcase(target) in {os.path.normcase(p) for p in temps}
    assert os.path.normcase(target) in _manifest_paths()


def test_existing_file_not_registered(env):
    target = os.path.join(env, "keep.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("keep")
    r, temps = _run_tool("echo more >> keep.txt")
    assert r.success, r.message
    assert os.path.normcase(target) not in {os.path.normcase(p) for p in temps}
    assert os.path.normcase(target) not in _manifest_paths()
    assert os.path.isfile(target)


def test_failed_command_still_registers(env):
    r, _ = _run_tool("echo x > made.txt & exit /b 3")
    assert r.success is False
    target = os.path.join(env, "made.txt")
    assert os.path.isfile(target)
    assert os.path.normcase(target) in _manifest_paths()


def test_deepcollab_temp_dir_not_registered_but_listed(env):
    os.makedirs(os.path.join(env, ".deepcollab", "temp"), exist_ok=True)
    r, _ = _run_tool("echo t > .deepcollab\\temp\\mid.txt")
    assert r.success, r.message
    target = os.path.join(env, ".deepcollab", "temp", "mid.txt")
    assert os.path.isfile(target)
    assert os.path.normcase(target) not in _manifest_paths()
    assert os.path.normcase(target) in {
        os.path.normcase(p) for p in temp_manifest.list_temp_dir(env)
    }


def test_depth_limit_keeps_scanned_part(env, monkeypatch):
    """深度到顶时 complete=False，但已扫到的部分照常返回。"""
    with open(os.path.join(env, "top.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    deep = os.path.join(env, "a", "b")
    os.makedirs(deep, exist_ok=True)
    with open(os.path.join(deep, "deep.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    monkeypatch.setattr(command_tools, "_SNAPSHOT_MAX_DEPTH", 1)
    files, complete = command_tools._walk_workspace(env)
    assert complete is False
    names = {os.path.basename(p) for p in files.values()}
    assert "top.txt" in names
    assert "deep.txt" not in names


def test_incomplete_snapshot_still_registers(env, monkeypatch):
    """快照不完整时命令产物仍登记（旧实现遇不完整直接放弃登记）。"""
    monkeypatch.setattr(command_tools, "_SNAPSHOT_MAX_DEPTH", 1)
    os.makedirs(os.path.join(env, "deep", "deeper"), exist_ok=True)
    baseline = asyncio.run(command_tools._prepare_baseline(env, {}))
    assert baseline is not None
    assert baseline[1] is False
    r, temps = _run_tool("echo n > fresh.txt")
    assert r.success, r.message
    target = os.path.join(env, "fresh.txt")
    assert os.path.normcase(target) in {os.path.normcase(p) for p in temps}
    assert os.path.normcase(target) in _manifest_paths()


def test_subtree_budget_prunes_huge_subtree(env, monkeypatch):
    """单棵子树超预算被剪，同目录其余文件照常登记。"""
    monkeypatch.setattr(command_tools, "_SNAPSHOT_MAX_SUBTREE_FILES", 3)
    keep = os.path.join(env, "keep.txt")
    with open(keep, "w", encoding="utf-8") as f:
        f.write("k")
    huge = os.path.join(env, "huge")
    os.makedirs(huge, exist_ok=True)
    for i in range(6):
        with open(os.path.join(huge, f"h{i}.txt"), "w", encoding="utf-8") as f:
            f.write("x")
    files, complete = command_tools._walk_workspace(env)
    assert complete is False
    names = {os.path.basename(p) for p in files.values()}
    assert "keep.txt" in names
    assert not [n for n in names if n.startswith("h") and n.endswith(".txt")]


def test_skip_prefix_config_excludes_dir(env):
    """guards.snapshot_skip_prefixes 命中的相对路径前缀被跳过，同级目录照常登记。"""
    portable = os.path.join(env, "scripts", ".portable")
    os.makedirs(portable, exist_ok=True)
    with open(os.path.join(portable, "big.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    with open(os.path.join(env, "scripts", "keep.txt"), "w", encoding="utf-8") as f:
        f.write("k")
    cfg = {"guards": {"snapshot_skip_prefixes": ["scripts/.portable"]}}
    files, complete = command_tools._walk_workspace(env, cfg)
    assert complete is True
    names = {os.path.basename(p) for p in files.values()}
    assert "keep.txt" in names
    assert "big.txt" not in names


def test_skip_prefix_requires_path_boundary(env):
    """前缀按路径边界匹配：scripts/.portable_backup 不被 scripts/.portable 命中。"""
    backup = os.path.join(env, "scripts", ".portable_backup")
    os.makedirs(backup, exist_ok=True)
    with open(os.path.join(backup, "keep.txt"), "w", encoding="utf-8") as f:
        f.write("k")
    cfg = {"guards": {"snapshot_skip_prefixes": ["scripts/.portable"]}}
    files, complete = command_tools._walk_workspace(env, cfg)
    assert complete is True
    assert "keep.txt" in {os.path.basename(p) for p in files.values()}


def test_default_depth_covers_deep_tree(env):
    """深度上限 24：8 层目录下的文件能被扫到（旧上限 8 会剪掉）。"""
    cur = env
    for name in ("a", "b", "c", "d", "e", "f", "g", "h"):
        cur = os.path.join(cur, name)
    os.makedirs(cur, exist_ok=True)
    with open(os.path.join(cur, "deep.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    files, complete = command_tools._walk_workspace(env)
    assert complete is True
    assert "deep.txt" in {os.path.basename(p) for p in files.values()}


def test_mtime_guard_skips_stale_file(env):
    """baseline 之后出现但 mtime 早于命令开始时间的文件不登记（防扫描边界不一致误登记）。"""
    baseline = asyncio.run(command_tools._prepare_baseline(env, {}))
    assert baseline is not None
    stale = os.path.join(env, "stale.txt")
    with open(stale, "w", encoding="utf-8") as f:
        f.write("x")
    old = time.time() - 3600
    os.utime(stale, (old, old))
    fresh = asyncio.run(command_tools._register_new_files(env, baseline))
    assert os.path.normcase(stale) not in {os.path.normcase(p) for p in fresh}
    assert os.path.normcase(stale) not in _manifest_paths()
