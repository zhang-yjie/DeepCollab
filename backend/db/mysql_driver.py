"""MySQL 只读驱动（pymysql）：连接即置会话只读，查询受行数与时长约束。"""

import logging
import time

from backend.db.base import DBDriver, DBError, QueryResult, jsonable
from backend.db.readonly import check_readonly_sql

logger = logging.getLogger(__name__)

_DEFAULT_PORT = 3306
_DEFAULT_MAX_ROWS = 200
_MAX_MAX_ROWS = 5000
_DEFAULT_TIMEOUT_S = 15
_MAX_TIMEOUT_S = 300


def _clamp(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _err_text(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    return text[:300]


def _connect(conn: dict):
    try:
        import pymysql
    except ImportError as exc:
        raise DBError("缺少 pymysql 依赖，请先安装：pip install pymysql") from exc
    timeout = _clamp(conn.get("timeout_s"), _DEFAULT_TIMEOUT_S, 1, _MAX_TIMEOUT_S)
    kwargs = {
        "host": str(conn.get("host") or "127.0.0.1"),
        "port": _clamp(conn.get("port"), _DEFAULT_PORT, 1, 65535),
        "user": str(conn.get("user") or ""),
        "password": str(conn.get("password") or ""),
        "charset": str(conn.get("charset") or "utf8mb4"),
        "connect_timeout": min(10, timeout),
        "read_timeout": timeout,
        "write_timeout": timeout,
        "autocommit": True,
    }
    database = str(conn.get("database") or "").strip()
    if database:
        kwargs["database"] = database
    try:
        return pymysql.connect(**kwargs)
    except Exception as exc:
        raise DBError(f"连接失败: {_err_text(exc)}") from exc


def _open_readonly(conn: dict):
    client = _connect(conn)
    timeout = _clamp(conn.get("timeout_s"), _DEFAULT_TIMEOUT_S, 1, _MAX_TIMEOUT_S)
    try:
        cur = client.cursor()
        try:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        except Exception as exc:
            logger.warning("MySQL 会话只读设置失败（仅依赖 SQL 审查层）: %s", _err_text(exc))
        try:
            cur.execute(f"SET SESSION max_execution_time = {timeout * 1000}")
        except Exception:
            pass
        cur.close()
    except Exception:
        client.close()
        raise
    return client


class MySQLDriver(DBDriver):
    type = "mysql"
    label = "MySQL"

    def test_connection(self, conn: dict) -> dict:
        started = time.perf_counter()
        result = self.query(
            conn,
            "SELECT VERSION() AS version, DATABASE() AS db, CURRENT_USER() AS account",
            None,
            5,
        )
        info = dict(zip(result.columns, result.rows[0])) if result.rows else {}
        return {
            "ok": True,
            "version": str(info.get("version") or ""),
            "database": str(info.get("db") or ""),
            "account": str(info.get("account") or ""),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    def list_tables(self, conn: dict, limit: int = 500) -> list:
        cap = _clamp(limit, 500, 1, 2000)
        database = str(conn.get("database") or "").strip()
        if database:
            sql = (
                "SELECT TABLE_NAME AS name, TABLE_TYPE AS kind, "
                "TABLE_ROWS AS rows_estimate, TABLE_COMMENT AS comment "
                "FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
                "ORDER BY TABLE_NAME LIMIT %s"
            )
            params = [database, cap]
        else:
            sql = (
                "SELECT TABLE_SCHEMA AS db, TABLE_NAME AS name, TABLE_TYPE AS kind, "
                "TABLE_ROWS AS rows_estimate, TABLE_COMMENT AS comment "
                "FROM information_schema.TABLES ORDER BY TABLE_SCHEMA, TABLE_NAME LIMIT %s"
            )
            params = [cap]
        result = self.query(conn, sql, params, cap)
        return [dict(zip(result.columns, row)) for row in result.rows]

    def describe_table(self, conn: dict, table: str) -> dict:
        name = str(table or "").strip()
        if not name:
            raise DBError("表名不能为空")
        database = str(conn.get("database") or "").strip()
        if not database:
            raise DBError("该连接未指定数据库名，无法查看表结构（请在设置里填写数据库）")
        cols = self.query(
            conn,
            "SELECT COLUMN_NAME AS name, COLUMN_TYPE AS col_type, IS_NULLABLE AS nullable, "
            "COLUMN_KEY AS col_key, COLUMN_DEFAULT AS default_value, EXTRA AS extra, "
            "COLUMN_COMMENT AS comment FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION",
            [database, name],
            500,
        )
        idx = self.query(
            conn,
            "SELECT INDEX_NAME AS name, NON_UNIQUE AS non_unique, "
            "GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS idx_columns "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
            "GROUP BY INDEX_NAME, NON_UNIQUE",
            [database, name],
            200,
        )
        return {
            "database": database,
            "table": name,
            "columns": [dict(zip(cols.columns, row)) for row in cols.rows],
            "indexes": [dict(zip(idx.columns, row)) for row in idx.rows],
        }

    def query(self, conn: dict, statement: str, params: list | None, max_rows: int) -> QueryResult:
        sql = check_readonly_sql(statement)
        cap = _clamp(max_rows, _DEFAULT_MAX_ROWS, 1, _MAX_MAX_ROWS)
        started = time.perf_counter()
        client = _open_readonly(conn)
        try:
            cur = client.cursor()
            try:
                cur.execute(sql, list(params) if params else None)
                if cur.description is None:
                    return QueryResult(
                        elapsed_ms=int((time.perf_counter() - started) * 1000),
                        statement=sql,
                    )
                columns = [str(d[0]) for d in cur.description]
                fetched = cur.fetchmany(cap + 1)
                rows = [[jsonable(v) for v in row] for row in fetched[:cap]]
                return QueryResult(
                    columns=columns,
                    rows=rows,
                    truncated=len(fetched) > cap,
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    statement=sql,
                )
            finally:
                cur.close()
        except DBError:
            raise
        except Exception as exc:
            raise DBError(f"查询失败: {_err_text(exc)}") from exc
        finally:
            try:
                client.close()
            except Exception:
                pass
