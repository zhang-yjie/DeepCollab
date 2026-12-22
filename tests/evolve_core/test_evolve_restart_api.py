"""金标集：一键重启（系统优化会话）——发布/恢复 API（POST /api/evolve/restart|restore）。

覆盖：
1. restart 干净工作区：跳过提交 → 打包 → 打发布版本（evolve-good-N）
2. restart 有未提交改动：git add/commit → 打包 → 打版本，返回变更文件
3. restart 打包失败 → ok=False 带原因
4. restore 缺 tag / 版本不存在 → ok=False
5. restore 正常：stash 保护未提交改动 → checkout 目标 tag → 打包

安全：git 与 npm 全部 monkeypatch（subprocess.run / _build_project），
真实仓库零改动；SUPERGUY_DATA_DIR 隔离版本索引文件。
"""

from conftest import api_headers

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _fake_git(cmd, cwd=None):
    """git 命令脚本：按子命令返回可预测结果。"""
    def ok(out=""):
        return subprocess.CompletedProcess(cmd, 0, out, "")

    head = cmd[0]
    if head == "status":
        return ok(" M src/x.ts\n?? backend/new.py\n")
    if head == "add":
        return ok()
    if head == "-c":  
        return ok()
    if head == "show":
        return ok("src/x.ts\nbackend/new.py\n")
    if head == "tag":
        if "-l" in cmd:
            return ok("evolve-good-2\nevolve-good-1\n")
        return ok()
    if head == "rev-parse":
        return ok("abc123")
    if head == "stash":
        return ok()
    if head == "checkout":
        return ok()
    return ok()


def _client(monkeypatch, tmp, build_ok=True, dirty=True):
    import backend.evolution.version_backup as vb
    import backend.main as main_mod
    from fastapi.testclient import TestClient

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    monkeypatch.setattr(vb, "_run_git", _fake_git)
    if dirty:
        monkeypatch.setattr(vb, "_run_git", _fake_git)
    else:
        def _clean_git(cmd, cwd=None):
            if cmd[0] == "status":
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return _fake_git(cmd, cwd)
        monkeypatch.setattr(vb, "_run_git", _clean_git)

    def _build():
        return build_ok, "build ok"
    monkeypatch.setattr(main_mod, "_build_project", _build)

    return TestClient(__import__("backend.main", fromlist=["app"]).app, headers=api_headers())


def test_restart_dirty_commits_and_tags(monkeypatch):
    """有改动：提交 + 打包 + 打版本，返回变更文件。"""
    tmp = tempfile.mkdtemp(prefix="dc_evr_")
    client = _client(monkeypatch, tmp)
    r = client.post("/api/evolve/restart", json={"label": "测试发布"})
    data = r.json()
    assert data.get("ok") is True
    assert data.get("committed") is True
    assert data.get("tag") == "evolve-good-3"  
    assert "src/x.ts" in data.get("files", [])


def test_restart_clean_skips_commit(monkeypatch):
    """干净工作区：不提交仍打包打版本。"""
    tmp = tempfile.mkdtemp(prefix="dc_evr_")
    client = _client(monkeypatch, tmp, dirty=False)
    r = client.post("/api/evolve/restart")
    data = r.json()
    assert data.get("ok") is True
    assert data.get("committed") is False
    assert data.get("tag").startswith("evolve-good-")


def test_restart_build_failure(monkeypatch):
    """打包失败 → ok=False 且不打版本。"""
    tmp = tempfile.mkdtemp(prefix="dc_evr_")
    client = _client(monkeypatch, tmp, build_ok=False)
    r = client.post("/api/evolve/restart")
    data = r.json()
    assert data.get("ok") is False
    assert "打包失败" in data.get("message", "")


def test_restore_validation(monkeypatch):
    """缺 tag / 版本不存在 → ok=False。"""
    tmp = tempfile.mkdtemp(prefix="dc_evr_")
    client = _client(monkeypatch, tmp)
    r = client.post("/api/evolve/restore", json={})
    assert r.json().get("ok") is False
    r = client.post("/api/evolve/restore", json={"tag": "evolve-good-99"})
    data = r.json()
    assert data.get("ok") is False
    assert "不存在" in data.get("message", "")


def test_restore_success(monkeypatch):
    """恢复：stash 保护 → checkout 目标 tag → 打包。"""
    tmp = tempfile.mkdtemp(prefix="dc_evr_")
    calls = []
    real = _fake_git

    def recording_git(cmd, cwd=None):
        calls.append(cmd[0])
        return real(cmd, cwd)
    monkeypatch.setattr("backend.evolution.version_backup._run_git", recording_git)

    client = _client(monkeypatch, tmp)
    
    import backend.evolution.version_backup as vb
    monkeypatch.setattr(vb, "_run_git", recording_git)

    r = client.post("/api/evolve/restore", json={"tag": "evolve-good-1"})
    data = r.json()
    assert data.get("ok") is True
    assert data.get("tag") == "evolve-good-1"
    assert "stash" in calls and "checkout" in calls
