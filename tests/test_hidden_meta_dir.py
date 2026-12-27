"""工作区 .deepcollab 隐藏属性（backend/core/hidden_dirs.py）的用例。"""

import os
import stat

import pytest

from backend.core import hidden_dirs as H


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows 文件隐藏属性")


def _hidden(path) -> bool:
    return bool(os.stat(str(path)).st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)


def test_hide_meta_dir_from_nested_path(tmp_path):
    meta = tmp_path / ".deepcollab"
    nested = meta / "temp" / "conv-c1" / "turn"
    nested.mkdir(parents=True)
    assert not _hidden(meta)
    assert H.hide_meta_dir(str(nested))
    assert _hidden(meta)
    assert not _hidden(nested)


def test_hide_meta_dir_ignores_non_meta_path(tmp_path):
    plain = tmp_path / "plain" / "sub"
    plain.mkdir(parents=True)
    assert H.hide_meta_dir(str(plain)) is False
    assert not _hidden(plain)


def test_turn_temp_dir_hides_meta_dir(tmp_path):
    from backend.core import temp_manifest as T

    path = T.turn_temp_dir(str(tmp_path), "conv-c9", "turn")
    assert path and os.path.isdir(path)
    assert _hidden(tmp_path / ".deepcollab")


def test_run_temp_dir_hides_meta_dir(tmp_path):
    from backend.core import temp_manifest as T

    path = T.run_temp_dir(str(tmp_path), "run1", "s1")
    assert path and os.path.isdir(path)
    assert _hidden(tmp_path / ".deepcollab")


def test_save_memory_file_hides_meta_dir(tmp_path):
    from backend.memory.files import save_memory_file

    target = tmp_path / ".deepcollab" / "memory" / "project.md"
    assert save_memory_file(str(target), "内容")
    assert target.is_file()
    assert _hidden(tmp_path / ".deepcollab")


def test_ensure_memory_file_hides_meta_dir(tmp_path):
    from backend.memory.files import ensure_memory_file

    target = tmp_path / ".deepcollab" / "memory" / "project.md"
    assert ensure_memory_file(str(target))
    assert _hidden(tmp_path / ".deepcollab")


def test_begin_batch_hides_meta_dir(tmp_path):
    from backend.core import file_snapshot as S

    ws = str(tmp_path)
    batch = S.begin_batch("test", conv_id="c1", workspace=ws, cfg={}, scope="conv-c1")
    assert batch
    assert _hidden(os.path.join(ws, ".deepcollab"))
