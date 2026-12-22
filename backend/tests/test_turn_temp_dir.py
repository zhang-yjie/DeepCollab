from __future__ import annotations

import asyncio
import os

from backend.core import temp_manifest as T
from backend.core.context import (
    begin_turn_temp_dir,
    reset_turn_state,
    set_request_context,
    temp_dir_var,
    temp_scope_var,
    temp_turn_var,
    workspace_var,
)
from backend.tools.apply_patch_tool import ApplyPatchTool


def _run(coro):
    return asyncio.run(coro)


def _reset(ws):
    set_request_context(parent_conv_id="c1", workspace=ws)
    reset_turn_state()
    workspace_var.set(ws)


def test_temp_artifact_name_detection():
    assert T.is_temp_artifact_name("_probe.py")
    assert T.is_temp_artifact_name("~$doc.docx")
    assert T.is_temp_artifact_name("tmp_out.txt")
    assert T.is_temp_artifact_name("scan_1.txt")
    assert T.is_temp_artifact_name("dbg.json")
    assert T.is_temp_artifact_name("run.log")
    assert not T.is_temp_artifact_name("app.py")
    assert not T.is_temp_artifact_name(".gitignore")
    assert not T.is_temp_artifact_name("README.md")
    assert not T.is_temp_artifact_name("")


def test_turn_temp_dir_resets_each_turn(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    first = begin_turn_temp_dir("c1", ws)
    assert os.path.isdir(first)
    expected = os.path.join(ws, ".deepcollab", "temp", "conv-c1", "turn")
    assert os.path.normcase(first) == os.path.normcase(expected)
    with open(os.path.join(first, "a.py"), "w", encoding="utf-8") as fh:
        fh.write("x")
    second = begin_turn_temp_dir("c1", ws)
    assert os.path.normcase(second) == os.path.normcase(expected)
    assert not os.path.exists(os.path.join(second, "a.py"))
    assert temp_dir_var.get() == second
    assert temp_scope_var.get() == "conv-c1"
    assert temp_turn_var.get() == "turn"


def test_instance_scope_keeps_turns_until_purge(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    first = begin_turn_temp_dir("c1", ws, instance_id="inst1", turn_key="t1")
    with open(os.path.join(first, "a.py"), "w", encoding="utf-8") as fh:
        fh.write("x")
    second = begin_turn_temp_dir("c1", ws, instance_id="inst1", turn_key="t2")
    base = os.path.join(ws, ".deepcollab", "temp", "inst1")
    assert os.path.normcase(first) == os.path.normcase(os.path.join(base, "t1"))
    assert os.path.normcase(second) == os.path.normcase(os.path.join(base, "t2"))
    assert os.path.isdir(first)
    assert os.path.isdir(second)
    assert T.purge_run_temp(ws, "inst1") == 1
    assert not os.path.exists(first)
    assert not os.path.exists(second)
    assert not os.path.exists(base)


def test_purge_conv_scope_removes_all_turns(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    first = begin_turn_temp_dir("c1", ws, turn_key="t1")
    with open(os.path.join(first, "a.py"), "w", encoding="utf-8") as fh:
        fh.write("x")
    assert T.purge_run_temp(ws, T.conv_scope("c1")) == 1
    assert not os.path.exists(os.path.join(ws, ".deepcollab", "temp", "conv-c1"))


def test_apply_patch_rejects_temp_artifact_at_root(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    temp = begin_turn_temp_dir("c1", ws, turn_key="t1")
    tool = ApplyPatchTool()
    patch = "*** Begin Patch\n*** Add File: _probe_x.py\n+print(1)\n*** End Patch"
    res = _run(tool.execute(patch=patch))
    assert not res.success
    assert "临时文件目录" in res.message
    assert not os.path.exists(os.path.join(ws, "_probe_x.py"))
    ok = ("*** Begin Patch\n*** Add File: "
          + os.path.join(temp, "_probe_x.py") + "\n+print(1)\n*** End Patch")
    res2 = _run(tool.execute(patch=ok))
    assert res2.success
    assert os.path.isfile(os.path.join(temp, "_probe_x.py"))


def test_apply_patch_allows_source_file_in_subdir(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    begin_turn_temp_dir("c1", ws, turn_key="t1")
    patch = "*** Begin Patch\n*** Add File: backend/_probe_x.py\n+print(1)\n*** End Patch"
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    assert os.path.isfile(os.path.join(ws, "backend", "_probe_x.py"))


def test_apply_patch_rejects_system_temp_dir(tmp_path, monkeypatch):
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    sys_temp = str(tmp_path / "systmp")
    os.makedirs(sys_temp)
    monkeypatch.setenv("TEMP", sys_temp)
    monkeypatch.setenv("TMP", sys_temp)
    _reset(ws)
    begin_turn_temp_dir("c1", ws, turn_key="t1")
    target = os.path.join(sys_temp, "x.py")
    patch = "*** Begin Patch\n*** Add File: " + target + "\n+print(1)\n*** End Patch"
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert not res.success
    assert "系统临时目录" in res.message
    assert not os.path.exists(target)


def test_command_relocates_root_artifacts(tmp_path):
    from backend.tools.command_tools import _relocate_root_artifacts

    ws = str(tmp_path)
    _reset(ws)
    temp = begin_turn_temp_dir("c1", ws, turn_key="t1")
    probe = os.path.join(ws, "_probe_x.py")
    keep = os.path.join(ws, "app.py")
    for p in (probe, keep):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x")
    _relocate_root_artifacts(ws, [probe, keep])
    assert not os.path.exists(probe)
    assert os.path.isfile(os.path.join(temp, "_probe_x.py"))
    assert os.path.isfile(keep)


def test_env_block_carries_turn_temp():
    from backend.core.env_info import build_env_block

    path = os.path.join("D:/ws", ".deepcollab", "temp", "conv-c1", "t1")
    text = build_env_block("D:/ws", temp_dir=path)
    assert "本轮临时文件目录" in text
    assert path in text
    assert "临时文件规则" in text
    assert "本轮临时文件目录" not in build_env_block("D:/ws")
