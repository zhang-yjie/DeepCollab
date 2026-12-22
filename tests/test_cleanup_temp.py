import asyncio
import json
import os
import sys
import tempfile
import time

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import context as ctx  # noqa: E402
from backend.core import temp_manifest  # noqa: E402
from backend.tools.cleanup_tools import CleanupTempTool  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    data = tempfile.mkdtemp(prefix="dc_clean_data_")
    ws = tempfile.mkdtemp(prefix="dc_clean_ws_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", data)
    temp_manifest._seen.clear()
    temp_manifest._git_tracked_cache.clear()
    ctx.set_request_context(ws=ws, parent_conv_id="conv-clean", workspace=ws, config={})
    ctx.reset_turn_state()
    yield ws
    temp_manifest._seen.clear()
    temp_manifest._git_tracked_cache.clear()


def _run(dry_run=False):
    return asyncio.run(CleanupTempTool().execute(dry_run=dry_run))


def _mk(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _age_manifest(seconds, conv_id="conv-clean"):
    path = temp_manifest.manifest_file(conv_id)
    with open(path, encoding="utf-8") as f:
        lines = [line for line in f.read().splitlines() if line.strip()]
    out = []
    for line in lines:
        entry = json.loads(line)
        entry["ts"] = time.time() - seconds
        out.append(json.dumps(entry, ensure_ascii=False))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


def test_aged_registered_temp_deleted(env):
    p = _mk(os.path.join(env, "a.log"))
    ctx.record_temp_file(p, tool="apply_patch")
    _age_manifest(2 * 24 * 3600)
    r = _run()
    assert r.success, r.message
    assert not os.path.isfile(p)
    assert (r.data or {}).get("count") == 1
    assert temp_manifest.read_paths("conv-clean") == set()


def test_fresh_registered_temp_kept(env):
    p = _mk(os.path.join(env, "fresh.log"))
    ctx.record_temp_file(p, tool="apply_patch")
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_deliverable_never_deleted(env):
    p = _mk(os.path.join(env, "report.log"))
    ctx.record_temp_file(p, tool="apply_patch")
    ctx.record_deliverable(p)
    _age_manifest(2 * 24 * 3600)
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_document_extension_kept(env):
    p = _mk(os.path.join(env, "notes.md"))
    ctx.record_temp_file(p, tool="apply_patch")
    _age_manifest(2 * 24 * 3600)
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_unregistered_file_kept(env):
    p = _mk(os.path.join(env, "manual.log"))
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_convention_dir_aged_deleted(env):
    p = _mk(os.path.join(env, ".deepcollab", "temp", "mid.log"))
    old = time.time() - 2 * 24 * 3600
    os.utime(p, (old, old))
    r = _run()
    assert r.success, r.message
    assert not os.path.isfile(p)
    assert (r.data or {}).get("count") == 1


def test_convention_dir_fresh_kept(env):
    p = _mk(os.path.join(env, ".deepcollab", "temp", "mid.log"))
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_convention_dir_document_kept(env):
    p = _mk(os.path.join(env, ".deepcollab", "temp", "deliverable.md"))
    old = time.time() - 2 * 24 * 3600
    os.utime(p, (old, old))
    r = _run()
    assert os.path.isfile(p)


def test_dry_run_lists_without_delete(env):
    p = _mk(os.path.join(env, "a.log"))
    ctx.record_temp_file(p, tool="apply_patch")
    _age_manifest(2 * 24 * 3600)
    r = _run(dry_run=True)
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 1
    assert (r.data or {}).get("dry_run") is True


def test_cleanup_scoped_to_current_conversation(env):
    p = _mk(os.path.join(env, "other.log"))
    temp_manifest.record(p, conv_id="conv-other", kind=temp_manifest.KIND_TEMP,
                         workspace=env)
    _age_manifest(2 * 24 * 3600, conv_id="conv-other")
    r = _run()
    assert os.path.isfile(p)
    assert (r.data or {}).get("count") == 0


def test_vanished_entry_pruned_from_manifest(env):
    p = os.path.join(env, "gone.log")
    temp_manifest.record(p, conv_id="conv-clean", kind=temp_manifest.KIND_TEMP,
                         workspace=env)
    assert temp_manifest.read_paths("conv-clean") == {p}
    _run()
    assert temp_manifest.read_paths("conv-clean") == set()


def test_convention_dir_empty_subdir_pruned(env):
    nested = os.path.join(env, ".deepcollab", "temp", "sub", "deep")
    os.makedirs(nested, exist_ok=True)
    _run()
    assert not os.path.isdir(os.path.join(env, ".deepcollab", "temp", "sub"))


def test_convention_dir_nonempty_subdir_kept(env):
    nested = os.path.join(env, ".deepcollab", "temp", "keep")
    os.makedirs(nested, exist_ok=True)
    _mk(os.path.join(nested, "fresh.log"))
    _run()
    assert os.path.isdir(nested)
