# -*- coding: utf-8 -*-
"""角色人设：GET/PUT /api/personas 读写与人设注入行为。

恢复的四个人设文件初始正文为空，空正文不得在 system prompt 里留下空段；
填写后按角色注入。写入路径由角色白名单决定，非白名单角色一律拒绝。
"""
import asyncio
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def _isolate_personas(monkeypatch, tmp_path):
    from backend.core import prompt_registry as pr

    d = tmp_path / "personas"
    d.mkdir()
    monkeypatch.setattr(pr, "get_personas_dir", lambda: str(d))
    return d


def test_personas_get_returns_five_roles(monkeypatch, tmp_path):
    import backend.main as m

    d = _isolate_personas(monkeypatch, tmp_path)
    (d / "host.md").write_text("---\nname: host\n---\n\n主持角色正文", encoding="utf-8")
    for name in ("expert", "worker", "subtask", "inspector"):
        (d / f"{name}.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")

    got = asyncio.run(m.api_personas_get())["personas"]
    assert set(got) == {"main", "expert", "worker", "subtask", "inspector"}
    assert got["main"] == "主持角色正文"
    for name in ("expert", "worker", "subtask", "inspector"):
        assert got[name] == ""


def test_personas_put_roundtrip_keeps_front_matter(monkeypatch, tmp_path):
    import backend.main as m

    d = _isolate_personas(monkeypatch, tmp_path)
    (d / "worker.md").write_text("---\nname: worker\nversion: 3\n---\n", encoding="utf-8")

    r = asyncio.run(m.api_personas_put({"personas": {"worker": "你是牛马，干活麻利。"}}))
    assert r["ok"] is True, r
    assert r["personas"]["worker"] == "你是牛马，干活麻利。"

    raw = (d / "worker.md").read_text(encoding="utf-8")
    assert "version: 3" in raw
    assert "你是牛马，干活麻利。" in raw
    assert asyncio.run(m.api_personas_get())["personas"]["worker"] == "你是牛马，干活麻利。"


def test_personas_put_clears_body_when_empty(monkeypatch, tmp_path):
    import backend.main as m

    d = _isolate_personas(monkeypatch, tmp_path)
    (d / "inspector.md").write_text("---\nname: inspector\n---\n\n旧的评审人设", encoding="utf-8")

    r = asyncio.run(m.api_personas_put({"personas": {"inspector": ""}}))
    assert r["ok"] is True, r
    assert r["personas"]["inspector"] == ""
    raw = (d / "inspector.md").read_text(encoding="utf-8")
    assert "旧的评审人设" not in raw
    assert raw.startswith("---")


def test_personas_put_rejects_unknown_role(monkeypatch, tmp_path):
    import backend.main as m

    d = _isolate_personas(monkeypatch, tmp_path)
    r = asyncio.run(m.api_personas_put({"personas": {"root": "x"}}))
    assert r["ok"] is False
    assert "未知角色" in r["error"]
    assert list(d.iterdir()) == []


def test_personas_put_rejects_non_string(monkeypatch, tmp_path):
    import backend.main as m

    d = _isolate_personas(monkeypatch, tmp_path)
    r = asyncio.run(m.api_personas_put({"personas": {"expert": 123}}))
    assert r["ok"] is False
    assert list(d.iterdir()) == []


def test_persona_role_maps_main_to_host(monkeypatch, tmp_path):
    import backend.main as m

    _isolate_personas(monkeypatch, tmp_path)
    assert os.path.basename(m._persona_path("main")) == "host.md"
    assert os.path.basename(m._persona_path("expert")) == "expert.md"
    assert os.path.basename(m._persona_path("inspector")) == "inspector.md"


def test_empty_persona_not_injected_and_filled_persona_injected(tmp_path):
    from backend.core.prompt_registry import PromptRegistry

    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "security-core.md").write_text(
        "---\nname: security-core\n---\n\n安全底线", encoding="utf-8"
    )
    (tmp_path / "personas").mkdir()
    (tmp_path / "personas" / "expert.md").write_text("---\nname: expert\n---\n", encoding="utf-8")

    reg = PromptRegistry(str(tmp_path))
    assert reg.get_persona("expert").content == ""
    assert reg.assemble(persona="expert") == "安全底线", "空人设不应产生空段"

    (tmp_path / "personas" / "expert.md").write_text(
        "---\nname: expert\n---\n\n你是专家，先读代码再下结论。", encoding="utf-8"
    )
    reg.reload()
    assert reg.assemble(persona="expert") == "安全底线\n\n你是专家，先读代码再下结论。"
