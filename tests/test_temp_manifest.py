import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import temp_manifest  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_tm_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    temp_manifest._seen.clear()
    yield tmp
    temp_manifest._seen.clear()


def _lines(conv_id):
    f = temp_manifest.manifest_file(conv_id)
    if not os.path.isfile(f):
        return []
    with open(f, encoding="utf-8") as fh:
        return [line for line in fh.read().splitlines() if line.strip()]


def test_record_writes_json_line(env):
    p = os.path.join(env, "a.txt")
    assert temp_manifest.record(p, conv_id="c1", tool="command") is True
    lines = _lines("c1")
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["path"] == os.path.abspath(p)
    assert entry["kind"] == temp_manifest.KIND_TEMP
    assert entry["tool"] == "command"
    assert entry["conv_id"] == "c1"
    assert entry["ts"] > 0
    assert entry["boot_id"] == temp_manifest.boot_id()


def test_record_dedup_same_path(env):
    p = os.path.join(env, "b.txt")
    assert temp_manifest.record(p, conv_id="c1") is True
    assert temp_manifest.record(p, conv_id="c1") is False
    assert len(_lines("c1")) == 1
    assert temp_manifest.read_paths("c1") == {os.path.abspath(p)}


def test_read_paths_by_kind(env):
    t = os.path.join(env, "t.txt")
    d = os.path.join(env, "d.txt")
    temp_manifest.record(t, conv_id="c1", kind=temp_manifest.KIND_TEMP)
    temp_manifest.record(d, conv_id="c1", kind=temp_manifest.KIND_DELIVERABLE)
    assert temp_manifest.read_paths("c1", kind=temp_manifest.KIND_TEMP) == {os.path.abspath(t)}
    assert temp_manifest.read_paths("c1", kind=temp_manifest.KIND_DELIVERABLE) == {os.path.abspath(d)}
    assert temp_manifest.read_paths("c1") == {os.path.abspath(t), os.path.abspath(d)}


def test_scan_orphans_filters_boot_and_missing(env):
    alive = os.path.join(env, "old_alive.txt")
    gone = os.path.join(env, "old_gone.txt")
    with open(alive, "w", encoding="utf-8") as f:
        f.write("x")
    temp_manifest.record(alive, conv_id="c1")
    temp_manifest.record(gone, conv_id="c1")
    assert temp_manifest.scan_orphans(conv_id="c1") == []
    orphans = temp_manifest.scan_orphans(skip_boot="other-boot", conv_id="c1")
    paths = {o["path"] for o in orphans}
    assert os.path.abspath(alive) in paths
    assert os.path.abspath(gone) not in paths
    assert orphans[0]["exists"] is True
    wide = temp_manifest.scan_orphans(skip_boot="other-boot", conv_id="c1", existing_only=False)
    assert len(wide) == 2


def test_record_unwritable_dir_returns_false(env):
    with open(os.path.join(env, "temp_manifest"), "w", encoding="utf-8") as f:
        f.write("block")
    assert temp_manifest.record(os.path.join(env, "x.txt"), conv_id="c1") is False
    assert temp_manifest.read_entries("c1") == []
    assert temp_manifest.mark_resolved([os.path.join(env, "x.txt")], conv_id="c1") == 0
    assert temp_manifest.scan_orphans(conv_id="c1") == []


def test_mark_resolved_removes_entry(env):
    p1 = os.path.join(env, "r1.txt")
    p2 = os.path.join(env, "r2.txt")
    temp_manifest.record(p1, conv_id="c1")
    temp_manifest.record(p2, conv_id="c1")
    assert temp_manifest.mark_resolved([p1], conv_id="c1") == 1
    assert temp_manifest.read_paths("c1") == {os.path.abspath(p2)}
    assert temp_manifest.record(p1, conv_id="c1") is True
    assert len(temp_manifest.read_paths("c1")) == 2


def test_drop_removes_manifest(env):
    p = os.path.join(env, "x.txt")
    temp_manifest.record(p, conv_id="c1")
    assert temp_manifest.drop("c1") is True
    assert temp_manifest.read_entries("c1") == []
