"""预留数据库类型：可在设置中新建，连接时明确提示暂未支持。"""

from backend.db.base import DBDriver, DBError


class _UnsupportedDriver(DBDriver):
    implemented = False

    def _reject(self) -> None:
        raise DBError(f"{self.label} 暂未支持，当前版本仅实现了 MySQL 连接")

    def test_connection(self, conn: dict) -> dict:
        self._reject()

    def list_tables(self, conn: dict, limit: int = 500) -> list:
        self._reject()

    def describe_table(self, conn: dict, table: str) -> dict:
        self._reject()

    def query(self, conn: dict, statement: str, params: list | None, max_rows: int):
        self._reject()


class PostgreSQLDriver(_UnsupportedDriver):
    type = "postgresql"
    label = "PostgreSQL"


class OracleDriver(_UnsupportedDriver):
    type = "oracle"
    label = "Oracle"


class RedisDriver(_UnsupportedDriver):
    type = "redis"
    label = "Redis"


class MongoDBDriver(_UnsupportedDriver):
    type = "mongodb"
    label = "MongoDB"


PLACEHOLDER_DRIVERS = (
    PostgreSQLDriver(),
    OracleDriver(),
    RedisDriver(),
    MongoDBDriver(),
)
