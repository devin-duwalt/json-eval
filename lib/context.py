"""Context store — per-table quantitative JSONs + master semantic menu.

Per-table JSON: schema, sample rows, row count, LLM-written semantic blurb.
Master JSON (`_menu.json`): compact {name, semantic} list so Page 2 can cherrypick
tables before pulling full per-table details for SQL drafting.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import db


CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context_store"
MENU_FILENAME = "_menu.json"


def context_dir() -> Path:
    CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
    return CONTEXT_DIR


def _path_for(table_name: str) -> Path:
    safe = table_name.replace("/", "_").replace("\\", "_")
    return context_dir() / f"{safe}.json"


def _menu_path() -> Path:
    return context_dir() / MENU_FILENAME


def ensure_meta_table() -> None:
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


def render_context_text(table_json: dict) -> str:
    """Render a per-table JSON into the LLM-readable text used at SQL-drafting time."""
    lines: list[str] = []
    lines.append(f"TABLE: dbo.[{table_json['table_name']}]")
    if table_json.get("semantic"):
        lines.append(f"SEMANTIC: {table_json['semantic']}")
    lines.append(f"ROW_COUNT: {table_json.get('row_count', 0)}")

    per_col_samples: dict[str, list] = {}
    for row in table_json.get("sample_rows", []):
        for k, v in row.items():
            per_col_samples.setdefault(k, []).append(v)

    lines.append("COLUMNS:")
    for c in table_json.get("columns", []):
        nn = "NULL" if c["is_nullable"] else "NOT NULL"
        note = ""
        if c["data_type"].lower() in ("nvarchar", "varchar", "text") and _looks_like_json(per_col_samples.get(c["column_name"], [])):
            child = f"{table_json['table_name']}_{c['column_name']}"
            note = f"  -- JSON blob; if flattened child table dbo.[{child}] exists in catalog, query THAT instead of parsing this"
        lines.append(f"  - [{c['column_name']}] {c['data_type'].upper()} {nn}{note}")

    if table_json.get("sample_rows"):
        lines.append("SAMPLE_ROWS:")
        for r in table_json["sample_rows"]:
            lines.append(f"  {json.dumps(r, default=str, ensure_ascii=False)}")
    return "\n".join(lines)


_SEMANTIC_SYSTEM = (
    "Given a SQL table's schema and up to 3 sample rows, write ONE compact sentence "
    "(<=30 words) naming the business entity/measure and the kind of questions the table can answer. "
    "No 'This table' opener. No fluff. Plain text only."
)


def _semantic_blurb(quantitative: str) -> str:
    # Reuse the Azure OpenAI client wired up for the Page 2 assistant.
    from .assistant import _client
    resp = _client().chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[
            {"role": "system", "content": _SEMANTIC_SYSTEM},
            {"role": "user", "content": quantitative},
        ],
        temperature=0.1,
    )
    return (resp.choices[0].message.content or "").strip()


def build_table_json(table_name: str) -> dict:
    return {
        "table_name": table_name,
        "row_count": _row_count(table_name),
        "columns": _table_columns(table_name),
        "sample_rows": _sample_rows(table_name, 3),
        "semantic": "",
    }


def upsert_context(
    table_name: str,
    generate_semantic: bool = True,
    log: Callable[[str], None] | None = None,
) -> Path:
    log = log or (lambda _m: None)
    log("pulling schema + sample rows")
    payload = build_table_json(table_name)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    if generate_semantic:
        try:
            log("generating semantic blurb (LLM)...")
            payload["semantic"] = _semantic_blurb(render_context_text(payload))
            preview = payload["semantic"][:80] + ("..." if len(payload["semantic"]) > 80 else "")
            log(f'semantic: "{preview}"')
        except Exception as e:
            payload["semantic"] = ""
            payload["semantic_error"] = repr(e)
            log(f"semantic FAILED: {e!r}")
    path = _path_for(table_name)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def list_context_files() -> list[Path]:
    return sorted(p for p in context_dir().glob("*.json") if not p.name.startswith("_"))


def load_table_context(table_name: str) -> dict | None:
    p = _path_for(table_name)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def load_all_contexts() -> str:
    """Concatenated text of every table's context. Used by the single-shot assistant."""
    parts: list[str] = []
    for p in list_context_files():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            parts.append(render_context_text(data))
        except Exception:
            continue
    return "\n\n---\n\n".join(parts)


def write_menu() -> Path:
    tables = []
    for p in list_context_files():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            tables.append({"name": data["table_name"], "semantic": data.get("semantic", "")})
        except Exception:
            continue
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tables": tables,
    }
    path = _menu_path()
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_menu() -> dict | None:
    p = _menu_path()
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def known_identifiers() -> tuple[set[str], set[str]]:
    """Return (tables, columns) — lowercased names actually present in the catalog."""
    tables: set[str] = set()
    columns: set[str] = set()
    for p in list_context_files():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        tables.add(data["table_name"].lower())
        for c in data.get("columns", []):
            columns.add(c["column_name"].lower())
    return tables, columns


def clear_all_contexts() -> int:
    removed = 0
    for p in context_dir().glob("*.json"):
        p.unlink()
        removed += 1
    return removed
