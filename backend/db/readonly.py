"""SQL 只读审查：词法级剥离注释与字符串后校验语句类型，拒绝写操作与多语句。"""

import re

from backend.db.base import DBError

_STATEMENT_START_ALLOWED = frozenset(
    {"select", "with", "show", "desc", "describe", "explain", "table"}
)

_FORBIDDEN_WORDS = frozenset(
    {
        "insert", "update", "delete", "replace", "drop", "alter", "create",
        "truncate", "rename", "grant", "revoke", "call", "execute", "prepare",
        "deallocate", "handler", "load", "lock", "unlock", "outfile", "dumpfile",
        "into", "set", "use", "commit", "rollback", "savepoint", "analyze",
        "optimize", "repair", "shutdown", "kill", "flush", "reset", "purge",
        "load_file", "sleep", "benchmark", "get_lock", "release_lock",
        "release_all_locks", "master_pos_wait", "sys_exec", "sys_eval",
    }
)

_MAX_SQL_CHARS = 20000
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def _scrub(sql: str) -> str:
    """剥离注释/字符串/反引号标识符，仅保留结构性关键字，防绕过。"""
    out: list = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            if i + 2 < n and sql[i + 2] == "!":
                raise DBError("拒绝执行 MySQL 可执行注释（/*! ... */）")
            j = sql.find("*/", i + 2)
            if j < 0:
                raise DBError("SQL 注释未闭合")
            out.append(" ")
            i = j + 2
            continue
        if ch == "#":
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            out.append(" ")
            continue
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            out.append(" ")
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            closed = False
            while i < n:
                c = sql[i]
                if c == "\\" and i + 1 < n:
                    i += 2
                    continue
                if c == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise DBError("SQL 字符串未闭合")
            out.append(" ")
            continue
        if ch == "`":
            j = sql.find("`", i + 1)
            if j < 0:
                raise DBError("SQL 反引号标识符未闭合")
            out.append(" ident ")
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def check_readonly_sql(sql: str) -> str:
    """校验并返回原 SQL；不合规抛 DBError（只允许单条只读查询）。"""
    raw = str(sql or "").strip()
    if not raw:
        raise DBError("SQL 不能为空")
    if len(raw) > _MAX_SQL_CHARS:
        raise DBError(f"SQL 过长（上限 {_MAX_SQL_CHARS} 字符）")
    scrubbed = _scrub(raw)
    segments = [seg for seg in scrubbed.split(";") if seg.strip()]
    if not segments:
        raise DBError("SQL 不能为空")
    if len(segments) > 1:
        raise DBError("只允许单条语句，检测到多语句执行")
    body = segments[0]
    words = _WORD_RE.findall(body)
    if not words:
        raise DBError("无法识别的 SQL 语句")
    first = words[0].lower()
    if first not in _STATEMENT_START_ALLOWED:
        raise DBError(
            f"只读模式仅允许 SELECT/WITH/SHOW/DESC/EXPLAIN，检测到 {first.upper()}"
        )
    lowered = {w.lower() for w in words}
    for bad in sorted(lowered & _FORBIDDEN_WORDS):
        raise DBError(f"只读模式禁止 {bad.upper()}（写操作或锁语句）")
    return raw
