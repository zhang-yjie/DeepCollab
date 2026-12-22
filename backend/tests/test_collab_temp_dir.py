"""协作阶段中间产物目录：建目录 / 整目录回收 / 阶段提示注入。"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from backend.collaboration import flow as F
from backend.core import temp_manifest as T


def _run(coro):
    return asyncio.run(coro)


def _stage():
    return F.StageSpec(id="s1", title="实施", role="worker", stage_type="task",
                       accept_role="expert", content="按规格实施", exit="输出结果")


def test_run_temp_dir_builds_run_and_stage_dirs(tmp_path):
    ws = str(tmp_path)
    path = T.run_temp_dir(ws, "run1", "s1")
    assert path and os.path.isdir(path)
    assert os.path.normcase(path) == os.path.normcase(
        os.path.join(ws, ".deepcollab", "temp", "run1", "s1"))
    assert T.run_temp_dir(ws, "", "s1") == ""
    assert T.run_temp_dir("", "run1", "s1") == ""


def test_purge_run_temp_removes_only_target_run(tmp_path):
    ws = str(tmp_path)
    keep = T.run_temp_dir(ws, "run1", "s2")
    drop = T.run_temp_dir(ws, "run2", "s1")
    for p in (os.path.join(drop, "a.py"), os.path.join(drop, "b.txt"),
              os.path.join(keep, "c.py")):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x")
    assert T.purge_run_temp(ws, "run2") == 2
    assert not os.path.exists(os.path.join(ws, ".deepcollab", "temp", "run2"))
    assert os.path.isfile(os.path.join(keep, "c.py"))


def test_purge_run_temp_rejects_empty_and_traversal(tmp_path):
    ws_path = tmp_path / "ws"
    ws_path.mkdir()
    ws = str(ws_path)
    outside = tmp_path / "outside_keep.txt"
    outside.write_text("keep", encoding="utf-8")
    assert T.purge_run_temp(ws, "") == 0
    assert T.purge_run_temp("", "run1") == 0
    assert T.purge_run_temp(ws, "..") == 0
    assert T.purge_run_temp(ws, "../../outside_keep") == 0
    assert T.purge_run_temp(ws, "../../outside_keep.txt") == 0
    assert outside.exists()


def test_stage_prompt_carries_temp_dir(tmp_path):
    path = os.path.join(str(tmp_path), ".deepcollab", "temp", "run1", "s1")
    prompt = F._system_prompt(SimpleNamespace(name="测试技能"), "# 说明",
                              _stage(), [], temp_dir=path)
    assert path in prompt
    assert "中间产物目录" in prompt
    assert "唯一存放位置" in prompt
    assert "整目录删除" in prompt


def test_stage_prompt_omits_temp_block_without_dir():
    prompt = F._system_prompt(SimpleNamespace(name="测试技能"), "# 说明", _stage(), [])
    assert "中间产物目录" not in prompt


class _Arbiter:
    def __init__(self, inst):
        self._inst = inst
        self.released = []

    def active_instance(self, conv_id):
        return self._inst

    def release(self, conv_id, reason=""):
        self.released.append((conv_id, reason))
        return True


def _svc(instance_id):
    arb = _Arbiter(SimpleNamespace(instance_id=instance_id))
    return SimpleNamespace(runtime=SimpleNamespace(arbiter=arb)), arb


def test_release_purges_run_temp(tmp_path):
    ws = str(tmp_path)
    stage_dir = T.run_temp_dir(ws, "inst1", "s1")
    with open(os.path.join(stage_dir, "mid.py"), "w", encoding="utf-8") as fh:
        fh.write("x")
    svc, arb = _svc("inst1")
    _run(F._release(svc, "conv_T", "flow_completed", SimpleNamespace(workspace=ws)))
    assert not os.path.exists(os.path.join(ws, ".deepcollab", "temp", "inst1"))
    assert arb.released == [("conv_T", "flow_completed")]


def test_release_keeps_files_without_workspace(tmp_path):
    ws = str(tmp_path)
    stage_dir = T.run_temp_dir(ws, "inst2", "s1")
    target = os.path.join(stage_dir, "mid.py")
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("x")
    svc, arb = _svc("inst2")
    _run(F._release(svc, "conv_T", "flow_completed", SimpleNamespace()))
    assert os.path.isfile(target)
    assert arb.released == [("conv_T", "flow_completed")]


def test_purge_run_temp_ws_uses_given_workspace(tmp_path):
    ws = str(tmp_path)
    stage_dir = T.run_temp_dir(ws, "inst3", "s1")
    with open(os.path.join(stage_dir, "x.py"), "w", encoding="utf-8") as fh:
        fh.write("x")
    assert T.purge_run_temp_ws("inst3", ws) == 1
    assert not os.path.exists(os.path.join(ws, ".deepcollab", "temp", "inst3"))
    assert T.purge_run_temp_ws("", ws) == 0
