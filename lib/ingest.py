"""JSON -> MSSQL tables.

Rules:
- Walk the JSON. Every array of objects becomes one table.
- Scalar keys on ancestor objects become 'wrapper' columns denormalized onto every row.
- Values inside a row that are themselves objects/arrays get stored as JSON text.
- Table name = "<file_slug>__<path>"; if root itself is the array, "<file_slug>".
- Column types inferred from the whole column across all rows.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import db


class Aborted(Exception):
    """Raised when a cancel signal is observed between cancellable steps."""


ISO_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


# ---------- naming ----------

def slugify(s: str) -> str:
    s = re.sub(r"[^0-9A-Za-z]+", "_", s).strip("_").lower()
    return re.sub(r"_+", "_", s) or "col"


def file_slug(filename: str) -> str:
    stem = re.sub(r"\.json$", "", filename, flags=re.I)
    return slugify(stem)


# ---------- walking ----------

@dataclass
class Table:
    name: str
    rows: list[dict] = field(default_factory=list)


def extract_tables(data: Any, fslug: str) -> list[Table]:
    tables: list[Table] = []
    _walk(data, fslug, path_parts=[], wrapper={}, out=tables)
    merged: dict[str, Table] = {}
    for t in tables:
        if t.name in merged:
            merged[t.name].rows.extend(t.rows)
        else:
            merged[t.name] = t
    return list(merged.values())


def _walk(node: Any, fslug: str, path_parts: list[str], wrapper: dict, out: list[Table]) -> None:
    if isinstance(node, list) and node and all(isinstance(x, dict) for x in node):
        table_name = fslug if not path_parts else f"{fslug}__{'_'.join(path_parts)}"
        rows: list[dict] = []
        row_scalars_by_index: list[dict] = []
        for i, item in enumerate(node):
            row = dict(wrapper)
            row["_position"] = i
            row_scalars = {slugify(k): v for k, v in item.items() if not isinstance(v, (dict, list))}
            for k, v in item.items():
                col = slugify(k)
                if isinstance(v, (dict, list)):
                    row[col] = json.dumps(v, ensure_ascii=False, default=str)
                else:
                    row[col] = v
            rows.append(row)
            row_scalars_by_index.append(row_scalars)
        out.append(Table(name=table_name, rows=rows))
        # Recurse into nested arrays/objects inside each item so they get their own flattened tables,
        # carrying this row's scalars down as wrapper columns.
        for i, item in enumerate(node):
            item_wrapper = {**wrapper, **row_scalars_by_index[i], "_parent_position": i}
            for k, v in item.items():
                if isinstance(v, (list, dict)):
                    _walk(v, fslug, path_parts + [slugify(k)], item_wrapper, out)
        return

    if isinstance(node, dict):
        scalars = {slugify(k): v for k, v in node.items() if not isinstance(v, (dict, list))}
        new_wrapper = {**wrapper, **scalars}
        for k, v in node.items():
            if isinstance(v, (list, dict)):
                _walk(v, fslug, path_parts + [slugify(k)], new_wrapper, out)


# ---------- type inference ----------

def _is_iso_dt(s: str) -> bool:
    return isinstance(s, str) and bool(ISO_DT_RE.match(s))


def infer_type(values: list[Any]) -> str:
    non_null = [v for v in values if v is not None]
    if not non_null:
        return "NVARCHAR(255)"
    if all(isinstance(v, bool) for v in non_null):
        return "BIT"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "BIGINT"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "FLOAT"
    if all(_is_iso_dt(v) for v in non_null):
        return "DATETIME2"
    if all(isinstance(v, str) for v in non_null):
        max_len = max(len(v) for v in non_null)
        return "NVARCHAR(MAX)" if max_len > 4000 else f"NVARCHAR({max(50, min(4000, max_len * 2))})"
    return "NVARCHAR(MAX)"


def infer_schema(rows: list[dict]) -> dict[str, str]:
    cols: dict[str, list] = {}
    for r in rows:
        for k, v in r.items():
            cols.setdefault(k, []).append(v)
    for r in rows:
        for k in cols:
            if k not in r:
                cols[k].append(None)
    return {k: infer_type(v) for k, v in cols.items()}


# ---------- DDL / insert ----------

def _coerce(v: Any, sql_type: str) -> Any:
    if v is None:
        return None
    if sql_type == "DATETIME2" and isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return v
    if sql_type == "BIT":
        return 1 if v else 0
    return v


def create_and_load(table: Table, log: Callable[[str], None] | None = None) -> tuple[str, int]:
    log = log or (lambda _msg: None)
    schema = infer_schema(table.rows)
    cols_ddl = ",\n    ".join(f"[{c}] {t} NULL" for c, t in schema.items())
    drop = f"IF OBJECT_ID('dbo.[{table.name}]', 'U') IS NOT NULL DROP TABLE dbo.[{table.name}];"
    create = f"CREATE TABLE dbo.[{table.name}] (\n    {cols_ddl}\n);"

    log(f"schema inferred: {len(schema)} column(s)")
    with db.conn() as c:
        cur = c.cursor()
        log(f"DROP+CREATE dbo.[{table.name}]")
        cur.execute(drop)
        cur.execute(create)
        c.commit()

        cols = list(schema.keys())
        placeholders = ",".join(["%s"] * len(cols))
        col_list = ",".join(f"[{c_}]" for c_ in cols)
        insert = f"INSERT INTO dbo.[{table.name}] ({col_list}) VALUES ({placeholders})"
        payload = [tuple(_coerce(r.get(c_), schema[c_]) for c_ in cols) for r in table.rows]
        if payload:
            t0 = time.perf_counter()
            log(f"INSERT {len(payload)} row(s)...")
            cur.executemany(insert, payload)
            log(f"insert done in {time.perf_counter() - t0:.2f}s")
        c.commit()
    return table.name, len(table.rows)


# ---------- driver ----------

def ingest_file(
    filename: str,
    raw_bytes: bytes,
    log: Callable[[str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> list[tuple[str, int]]:
    log = log or (lambda _msg: None)
    cancel = cancel or (lambda: False)

    def _check():
        if cancel():
            raise Aborted()

    log(f"decoding {len(raw_bytes)} byte(s)")
    data = json.loads(raw_bytes.decode("utf-8-sig"))
    _check()
    log("walking JSON tree for tabular arrays")
    tables = extract_tables(data, file_slug(filename))
    log(f"discovered {len(tables)} table(s): {', '.join(t.name for t in tables) or '(none)'}")
    results = []
    for t in tables:
        _check()
        log(f"→ dbo.[{t.name}] ({len(t.rows)} row(s))")
        results.append(create_and_load(t, log=log))
        log(f"✓ dbo.[{t.name}] loaded")
    return results
