# -*- coding: utf-8 -*-
import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.config import (
    DEFAULT_CONFIG,
    _ensure_databases_defaults,
    _merge_db_connections,
    load_config,
)
from backend.db import DBError, QueryResult, check_readonly_sql, get_driver, list_driver_types
from backend.tools import MAIN_TOOLSET, tool_registry
from backend.tools.database_tools import (
    DbConnectionsTool, DbQueryTool, DbSchemaTool, database_prompt_block,
)

ALLOWED_SQL = [
    "SELECT 1",
    "select id, name from users where id = 1 limit 10",
    "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
    "SHOW TABLES",
    "DESC users",
    "EXPLAIN SELECT * FROM users",
    "SELECT * FROM `update`",
    "SELECT * FROM t WHERE name = 'delete from users'",
    "SELECT /* drop table x */ 1",
    "SELECT 1 -- 注释里的 delete",
    "SELECT * FROM t;",
    "-- drop table t\nSELECT 1",
]

DENIED_SQL = [
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET a = 1",
    "DELETE FROM t",
    "DROP TABLE t",
    "TRUNCATE TABLE t",
    "ALTER TABLE t ADD c INT",
    "GRANT ALL ON *.* TO x",
    "CALL proc()",
    "SELECT * FROM t; DROP TABLE t",
    "SELECT 1; SELECT 2",
    "/*!50000 DROP TABLE t */",
    "SELECT * FROM t INTO OUTFILE '/tmp/x'",
    "SELECT * FROM t FOR UPDATE",
    "SELECT * FROM t LOCK IN SHARE MODE",
    "SET @a = 1",
    "USE mysql",
    "SELECT LOAD_FILE('/etc/passwd')",
    "SELECT SLEEP(10)",
    "  ",
    "SELECT 'unclosed",
]

CONN_A = {
    "id": "c1", "name": "生产只读", "type": "mysql", "host": "10.0.0.1", "port": 3306,
    "user": "reader", "password": "super-secret-pw", "database": "app",
    "charset": "utf8mb4", "max_rows": 100, "timeout_s": 10,
    "readonly": True, "enabled": True,
}
CONN_B = {**CONN_A, "id": "c2", "name": "日志库", "database": "log"}
CFG = {"databases": {"connections": [CONN_A, CONN_B], "max_rows": 200, "timeout_s": 15}}


@pytest.mark.parametrize("sql", ALLOWED_SQL)
def test_readonly_guard_allows_read_statements(sql):
    assert check_readonly_sql(sql).strip() == sql.strip()


@pytest.mark.parametrize("sql", DENIED_SQL)
def test_readonly_guard_rejects_write_and_bypass(sql):
    with pytest.raises(DBError):
        check_readonly_sql(sql)


def test_driver_registry_has_mysql_and_reserved_types():
    types = {t["type"]: t for t in list_driver_types()}
    assert types["mysql"]["implemented"] is True
    for reserved in ("postgresql", "oracle", "redis", "mongodb"):
        assert types[reserved]["implemented"] is False
    assert get_driver("mysql").label == "MySQL"
    assert get_driver("sqlite") is None
    with pytest.raises(DBError):
        get_driver("redis").test_connection({"host": "127.0.0.1"})


def test_database_tools_registered_readonly_and_visible_to_main():
    for name in ("db_connections", "db_schema", "db_query"):
        tool = tool_registry.get(name)
        assert tool is not None
        assert name in MAIN_TOOLSET
        assert tool.permissions == {"read"}
    from backend.tools.base import strip_tool_prefix

    names = [strip_tool_prefix(s["function"]["name"]) for s in tool_registry.list_openai_schemas()]
    assert {"db_connections", "db_schema", "db_query"} <= set(names)


def test_db_connections_lists_without_password():
    result = asyncio.run(DbConnectionsTool().execute(__config__=CFG))
    assert result.success
    assert len(result.data) == 2
    assert result.data[0]["name"] == "生产只读"
    assert "password" not in json.dumps(result.data, ensure_ascii=False)
    assert "super-secret-pw" not in json.dumps(result.data, ensure_ascii=False)


def test_db_connections_empty_config():
    result = asyncio.run(DbConnectionsTool().execute(__config__={}))
    assert result.success
    assert result.data == []
    assert "尚未配置" in result.message


def test_db_query_without_config_returns_error():
    result = asyncio.run(DbQueryTool().execute(sql="SELECT 1", __config__={}))
    assert result.success is False
    assert "尚未配置" in result.message


def test_db_query_requires_connection_when_multiple(monkeypatch):
    result = asyncio.run(DbQueryTool().execute(sql="SELECT 1", __config__=CFG))
    assert result.success is False
    assert "请用 connection 参数指定连接名" in result.message


def test_db_query_unknown_connection_lists_available(monkeypatch):
    result = asyncio.run(DbQueryTool().execute(sql="SELECT 1", connection="不存在", __config__=CFG))
    assert result.success is False
    assert "未找到" in result.message
    assert "生产只读" in result.message and "日志库" in result.message


def test_db_query_returns_rows_and_truncation_flag(monkeypatch):
    import backend.tools.database_tools as dt

    class FakeDriver:
        implemented = True
        label = "MySQL"

        def __init__(self):
            self.calls = []

        def query(self, conn, statement, params, max_rows):
            self.calls.append((statement, params, max_rows))
            return QueryResult(columns=["id"], rows=[[1], [2]], truncated=True,
                               elapsed_ms=7, statement=statement)

    fake = FakeDriver()
    monkeypatch.setattr(dt, "get_driver", lambda t: fake)
    result = asyncio.run(DbQueryTool().execute(
        sql="SELECT id FROM t", connection="生产只读", max_rows=50, __config__=CFG))
    assert result.success
    assert result.data["row_count"] == 2
    assert result.data["truncated"] is True
    assert result.data["connection"] == "生产只读"
    assert "截断" in result.message
    assert fake.calls[0][2] == 50


def test_db_query_maps_driver_error_to_tool_failure(monkeypatch):
    import backend.tools.database_tools as dt

    class FakeDriver:
        implemented = True
        label = "MySQL"

        def query(self, conn, statement, params, max_rows):
            raise DBError("只读模式禁止 DELETE（写操作或锁语句）")

    monkeypatch.setattr(dt, "get_driver", lambda t: FakeDriver())
    result = asyncio.run(DbQueryTool().execute(
        sql="DELETE FROM t", connection="生产只读", __config__=CFG))
    assert result.success is False
    assert "只读模式禁止" in result.message


def test_db_schema_lists_tables_and_describes(monkeypatch):
    import backend.tools.database_tools as dt

    class FakeDriver:
        implemented = True
        label = "MySQL"

        def list_tables(self, conn, limit):
            return [{"name": "users"}, {"name": "orders"}]

        def describe_table(self, conn, table):
            return {"database": "app", "table": table,
                    "columns": [{"name": "id"}, {"name": "name"}],
                    "indexes": [{"name": "PRIMARY"}]}

    monkeypatch.setattr(dt, "get_driver", lambda t: FakeDriver())
    listed = asyncio.run(DbSchemaTool().execute(connection="生产只读", __config__=CFG))
    assert listed.success and len(listed.data) == 2
    described = asyncio.run(DbSchemaTool().execute(
        connection="生产只读", table="users", __config__=CFG))
    assert described.success
    assert "2 列" in described.message and "1 个索引" in described.message


def test_ensure_databases_defaults_normalizes_and_drops_invalid():
    merged = {"databases": {"connections": [
        {"id": "a", "type": "MYSQL", "name": "库A"},
        {"id": "a", "name": "重复"},
        {"name": "无 id"},
        {"id": "b", "type": "redis"},
        "bad",
    ]}}
    _ensure_databases_defaults(merged)
    conns = merged["databases"]["connections"]
    assert len(conns) == 2
    assert conns[0]["type"] == "mysql" and conns[0]["port"] == 3306
    assert conns[0]["charset"] == "utf8mb4"
    assert conns[0]["readonly"] is True and conns[0]["enabled"] is True
    assert conns[1]["port"] == 6379
    assert merged["databases"]["max_rows"] == DEFAULT_CONFIG["databases"]["max_rows"]

    broken = {"databases": "oops"}
    _ensure_databases_defaults(broken)
    assert broken["databases"]["connections"] == []


def test_merge_db_connections_keeps_secret():
    existing = [{"id": "a", "password": "real-pw", "database": "old"}]
    merged = _merge_db_connections(existing, [
        {"id": "a", "password": "", "database": "new"},
    ])
    assert len(merged) == 1
    assert merged[0]["password"] == "real-pw"
    assert merged[0]["database"] == "new"

    masked = _merge_db_connections(existing, [{"id": "a", "password": "****l-pw"}])
    assert masked[0]["password"] == "real-pw"

    replaced = _merge_db_connections(existing, [{"id": "a", "password": "brand-new"}])
    assert replaced[0]["password"] == "brand-new"

    kept = _merge_db_connections(existing, [{"id": "b", "password": "x"}])
    assert {c["id"] for c in kept} == {"a", "b"}

    fresh = _merge_db_connections([], [{"id": "c", "password": "****t-pw"}])
    assert fresh[0]["password"] == ""


def test_config_api_masks_password_and_keeps_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    from backend.main import api_config_get, api_config_put

    created = asyncio.run(api_config_put({"databases": {"connections": [
        {"name": "本地库", "type": "mysql", "host": "127.0.0.1", "port": 3306,
         "user": "reader", "password": "super-secret-pw", "database": "app"},
    ], "max_rows": 300}}))
    assert created["ok"] is True
    conn = created["config"]["databases"]["connections"][0]
    assert conn["id"].startswith("db-")
    assert conn["password"] == "****t-pw"
    assert "super-secret-pw" not in json.dumps(created["config"], ensure_ascii=False)
    assert created["config"]["databases"]["max_rows"] == 300
    types = {t["type"]: t for t in created["config"]["databases"]["types"]}
    assert types["mysql"]["implemented"] is True

    disk = load_config()["databases"]["connections"][0]
    assert disk["password"] == "super-secret-pw"

    asyncio.run(api_config_put({"databases": {"connections": [{**conn, "password": ""}]}}))
    assert load_config()["databases"]["connections"][0]["password"] == "super-secret-pw"

    asyncio.run(api_config_put({"databases": {"connections": [
        {**conn, "password": "****t-pw", "database": "app2"}]}}))
    disk2 = load_config()["databases"]["connections"][0]
    assert disk2["password"] == "super-secret-pw"
    assert disk2["database"] == "app2"

    deleted = asyncio.run(api_config_put({
        "databases": {"deleted_connections": [conn["id"]]}}))
    assert deleted["ok"] is True
    assert load_config()["databases"]["connections"] == []

    empty = asyncio.run(api_config_get())
    assert empty["databases"]["connections"] == []


def test_database_test_endpoint_rejects_unsupported_and_missing_host(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    from backend.main import api_database_test

    unsupported = asyncio.run(api_database_test({"type": "mongodb", "host": "10.0.0.9"}))
    assert unsupported["ok"] is False
    assert "暂未支持" in unsupported["message"]

    no_host = asyncio.run(api_database_test({"type": "mysql", "host": "  "}))
    assert no_host["ok"] is False
    assert "主机地址" in no_host["message"]


def test_database_test_endpoint_success_and_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    from backend.db.mysql_driver import MySQLDriver
    from backend.main import api_database_test

    monkeypatch.setattr(MySQLDriver, "test_connection", lambda self, conn: {
        "ok": True, "version": "8.0.36", "database": "app",
        "account": "reader@localhost", "elapsed_ms": 4,
    })
    ok = asyncio.run(api_database_test({
        "type": "mysql", "host": "127.0.0.1", "user": "reader", "password": "p"}))
    assert ok["ok"] is True
    assert ok["version"] == "8.0.36"
    assert ok["message"] == "连接成功"

    def boom(self, conn):
        raise DBError("连接失败: (2003, \"Can't connect to MySQL server\")")

    monkeypatch.setattr(MySQLDriver, "test_connection", boom)
    failed = asyncio.run(api_database_test({"type": "mysql", "host": "127.0.0.1"}))
    assert failed["ok"] is False
    assert "连接失败" in failed["message"]


def test_database_prompt_block_lists_enabled_connections_without_secrets():
    block = database_prompt_block(CFG)
    assert "## 数据库连接" in block
    assert "生产只读" in block and "日志库" in block
    assert "MySQL" in block and "10.0.0.1:3306" in block
    assert "db_query" in block
    assert "super-secret-pw" not in block
    assert "reader" not in block


def test_database_prompt_block_empty_without_enabled_connections():
    assert database_prompt_block({}) == ""
    assert database_prompt_block({"databases": {"connections": []}}) == ""
    assert database_prompt_block(
        {"databases": {"connections": [{**CONN_A, "enabled": False}]}}) == ""
    block = database_prompt_block(
        {"databases": {"connections": [{**CONN_A, "enabled": False}, CONN_B]}})
    assert "日志库" in block and "生产只读" not in block


class _EmptyMemory:
    def get_recent_messages(self, conv_id, tail=40):
        return []


def _db_hint_msgs(monkeypatch, config):
    from backend.orchestration import fsm
    from backend.orchestration.fsm import FsmContext, build_messages

    for name in ("_inject_doc_front", "_inject_reading_notes", "_inject_memory_notes",
                 "_inject_source_index_hint", "_inject_platform_env_guide",
                 "_inject_apply_patch_reference"):
        monkeypatch.setattr(fsm, name, lambda *a, **k: "")
    ctx = FsmContext(websocket=None, memory=_EmptyMemory(), llm_manager=None,
                     config=config, conv_id="c1")
    msgs = build_messages(SimpleNamespace(plan_list=[], gate=None), ctx,
                          role="main", persona="host", solo=False)
    return [m for m in msgs if isinstance(m.get("content"), str)
            and "## 数据库连接" in m["content"]]


def test_build_messages_injects_database_hint(monkeypatch):
    hits = _db_hint_msgs(monkeypatch, CFG)
    assert len(hits) == 1
    assert hits[0]["role"] == "system"
    assert "日志库" in hits[0]["content"]
    assert _db_hint_msgs(monkeypatch, {}) == []


def test_stage_prompt_injects_database_block():
    from backend.collaboration import flow as F

    stage = F.StageSpec(id="s1", title="实施", role="worker", stage_type="task",
                        accept_role="expert", content="按规格实施", exit="输出结果")
    plain = F._system_prompt(SimpleNamespace(name="测试技能"), "# 说明", stage, [])
    assert "## 数据库连接" not in plain
    with_db = F._system_prompt(SimpleNamespace(name="测试技能"), "# 说明", stage, [],
                               config=CFG)
    assert "## 数据库连接" in with_db and "生产只读" in with_db
    no_enabled = F._system_prompt(SimpleNamespace(name="测试技能"), "# 说明", stage, [],
                                  config={"databases": {"connections": []}})
    assert "## 数据库连接" not in no_enabled
