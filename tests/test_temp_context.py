import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import context as ctx  # noqa: E402
from backend.core import temp_manifest  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_ctx_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    temp_manifest._seen.clear()
    ctx.set_request_context(ws=tmp, parent_conv_id="conv-ctx", workspace=tmp)
    ctx.reset_turn_state()
    yield tmp
    temp_manifest._seen.clear()


def test_record_temp_file_persists(env):
    p = os.path.join(env, "t.txt")
    ctx.record_temp_file(p, tool="apply_patch")
    assert os.path.abspath(p) in ctx.get_temp_files()
    entries = temp_manifest.read_entries("conv-ctx")
    assert len(entries) == 1
    assert entries[0]["kind"] == temp_manifest.KIND_TEMP
    assert entries[0]["tool"] == "apply_patch"
    assert entries[0]["workspace"] == os.path.abspath(env)


def test_record_deliverable_persists(env):
    p = os.path.join(env, "d.txt")
    ctx.record_deliverable(p)
    assert os.path.abspath(p) in ctx.get_deliverables()
    entries = temp_manifest.read_entries("conv-ctx")
    assert len(entries) == 1
    assert entries[0]["kind"] == temp_manifest.KIND_DELIVERABLE
    assert entries[0]["tool"] == "declare_deliverables"


def test_manifest_survives_turn_reset(env):
    p = os.path.join(env, "t.txt")
    ctx.record_temp_file(p, tool="apply_patch")
    ctx.reset_turn_state()
    assert ctx.get_temp_files() == set()
    assert temp_manifest.read_paths("conv-ctx", kind=temp_manifest.KIND_TEMP) == {os.path.abspath(p)}
