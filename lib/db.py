"""MSSQL access via pymssql — pure-wheel install, no system ODBC driver needed."""

from __future__ import annotations

import os
import re
from contextlib import contextmanager

import pymssql
from dotenv import load_dotenv

load_dotenv()


_QMARK_OUTSIDE_STRINGS = re.compile(r"'(?:[^']|'')*'|(\?)", re.DOTALL)


def _qmark_to_pyformat(sql: str) -> str:
    """Translate pyodbc-style `?` placeholders to pymssql `%s`, skipping single-quoted strings."""
    def repl(m: re.Match) -> str:
        return "%s" if m.group(1) else m.group(0)
    return _QMARK_OUTSIDE_STRINGS.sub(repl, sql)


def _conn_kwargs() -> dict:
    server = os.environ["MSSQL_SERVER"].strip()
    port = None
    if "," in server:
        server, port_str = server.split(",", 1)
        port = int(port_str.strip())
    kwargs = dict(
        server=server.strip(),
        user=os.environ["MSSQL_USER"],
        password=os.environ["MSSQL_PASSWORD"],
        database=os.environ["MSSQL_DATABASE"],
        login_timeout=15,
        timeout=120,
    )
    if port:
        kwargs["port"] = port
    return kwargs


@contextmanager
def conn():
    c = pymssql.connect(**_conn_kwargs())
    try:
        yield c
    finally:
        c.close()


def _rows_as_dicts(cur):
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def exec_sql(sql: str, params: tuple = (), fetch: bool = False):
    with conn() as c:
        cur = c.cursor()
        if params:
            cur.execute(_qmark_to_pyformat(sql), tuple(params))
        else:
            cur.execute(sql)
        rows = _rows_as_dicts(cur) if fetch else None
        c.commit()
        return rows


def executemany(sql: str, seq_of_params):
    with conn() as c:
        cur = c.cursor()
        cur.executemany(_qmark_to_pyformat(sql), [tuple(p) for p in seq_of_params])
        c.commit()


def ping() -> str:
    rows = exec_sql("SELECT @@VERSION AS v", fetch=True)
    return rows[0]["v"] if rows else ""
