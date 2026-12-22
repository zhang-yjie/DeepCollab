import asyncio
import json
import logging
import os
import sys
import tempfile
import time

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import temp_manifest  # noqa: E402


@pytest.fixture()
def env(monkeypatch):
    data = tempfile.mkdtemp(prefix="dc_orphan_data_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", data)
    temp_manifest._seen.clear()
    yield data
    temp_manifest._seen.clear()


def _write_manifest(conv_id, path, boot="other-boot", ts=None):
    entry = {
        "path": path,
        "kind": temp_manifest.KIND_TEMP,
        "tool": "command",
        "conv_id": conv_id,
        "workspace": "",
        "turn": None,
        "ts": time.time() if ts is None else ts,
        "boot_id": boot,
    }
    with open(temp_manifest.manifest_file(conv_id), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _mk(path):
    with open(path, "w", encoding="utf-8") as f:
        f.write("x")
    return path


def test_startup_reports_orphans(env, caplog):
    from backend.main import _report_orphan_temp_files

    p = _mk(os.path.join(env, "left.log"))
    _write_manifest("conv-orphan", p)
    with caplog.at_level(logging.INFO):
        report = asyncio.run(_report_orphan_temp_files())
    assert "conv-orphan" in report
    assert p in report["conv-orphan"]
    assert any("自动整理" in rec.message for rec in caplog.records)
    assert any("保留" in rec.message for rec in caplog.records)


def test_startup_deletes_aged_orphans(env):
    from backend.main import _report_orphan_temp_files

    p = _mk(os.path.join(env, "old.log"))
    _write_manifest("conv-orphan3", p, ts=time.time() - 3 * 24 * 3600)
    asyncio.run(_report_orphan_temp_files())
    assert not os.path.isfile(p)


def test_startup_scan_does_not_delete(env):
    from backend.main import _report_orphan_temp_files

    p = _mk(os.path.join(env, "keep.log"))
    _write_manifest("conv-orphan2", p)
    report = asyncio.run(_report_orphan_temp_files())
    assert os.path.isfile(p)
    assert p in report["conv-orphan2"]


def test_startup_report_empty(env, caplog):
    from backend.main import _report_orphan_temp_files

    with caplog.at_level("INFO"):
        report = asyncio.run(_report_orphan_temp_files())
    assert report == {}
    assert any("无跨进程遗留" in rec.message for rec in caplog.records)


def test_startup_report_missing_dir(env):
    from backend.main import _report_orphan_temp_files

    d = temp_manifest.manifest_dir()
    os.rmdir(d)
    report = asyncio.run(_report_orphan_temp_files())
    assert report == {}
