"""JARVIS database plugin with mandatory approval for SQL mutations."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from core import outcome
from core.gated import gate


PLUGIN = {
    "name": "database",
    "description": "Run SQL queries against SQLite (default) or PostgreSQL/MySQL. Actions: query, tables, schema.",
    "brief": "Database: run SQL queries (SQLite/Postgres/MySQL).",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "query|tables|schema"},
            "sql": {"type": "STRING", "description": "SQL query (query)."},
            "db_path": {"type": "STRING", "description": "SQLite db path (default: memory/data.db)."},
            "connection_string": {"type": "STRING", "description": "Postgres/MySQL connection string (optional)."},
            "table": {"type": "STRING", "description": "Table name (schema)."},
        },
        "required": ["action"],
    },
    "tier": "extra",
}

DATA_DIR = Path(__file__).resolve().parents[1] / "memory"

# SQLite authorizer callbacks expose function names separately from read/write
# opcodes. Only deterministic, side-effect-free built-ins are accepted.
_SAFE_SQL_FUNCTIONS = {
    "abs", "avg", "char", "coalesce", "concat", "concat_ws", "count",
    "date", "datetime", "glob", "group_concat", "hex", "ifnull", "iif",
    "instr", "julianday", "length", "like", "likelihood", "likely",
    "lower", "ltrim", "max", "min", "nullif", "printf", "quote",
    "replace", "round", "rtrim", "sign", "soundex", "sqlite_source_id",
    "sqlite_version", "substr", "substring", "sum", "time", "total",
    "trim", "typeof", "unicode", "upper", "zeroblob",
}
_READ_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    getattr(sqlite3, "SQLITE_RECURSIVE", -1),
}


def _inside_data_dir(path: Path) -> bool:
    """Resolve symlinks before deciding whether a database is app-owned."""
    try:
        path.resolve().relative_to(DATA_DIR.resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _sqlite_authorizer(state):
    def authorize(action, arg1, arg2, database, trigger):
        if action == sqlite3.SQLITE_FUNCTION:
            function = (arg2 or arg1 or "").lower()
            if function not in _SAFE_SQL_FUNCTIONS:
                state["forbidden"] = function or "unknown"
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in _READ_ACTIONS:
            return sqlite3.SQLITE_OK
        state["write_attempt"] = True
        return sqlite3.SQLITE_DENY
    return authorize


def _sqlite_read(db_path: str, sql: str, state):
    conn = sqlite3.connect(db_path)
    try:
        conn.set_authorizer(_sqlite_authorizer(state))
        cur = conn.cursor()
        cur.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [dict(zip(cols, row)) for row in cur.fetchmany(50)]
        return outcome.done(
            "database", note=json.dumps(rows, default=str)[:4000],
            rows=rows, columns=cols,
        )
    finally:
        conn.close()


def _sqlite_write(db_path: str, sql: str):
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(sql)
        affected = cur.rowcount
        conn.commit()
        return outcome.done("database", note=f"{affected} rows affected")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _remote_query(conn_str: str, sql: str):
    import sqlalchemy
    engine = sqlalchemy.create_engine(conn_str)
    try:
        with engine.begin() as conn:
            result = conn.execute(sqlalchemy.text(sql))
            cols = list(result.keys()) if result.returns_rows else []
            rows = [dict(row._mapping) for row in result.fetchmany(50)] if result.returns_rows else []
            return outcome.done(
                "database", note=json.dumps(rows, default=str)[:4000],
                rows=rows, columns=cols,
            )
    finally:
        engine.dispose()


def _run_sqlite(params: dict, action: str, db_path: Path) -> str:
    db_path = str(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        if action == "tables":
            rows = [r[0] for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()]
            return outcome.done("database", note="\n".join(rows) or "no tables", tables=rows)
        if action == "schema":
            table = str(params.get("table") or "")
            if "\x00" in table:
                return outcome.failed("database", "invalid table name")
            quoted = '"' + table.replace('"', '""') + '"'
            rows = [f"{r[1]}: {r[2]}" for r in cur.execute(
                f"PRAGMA table_info({quoted})"
            ).fetchall()]
            return outcome.done("database", note="\n".join(rows), columns=rows)
    finally:
        conn.close()

    sql = str(params.get("sql") or "").strip()
    if not sql:
        return outcome.failed("database", "sql required")
    state = {"write_attempt": False, "forbidden": ""}
    try:
        return _sqlite_read(db_path, sql, state)
    except sqlite3.DatabaseError as exc:
        if state["forbidden"]:
            return outcome.failed(
                "database", f"SQLite function '{state['forbidden']}' is not allowed"
            )
        # The read-only authorizer denies mutations before they execute.
        if "not authorized" not in str(exc).lower():
            raise
        return gate(
            "database_sqlite_write", "Modify local SQLite database",
            f"Database: {Path(db_path).name}\nSQL: {sql}",
            lambda: _sqlite_write(db_path, sql),
        )


def run(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action") or "").strip().lower()
    db_path = Path(params.get("db_path") or (DATA_DIR / "data.db")).expanduser()
    conn_str = str(params.get("connection_string") or "")

    if action not in {"query", "tables", "schema"}:
        return outcome.failed("database", "action must be query, tables, or schema")

    try:
        if conn_str:
            import sqlalchemy
            engine = sqlalchemy.create_engine(conn_str)
            try:
                with engine.connect() as conn:
                    if action == "tables":
                        rows = [r[0] for r in conn.execute(sqlalchemy.text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema='public'"
                        ))]
                        return outcome.done("database", note="\n".join(rows) or "no tables", tables=rows)
                    if action == "schema":
                        table = str(params.get("table") or "")
                        rows = [f"{r[0]}: {r[1]}" for r in conn.execute(
                            sqlalchemy.text(
                                "SELECT column_name, data_type FROM information_schema.columns "
                                "WHERE table_name=:table_name"
                            ), {"table_name": table}
                        )]
                        return outcome.done("database", note="\n".join(rows), columns=rows)
            finally:
                engine.dispose()

            sql = str(params.get("sql") or "").strip()
            if not sql:
                return outcome.failed("database", "sql required")
            return gate(
                "database_remote_sql", "Execute remote database SQL",
                f"Remote database operation\nSQL: {sql}",
                lambda: _remote_query(conn_str, sql),
            )

        resolved_db = db_path.resolve()
        if not _inside_data_dir(resolved_db):
            return gate(
                "database_external_path", "Access external SQLite database",
                f"Database path: {resolved_db}",
                lambda: _run_sqlite(params, action, resolved_db),
            )
        return _run_sqlite(params, action, resolved_db)
    except ImportError:
        return outcome.failed("database", "sqlalchemy not installed")
    except Exception as exc:
        return outcome.failed("database", str(exc))
