# -*- coding: utf-8 -*-
"""创建项目时的项目记忆空文件初始化测试（create_project 三个出口）。

覆盖：新建建 0 字节 / already_exists 补齐 / 软删复活不覆盖 / workspace 不存在跳过 /
config.project_memory_path 显式路径优先。
"""

import json
import os
import tempfile

from backend.memory.files import load_memory_file, save_memory_file
from backend.memory.store import MemoryManager


def _default_memory_path(workspace: str) -> str:
    return os.path.join(workspace, ".deepcollab", "memory", "project.md")


def _env(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_pmi_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    return MemoryManager(data_dir=tmp), tmp


def test_new_project_creates_empty_memory_file(monkeypatch):
    """新建项目 → <workspace>/.deepcollab/memory/project.md 存在且 0 字节。"""
    mm, tmp = _env(monkeypatch)
    ws = os.path.join(tmp, "ws")
    os.makedirs(ws)

    mm.create_project("P", ws)

    path = _default_memory_path(ws)
    assert os.path.isfile(path), "创建项目应创建记忆文件"
    assert os.path.getsize(path) == 0, "必须是 0 字节空文件（模板文本会每轮进上下文）"
    assert load_memory_file(path) == ""


def test_existing_project_ensures_file(monkeypatch):
    """同 workspace 再次创建（already_exists 出口）→ 缺失的记忆文件被补齐。"""
    mm, tmp = _env(monkeypatch)
    ws = os.path.join(tmp, "ws2")
    os.makedirs(ws)
    mm.create_project("P", ws)
    path = _default_memory_path(ws)
    os.remove(path)

    again = mm.create_project("P2", ws)

    assert again.get("already_exists") is True
    assert os.path.isfile(path) and os.path.getsize(path) == 0


def test_revived_project_keeps_existing_content(monkeypatch):
    """软删除后同 workspace 复活 → 已有记忆内容不被空文件覆盖。"""
    mm, tmp = _env(monkeypatch)
    ws = os.path.join(tmp, "ws3")
    os.makedirs(ws)
    proj_id = mm.create_project("P", ws)["id"]
    path = _default_memory_path(ws)
    save_memory_file(path, "# 保留内容")

    mm.delete_project(proj_id)
    revived = mm.create_project("P-again", ws)

    assert revived.get("revived") is True
    assert load_memory_file(path) == "# 保留内容"


def test_missing_workspace_skipped(monkeypatch):
    """workspace 目录不存在 → 跳过记忆文件初始化，且不创建该目录树。"""
    mm, tmp = _env(monkeypatch)
    ws = os.path.join(tmp, "no_such_ws")

    mm.create_project("P", ws)

    assert not os.path.exists(ws), "workspace 不存在时不应创建目录树"


def test_explicit_config_path_takes_priority(monkeypatch):
    """config.project_memory_path 显式配置 → 按该路径创建（而非 workspace 默认路径）。"""
    tmp = tempfile.mkdtemp(prefix="dc_pmi_cfg_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    explicit = os.path.join(tmp, "shared", "mem.md")
    os.makedirs(os.path.dirname(explicit))
    with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"project_memory_path": explicit}, f, ensure_ascii=False)
    mm = MemoryManager(data_dir=tmp)
    ws = os.path.join(tmp, "ws5")
    os.makedirs(ws)

    mm.create_project("P", ws)

    assert os.path.isfile(explicit) and os.path.getsize(explicit) == 0
    assert not os.path.exists(_default_memory_path(ws)), "显式路径优先，不应再建默认路径文件"
