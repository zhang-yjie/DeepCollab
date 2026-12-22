"""消息区分页加载（按需加载历史）后端回归。

背景：前端消息区改为分页加载后，后端需要提供按页查询能力：
- MemoryManager.get_messages_page：尾页（默认）/ before_id 向上翻页 /
  around_id 定位一页 + has_more（是否还有更早消息）；
- GET /api/conversations/{id}/messages 支持 limit / before_id / around_id
  并返回 has_more；不带分页参数时保持旧行为（全量返回）。
"""
import tempfile


def _make_mm():
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_msgpage_")
    return MemoryManager(data_dir=tmp)


def _seed(mm, conv_id: str, n: int) -> None:
    for i in range(1, n + 1):
        mm.add_message(conv_id, "user" if i % 2 else "assistant", f"消息{i}",
                       msg_type="normal", source="direct",
                       speaker="user" if i % 2 else "main")


def test_get_messages_page_tail_default():
    """默认返回最近 limit 条且 id 升序，has_more=True。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 25)
    msgs, has_more = mm.get_messages_page(conv_id, limit=10)
    assert [m["id"] for m in msgs] == list(range(16, 26)), "默认应返回最近 10 条（id 升序）"
    assert has_more is True
    assert msgs[-1]["role"] == "user" and msgs[-1]["speaker"] == "user"
    assert msgs[-2]["role"] == "assistant" and msgs[-2]["speaker"] == "main"


def test_get_messages_page_before_id_walks_to_top():
    """before_id 向上翻页：返回该 id 之前的一页；翻到最早一页时 has_more=False。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 25)
    msgs, has_more = mm.get_messages_page(conv_id, before_id=16, limit=10)
    assert [m["id"] for m in msgs] == list(range(6, 16)), "应返回 id<16 的最近 10 条"
    assert has_more is True
    msgs2, has_more2 = mm.get_messages_page(conv_id, before_id=6, limit=10)
    assert [m["id"] for m in msgs2] == list(range(1, 6)), "最早一页只返回剩余消息"
    assert has_more2 is False, "没有更早消息时 has_more 应为 False"


def test_get_messages_page_around_id_centers_target():
    """around_id 返回目标附近一页（前半 + 自身 + 后半），前半不足时向后补齐。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 25)
    msgs, has_more = mm.get_messages_page(conv_id, around_id=20, limit=10)
    assert [m["id"] for m in msgs] == list(range(15, 25)), "应取目标前 5 条 + 自身 + 后 4 条"
    assert has_more is True
    msgs2, _ = mm.get_messages_page(conv_id, around_id=2, limit=10)
    assert [m["id"] for m in msgs2] == list(range(1, 11)), "目标靠前时前半不足应由后半补齐"


def test_get_messages_page_rows_match_get_messages_shape():
    """分页行字段与 get_messages 一致（思维链/耗时/图片等不丢）。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "assistant", "汇报正文", msg_type="normal", source="direct",
                   speaker="main", reasoning_content="思考过程C", turn_duration_ms=1234)
    msgs, _ = mm.get_messages_page(conv_id, limit=10)
    assert msgs[0]["reasoning_content"] == "思考过程C"
    assert msgs[0]["turn_duration_ms"] == 1234
    full = mm.get_messages(conv_id)
    assert {k: v for k, v in full[0].items()} == {k: v for k, v in msgs[0].items()}


def test_messages_api_paged_and_legacy():
    """/messages 接口：分页参数返回页数据 + has_more；无参数保持旧行为（全量）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from conftest import api_headers

    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 25)
    main_mod.memory = mm
    client = TestClient(main_mod.app, headers=api_headers())

    r = client.get(f"/api/conversations/{conv_id}/messages?limit=10")
    assert r.status_code == 200
    data = r.json()
    assert [m["id"] for m in data["messages"]] == list(range(16, 26))
    assert data["has_more"] is True

    r2 = client.get(f"/api/conversations/{conv_id}/messages?before_id=16&limit=10")
    data2 = r2.json()
    assert [m["id"] for m in data2["messages"]] == list(range(6, 16))
    assert data2["has_more"] is True

    r3 = client.get(f"/api/conversations/{conv_id}/messages?around_id=20&limit=10")
    assert 20 in [m["id"] for m in r3.json()["messages"]]

    r4 = client.get(f"/api/conversations/{conv_id}/messages")
    data4 = r4.json()
    assert len(data4["messages"]) == 25, "不带分页参数应保持旧行为（全量返回）"
    assert data4["has_more"] is False


def test_get_messages_incremental_full_shape():
    """after_id 增量拉取：返回其后消息（全字段行），供重连补拉避免全量传输。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "user", "提问", msg_type="normal", source="direct",
                   speaker="user", reasoning_content="思考D")
    mm.add_message(conv_id, "assistant", "回答", msg_type="normal", source="direct", speaker="main")
    mm.add_message(conv_id, "user", "追问", msg_type="normal", source="direct", speaker="user")
    msgs, has_more = mm.get_messages_incremental(conv_id, after_id=2, limit=500)
    assert [m["id"] for m in msgs] == [3], "只返回 id>2 的消息"
    assert has_more is True, "前端语义：是否还有更早消息（此处有）"
    # 全字段行（增量补拉不丢 speaker/思维链等字段）
    full = {m["id"]: m for m in mm.get_messages(conv_id)}
    for m in msgs:
        assert {k: v for k, v in m.items()} == {k: v for k, v in full[m["id"]].items()}


def test_get_user_message_index_and_api():
    """用户消息锚点索引：最近 user 消息 (id, snippet)；/messages/index 端点可用。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from conftest import api_headers

    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    for i in range(1, 6):
        mm.add_message(conv_id, "user", f"用户提问{i}\n第二行", msg_type="normal",
                       source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"回答{i}", msg_type="normal",
                       source="direct", speaker="main")
    turns = mm.get_user_message_index(conv_id, limit=200)
    assert [t["id"] for t in turns] == [1, 3, 5, 7, 9], "只含 user 消息且升序"
    assert turns[0]["snippet"] == "用户提问1 第二行", "摘要取前 60 字符且换行转空格"
    # 口径与聊天区分页（get_messages_page）一致：记忆归档机制把窗口外 user 消息
    # 标记为 archived 后仍须计入索引，否则页签条目数远少于聊天区实际轮次数
    mm.conn.execute("UPDATE messages SET msg_type='archived' WHERE id=1")
    mm.conn.commit()
    turns_archived = mm.get_user_message_index(conv_id, limit=200)
    assert [t["id"] for t in turns_archived] == [1, 3, 5, 7, 9], "archived 的 user 消息不排除"

    main_mod.memory = mm
    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get(f"/api/conversations/{conv_id}/messages/index")
    assert r.status_code == 200
    data = r.json()
    assert [t["id"] for t in data["turns"]] == [1, 3, 5, 7, 9]


def test_get_messages_incremental_empty_and_boundary():
    """增量拉取边界：游标后无消息返回空页；恰好等于上限时由前端续拉；has_more 语义一致。"""
    mm = _make_mm()
    conv_id = mm.create_conversation()["id"]
    _seed(mm, conv_id, 3)
    # 游标之后无消息 → 空页；更早消息存在 → has_more=True（「是否还有更早消息」语义）
    msgs, has_more = mm.get_messages_incremental(conv_id, after_id=3, limit=500)
    assert msgs == []
    assert has_more is True
    # 会话首条之前无更早消息 → 空页且 has_more=False
    msgs2, has_more2 = mm.get_messages_incremental(conv_id, after_id=0, limit=500)
    assert [m["id"] for m in msgs2] == [1, 2, 3]
    assert has_more2 is False
