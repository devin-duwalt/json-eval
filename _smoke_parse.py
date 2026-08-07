"""Quick offline check: parse each JSON, print detected tables + schema (no DB writes)."""
import json
from pathlib import Path
from lib import ingest

files = sorted(Path(".").glob("*.json"))
for f in files:
    print("=" * 70)
    print(f"FILE: {f.name}")
    data = json.loads(f.read_bytes().decode("utf-8-sig"))
    tables = ingest.extract_tables(data, ingest.file_slug(f.name))
    for t in tables:
        schema = ingest.infer_schema(t.rows)
        print(f"\n  TABLE: {t.name}  ({len(t.rows)} rows, {len(schema)} cols)")
        for c, ty in schema.items():
            print(f"    [{c}] {ty}")
    print()
