"""普通技能（kind=normal）触发词内联注入：不建实例，直接把 SKILL.md 正文注入本轮上下文。"""

from __future__ import annotations

from types import SimpleNamespace

from backend.orchestration.fsm import FsmContext, _skill_context_block
from backend.skill_engine.errors import NotStateMachineError
from backend.skill_engine.routing import resolve_chat_turn, strip_trigger_prefix
from backend.skill_engine.service import SkillService
from backend.skill_engine.state_machine_turn import read_skill_instructions


class _FakeArbiter:
    def __init__(self, inst=None):
        self._inst = inst

    def active_instance(self, conv_id):
        return self._inst

    def route(self, conv_id):
        return "skill" if self._inst else "solo"


class _FakeRuntime:
    def __init__(self, exc=None, inst=None):
        self.exc = exc
        self.inst = inst
        self.arbiter = _FakeArbiter(inst=None)
        self.started = []

    def start(self, conv_id, skill_id, *args, **kwargs):
        if self.exc is not None:
            raise self.exc
        self.started.append((conv_id, skill_id))
        return self.inst


def _service(tmp_path, runtime):
    svc = SkillService(
        root_dir=str(tmp_path / "builtin"),
        user_dir=str(tmp_path / "user"),
        state_file=str(tmp_path / "skills_state.json"),
    )
    svc.runtime = runtime
    return svc


def _ctx(**kw) -> FsmContext:
    skill = SimpleNamespace(name="演示技能", skill_id="demo-skill", states={})
    base = dict(websocket=None, memory=None, llm_manager=None, config={},
                conv_id="C1", skill_definition=skill, skill_instructions="手册正文")
    base.update(kw)
    return FsmContext(**base)


class TestStripTriggerPrefix:
    def test_strips_single_word_trigger(self):
        assert strip_trigger_prefix("demo 帮我写一份周报", "demo") == "帮我写一份周报"

    def test_trigger_only_returns_empty(self):
        assert strip_trigger_prefix("demo", "demo") == ""

    def test_keeps_multiline_request(self):
        msg = "demo 第一步\n第二步：\n- 细节"
        assert strip_trigger_prefix(msg, "demo") == "第一步\n第二步：\n- 细节"

    def test_case_insensitive(self):
        assert strip_trigger_prefix("Demo 写点东西", "demo") == "写点东西"

    def test_trigger_with_space(self):
        assert strip_trigger_prefix("novel write 一段故事", "novel write") == "一段故事"

    def test_slash_trigger(self):
        assert strip_trigger_prefix("/exp 帮我总结经验", "/exp") == "帮我总结经验"

    def test_slash_trigger_only(self):
        assert strip_trigger_prefix("/exp", "/exp") == ""

    def test_no_prefix_returns_raw(self):
        assert strip_trigger_prefix("帮我查一下日志", "demo") == "帮我查一下日志"

    def test_partial_word_not_treated_as_trigger(self):
        assert strip_trigger_prefix("demolition 报告", "demo") == "demolition 报告"

    def test_empty_message(self):
        assert strip_trigger_prefix("", "demo") == ""


class TestActivateByTriggerNormalSkill:
    def test_returns_trigger_for_normal_skill(self, tmp_path):
        svc = _service(tmp_path, _FakeRuntime(exc=NotStateMachineError("normal")))
        svc._trigger_index = {"demo": "demo-skill"}
        r = svc.activate_by_trigger("C1", "demo 写点东西")
        assert r["activated"] is False
        assert r["reason"] == "normal_skill"
        assert r["skill_id"] == "demo-skill"
        assert r["trigger"] == "demo"


class TestResolveChatTurnInline:
    def test_normal_skill_returns_inline_signal(self, tmp_path):
        svc = _service(tmp_path, _FakeRuntime(exc=NotStateMachineError("normal")))
        svc._trigger_index = {"demo": "demo-skill"}
        route = resolve_chat_turn("C1", "demo 帮我写一份周报", service=svc)
        assert route["mode"] == "solo"
        assert route["reason"] == "normal_skill"
        assert route["inline_skill_id"] == "demo-skill"
        assert route["trigger"] == "demo"
        assert route["inline_request"] == "帮我写一份周报"

    def test_state_machine_skill_still_enters_skill_mode(self, tmp_path):
        inst = SimpleNamespace(skill_id="sm-skill", instance_id="I1", state="intake")
        svc = _service(tmp_path, _FakeRuntime(inst=inst))
        svc._trigger_index = {"sm": "sm-skill"}
        route = resolve_chat_turn("C1", "sm 开始", service=svc)
        assert route["mode"] == "skill"
        assert route["instance_id"] == "I1"
        assert "inline_skill_id" not in route

    def test_no_match_stays_plain_solo(self, tmp_path):
        svc = _service(tmp_path, _FakeRuntime(exc=NotStateMachineError("normal")))
        svc._trigger_index = {"demo": "demo-skill"}
        route = resolve_chat_turn("C1", "随便问个问题", service=svc)
        assert route["mode"] == "solo"
        assert "inline_skill_id" not in route


class TestReadSkillInstructions:
    def test_strips_front_matter(self, tmp_path):
        pkg = tmp_path / "demo-skill"
        pkg.mkdir()
        (pkg / "SKILL.md").write_text(
            "---\nname: 演示技能\ntriggers:\n  - demo\n---\n# 演示技能\n\n步骤一\n",
            encoding="utf-8")
        text = read_skill_instructions(
            SimpleNamespace(package_dir=str(pkg)))
        assert "步骤一" in text
        assert "triggers" not in text

    def test_missing_package_dir_returns_empty(self):
        assert read_skill_instructions(SimpleNamespace(package_dir="")) == ""


class TestInlineSkillBlock:
    def test_contains_request_and_manual(self):
        block = _skill_context_block(_ctx(
            skill_inline=True, skill_inline_trigger="demo",
            skill_inline_request="帮我写一份周报"))
        assert block.startswith("## 当前激活技能（必须遵守）")
        assert "技能：演示技能（demo-skill）" in block
        assert "用户本轮请求：帮我写一份周报" in block
        assert "写入工作区" in block
        assert "技能操作手册：\n手册正文" in block

    def test_no_state_machine_segments(self):
        block = _skill_context_block(_ctx(
            skill_inline=True, skill_inline_trigger="demo",
            skill_inline_request="x"))
        assert "当前状态" not in block
        assert "合法下一状态" not in block
        assert "skill_transition" not in block

    def test_empty_request_falls_back(self):
        block = _skill_context_block(_ctx(
            skill_inline=True, skill_inline_trigger="demo",
            skill_inline_request=""))
        assert "按手册开始执行" in block

    def test_state_machine_block_unchanged(self):
        skill = SimpleNamespace(
            name="小说创作采访与规划", skill_id="novel",
            states={"collecting": SimpleNamespace(
                transitions=[SimpleNamespace(to="verifying")])})
        ctx = FsmContext(websocket=None, memory=None, llm_manager=None, config={},
                         conv_id="C1", skill_definition=skill,
                         skill_instructions="操作手册正文", skill_state="collecting")
        block = _skill_context_block(ctx)
        assert "当前状态：collecting" in block
        assert "合法下一状态：verifying" in block
