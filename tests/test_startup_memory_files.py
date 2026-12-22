# -*- coding: utf-8 -*-
"""启动时全局记忆文件兜底测试（backend.main._ensure_memory_files）。

覆盖：配置路径缺失 → 创建 0 字节空文件；已有内容 → 不改写。
"""

import json
import os
import tempfile

from backend.memory.files import load_memory_file, save_memory_file


def _write_config(tmp: str, cfg: dict) -> None:
    with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)


def test_startup_creates_empty_global_memory(monkeypatch):
    """配置的全局记忆路径不存在 → 启动钩子创建 0 字节空文件。"""
    tmp = tempfile.mkdtemp(prefix="dc_startmem1_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    gpath = os.path.join(tmp, "gmem", "global.md")
    os.makedirs(os.path.dirname(gpath))
    _write_config(tmp, {"global_memory_path": gpath})

    import backend.main as main_mod

    main_mod._ensure_memory_files()

    assert os.path.isfile(gpath)
    assert os.path.getsize(gpath) == 0
    assert load_memory_file(gpath) == ""


def test_startup_keeps_existing_global_memory(monkeypatch):
    """全局记忆已有内容 → 启动钩子不改写。"""
    tmp = tempfile.mkdtemp(prefix="dc_startmem2_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    gpath = os.path.join(tmp, "global.md")
    save_memory_file(gpath, "# 已有全局记忆")
    _write_config(tmp, {"global_memory_path": gpath})

    import backend.main as main_mod

    main_mod._ensure_memory_files()

    assert load_memory_file(gpath) == "# 已有全局记忆"
