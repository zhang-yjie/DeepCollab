import asyncio
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core import temp_manifest  # noqa: E402


def _boom(**kwargs):
    raise RuntimeError("boom")


def test_startup_report_swallows_cleanup_error(monkeypatch):
    monkeypatch.setattr(temp_manifest, "auto_cleanup", _boom)
    msg = temp_manifest.cleanup_startup_report()
    assert isinstance(msg, str)
    assert "跳过" in msg


def test_startup_report_reports_nothing_to_do(monkeypatch):
    monkeypatch.setattr(
        temp_manifest, "auto_cleanup",
        lambda **kwargs: {"dry_run": False, "scanned": 0, "deleted": [],
                          "failed": [], "kept": {}},
    )
    msg = temp_manifest.cleanup_startup_report()
    assert "无需处理" in msg


def test_startup_hook_never_raises(monkeypatch):
    from backend.main import _report_orphan_temp_files

    monkeypatch.setattr(temp_manifest, "auto_cleanup", _boom)
    monkeypatch.setattr(temp_manifest, "orphan_report", _boom)
    result = asyncio.run(_report_orphan_temp_files())
    assert isinstance(result, dict)


def test_auto_cleanup_tolerates_broken_manifest(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(data))
    manifest_dir = data / temp_manifest.MANIFEST_DIR_NAME
    manifest_dir.mkdir()
    (manifest_dir / "conv-bad.jsonl").write_text("{not-json}\n", encoding="utf-8")
    res = temp_manifest.auto_cleanup()
    assert res["deleted"] == []
    assert res["failed"] == []
