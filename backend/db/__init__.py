"""数据库只读访问层（设置 → 数据库）。"""

from backend.db.base import (
    DBDriver,
    DBError,
    QueryResult,
    get_driver,
    list_driver_types,
    register_driver,
)
from backend.db.readonly import check_readonly_sql

from backend.db.mysql_driver import MySQLDriver
from backend.db.placeholders import PLACEHOLDER_DRIVERS


def _register_builtin_drivers() -> None:
    register_driver(MySQLDriver())
    for driver in PLACEHOLDER_DRIVERS:
        register_driver(driver)


_register_builtin_drivers()

__all__ = [
    "DBDriver",
    "DBError",
    "QueryResult",
    "check_readonly_sql",
    "get_driver",
    "list_driver_types",
    "register_driver",
]
