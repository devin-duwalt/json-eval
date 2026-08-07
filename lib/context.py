"""Semantic context builder — deterministic, no LLM.

For each user table, capture: DDL, 3 sample rows, per-column stats (nulls, distinct, min/max for numeric).
Stored one row per table in _meta_semantic_context.
"""

from __future__ import annotations

import json

from . import db


META_TABLE = "_meta_semantic_context"


def ensure_meta_table():
    ddl = f"""
    IF OBJECT_ID('dbo.[{META_TABLE}]', 'U') IS NULL
    CREATE TABLE dbo.[{META_TABLE}] (
        table_name NVARCHAR(400) PRIMARY KEY,
        context NVARCHAR(MAX) NOT NULL,
        updated_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
    """
    db.exec_sql(ddl)


def _table_columns(table_name: str) -> list[dict]:
    return db.exec_sql(
        """
        SELECT c.name AS column_name, t.name AS data_type, c.is_nullable
        FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(?)
        ORDER BY c.column_id
        """,
        (f"dbo.[{table_name}]",),
        fetch=True,
    ) or []


def _sample_rows(table_name: str, n: int = 3) -> list[dict]:
    return db.exec_sql(f"SELECT TOP {n} * FROM dbo.[{table_name}]", fetch=True) or []


def _row_count(table_name: str) -> int:
    r = db.exec_sql(f"SELECT COUNT(*) AS c FROM dbo.[{table_name}]", fetch=True)
    return r[0]["c"] if r else 0


def _looks_like_json(sample_values: list) -> bool:
    non_empty = [v for v in sample_values if isinstance(v, str) and v.strip()]
    if not non_empty:
        return False
    try_parse = 0
    for v in non_empty[:3]:
        s = v.lstrip()
        if s.startswith("[") or s.startswith("{"):
            try:
                json.loads(v)
                try_parse += 1
            except Exception:
                pass
    return try_parse == len(non_empty[:3]) and try_parse > 0


def build_context(table_name: str) -> str:
    cols = _table_columns(table_name)
    rows = _sample_rows(table_name, 3)
    n = _row_count(table_name)

    per_col_samples: dict[str, list] = {c["column_name"]: [] for c in cols}
    for r in rows:
        for k, v in r.items():
            if k in per_col_samples:
                per_col_samples[k].append(v)

    lines = []
    lines.append(f"TABLE: dbo.[{table_name}]")
    lines.append(f"ROW_COUNT: {n}")
    lines.append("COLUMNS:")
    for c in cols:
        nn = "NULL" if c["is_nullable"] else "NOT NULL"
        note = ""
        if c["data_type"].lower() in ("nvarchar", "varchar", "text") and _looks_like_json(per_col_samples.get(c["column_name"], [])):
            child = f"{table_name}_{c['column_name']}"
            note = f"  -- JSON blob; if flattened child table dbo.[{child}] exists in catalog, query THAT instead of parsing this"
        lines.append(f"  - [{c['column_name']}] {c['data_type'].upper()} {nn}{note}")
    return "\n".join(lines)


def upsert_context(table_name: str) -> None:
    ctx = build_context(table_name)
    db.exec_sql(
        f"""
        MERGE dbo.[{META_TABLE}] AS tgt
        USING (SELECT ? AS table_name, ? AS context) AS src
        ON tgt.table_name = src.table_name
        WHEN MATCHED THEN UPDATE SET context = src.context, updated_at = SYSUTCDATETIME()
        WHEN NOT MATCHED THEN INSERT (table_name, context) VALUES (src.table_name, src.context);
        """,
        (table_name, ctx),
    )


def load_all_contexts() -> str:
    rows = db.exec_sql(
        f"SELECT table_name, context FROM dbo.[{META_TABLE}] ORDER BY table_name",
        fetch=True,
    ) or []
    return "\n\n---\n\n".join(r["context"] for r in rows)
