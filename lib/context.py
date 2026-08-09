"""Semantic context builder — deterministic, no LLM.

For each user table, capture: DDL, 3 sample rows, per-column stats.
Persisted to local disk as one JSON file per table under ./context_store/.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import db


CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context_store"


def context_dir() -> Path:
    CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
    return CONTEXT_DIR


def _path_for(table_name: str) -> Path:
    safe = table_name.replace("/", "_").replace("\\", "_")
    return context_dir() / f"{safe}.json"


def ensure_meta_table() -> None:
    """No-op kept for API compatibility. Context now lives on disk."""
    context_dir()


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


def upsert_context(table_name: str) -> Path:
    ctx = build_context(table_name)
    path = _path_for(table_name)
    payload = {
        "table_name": table_name,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "context": ctx,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def list_context_files() -> list[Path]:
    return sorted(context_dir().glob("*.json"))


def load_all_contexts() -> str:
    parts: list[str] = []
    for p in list_context_files():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            parts.append(data["context"])
        except Exception:
            continue
    return "\n\n---\n\n".join(parts)


def clear_all_contexts() -> int:
    removed = 0
    for p in list_context_files():
        p.unlink()
        removed += 1
    return removed
