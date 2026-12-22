"""v3.94：语言策略改为独立静态提示词 language-core.md，评审员（inspector）不注入。

断言落点：registry 组装（主对话恒定前缀顺序）、build_messages（主对话/角色 turn）、
提示词文件内容（security-core 不再承载语言策略，避免两份漂移）。
"""
import os
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_LANG_MARK = "必须使用简体中文"
_THINK_MARK = "必须使用简体中文书写正文回复内容和全部可见思考/推理文本"
_TERM_MARK = "保持原文"
_TERMS = ("代码", "标识符", "文件路径", "shell 命令")


def _system_text(role: str, config: dict | None = None) -> str:
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, build_messages
    from backend.orchestration.state import PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_langpolicy_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    ctx = FsmContext(
        websocket=None, memory=mm, llm_manager=None,
        config=config if config is not None else {},
        conv_id=conv_id, user_message="看一下这个项目结构",
    )
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx, role=role, persona="host")
    return "\n".join(m["content"] for m in msgs if m["role"] == "system")


def test_registry_includes_language_core_after_security():
    """主对话恒定前缀：system-core → security-core → language-core 顺序稳定。"""
    from backend.core.prompt_registry import get_registry

    text = get_registry().assemble_system(persona="host")
    assert _LANG_MARK in text, "主对话 system 应含 language-core 语言策略"
    assert _THINK_MARK in text, "语言策略应含可见思考文本用中文的约束"
    assert _TERM_MARK in text, "语言策略应含代码/标识符/路径/命令/术语保持原样的约束"
    assert all(t in text for t in _TERMS), "语言策略应逐项列出保持原文的对象"
    assert text.find("安全底线") < text.find(_LANG_MARK), "语言策略应排在 security-core 之后"


def test_registry_can_exclude_language_core():
    from backend.core.prompt_registry import get_registry

    text = get_registry().assemble_system(persona="host", include_language=False)
    assert _LANG_MARK not in text, "include_language=False 时不应注入语言策略"
    assert "安全底线" in text, "排除语言策略不应影响 security-core"


def test_build_messages_main_injects_language_policy():
    sp = _system_text("main")
    assert _LANG_MARK in sp, "主对话 system 应含语言策略"


def test_build_messages_inspector_excludes_language_policy():
    sp = _system_text("inspector")
    assert _LANG_MARK not in sp, "评审员（inspector）turn 不应注入语言策略"
    assert "安全底线" in sp, "评审员仍应保留安全底线"


def test_build_messages_expert_excludes_language_policy_by_default():
    sp = _system_text("expert")
    assert _LANG_MARK not in sp, "专家（expert）默认不注入语言策略"
    assert "安全底线" in sp, "专家仍应保留安全底线"


def test_build_messages_role_switch_overrides_default():
    sp = _system_text("expert", config={"roles": {"expert": {"chinese_think": True}}})
    assert _LANG_MARK in sp, "专家显式开启中文思考后应注入语言策略"
    assert _THINK_MARK in sp, "开启后应含可见思考文本用中文的约束"

    sp = _system_text("main", config={"roles": {"main": {"chinese_think": False}}})
    assert _LANG_MARK not in sp, "大哥显式关闭中文思考后不应注入语言策略"
    assert "安全底线" in sp, "关闭语言策略不应影响 security-core"


def test_prompt_files_single_source_of_language_policy():
    core_dir = os.path.join(BACKEND_ROOT, "backend", "prompts", "core")
    with open(os.path.join(core_dir, "security-core.md"), encoding="utf-8") as f:
        sec = f.read()
    with open(os.path.join(core_dir, "language-core.md"), encoding="utf-8") as f:
        lang = f.read()
    assert "语言策略" not in sec, "语言策略不应留在 security-core.md（唯一来源为 language-core.md）"
    assert "name: language-core" in lang
    assert _LANG_MARK in lang and _THINK_MARK in lang, "language-core.md 应含中文书写要求"
    assert _TERM_MARK in lang and all(t in lang for t in _TERMS), \
        "language-core.md 应含术语保持原样的约束"
