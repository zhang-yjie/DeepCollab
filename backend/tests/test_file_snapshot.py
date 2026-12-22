from __future__ import annotations

import asyncio
import json
import os
import time

from backend.core import file_snapshot as S
from backend.core import temp_manifest as T
from backend.core.context import (
    config_var,
    reset_turn_state,
    set_request_context,
    temp_scope_var,
    workspace_var,
)
from backend.tools.apply_patch_tool import ApplyPatchTool
from backend.tools.snapshot_tools import SnapshotTool


def _run(coro):
    return asyncio.run(coro)


def _reset(ws, guards=None):
    set_request_context(parent_conv_id="c1", workspace=ws)
    reset_turn_state()
    workspace_var.set(ws)
    config_var.set({"guards": dict(guards or {})})


def _write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _blob_files(ws):
    base = os.path.join(S.root_dir(ws), S.BLOB_SUBDIR)
    out = []
    for _cur, _dirs, names in os.walk(base):
        out.extend(names)
    return out


def _use_scope(scope):
    temp_scope_var.set(scope)


def test_update_snapshot_then_restore(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    batch_id = res.data.get("snapshot")
    assert batch_id
    assert batch_id in res.message
    assert _read(target) == "value = 2\n"
    listed = S.list_batches()
    assert listed and listed[0]["id"] == batch_id
    assert listed[0]["paths"] == ["app.py"]
    out = _run(SnapshotTool().execute(action="restore", batch_id=batch_id))
    assert out.success
    assert _read(target) == "value = 1\n"


def test_add_snapshot_then_restore_removes_file(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "backend", "new_module.py")
    patch = "*** Begin Patch\n*** Add File: backend/new_module.py\n+print(1)\n*** End Patch"
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    assert os.path.isfile(target)
    out = _run(SnapshotTool().execute(action="restore", batch_id=res.data["snapshot"]))
    assert out.success
    assert not os.path.exists(target)


def test_delete_snapshot_then_restore(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "app.py")
    _write(target, "x = 1\n")
    res = _run(ApplyPatchTool().execute(patch="*** Begin Patch\n*** Delete File: app.py\n*** End Patch"))
    assert res.success
    assert not os.path.exists(target)
    out = _run(SnapshotTool().execute(action="restore", batch_id=res.data["snapshot"]))
    assert out.success
    assert _read(target) == "x = 1\n"


def test_replace_snapshot_then_restore(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "app.py")
    _write(target, "head()\nbody_one()\nbody_two()\ntail()\n")
    patch = (
        "*** Begin Patch\n*** Replace: app.py\n@@\n head()\n"
        "*** Between:\n tail()\n+mid()\n*** End Patch"
    )
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    assert _read(target) == "head()\nmid()\ntail()\n"
    out = _run(SnapshotTool().execute(action="restore", batch_id=res.data["snapshot"]))
    assert out.success
    assert _read(target) == "head()\nbody_one()\nbody_two()\ntail()\n"


def test_blob_deduplicated(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "a.py")
    _write(target, "same\n")
    for _ in range(2):
        batch = S.begin_batch(tool="t")
        assert S.capture(batch, target).get("ok")
    assert len(_blob_files(ws)) == 1


def test_same_file_captured_once_per_batch(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "a.py")
    _write(target, "first\n")
    batch = S.begin_batch(tool="t")
    assert S.capture(batch, target).get("ok")
    _write(target, "second\n")
    again = S.capture(batch, target)
    assert again.get("skipped") == "already"
    S.restore_batch(batch)
    assert _read(target) == "first\n"


def test_restore_partial_files(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    one = os.path.join(ws, "one.py")
    two = os.path.join(ws, "two.py")
    _write(one, "1\n")
    _write(two, "2\n")
    batch = S.begin_batch(tool="t")
    S.capture(batch, one)
    S.capture(batch, two)
    _write(one, "1 changed\n")
    _write(two, "2 changed\n")
    out = _run(SnapshotTool().execute(action="restore", batch_id=batch, files=["one.py"]))
    assert out.success
    assert _read(one) == "1\n"
    assert _read(two) == "2 changed\n"


def test_restore_saves_safety_batch(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "a.py")
    _write(target, "v1\n")
    batch = S.begin_batch(tool="t")
    S.capture(batch, target)
    _write(target, "v2\n")
    result = S.restore_batch(batch)
    assert result["ok"]
    safety = result["safety_batch"]
    assert safety and safety != batch
    assert _read(target) == "v1\n"
    S.restore_batch(safety)
    assert _read(target) == "v2\n"


def test_prune_keeps_latest_batches(tmp_path):
    ws = str(tmp_path)
    _reset(ws, {"file_snapshot_keep": 2})
    target = os.path.join(ws, "a.py")
    for i in range(3):
        _write(target, f"v{i}\n")
        batch = S.begin_batch(tool="t")
        S.capture(batch, target)
        time.sleep(0.02)
    pruned = S.prune()
    assert pruned["kept"] == 2
    assert len(S.list_batches(limit=50)) == 2
    assert len(_blob_files(ws)) == 2


def test_capture_rejects_path_outside_workspace(tmp_path):
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    _reset(ws)
    outside = str(tmp_path / "outside.py")
    _write(outside, "x\n")
    batch = S.begin_batch(tool="t")
    result = S.capture(batch, outside)
    assert not result.get("ok")
    assert "工作区" in result.get("reason")


def test_capture_skips_snapshot_dir(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    inner = os.path.join(ws, ".deepcollab", "tmp", "x.py")
    _write(inner, "1\n")
    batch = S.begin_batch(tool="t")
    assert S.capture(batch, inner).get("skipped") == "excluded"
    assert S.describe_batch(batch)["files"] == []


def test_restore_rejects_escaped_manifest_path(tmp_path):
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    _reset(ws)
    victim = str(tmp_path / "victim.py")
    _write(victim, "keep\n")
    batch = S.begin_batch(tool="t")
    manifest_path = os.path.join(S.root_dir(ws), S.BATCH_SUBDIR, batch, "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    manifest["files"] = [{"path": "../victim.py", "action": "modify", "blob": None,
                          "size": 0, "existed": False}]
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    result = S.restore_batch(batch)
    assert not result["ok"]
    assert result["failed"] and "越界" in result["failed"][0]["reason"]
    assert os.path.isfile(victim)
    assert _read(victim) == "keep\n"


def test_oversize_file_blocks_delete(tmp_path):
    ws = str(tmp_path)
    _reset(ws, {"file_snapshot_max_file_mb": 1})
    target = os.path.join(ws, "big.txt")
    _write(target, "a" * (2 * 1024 * 1024))
    res = _run(ApplyPatchTool().execute(patch="*** Begin Patch\n*** Delete File: big.txt\n*** End Patch"))
    assert not res.success
    assert "超过单文件快照上限" in res.message
    assert os.path.isfile(target)
    assert S.list_batches() == []


def test_snapshot_disabled(tmp_path):
    ws = str(tmp_path)
    _reset(ws, {"file_snapshot_enabled": False})
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    assert _read(target) == "value = 2\n"
    assert "snapshot" not in (res.data or {})
    assert not os.path.isdir(S.root_dir())


def test_snapshot_tool_list_and_show(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    batch = _run(ApplyPatchTool().execute(patch=patch)).data["snapshot"]
    listed = _run(SnapshotTool().execute(action="list"))
    assert listed.success
    assert batch in listed.message
    shown = _run(SnapshotTool().execute(action="show", batch_id=batch))
    assert shown.success
    assert "app.py" in shown.message
    empty = _run(SnapshotTool().execute(action="show", batch_id="not-exist"))
    assert not empty.success


def test_solo_scope_uses_conv_dir(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    assert S.scope_id() == "conv-c1"
    assert os.path.normcase(S.root_dir()) == os.path.normcase(
        os.path.join(ws, ".deepcollab", "temp", "conv-c1", "snapshot"))


def test_snapshot_lives_in_skill_scope_dir(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    _use_scope("instabc123")
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    res = _run(ApplyPatchTool().execute(patch=patch))
    assert res.success
    root = S.root_dir(ws)
    assert os.path.normcase(root) == os.path.normcase(
        os.path.join(ws, ".deepcollab", "temp", "instabc123", "snapshot"))
    assert os.path.isdir(os.path.join(root, S.BATCH_SUBDIR, res.data["snapshot"]))
    out = _run(SnapshotTool().execute(action="restore", batch_id=res.data["snapshot"]))
    assert out.success
    assert _read(target) == "value = 1\n"


def test_skill_end_purges_snapshot(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    _use_scope("instabc123")
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    assert _run(ApplyPatchTool().execute(patch=patch)).success
    inst_dir = os.path.join(ws, ".deepcollab", "temp", "instabc123")
    assert os.path.isdir(os.path.join(inst_dir, "snapshot"))
    assert T.purge_run_temp_ws("instabc123", ws) > 0
    assert not os.path.exists(inst_dir)
    assert _read(target) == "value = 2\n"


def test_snapshot_scopes_isolated(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    one = os.path.join(ws, "one.py")
    two = os.path.join(ws, "two.py")
    _write(one, "1\n")
    _write(two, "2\n")
    _use_scope("inst1")
    batch_one = S.begin_batch(tool="t")
    assert S.capture(batch_one, one).get("ok")
    _use_scope("inst2")
    batch_two = S.begin_batch(tool="t")
    assert S.capture(batch_two, two).get("ok")
    assert [b["id"] for b in S.list_batches()] == [batch_two]
    _use_scope("inst1")
    assert [b["id"] for b in S.list_batches()] == [batch_one]
    assert not os.path.exists(
        os.path.join(S.root_dir(ws, "inst2"), S.BATCH_SUBDIR, batch_one))
    assert os.path.isdir(
        os.path.join(S.root_dir(ws, "inst2"), S.BATCH_SUBDIR, batch_two))


def test_cleanup_keeps_snapshot(tmp_path):
    ws = str(tmp_path)
    _reset(ws)
    _use_scope("inst1")
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    batch = S.begin_batch(tool="t")
    assert S.capture(batch, target).get("ok")
    junk = os.path.join(ws, ".deepcollab", "temp", "inst1", "turn", "scratch.json")
    _write(junk, "{}\n")
    T.auto_cleanup(max_age_s=0, conv_id="c1", workspace=ws)
    assert not os.path.exists(junk)
    assert len(_blob_files(ws)) == 1
    assert S.describe_batch(batch)["files"]


def test_skill_transition_terminal_purges_snapshot(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _reset(ws)
    _use_scope("instdone1")
    target = os.path.join(ws, "app.py")
    _write(target, "value = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: app.py\n@@\n"
        "-value = 1\n+value = 2\n*** End Patch"
    )
    assert _run(ApplyPatchTool().execute(patch=patch)).success
    inst_dir = os.path.join(ws, ".deepcollab", "temp", "instdone1")
    assert os.path.isdir(os.path.join(inst_dir, "snapshot"))

    from backend.tools import skill_tools

    class _Runtime:
        def transition(self, **kwargs):
            return {"ok": True, "status": "done", "reason": "已结束"}

    monkeypatch.setattr(skill_tools, "_runtime", lambda: _Runtime())
    res = _run(skill_tools.SkillTransitionTool().execute(instance_id="instdone1", to="done"))
    assert res.success
    assert not os.path.exists(inst_dir)
    assert _read(target) == "value = 2\n"
