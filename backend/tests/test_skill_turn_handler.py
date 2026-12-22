"""Skill Package Runtime v1：轮次处理器注册表与声明式路由（§5/§11）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.skill_engine.handlers import (
    get_turn_handler,
    register_turn_handler,
    registered_turn_handlers,
)

REPO_SKILLS = Path(__file__).resolve().parents[2] / "skills"


class TestHandlerRegistry:
    def test_register_and_get(self):
        async def handler(conv_id, content, emit_fn, **kw):
            return {"handled": True}

        register_turn_handler("dummy-x", handler)
        assert get_turn_handler("dummy-x") is handler
        assert "dummy-x" in registered_turn_handlers()

    def test_invalid_name_rejected(self):
        with pytest.raises(ValueError):
            register_turn_handler("bad name", lambda: None)

    def test_missing_handler_returns_none(self):
        assert get_turn_handler("never-registered") is None

    def test_collaboration_handler_registered(self):
        import backend.collaboration.turn_handler  # noqa: F401
        from backend.collaboration.skill_turn import run_skill_chat_turn

        assert get_turn_handler("collaboration") is run_skill_chat_turn


class TestRepoPackageDeclaration:
    def test_collab_package_declares_trigger_and_handler(self):
        from backend.skill_engine.registry import SkillRegistry

        reg = SkillRegistry(str(REPO_SKILLS))
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("collaboration-workflow")
        assert d is not None
        assert d.triggers == ("/协作分工",)
        assert d.turn_handler == "collaboration"
        assert d.consultation is None
        assert {"main", "expert", "worker", "inspector"} <= set(d.roles)
        assert d.stages == {}
        assert get_turn_handler(d.turn_handler) is not None

    def test_repo_packages_no_trigger_conflict(self):
        from backend.skill_engine.registry import SkillRegistry

        reg = SkillRegistry(str(REPO_SKILLS))
        reg.load()
        assert reg.trigger_conflicts() == {}
