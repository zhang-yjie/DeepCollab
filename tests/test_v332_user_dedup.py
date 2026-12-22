"""v3.32 回归：当轮用户消息去重（「LLM 交互」视图暴露的重复 USER）。

背景：main.py 的 chat_fsm 先把当轮用户消息落库（memory.add_message），
再构造 FsmContext(user_message=content) 调 fsm.step。build_messages 组装
LLM 输入时，_history_messages 重放（get_recent_messages tail=40）会把刚落库
的当轮 user 当作最近一条历史包含进来，末尾又注入 ctx.user_message ——
同一内容出现两次（浪费 token、干扰模型）。修复：注入前剔除历史末尾与
当轮用户消息完全相同的 user 消息，由末尾统一注入一次。

v3.87：当轮 user 消息前置当前本地时间标签（[当前时间 ...]）、历史消息前置本地
时间戳（[YYYY-MM-DD HH:MM]，core/timefmt），断言先剥离时间标签再比对正文——
去重依旧基于原始内容（时间戳不参与比对）。
v3.94：思考语言机制移除——语言策略改为静态提示词，不再按配置在消息前缀注入
语言块；断言去掉语言块剥离逻辑，仅剥离时间标签。
"""
import re
import tempfile


def _make(history: list[tuple[str, str]], current: str):
    """构造最小 FsmContext + 已落库历史，返回 build_messages 结果。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, build_messages
    from backend.orchestration.state import PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_v332_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    for role, content in history:
        mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                       speaker="user" if role == "user" else "main")
    ctx = FsmContext(
        websocket=None, memory=mm, llm_manager=None, config={},
        conv_id=conv_id, user_message=current,
    )
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx, role="main", persona="host")
    return msgs


def _users(msgs: list[dict]) -> list[str]:
    return [m["content"] for m in msgs if m["role"] == "user"]


_TIME_RE = re.compile(r"^\[(?:当前时间 )?[^\]]*\]\n")


def _strip_time_prefix(content: str) -> str:
    return _TIME_RE.sub("", content, count=1)


def test_current_user_persisted_not_duplicated():
    """当轮 user 已落库（真实链路 main.py 先 add_message 再 fsm.step）→ 只注入一次。

    剥离时间标签前缀后须等于原始正文，且消息内不含语言块（语言块注入已移除）。
    """
    msgs = _make(history=[("user", "帮我看看这个项目结构")], current="帮我看看这个项目结构")
    users = _users(msgs)
    assert len(users) == 1, f"当轮 user 应只注入一次，实际 {len(users)} 次: {users}"
    assert "<reasoning-language>" not in users[0], "语言块注入已移除"
    assert _strip_time_prefix(users[0]) == "帮我看看这个项目结构"


def test_prior_user_kept_current_once():
    """历史旧 user（内容不同）保留 + 当轮 user 注入一次（不误删历史）。"""
    msgs = _make(
        history=[("user", "旧问题一"), ("assistant", "旧回答"), ("user", "当前问题")],
        current="当前问题",
    )
    users = _users(msgs)
    assert _strip_time_prefix(users[0]) == "旧问题一", "历史旧 user 保留（仅时间戳前缀）"
    assert _strip_time_prefix(users[1]) == "当前问题", "当轮只注入一次（时间标签前缀）"


def test_current_user_not_persisted_still_injected():
    """当轮 user 未落库（历史不含它）→ 正常注入一次（不破坏原行为）。"""
    msgs = _make(history=[("user", "旧问题"), ("assistant", "旧回答")], current="新问题")
    users = _users(msgs)
    assert _strip_time_prefix(users[0]) == "旧问题"
    assert _strip_time_prefix(users[1]) == "新问题"


def _make_image(role_multimodal: bool, image_desc: str = "", text: str = "看看这个报错"):
    """构造「带图当轮消息」最小链路：先落库（含 images）→ build_messages。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, build_messages
    from backend.orchestration.state import PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_v332_img_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mid = mm.add_message(conv_id, "user", text, msg_type="normal", source="direct",
                         speaker="user", images=["uploads/c1/err.png"])
    if image_desc:
        mm.update_message_image_desc(mid, image_desc)
    ctx = FsmContext(
        websocket=None, memory=mm, llm_manager=None,
        config={"roles": {"main": {"multimodal": role_multimodal}}},
        conv_id=conv_id, user_message=text, images=["uploads/c1/err.png"],
        image_desc=image_desc,
    )
    return build_messages(PipelineState(conv_id=conv_id), ctx, role="main", persona="host")


def test_image_current_user_not_duplicated_when_role_multimodal():
    """角色开多模态（图直发）→ 历史里刚落库的那条（带「图片不在本轮」注释）被剔除。

    该注释与本轮直发的图片互相矛盾，是模型误调 vision_analyze 的直接诱因。
    """
    users = _users(_make_image(True))
    assert len(users) == 1, f"带图当轮消息应只注入一次，实际 {len(users)} 次: {users}"
    assert "该消息附有" not in users[0], "不应混入历史图片注释（与本轮直发矛盾）"
    assert "vision_analyze" not in users[0]


def test_image_history_note_kept_when_role_not_multimodal():
    """角色未开多模态（图走识图降级）→ 行为不变：历史条目与图片注释保留，当轮带识图结果。"""
    users = _users(_make_image(False, image_desc="报错弹窗截图"))
    assert len(users) == 2, f"降级路径应保持原行为（历史 + 当轮），实际 {users}"
    assert "附有 1 张图片" in users[0]
    assert "识图结果：报错弹窗截图" in users[1]
