from __future__ import annotations

from types import SimpleNamespace

from backend.orchestration.fsm import FsmContext, _skill_context_block


def _ctx(skill_state: str = "collecting") -> FsmContext:
    skill = SimpleNamespace(
        name="小说创作采访与规划",
        skill_id="novel-creation-interviewer",
        states={"collecting": SimpleNamespace(
            transitions=[SimpleNamespace(to="verifying")])},
    )
    return FsmContext(websocket=None, memory=None, llm_manager=None, config={},
                      conv_id="C1", skill_definition=skill,
                      skill_instructions="操作手册正文", skill_state=skill_state)


class TestSkillContextBlock:
    def test_contains_terminal_and_notice_directive(self):
        block = _skill_context_block(_ctx())
        assert "转入终态" in block
        assert "skill_abort" in block
        assert "流程已结束" in block

    def test_keeps_existing_segments(self):
        block = _skill_context_block(_ctx())
        assert block.startswith("## 当前激活技能（必须遵守）")
        assert "技能：小说创作采访与规划（novel-creation-interviewer）" in block
        assert "当前状态：collecting" in block
        assert "合法下一状态：verifying" in block
        assert "技能操作手册：\n操作手册正文" in block

    def test_unknown_state_falls_back_to_skill_status_hint(self):
        block = _skill_context_block(_ctx(skill_state=""))
        assert "当前状态：intake" in block
        assert "合法下一状态：见 skill_status" in block
