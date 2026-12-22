"""新增用例：project_index 自动生成与脏检测（v8.0 启动时源码索引重建）。"""
import json
import os
import tempfile

import pytest

from backend.orchestration import project_index


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    return tmp_path


def test_first_ensure_builds(iso):
    ok = project_index.ensure_index()
    assert ok is True
    assert os.path.isfile(project_index.get_index_path())
    with open(project_index.get_index_path(), "r", encoding="utf-8") as f:
        md = f.read()
    assert "系统源码索引" in md
    assert "backend/" in md
    assert "## 目录结构" in md
    with open(project_index.get_state_path(), "r", encoding="utf-8") as f:
        state = json.load(f)
    assert state.get("kind") in ("git", "mtime")


def test_unchanged_skips_rebuild(iso):
    assert project_index.ensure_index() is True
    assert project_index.ensure_index() is False


def test_force_rebuilds(iso):
    project_index.ensure_index()
    assert project_index.ensure_index(force=True) is True


def test_fsm_hint_path_points_to_generated(iso):
    from backend.orchestration.fsm import _source_index_path

    assert _source_index_path() == project_index.get_index_path()
