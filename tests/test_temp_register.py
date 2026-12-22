# -*- coding: utf-8 -*-
"""临时产物登记入口：批量写入、去重与下载落盘登记（登记逻辑修复配套用例）。

覆盖：
1. temp_manifest.record_many：批量登记一次落盘、重复批次不重复写；
2. context.record_temp_files：同步更新 turn 集合与清单，字段与单条登记一致；
3. download_file 落盘登记：契约 path 与请求 dest 双来源，文件不存在不登记。
"""

import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import context as ctx  # noqa: E402
from backend.core import temp_manifest  # noqa: E402
from backend.tools.semantic_tasks import _record_download_output  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    data = tempfile.mkdtemp(prefix="dc_reg_data_")
    ws = tempfile.mkdtemp(prefix="dc_reg_ws_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", data)
    temp_manifest._seen.clear()
    ctx.set_request_context(ws=ws, parent_conv_id="conv-reg", workspace=ws, config={})
    ctx.reset_turn_state()
    yield ws
    temp_manifest._seen.clear()


def _mk(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _registered():
    return {os.path.normcase(p) for p in temp_manifest.read_paths("conv-reg")}


def test_record_many_writes_batch_once(env):
    paths = [_mk(os.path.join(env, f"b{i}.log")) for i in range(5)]
    written = temp_manifest.record_many(paths, conv_id="conv-reg", tool="command",
                                        workspace=env)
    assert written == 5
    entries = temp_manifest.read_entries("conv-reg")
    assert len(entries) == 5
    assert {e["tool"] for e in entries} == {"command"}
    assert {e["kind"] for e in entries} == {temp_manifest.KIND_TEMP}
    assert {e["workspace"] for e in entries} == {os.path.abspath(env)}


def test_record_many_dedupes_repeat_batch(env):
    paths = [_mk(os.path.join(env, f"b{i}.log")) for i in range(3)]
    assert temp_manifest.record_many(paths, conv_id="conv-reg") == 3
    assert temp_manifest.record_many(paths, conv_id="conv-reg") == 0
    assert len(temp_manifest.read_entries("conv-reg")) == 3


def test_record_temp_files_updates_turn_and_manifest(env):
    paths = [_mk(os.path.join(env, f"t{i}.txt")) for i in range(3)]
    assert ctx.record_temp_files(paths, tool="command") == 3
    assert {os.path.abspath(p) for p in paths} <= ctx.get_temp_files()
    entries = temp_manifest.read_entries("conv-reg")
    assert len(entries) == 3
    assert {e["tool"] for e in entries} == {"command"}
    assert {e["kind"] for e in entries} == {temp_manifest.KIND_TEMP}


def test_record_temp_files_skips_repeat(env):
    p = _mk(os.path.join(env, "once.txt"))
    assert ctx.record_temp_files([p], tool="command") == 1
    assert ctx.record_temp_files([p], tool="command") == 0
    assert len(temp_manifest.read_entries("conv-reg")) == 1


def test_download_output_registered_from_contract(env):
    p = _mk(os.path.join(env, "file.zip"))
    _record_download_output("", {"path": "file.zip", "success": True})
    assert os.path.normcase(os.path.abspath(p)) in _registered()


def test_download_output_registered_from_dest(env):
    p = _mk(os.path.join(env, "dest.bin"))
    _record_download_output(os.path.join(env, "dest.bin"), None)
    assert os.path.normcase(os.path.abspath(p)) in _registered()


def test_download_output_missing_file_not_registered(env):
    _record_download_output("", {"path": "not-there.zip"})
    _record_download_output("", None)
    _record_download_output("工作区目录", {"success": True})
    assert _registered() == set()
