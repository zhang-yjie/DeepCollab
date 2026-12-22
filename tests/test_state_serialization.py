"""P0-2 门禁：PipelineState 表驱动序列化（13 号设计 §7.1 P0-2/A6）。

断言：
- round-trip：state.to_row() → sqlite3.Row → from_row 还原 == 原 state（逐字段比对）
- reset_for_new_turn：轮级字段恢复默认、会话级字段保留
- 旧库缺列（opt 字段）兼容：无 turn_done/requirement_confirmed/cache_* 列时读侧不炸
- deliver_review_verdict 旧单值 dict 兼容
"""
import sqlite3

from backend.orchestration.state import ALL_ROLES, PipelineState, _FIELD_SPECS
from backend.orchestration.store import _CREATE_TABLE_SQL, _INSERT_SQL

_COLUMNS = [c for _, c, *_ in _FIELD_SPECS]


def _row_from_state(state: PipelineState) -> sqlite3.Row:
    """用真实 pipeline_state 表结构构造行（列类型与线上库一致）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_TABLE_SQL)
    conn.execute(_INSERT_SQL, state.to_row() + (0,))
    return conn.execute("SELECT * FROM pipeline_state WHERE conv_id = ?", (state.conv_id,)).fetchone()


def _make_state(conv_id="convX") -> PipelineState:
    s = PipelineState(conv_id=conv_id)
    s.mode = "collab"
    s.turn_done = True
    s.requirement_confirmed = True
    s.gate = "wait_confirm"
    s.confirm_kind = "stage"
    s.need_split = True
    s.plan_list = [{"id": 1, "name": "调研", "goal": "g"}, {"id": 2, "name": "实施", "goal": "g2"}]
    s.requirement = "用户需求描述"
    
    
    s.test_list = [{"name": "t1", "command": "pytest", "expected": "pass"}]
    s.test_results = [{"name": "t1", "command": "pytest", "pass": True, "output": "ok"}]
    s.test_loop_count = 2
    s.requirement_confirm = {"confirmed": True, "notes": "补充"}
    s.plan_review_verdicts = [{"verdict": "pass", "issues": []}]
    s.deliver_review_verdicts = [{"verdict": "pass", "issues": []}]
    s.review_counter = {"plan": 1, "deliverable": 2}
    s.deliverables = [{"path": "docs/a.md", "kind": "doc"}]
    s.active_role = "expert"
    s.collaborators = ["main", "expert"]
    s.anchor_stats = {"delegate": 3}
    s.idempotency_map = {"call1": {"content": "c", "meta": {}}}
    s.cost_by_role = {r: 1.5 for r in ALL_ROLES}
    s.cost_total = 7.5
    s.cost_budget = 10.0
    s.tokens_by_role = {r: 100 for r in ALL_ROLES}
    s.cost_budget_source = "user"
    s.budget_overridden = True
    s.budget_notice_sent = True
    s.cache_hit_total = 123
    s.cache_miss_total = 456
    s.started_at = 1700000000
    s.stop_requested = True
    s.stop_reason = "pause_for_input"
    s.abort_reason = "budget"
    s.last_handoff = "handoff 摘要"
    s.revision_prompt = "weak_prompt"
    s.memory_proposal_prompt = "proposal"
    s.memory_proposal_suppressed = True
    return s


def _row_from_tuple(values) -> sqlite3.Row:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cols_sql = ",".join(f"? AS {c}" for c in _COLUMNS)
    cur = conn.execute(f"SELECT {cols_sql}", values)
    return cur.fetchone()


def test_roundtrip_all_fields():
    s = _make_state()
    restored = PipelineState.from_row(_row_from_state(s))
    for spec in _FIELD_SPECS:
        name = spec[0]
        assert getattr(restored, name) == getattr(s, name), f"字段 {name} round-trip 不一致"


def test_switch_cooldown_remaining_retired():
    """18 号细则 10：切换防抖字段从表驱动字段集删除（dataclass/DDL 均无该字段）。"""
    import dataclasses

    s = PipelineState(conv_id="cooldown1")
    assert not hasattr(s, "switch_cooldown_remaining"), "防抖字段应已从 dataclass 移除"
    names = {spec[0] for spec in _FIELD_SPECS}
    assert "switch_cooldown_remaining" not in names
    assert "pending_switch" not in names
    assert "stage_flow_progress" not in names


def test_roundtrip_default_state():
    s = PipelineState(conv_id="convD")
    restored = PipelineState.from_row(_row_from_state(s))
    for spec in _FIELD_SPECS:
        name = spec[0]
        assert getattr(restored, name) == getattr(s, name), f"默认字段 {name} round-trip 不一致"


def test_old_db_missing_optional_columns():
    """旧库无 turn_done/requirement_confirmed/cache_* 列 → 读侧用默认值，不炸。"""
    s = PipelineState(conv_id="old")
    cols = [c for _, c, *_ in _FIELD_SPECS if c not in ("turn_done", "requirement_confirmed", "cache_hit_total", "cache_miss_total")]
    row_all = s.to_row()
    values = [v for v, (_, c, *_rest) in zip(row_all, _FIELD_SPECS) if c in cols]
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cols_sql = ",".join(f"? AS {c}" for c in cols)
    cur = conn.execute(f"SELECT {cols_sql}", values)
    restored = PipelineState.from_row(cur.fetchone())
    assert restored.turn_done is False
    assert restored.requirement_confirmed is False
    assert restored.cache_hit_total == 0
    assert restored.cache_miss_total == 0
    assert restored.conv_id == "old"


def test_verdicts_legacy_single_dict():
    """旧单值 dict 列 → 兼容为 [dict]。"""
    s = _make_state()
    values = list(s.to_row())
    idx = _COLUMNS.index("deliver_review_verdict")
    values[idx] = '{"verdict": "pass"}'
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_TABLE_SQL)
    conn.execute(_INSERT_SQL, list(values) + [0])
    row = conn.execute("SELECT * FROM pipeline_state WHERE conv_id = ?", (s.conv_id,)).fetchone()
    restored = PipelineState.from_row(row)
    assert restored.deliver_review_verdicts == [{"verdict": "pass"}]


def test_reset_for_new_turn():
    s = _make_state()
    s.reset_for_new_turn()
    
    assert s.turn_done is False
    assert s.requirement_confirmed is False
    assert s.gate is None
    assert s.confirm_kind == "plan"
    assert s.need_split is False
    
    assert s.plan_list == [{"id": 1, "name": "调研", "goal": "g"}, {"id": 2, "name": "实施", "goal": "g2"}]
    assert s.requirement == "用户需求描述"
    assert s.test_list == []
    assert s.test_results == []
    assert s.test_loop_count == 0
    
    assert s.requirement_confirm == {"confirmed": True, "notes": "补充"}
    assert s.plan_review_verdicts == []
    assert s.deliver_review_verdicts == []
    assert s.review_counter == {}
    assert s.deliverables == []
    assert s.idempotency_map == {}
    assert s.stop_requested is False
    assert s.stop_reason is None
    assert s.abort_reason is None
    assert s.last_handoff == ""
    assert s.revision_prompt == ""
    assert s.memory_proposal_prompt == ""
    assert s.memory_proposal_suppressed is False
    
    assert s.conv_id == "convX"
    assert s.mode == "collab"
    assert s.active_role == "expert"
    assert s.cost_total == 7.5
    assert s.anchor_stats == {"delegate": 3}
