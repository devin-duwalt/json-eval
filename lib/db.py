import os
from contextlib import contextmanager
import pyodbc
from dotenv import load_dotenv

load_dotenv()


def _driver() -> str:
    for pref in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server", "SQL Server"):
        if pref in pyodbc.drivers():
            return pref
    raise RuntimeError(f"No SQL Server ODBC driver installed. Have: {pyodbc.drivers()}")


def _conn_str() -> str:
    parts = [
        f"DRIVER={{{_driver()}}}",
        f"SERVER={os.environ['MSSQL_SERVER']}",
        f"DATABASE={os.environ['MSSQL_DATABASE']}",
        f"UID={os.environ['MSSQL_USER']}",
        f"PWD={os.environ['MSSQL_PASSWORD']}",
        "Encrypt=no",
        "TrustServerCertificate=yes",
        "Connection Timeout=15",
    ]
    return ";".join(parts) + ";"


@contextmanager
def conn():
    c = pyodbc.connect(_conn_str(), timeout=15, autocommit=False)
    try:
        yield c
    finally:
        c.close()


def _rows_as_dicts(cur):
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def exec_sql(sql: str, params: tuple = (), fetch: bool = False):
    with conn() as c:
        cur = c.cursor()
        cur.execute(sql, params)
        rows = _rows_as_dicts(cur) if fetch else None
        c.commit()
        return rows


def executemany(sql: str, seq_of_params):
    with conn() as c:
        cur = c.cursor()
        cur.fast_executemany = True
        cur.executemany(sql, list(seq_of_params))
        c.commit()


def ping() -> str:
    rows = exec_sql("SELECT @@VERSION AS v", fetch=True)
    return rows[0]["v"] if rows else ""
