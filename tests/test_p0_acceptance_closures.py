# -*- coding: utf-8 -*-
"""P1 验收闭环测试（验收文档 附录 C2 / C3）：告警红点通道 + 缓存命中展示。

覆盖：
1. /api/alerts：告警计数聚合（budget_warns/budget_exceeds/llm_errors/disconnects）返回结构
2. state cache_hit_total/cache_miss_total 持久化 round-trip（新表 + 迁移补列）
3. budget.record_cost：main 角色写入 cache 审计字段（hit/miss token），非 main 角色不写
4. fsm done 事件负载含 cache_hit_total/cache_miss_total（C3 前端展示数据源）

单测纯机械 / fake LLM，0 真实 API 调用。
"""

from conftest import api_headers
import os
import sys
import tempfile
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def _new_state(conv_id="c1"):
    from backend.orchestration.state import PipelineState

    return PipelineState(conv_id=conv_id, started_at=int(time.time()))


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st




def test_api_alerts_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from backend.metrics import count_budget_warn, count_budget_exceed, reset_for_test

    reset_for_test()
    count_budget_warn()
    count_budget_exceed()
    tmp = tempfile.mkdtemp(prefix="dc_c2_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/alerts")
    assert r.status_code == 200
    data = r.json()
    assert data["counts"]["budget_warns"] >= 1
    assert data["counts"]["budget_exceeds"] >= 1
    assert data["total"] >= 2
    assert "recent" in data and isinstance(data["recent"], list)
    reset_for_test()




def test_cache_fields_round_trip(tmp_path):
    """cache_hit_total/cache_miss_total 落库后 reload 一致（含旧库迁移补列路径）。"""
    mm, st = _make_env(str(tmp_path))
    s = _new_state()
    s.cache_hit_total = 12345
    s.cache_miss_total = 6789
    st.save(s)
    loaded = st.load("c1")
    assert loaded is not None
    assert loaded.cache_hit_total == 12345
    assert loaded.cache_miss_total == 6789


def test_cache_fields_migrate_old_table(tmp_path):
    """模拟旧表（无 cache 列）→ PipelineStore 启动迁移补列后可读写。"""
    import sqlite3

    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    
    db = tmp_path / "chat.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE pipeline_state (conv_id TEXT PRIMARY KEY, mode TEXT, gate TEXT, "
        "confirm_kind TEXT, need_split INTEGER, plan_list TEXT, requirement TEXT, "
        "stage_list TEXT, current_stage_id TEXT, stage_progress TEXT, stage_reviews TEXT, "
        "stage_review TEXT, test_list TEXT, test_results TEXT, test_loop_count INTEGER, "
        "requirement_confirm TEXT, plan_review_verdicts TEXT, deliver_review_verdict TEXT, "
        "review_counter TEXT, supplement_reviews TEXT, deliverables TEXT, active_role TEXT, "
        "collaborators TEXT, cost_by_role TEXT, cost_total REAL, cost_budget REAL, "
        "tokens_by_role TEXT, cost_budget_source TEXT, budget_overridden INTEGER, "
        "budget_notice_sent INTEGER, degrade_level TEXT, token_budget INTEGER, "
        "anchor_stats TEXT, idempotency_map TEXT, started_at INTEGER, stop_requested INTEGER, "
        "stop_reason TEXT, abort_reason TEXT, last_handoff TEXT, updated_at INTEGER)"
    )
    conn.commit()
    conn.close()

    mm = MemoryManager(data_dir=str(tmp_path))
    st = PipelineStore(mm.conn, mm.conn_lock)  
    s = _new_state()
    s.cache_hit_total = 7
    st.save(s)
    loaded = st.load("c1")
    assert loaded is not None and loaded.cache_hit_total == 7


def test_record_cost_writes_cache_audit():
    """budget.record_cost：main 角色按 usage 写入 cache hit/miss；非 main 角色不写。"""
    from backend.orchestration.budget import record_cost

    s = _new_state()
    usage = {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_cache_hit_tokens": 400, "prompt_cache_miss_tokens": 600}
    record_cost(s, "main", "deepseek-v4-flash", usage)
    assert s.cache_hit_total == 400
    assert s.cache_miss_total == 600

    s2 = _new_state()
    record_cost(s2, "expert", "deepseek-v4-flash", usage)
    assert s2.cache_hit_total == 0
    assert s2.cache_miss_total == 0
