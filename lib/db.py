"""DuckDB access — single embedded file, no server. Path from DUCKDB_PATH env or vessels.duckdb."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import duckdb
from dotenv import load_dotenv

load_dotenv()


def db_path() -> str:
    p = os.environ.get("DUCKDB_PATH", "vessels.duckdb").strip()
    Path(p).parent.mkdir(parents=True, exist_ok=True) if os.path.dirname(p) else None
    return p


@contextmanager
def conn():
    c = duckdb.connect(db_path())
    try:
        yield c
    finally:
        c.close()


@contextmanager
def conn_readonly():
    c = duckdb.connect(db_path(), read_only=True)
    try:
        yield c
    finally:
        c.close()


def _rows_as_dicts(cur) -> list[dict]:
    if cur.description is None:
        return []
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def exec_sql(sql: str, params: tuple = (), fetch: bool = False):
    with conn() as c:
        cur = c.execute(sql, list(params)) if params else c.execute(sql)
        return _rows_as_dicts(cur) if fetch else None


def exec_readonly(sql: str, params: tuple = ()) -> tuple[list[str], list[dict]]:
    """Run a SELECT under a read_only=True connection. Any DDL/DML raises at the DB layer."""
    with conn_readonly() as c:
        cur = c.execute(sql, list(params)) if params else c.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [dict(zip(cols, r)) for r in cur.fetchall()] if cols else []
        return cols, rows


def executemany(sql: str, seq_of_params):
    with conn() as c:
        c.executemany(sql, [list(p) for p in seq_of_params])


def ping() -> str:
    rows = exec_sql("SELECT version() AS v", fetch=True)
    return f"DuckDB {rows[0]['v']} @ {db_path()}" if rows else ""
