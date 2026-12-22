"""驱动抽象与注册表：新增数据库类型只需实现 DBDriver 并 register_driver。"""

from dataclasses import dataclass, field
from typing import Any


class DBError(Exception):
    """数据库访问错误（连接失败、SQL 被拒、执行异常）。"""


@dataclass
class QueryResult:
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    truncated: bool = False
    elapsed_ms: int = 0
    statement: str = ""

    def to_dict(self) -> dict:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "row_count": len(self.rows),
            "truncated": self.truncated,
            "elapsed_ms": self.elapsed_ms,
        }


class DBDriver:
    type: str = ""
    label: str = ""
    implemented: bool = True

    def test_connection(self, conn: dict) -> dict:
        raise NotImplementedError

    def list_tables(self, conn: dict, limit: int = 500) -> list:
        raise NotImplementedError

    def describe_table(self, conn: dict, table: str) -> dict:
        raise NotImplementedError

    def query(self, conn: dict, statement: str, params: list | None, max_rows: int) -> QueryResult:
        raise NotImplementedError


_DRIVERS: dict[str, DBDriver] = {}


def register_driver(driver: DBDriver) -> DBDriver:
    if not driver.type:
        raise ValueError("driver.type 不能为空")
    _DRIVERS[driver.type] = driver
    return driver


def get_driver(conn_type: str) -> DBDriver | None:
    return _DRIVERS.get(str(conn_type or "").strip().lower())


def list_driver_types() -> list:
    return [
        {"type": d.type, "label": d.label or d.type, "implemented": bool(d.implemented)}
        for d in _DRIVERS.values()
    ]


def jsonable(value: Any) -> Any:
    """把驱动返回值转成可 JSON 序列化的类型（Decimal/时间/bytes）。"""
    import datetime
    import decimal

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, decimal.Decimal):
        return format(value, "f")
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    return str(value)
