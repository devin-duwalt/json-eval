"""Context store — per-table catalog with deep semantic enrichment.

For each table we persist:
  - schema (columns + types)
  - row_count, sample_rows
  - a table-level `semantic` one-liner
  - **per-column** enrichment: {meaning, aliases, unit, rollup_of}
    - LLM-drafted from name-tokens + samples + numeric stats
    - `rollup_of` claims are VERIFIED against the real data with a SQL identity check
      before being persisted. Unverified claims are dropped.

Master JSON (`_menu.json`): compact {name, semantic} list so Page 2 can cherrypick
tables before pulling full per-table details.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import db


CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context_store"
MENU_FILENAME = "_menu.json"

# Rollup verification tolerance (absolute) — floating point drift.
_ROLLUP_ABS_TOL = 0.5
# Max components allowed in a claimed rollup (guard against LLM claiming huge sums).
_ROLLUP_MAX_PARTS = 8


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


# ---------- schema / samples / stats ----------

def _table_columns(table_name: str) -> list[dict]:
    rows = db.exec_sql(
        """
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_name = ? AND table_schema = 'main'
        ORDER BY ordinal_position
        """,
        (table_name,),
        fetch=True,
    ) or []
    for r in rows:
        r["is_nullable"] = str(r.get("is_nullable", "")).upper() == "YES"
    return rows


def _sample_rows(table_name: str, n: int = 3) -> list[dict]:
    return db.exec_sql(f'SELECT * FROM "{table_name}" LIMIT {n}', fetch=True) or []


def _row_count(table_name: str) -> int:
    r = db.exec_sql(f'SELECT COUNT(*) AS c FROM "{table_name}"', fetch=True)
    return r[0]["c"] if r else 0


_NUMERIC_TYPES = {"bigint", "double", "float", "decimal", "integer", "smallint", "hugeint", "real"}


def _column_stats(table_name: str, columns: list[dict]) -> dict[str, dict]:
    """Numeric: min/max/mean/nulls/distinct. Text: distinct-count (+ up to 8 sample values)."""
    out: dict[str, dict] = {}
    for c in columns:
        col = c["column_name"]
        dtype = c["data_type"].lower()
        try:
            if dtype in _NUMERIC_TYPES:
                r = db.exec_sql(
                    f'SELECT MIN("{col}") AS lo, MAX("{col}") AS hi, AVG("{col}") AS mean, '
                    f'COUNT(*) - COUNT("{col}") AS nulls, COUNT(DISTINCT "{col}") AS distinct_ct '
                    f'FROM "{table_name}"',
                    fetch=True,
                )
                out[col] = r[0] if r else {}
            else:
                r = db.exec_sql(
                    f'SELECT COUNT(*) - COUNT("{col}") AS nulls, COUNT(DISTINCT "{col}") AS distinct_ct '
                    f'FROM "{table_name}"',
                    fetch=True,
                ) or [{}]
                stat = dict(r[0])
                if stat.get("distinct_ct", 0) and stat["distinct_ct"] <= 8:
                    vals = db.exec_sql(
                        f'SELECT DISTINCT "{col}" AS v FROM "{table_name}" LIMIT 8', fetch=True
                    ) or []
                    stat["sample_values"] = [v["v"] for v in vals]
                out[col] = stat
        except Exception as e:
            out[col] = {"stats_error": str(e)[:120]}
    return out


# ---------- LLM enrichment ----------

_ENRICH_SYSTEM = """You are a data cataloguer. Given a table's columns, up to 3 sample rows, and per-column stats,
emit a strict JSON object describing each column's business meaning.

Rules for reading column names:
- Names may be camelCase (`contributionAfterParticipantAllocationPeriod`), snake_case, or a mix. Tokenize by case boundaries and underscores.
- Suffixes carry meaning. Common patterns: `Period`/`RPD` (period total vs rate per day), `Incl`/`Excl` (including/excluding), `After`/`Before` (accounting stages), `Total`/`Sub` (aggregation levels).
- If the same base term appears in multiple columns with different prefixes (e.g. `total_x_contribution`, `adjustments_x_contribution`), they are typically components of a rollup — check the samples arithmetically.

For EACH column, output an object with these keys:
  "column_name":  exact string from the input
  "meaning":      one sentence, business-level. What does a business user gain from this column? No fluff.
  "aliases":      1-5 natural short phrases a user would say (e.g. ["contribution", "net contribution"]). Lowercase. No column-name paraphrases.
  "unit":         short string: "USD" | "%" | "days" | "days-ratio" | "count" | "dwt" | "date" | "identifier" | "text" | "ratio" | "unknown"
  "rollup_of":    null, OR an array of column_names in this same table whose values SUM to this column's value row-by-row. Only claim if the samples support it. Max 8 components.

Return ONLY a JSON object of shape:
{ "table_meaning": "one sentence, <=30 words, what the table represents and questions it answers",
  "columns": [ ...one object per column, in input order... ] }

Do not include any prose outside the JSON.
"""


def _enrich_columns(
    table_name: str,
    columns: list[dict],
    sample_rows: list[dict],
    stats: dict[str, dict],
) -> tuple[str, dict[str, dict]]:
    """Return (table_meaning, {column_name: enrichment_dict}). Empty on failure."""
    from .assistant import _client

    payload = {
        "table": table_name,
        "columns": [
            {"name": c["column_name"], "type": c["data_type"], "nullable": c["is_nullable"]}
            for c in columns
        ],
        "sample_rows": sample_rows,
        "stats": stats,
    }
    resp = _client().chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[
            {"role": "system", "content": _ENRICH_SYSTEM},
            {"role": "user", "content": json.dumps(payload, default=str, ensure_ascii=False)},
        ],
        temperature=0.1,
        response_format={"type": "json_object"},
    )
    raw = resp.choices[0].message.content or "{}"
    parsed = json.loads(raw)
    table_meaning = (parsed.get("table_meaning") or "").strip()
    by_col: dict[str, dict] = {}
    for entry in parsed.get("columns", []) or []:
        name = entry.get("column_name")
        if not name:
            continue
        by_col[name] = {
            "meaning": (entry.get("meaning") or "").strip(),
            "aliases": [a for a in (entry.get("aliases") or []) if isinstance(a, str) and a.strip()][:5],
            "unit": (entry.get("unit") or "unknown").strip(),
            "rollup_of": entry.get("rollup_of") if isinstance(entry.get("rollup_of"), list) else None,
        }
    return table_meaning, by_col


# ---------- rollup verification ----------

def _verify_rollup(table_name: str, target: str, parts: list[str]) -> dict:
    """Return {verified: bool, mismatches: int, tested_rows: int, reason: str|None}."""
    if not parts or len(parts) > _ROLLUP_MAX_PARTS:
        return {"verified": False, "reason": "too_many_or_zero_parts"}
    if target in parts:
        return {"verified": False, "reason": "target_in_parts"}
    ident = re.compile(r"^[A-Za-z_][0-9A-Za-z_]*$")
    for p in [target, *parts]:
        if not ident.match(p):
            return {"verified": False, "reason": "unsafe_identifier"}
    sum_expr = " + ".join(f'COALESCE("{p}", 0)' for p in parts)
    where_notnull = " AND ".join(f'"{p}" IS NOT NULL' for p in [target, *parts])
    try:
        r = db.exec_sql(
            f'''SELECT
                    COUNT(*) AS tested,
                    SUM(CASE WHEN ABS("{target}" - ({sum_expr})) > {_ROLLUP_ABS_TOL} THEN 1 ELSE 0 END) AS mismatches
                FROM "{table_name}"
                WHERE {where_notnull}''',
            fetch=True,
        ) or [{}]
    except Exception as e:
        return {"verified": False, "reason": f"sql_error:{str(e)[:80]}"}
    tested = int(r[0].get("tested") or 0)
    mismatches = int(r[0].get("mismatches") or 0)
    return {
        "verified": tested > 0 and mismatches == 0,
        "tested_rows": tested,
        "mismatches": mismatches,
    }


# ---------- rendering for the LLM catalog ----------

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
    """Render a per-table JSON into LLM-readable text used at SQL-drafting time."""
    lines: list[str] = []
    lines.append(f'TABLE: "{table_json["table_name"]}"')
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
        parts = [f'  - "{c["column_name"]}" {c["data_type"].upper()} {nn}']
        if c.get("meaning"):
            parts.append(f' — {c["meaning"]}')
        annots: list[str] = []
        if c.get("unit") and c["unit"] != "unknown":
            annots.append(f'unit={c["unit"]}')
        if c.get("aliases"):
            annots.append(f'aliases=[{", ".join(c["aliases"])}]')
        if c.get("rollup_of") and c.get("rollup_verified"):
            annots.append(f'= SUM({", ".join(c["rollup_of"])})')
        if annots:
            parts.append(f"  [{'; '.join(annots)}]")
        if c["data_type"].lower() in ("varchar", "text") and _looks_like_json(per_col_samples.get(c["column_name"], [])):
            child = f"{table_json['table_name']}_{c['column_name']}"
            parts.append(f'  -- JSON blob; if flattened child table "{child}" exists in catalog, query THAT instead of parsing this')
        lines.append("".join(parts))

    if table_json.get("sample_rows"):
        lines.append("SAMPLE_ROWS:")
        for r in table_json["sample_rows"]:
            lines.append(f"  {json.dumps(r, default=str, ensure_ascii=False)}")
    return "\n".join(lines)


# ---------- driver ----------

def build_table_json(table_name: str, log: Callable[[str], None] | None = None) -> dict:
    log = log or (lambda _m: None)
    columns = _table_columns(table_name)
    samples = _sample_rows(table_name, 3)
    log(f"stats: computing for {len(columns)} column(s)")
    stats = _column_stats(table_name, columns)

    table_meaning = ""
    enriched: dict[str, dict] = {}
    try:
        log("enrich: LLM per-column pass")
        table_meaning, enriched = _enrich_columns(table_name, columns, samples, stats)
    except Exception as e:
        log(f"enrich FAILED: {e!r}")

    # Merge enrichment onto columns; verify any claimed rollups against real data.
    known_col_names = {c["column_name"] for c in columns}
    verified_count = 0
    for c in columns:
        e = enriched.get(c["column_name"])
        if not e:
            continue
        c["meaning"] = e.get("meaning", "")
        c["aliases"] = e.get("aliases", [])
        c["unit"] = e.get("unit", "unknown")
        rollup = e.get("rollup_of")
        if isinstance(rollup, list) and rollup:
            parts = [p for p in rollup if p in known_col_names]
            if len(parts) == len(rollup) and len(parts) >= 2:
                v = _verify_rollup(table_name, c["column_name"], parts)
                if v["verified"]:
                    c["rollup_of"] = parts
                    c["rollup_verified"] = True
                    c["rollup_tested_rows"] = v["tested_rows"]
                    verified_count += 1
                # else: silently drop unverified claim
    if enriched:
        log(f"enrich: {len(enriched)} column(s) enriched; {verified_count} rollup(s) verified")

    return {
        "table_name": table_name,
        "row_count": _row_count(table_name),
        "columns": columns,
        "sample_rows": samples,
        "column_stats": stats,
        "semantic": table_meaning,
    }


def upsert_context(
    table_name: str,
    generate_semantic: bool = True,
    log: Callable[[str], None] | None = None,
) -> Path:
    log = log or (lambda _m: None)
    log("pulling schema + samples + stats")
    payload = build_table_json(table_name, log=log)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    preview = payload.get("semantic", "")[:80]
    log(f'semantic: "{preview}{"..." if len(payload.get("semantic","")) > 80 else ""}"')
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
