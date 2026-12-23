# -*- coding: utf-8 -*-
"""删除会话 / 清空上下文时一并删除 uploads/{conv_id} 目录。"""
import shutil
import tempfile

import pytest

from conftest import make_env


@pytest.fixture
def uploads_env(monkeypatch, tmp_path):
    import backend.memory.store as store_mod

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(store_mod, "get_uploads_dir", lambda: str(uploads))
    tmp = tempfile.mkdtemp(prefix="dc_uploads_")
    mm, _st, _ws = make_env(tmp)
    yield mm, uploads
    try:
        mm.conn.close()
    except Exception:
        pass
    shutil.rmtree(tmp, ignore_errors=True)


def _touch_conv_uploads(uploads, conv_id):
    d = uploads / conv_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "a.png").write_bytes(b"x")
    return d


def test_delete_conversation_removes_uploads_dir(uploads_env):
    mm, uploads = uploads_env
    conv_id = mm.create_conversation(model="deepseek-v4-flash")["id"]
    other = mm.create_conversation(model="deepseek-v4-flash")["id"]
    d = _touch_conv_uploads(uploads, conv_id)
    other_d = _touch_conv_uploads(uploads, other)

    mm.delete_conversation(conv_id)

    assert not d.exists()
    assert other_d.exists()


def test_clear_context_removes_uploads_dir(uploads_env):
    mm, uploads = uploads_env
    conv_id = mm.create_conversation(model="deepseek-v4-flash")["id"]
    mm.add_message(conv_id, "user", "看图")
    d = _touch_conv_uploads(uploads, conv_id)

    mm.clear_conversation_context(conv_id)

    assert not d.exists()
    assert mm.get_conversation(conv_id) is not None


def test_delete_parent_cascades_child_uploads(uploads_env):
    mm, uploads = uploads_env
    parent = mm.create_conversation(model="deepseek-v4-flash")["id"]
    child = mm.create_conversation(parent_id=parent, model="deepseek-v4-flash")["id"]
    pd = _touch_conv_uploads(uploads, parent)
    cd = _touch_conv_uploads(uploads, child)

    mm.delete_conversation(parent)

    assert not pd.exists()
    assert not cd.exists()


def test_missing_uploads_dir_is_tolerated(uploads_env):
    mm, _uploads = uploads_env
    conv_id = mm.create_conversation(model="deepseek-v4-flash")["id"]

    mm.clear_conversation_context(conv_id)
    mm.delete_conversation(conv_id)

    assert mm.get_conversation(conv_id) is None


def test_traversal_conv_id_does_not_escape(monkeypatch, tmp_path):
    import backend.memory.store as store_mod

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(store_mod, "get_uploads_dir", lambda: str(uploads))

    assert store_mod._remove_conv_uploads("..") is False
    assert store_mod._remove_conv_uploads("../outside") is False
    assert store_mod._remove_conv_uploads("a/../../outside") is False

    assert (outside / "keep.txt").exists()
    assert uploads.exists()
