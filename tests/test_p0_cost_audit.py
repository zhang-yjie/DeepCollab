# -*- coding: utf-8 -*-
"""第二批测试计划 #11：单成功任务成本口径脚本（scripts/cost_audit.py）自测（缺口 B1/P2）。

构造含成功/失败任务的库 → audit() 聚合断言：
- 单成功任务成本 = 成功任务总成本 ÷ 成功数（失败不计入分子）
- 失败任务成本/tokens 单独导出（计入分母口径可控）
- 成功/失败判定按 abort_reason（NULL=成功）
"""
import json
import os
import sqlite3
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)
sys.path.insert(0, os.path.join(BACKEND_ROOT, "scripts"))

from cost_audit import audit  # noqa: E402


def _make_db(tmp_path):
    db = str(tmp_path / "chat.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE pipeline_state (
            conv_id TEXT PRIMARY KEY, mode TEXT, cost_total REAL,
            tokens_by_role TEXT, abort_reason TEXT, started_at INTEGER)"""
    )
    
    conn.execute("INSERT INTO pipeline_state VALUES ('s1','solo',0.01,'{\"main\": 100}','',0)")
    conn.execute("INSERT INTO pipeline_state VALUES ('s2','solo',0.02,'{\"main\": 200}','',0)")
    
    conn.execute("INSERT INTO pipeline_state VALUES ('f1','solo',0.005,'{\"main\": 50}','llm_error',0)")
    
    conn.execute("INSERT INTO pipeline_state VALUES ('c1','collab',0.06,'{\"main\": 100, \"expert\": 400}',NULL,0)")
    conn.commit()
    conn.close()
    return db


def test_audit_success_cost_per_task(tmp_path):
    db = _make_db(tmp_path)
    r = audit(db)
    assert r["totals"]["tasks"] == 4
    assert r["totals"]["success"] == 3 and r["totals"]["failed"] == 1

    solo = r["modes"]["solo"]
    assert solo["success"] == 2 and solo["failed"] == 1
    
    assert solo["cost_per_success_yuan"] == 0.015
    assert solo["cost_failed_yuan"] == 0.005, "失败成本单独导出"
    assert solo["tokens_failed"] == 50, "失败 tokens 单独导出（计入分母可审计）"

    collab = r["modes"]["collab"]
    assert collab["success"] == 1 and collab["cost_per_success_yuan"] == 0.06
    
    assert r["failed_detail"] and r["failed_detail"][0]["conv_id"] == "f1"
    assert r["failed_detail"][0]["abort_reason"] == "llm_error"


def test_audit_empty_db(tmp_path):
    db = str(tmp_path / "empty.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE pipeline_state (
            conv_id TEXT PRIMARY KEY, mode TEXT, cost_total REAL,
            tokens_by_role TEXT, abort_reason TEXT, started_at INTEGER)"""
    )
    conn.close()
    r = audit(db)
    assert r["tasks"] == 0 and r["modes"] == {}
