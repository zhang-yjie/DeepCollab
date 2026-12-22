"""v3.73：执行身份引导验收测试（v3.75 适配：_build_autonomy_guidance 已拆散，
执行身份 → _inject_exec_identity，request_confirm 行 → _inject_request_confirm_line）。

背景：此前 host.md 写死「你的名字叫{role:main}」，set_role 切到专家后系统提示词
仍叫模型「大哥」，思考中自称大哥。v3.73 起 host.md 移除名字占位符（身份不静态
声明），改为动态注入「本轮你的名字叫做「角色名」」。

验收点：
- host.md 不再含 {role: 占位符与「你的名字叫」名字声明
- _inject_exec_identity：active_role=main/空 → 不注入「## 执行身份」
- active_role=expert → 注入且角色名取 config.roles.expert.name（前端设置可配置）
- 未配置 name → 回退默认中文名（专家）
- 自定义 name → 用自定义名（不写死大哥）
- _inject_request_confirm_line：regular 注入 / delivery 不注入（不回归）

单测纯机械，0 真实 API 调用。
"""

import os
import sys
from types import SimpleNamespace

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)




def test_host_md_no_name_declaration():
    path = os.path.join(BACKEND_ROOT, "backend", "prompts", "personas", "host.md")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert "{role:" not in text, "host.md 不应再含角色名占位符"
    assert "你的名字叫" not in text, "host.md 不应再静态声明名字（身份改由动态引导承担）"




def _exec_identity(active_role, roles_cfg=None):
    from backend.core.context import fsm_state_var
    from backend.orchestration.fsm import _inject_exec_identity

    ctx = SimpleNamespace(config={"permission_mode": "auto", "roles": roles_cfg or {}})
    tok = fsm_state_var.set(SimpleNamespace(active_role=active_role, plan_list=[]))
    try:
        return _inject_exec_identity(ctx)
    finally:
        fsm_state_var.reset(tok)


def test_main_role_no_identity_injection():
    for role in ("main", "", None):
        g = _exec_identity(role)
        assert "## 执行身份" not in g, f"active_role={role!r} 不应注入执行身份"


def test_expert_role_injects_default_name():
    g = _exec_identity("expert")
    assert "## 执行身份" in g
    assert "「专家」" in g, "未配置 name 应回退默认中文名「专家」"
    assert "大哥" not in g.split("## 执行身份")[1], "身份引导不得出现写死的「大哥」"


def test_custom_role_name_from_config():
    
    g = _exec_identity("expert", roles_cfg={"expert": {"name": "算法专家"}})
    assert "「算法专家」" in g, "应使用 config.roles.expert.name 自定义名"
    assert "「专家」" not in g.replace("算法专家", ""), "不得回退默认名"


def test_unknown_role_falls_back_to_key():
    g = _exec_identity("expert", roles_cfg={"expert": {"name": ""}})
    assert "「专家」" in g, "name 为空串应回退默认中文名"




def _rc_line(config=None):
    from backend.orchestration.fsm import _inject_request_confirm_line

    ctx = SimpleNamespace(config={"permission_mode": "auto", **(config or {})})
    return _inject_request_confirm_line(ctx)


def test_regular_injects_request_confirm_line():
    line = _rc_line()
    assert "停下来确认" in line, "v3.86：需要用户拍板时正文提问的软引导应注入"
    assert "正文提问" in line
    assert "不要调用任何弹窗/确认工具" in line


def test_delivery_also_injects_request_confirm_line():
    assert "正文提问" in _rc_line({"confirm_mode": "delivery"}), "v3.86 起确认引导与 confirm_mode 无关"
