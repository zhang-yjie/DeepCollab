"""数据库只读工具（设置 → 数据库连接）：列连接、看表结构、执行只读查询。"""

import asyncio

from backend.db import DBError, get_driver
from backend.tools.base import Tool, ToolResult

_DEFAULT_MAX_ROWS = 200
_MAX_MAX_ROWS = 5000
_DEFAULT_TABLE_LIMIT = 200
_MAX_TABLE_LIMIT = 2000


def _clamp(value, default: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(hi, n))


def _connections(config: dict) -> list:
    db = (config or {}).get("databases")
    conns = db.get("connections") if isinstance(db, dict) else None
    return [c for c in (conns or []) if isinstance(c, dict)]


def _public_view(conn: dict) -> dict:
    return {
        "id": conn.get("id"),
        "name": conn.get("name") or conn.get("id"),
        "type": conn.get("type"),
        "host": conn.get("host"),
        "port": conn.get("port"),
        "database": conn.get("database"),
        "readonly": conn.get("readonly") is not False,
        "enabled": conn.get("enabled") is not False,
    }


def _resolve_connection(config: dict, ref) -> dict:
    wanted = str(ref or "").strip()
    conns = [c for c in _connections(config) if c.get("enabled") is not False]
    if not conns:
        raise DBError("尚未配置可用的数据库连接，请到「设置 → 数据库」新建连接或启用已有连接")
    names = "、".join(str(c.get("name") or c.get("id")) for c in conns) or "（无）"
    if not wanted:
        if len(conns) == 1:
            return conns[0]
        raise DBError(f"请用 connection 参数指定连接名，可用连接：{names}")
    low = wanted.lower()
    for conn in conns:
        if str(conn.get("id") or "").lower() == low or str(conn.get("name") or "").lower() == low:
            return conn
    raise DBError(f"未找到启用的数据库连接「{wanted}」，可用连接：{names}")


def _require_driver(conn: dict):
    driver = get_driver(conn.get("type"))
    if driver is None:
        raise DBError(f"不支持的数据库类型：{conn.get('type')}")
    if not driver.implemented:
        raise DBError(f"{driver.label} 暂未支持，当前版本仅实现了 MySQL 连接")
    return driver


def database_prompt_block(config: dict) -> str:
    """已启用连接的能力提示块（无启用连接返回空串；不含口令与用户名）。"""
    conns = [c for c in _connections(config) if c.get("enabled") is not False]
    if not conns:
        return ""
    rows = []
    for conn in conns:
        view = _public_view(conn)
        driver = get_driver(view.get("type"))
        label = (driver.label if driver is not None and driver.label
                 else str(view.get("type") or "未知类型"))
        host = str(view.get("host") or "").strip()
        if view.get("port"):
            host = f"{host}:{view['port']}" if host else str(view["port"])
        meta = [label]
        if host:
            meta.append(host)
        meta.append(f"库：{view.get('database') or '未指定'}")
        rows.append(f"- {view.get('name') or view.get('id')}（{'，'.join(meta)}）")
    return (
        "## 数据库连接（用户在「设置 → 数据库」已配置并启用）\n"
        "你具备数据库只读查询能力，以下连接可直接查询，不必向用户索要连接信息：\n"
        + "\n".join(rows)
        + "\n用法：db_connections 确认连接名 → db_schema 查表与字段 → db_query 执行只读 SQL"
        "（仅放行 SELECT/WITH/SHOW/DESC/EXPLAIN，写操作、DDL、锁语句、多语句会被拒绝）。"
        "仅一个启用连接时 connection 参数可省略。"
    )


class DbConnectionsTool(Tool):
    name = "db_connections"
    description = (
        "列出「设置 → 数据库」中已配置的数据库连接（名称、类型、主机、库名、是否只读）。"
        "查询数据库前先用它确认可用的连接名。不会返回口令。"
    )
    parameters = {"type": "object", "properties": {}}

    async def execute(self, **kwargs) -> ToolResult:
        conns = _connections(kwargs.get("__config__") or {})
        if not conns:
            return ToolResult(
                success=True,
                message="尚未配置数据库连接，请到「设置 → 数据库」新建一条连接",
                data=[],
            )
        data = [_public_view(c) for c in conns]
        active = sum(1 for c in data if c["enabled"])
        return ToolResult(success=True, message=f"共 {len(data)} 个连接（启用 {active} 个）", data=data)


class DbSchemaTool(Tool):
    name = "db_schema"
    description = (
        "查看数据库结构：只给 connection 时列出该库所有表；再给 table 时返回该表的列定义与索引。"
        "写查询前用它确认表名与字段名，避免猜字段。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "connection": {"type": "string", "description": "连接名或 id；只有一个启用连接时可省略"},
            "table": {"type": "string", "description": "表名；省略则列出全部表"},
            "limit": {"type": "integer", "description": "列表模式下最多返回表数（默认 200，上限 2000）"},
        },
    }

    async def execute(self, **kwargs) -> ToolResult:
        config = kwargs.get("__config__") or {}
        try:
            conn = _resolve_connection(config, kwargs.get("connection"))
            driver = _require_driver(conn)
        except DBError as e:
            return ToolResult(success=False, message=str(e))
        table = str(kwargs.get("table") or "").strip()
        try:
            if table:
                data = await asyncio.to_thread(driver.describe_table, conn, table)
                cols = len(data.get("columns") or [])
                idx = len(data.get("indexes") or [])
                return ToolResult(
                    success=True,
                    message=f"表 {data.get('table')}：{cols} 列、{idx} 个索引",
                    data=data,
                )
            limit = _clamp(kwargs.get("limit"), _DEFAULT_TABLE_LIMIT, _MAX_TABLE_LIMIT)
            tables = await asyncio.to_thread(driver.list_tables, conn, limit)
            return ToolResult(
                success=True,
                message=f"连接「{_public_view(conn)['name']}」共 {len(tables)} 张表",
                data=tables,
            )
        except DBError as e:
            return ToolResult(success=False, message=str(e))
        except Exception as e:
            return ToolResult(success=False, message=f"读取表结构失败: {e}")


class DbQueryTool(Tool):
    name = "db_query"
    description = (
        "对已配置的数据库连接执行单条只读 SQL（仅 SELECT/WITH/SHOW/DESC/EXPLAIN），返回列名与行数据。"
        "写操作、DDL、锁语句与多语句会被拒绝。默认最多返回 200 行，超出会被截断并标注。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "单条只读 SQL，占位符用 %s"},
            "connection": {"type": "string", "description": "连接名或 id；只有一个启用连接时可省略"},
            "params": {
                "type": "array",
                "description": "按顺序绑定 %s 的参数（可选）",
                "items": {"type": ["string", "number", "boolean", "null"]},
            },
            "max_rows": {"type": "integer", "description": "最多返回行数（默认 200，上限 5000）"},
        },
        "required": ["sql"],
    }

    async def execute(self, **kwargs) -> ToolResult:
        config = kwargs.get("__config__") or {}
        sql = str(kwargs.get("sql") or "").strip()
        if not sql:
            return ToolResult(success=False, message="SQL 不能为空")
        try:
            conn = _resolve_connection(config, kwargs.get("connection"))
            driver = _require_driver(conn)
        except DBError as e:
            return ToolResult(success=False, message=str(e))
        params = kwargs.get("params")
        if params is not None and not isinstance(params, list):
            params = [params]
        default_rows = _clamp(conn.get("max_rows"), _DEFAULT_MAX_ROWS, _MAX_MAX_ROWS)
        cap = _clamp(kwargs.get("max_rows"), default_rows, _MAX_MAX_ROWS)
        try:
            result = await asyncio.to_thread(driver.query, conn, sql, params, cap)
        except DBError as e:
            return ToolResult(success=False, message=str(e))
        except Exception as e:
            return ToolResult(success=False, message=f"查询失败: {e}")
        payload = result.to_dict()
        payload["connection"] = _public_view(conn)["name"]
        note = f"返回 {payload['row_count']} 行，耗时 {result.elapsed_ms}ms"
        if result.truncated:
            note += f"（已达上限 {cap} 行，结果被截断，可加 LIMIT 或过滤条件收窄）"
        return ToolResult(success=True, message=note, data=payload)
