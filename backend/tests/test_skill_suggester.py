"""阶段 8：Skill 建议器自测（只建议，不激活，不切换控制权）。

覆盖：
- suggest_skills 纯函数（多信号协作建议）；
- 建议不触发激活/状态迁移（临时 sqlite 的 SkillRepository + SkillArbiter 前后路由不变、
  无实例落库）；active_skill_id 非空时返回空；
- suggestions_enabled 缺省/缺段回退 True，enabled=False 返回 False；
- match_keywords 只返回固定词表标签，建议序列化不含用户正文（敏感标记不外泄）；
- PlanTool 接线：skill_suggestions 作为附加数据回传，开关关闭时为空。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

from backend.core.context import fsm_ctx_var, fsm_state_var
from backend.skill_engine.arbiter import SkillArbiter
from backend.skill_engine.repository import SkillRepository
from backend.skill_engine.suggester import (
    TaskFeatures,
    match_keywords,
    suggest_skills,
    suggestions_enabled,
)
from backend.tools.plan_tools import PlanTool


class TestSuggestSkillsPure:
    """用例[1]：suggest_skills 纯函数——多信号协作建议。"""

    def test_multi_signal_returns_collaboration_workflow(self):
        """多信号（step_count>=3 + file_scope_count>=3）返回 collaboration-workflow 建议。"""
        feats = TaskFeatures(step_count=3, file_scope_count=3)
        sugs = suggest_skills(feats)
        ids = [s.skill_id for s in sugs]
        assert "collaboration-workflow" in ids
        collab = next(s for s in sugs if s.skill_id == "collaboration-workflow")
        assert collab.confidence == 0.7  # 0.5 + 0.1 * 2 信号
        assert "建议" in collab.reason and "显式激活" in collab.reason

    def test_single_signal_no_collaboration(self):
        """单信号不触发协作建议（避免噪音）。"""
        feats = TaskFeatures(step_count=3, file_scope_count=0)
        ids = [s.skill_id for s in suggest_skills(feats)]
        assert "collaboration-workflow" not in ids


class TestSuggestionsDoNotTouchArbiter:
    """用例[2]：临时 sqlite 的 SkillRepository + SkillArbiter——建议不触发激活/迁移。"""

    def test_route_unchanged_and_no_instance_persisted(self, tmp_path):
        conn = sqlite3.connect(str(tmp_path / "suggest.db"))
        repo = SkillRepository(conn)
        repo.ensure_schema()
        arb = SkillArbiter(repo)
        conv = "conv_solo"

        # 建议前：solo 路由、无活跃实例
        assert arb.route(conv) == "solo"
        assert arb.active_instance(conv) is None

        # 按 arbiter 当前状态取 active_skill_id（无激活 → ""），再调建议
        inst = arb.active_instance(conv)
        active_skill_id = inst.skill_id if inst is not None else ""
        feats = TaskFeatures(step_count=4, file_scope_count=4)
        sugs = suggest_skills(feats, active_skill_id=active_skill_id)
        assert sugs  # 建议非空
        assert any(s.skill_id == "collaboration-workflow" for s in sugs)

        # 建议后：路由不变（solo）、active_instance 仍为 None、无实例/事件落库
        assert arb.route(conv) == "solo"
        assert arb.active_instance(conv) is None
        inst_count = conn.execute(
            "SELECT COUNT(*) FROM skill_instances").fetchone()[0]
        ev_count = conn.execute(
            "SELECT COUNT(*) FROM skill_events").fetchone()[0]
        assert inst_count == 0, "建议不得落库任何技能实例"
        assert ev_count == 0, "建议不得产生任何状态事件"
        conn.close()

    def test_active_skill_id_nonempty_returns_empty(self, tmp_path):
        """active_skill_id 非空（已有技能控制权）时返回空，不叠加建议。"""
        conn = sqlite3.connect(str(tmp_path / "suggest2.db"))
        repo = SkillRepository(conn)
        repo.ensure_schema()
        SkillArbiter(repo)
        feats = TaskFeatures(step_count=5, file_scope_count=5)
        assert suggest_skills(feats, active_skill_id="collaboration-workflow") == []
        conn.close()


class TestSuggestionsEnabled:
    """用例[3]：开关 suggestions_enabled 缺省/缺段回退 True，关闭时建议为空。"""

    def test_defaults_true(self):
        assert suggestions_enabled(None) is True
        assert suggestions_enabled({}) is True
        assert suggestions_enabled({"skill_suggestions": {}}) is True
        assert suggestions_enabled("not-a-dict") is True  # 非法输入回退 True

    def test_explicit_false(self):
        assert suggestions_enabled(
            {"skill_suggestions": {"enabled": False}}) is False
        assert suggestions_enabled(
            {"skill_suggestions": {"enabled": True}}) is True

    def test_suggest_skills_disabled_returns_empty(self):
        feats = TaskFeatures(step_count=5, file_scope_count=5)
        assert suggest_skills(feats, enabled=False) == []


class TestMatchKeywordsWhitelist:
    """用例[4]：match_keywords 只返回固定词表标签，建议序列化不含用户正文。"""

    def test_sensitive_text_not_leaked(self):
        text = "机密abc123 调研"
        assert match_keywords(text) == ()
        sugs = suggest_skills(TaskFeatures(step_count=3, file_scope_count=3,
                                           keywords=("机密",)))
        assert sugs
        for s in sugs:
            serialized = json.dumps(s.to_dict(), ensure_ascii=False)
            assert "机密" not in serialized
            assert "abc123" not in serialized
            assert "调研" not in serialized

    def test_no_keyword_hit_returns_empty(self):
        assert match_keywords("没有任何词表词") == ()
        assert match_keywords("") == ()
        assert suggest_skills(TaskFeatures(keywords=())) == []


class TestPlanToolWiring:
    """用例[5]：PlanTool 接线——skill_suggestions 作为附加数据回传。"""

    _STEPS = [
        {"step": "调研竞品资料收集，梳理需求范围"},
        {"step": "编码实现核心功能模块"},
        {"step": "整理文档并输出交付说明"},
    ]

    @staticmethod
    def _execute_plan_tool(steps):
        async def _run():
            state = SimpleNamespace(conv_id="conv_t", plan_list=[], mode="solo")
            ctx = SimpleNamespace(websocket=None)
            tok_s = fsm_state_var.set(state)
            tok_c = fsm_ctx_var.set(ctx)
            try:
                return await PlanTool().execute(steps=steps)
            finally:
                fsm_state_var.reset(tok_s)
                fsm_ctx_var.reset(tok_c)

        return asyncio.run(_run())

    def test_plan_tool_returns_empty_suggestions(self, monkeypatch):
        monkeypatch.setattr(
            "backend.config.load_config",
            lambda: {"skill_suggestions": {"enabled": True}})
        result = self._execute_plan_tool(self._STEPS)
        assert result.success
        assert isinstance(result.data["skill_suggestions"], list)
        assert result.data["skill_suggestions"] == []

    def test_plan_tool_suggestions_empty_when_disabled(self, monkeypatch):
        monkeypatch.setattr(
            "backend.config.load_config",
            lambda: {"skill_suggestions": {"enabled": False}})
        result = self._execute_plan_tool(self._STEPS)
        assert result.success
        assert result.data["skill_suggestions"] == []
