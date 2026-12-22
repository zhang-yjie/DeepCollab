# -*- coding: utf-8 -*-
"""ensure_memory_file 空文件兜底测试（记忆文件自动创建）。

覆盖：创建 0 字节并建父目录 / 已有内容不改写 / 旧路径 .superguy 存在时不创建 /
空路径与父路径非法场景返回 False 不抛异常。
"""

import os
import tempfile

from backend.memory.files import ensure_memory_file, load_memory_file, save_memory_file


def test_creates_empty_file_with_parent_dirs():
    """路径不存在 → 创建 0 字节文件（父目录一并创建），读取内容为空串。"""
    tmp = tempfile.mkdtemp(prefix="dc_ensure1_")
    path = os.path.join(tmp, ".deepcollab", "memory", "project.md")

    assert ensure_memory_file(path) is True
    assert os.path.isfile(path)
    assert os.path.getsize(path) == 0, "兜底文件必须是 0 字节（模板占位文本会每轮进上下文）"
    assert load_memory_file(path) == ""


def test_existing_content_untouched():
    """文件已有内容 → 不改写，返回 True。"""
    tmp = tempfile.mkdtemp(prefix="dc_ensure2_")
    path = os.path.join(tmp, "project.md")
    save_memory_file(path, "# 已有内容")

    assert ensure_memory_file(path) is True
    assert load_memory_file(path) == "# 已有内容"


def test_legacy_path_blocks_creation():
    """旧路径 .superguy 有文件 → 不创建新路径空文件（保护 load_memory_file 旧路径回退）。"""
    tmp = tempfile.mkdtemp(prefix="dc_ensure3_")
    legacy = os.path.join(tmp, ".superguy", "memory", "project.md")
    save_memory_file(legacy, "# 旧路径内容")
    path = os.path.join(tmp, ".deepcollab", "memory", "project.md")

    assert ensure_memory_file(path) is False
    assert not os.path.exists(path), "旧路径有文件时不应创建新路径空文件"
    assert load_memory_file(path) == "# 旧路径内容", "旧路径回退读仍应生效"


def test_empty_path_and_invalid_target():
    """空路径返回 False；父路径是文件（无法建目录）返回 False 且不抛异常。"""
    assert ensure_memory_file("") is False

    tmp = tempfile.mkdtemp(prefix="dc_ensure4_")
    afile = os.path.join(tmp, "afile")
    save_memory_file(afile, "x")
    assert ensure_memory_file(os.path.join(afile, "sub", "memory.md")) is False
