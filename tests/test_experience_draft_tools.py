"""experience_draft 工具：草稿暂存/列表/读取/转正/删除，slug 白名单与头部校验。"""

import asyncio
import os

import pytest

from backend.memory import experience
from backend.tools import MAIN_TOOLSET, tool_registry


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path / "data"))
    yield tmp_path


def _tool():
    return tool_registry.get("experience_draft")


def _run(**kwargs):
    return asyncio.run(_tool().execute(**kwargs))


def _draft_file(slug):
    return os.path.join(experience.get_experience_dir(), experience.PENDING_DIRNAME, f"{slug}.md")


def _entry_file(slug):
    return os.path.join(experience.get_experience_dir(), f"{slug}.md")


def _all_files():
    out = []
    for cur, _dirs, names in os.walk(experience.get_experience_dir()):
        out.extend(os.path.join(cur, n) for n in names)
    return out


def test_registered_with_write_permission():
    t = _tool()
    assert t is not None
    assert "experience_draft" in MAIN_TOOLSET
    assert "write" in t.permissions
    from backend.tools.base import strip_tool_prefix

    assert strip_tool_prefix(t.get_openai_schema()["function"]["name"]) == "experience_draft"


def test_save_lands_in_pending_without_index():
    r = _run(action="save", slug="webm-decode", summary="VP9 透明 WebM 解码",
             when="需要解码透明视频", content="## 做法\n用 ffmpeg\n\n- 验证: ffmpeg -version")
    assert r.success is True, r.message
    path = _draft_file("webm-decode")
    assert os.path.isfile(path)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    assert "summary: VP9 透明 WebM 解码" in text
    assert "when: 需要解码透明视频" in text
    assert experience.scan_entries() == []
    assert experience.build_index() == ""
    assert not os.path.isfile(experience.get_index_path())


def test_save_requires_summary_and_content():
    assert _run(action="save", slug="a", content="x").success is False
    assert _run(action="save", slug="a", summary="s").success is False
    assert _all_files() == []


def test_list_and_load_roundtrip():
    _run(action="save", slug="alpha", summary="A 摘要", when="A 场景", content="A 正文")
    _run(action="save", slug="beta", summary="B 摘要", when="B 场景", content="B 正文")
    r = _run(action="list")
    assert r.success is True
    assert [it["slug"] for it in r.data] == ["alpha", "beta"]
    assert "A 摘要" in r.message
    loaded = _run(action="load", slug="alpha")
    assert loaded.success is True
    assert "A 正文" in loaded.data["content"]
    assert _run(action="load", slug="missing").success is False


def test_promote_writes_entry_and_rebuilds_index():
    _run(action="save", slug="alpha", summary="A 摘要", when="A 场景", content="A 正文")
    r = _run(action="promote", slug="alpha")
    assert r.success is True, r.message
    assert os.path.isfile(_entry_file("alpha"))
    assert not os.path.isfile(_draft_file("alpha"))
    assert [e["rel"] for e in experience.scan_entries()] == ["alpha.md"]
    assert "A 摘要" in experience.load_index()
    assert "A 摘要" in open(experience.get_index_path(), encoding="utf-8").read()


def test_promote_backs_up_existing_entry():
    os.makedirs(experience.get_experience_dir(), exist_ok=True)
    with open(_entry_file("alpha"), "w", encoding="utf-8") as f:
        f.write("summary: 旧摘要\nwhen: 旧场景\n\n旧正文\n")
    _run(action="save", slug="alpha", summary="新摘要", when="新场景", content="新正文")
    r = _run(action="promote", slug="alpha")
    assert r.success is True, r.message
    backup = r.data["backup"]
    assert backup and os.path.isfile(backup)
    assert "旧正文" in open(backup, encoding="utf-8").read()
    assert "新正文" in open(_entry_file("alpha"), encoding="utf-8").read()
    assert "新摘要" in experience.load_index()
    assert "旧摘要" not in experience.load_index()


def test_promote_with_target_name():
    _run(action="save", slug="alpha", summary="A", when="B", content="C")
    r = _run(action="promote", slug="alpha", target="renamed")
    assert r.success is True, r.message
    assert os.path.isfile(_entry_file("renamed"))
    assert not os.path.isfile(_entry_file("alpha"))
    assert not os.path.isfile(_draft_file("alpha"))


def test_promote_rejects_draft_without_header():
    _run(action="save", slug="alpha", summary="A", when="", content="正文")
    r = _run(action="promote", slug="alpha")
    assert r.success is False
    assert "when" in r.message
    assert os.path.isfile(_draft_file("alpha"))
    assert not os.path.isfile(_entry_file("alpha"))


def test_promote_missing_draft_rejected():
    assert _run(action="promote", slug="nope").success is False


def test_discard_removes_draft():
    _run(action="save", slug="alpha", summary="A", when="B", content="C")
    assert _run(action="discard", slug="alpha").success is True
    assert not os.path.isfile(_draft_file("alpha"))
    assert _run(action="discard", slug="alpha").success is False


def test_unknown_action_rejected():
    r = _run(action="rename", slug="alpha")
    assert r.success is False
    assert "action" in r.message


@pytest.mark.parametrize("bad", ["../escape", "a/b", "a\\b", ".hidden", "", "x" * 65, "..", "-lead"])
def test_rejects_illegal_slug(bad):
    assert _run(action="save", slug=bad, summary="s", when="w", content="c").success is False
    assert _all_files() == []


@pytest.mark.parametrize("bad", ["../escape", "a/b"])
def test_load_and_discard_reject_illegal_slug(bad):
    assert _run(action="load", slug=bad).success is False
    assert _run(action="discard", slug=bad).success is False
