"""Run a .sql file (or inline SQL) against the DuckDB file configured in .env.

Usage:
    python run_sql.py query.sql
    python run_sql.py -c "SELECT * FROM information_schema.tables"
"""

from __future__ import annotations

import argparse
import sys

from lib import db


def _split_statements(sql: str) -> list[str]:
    # Split on semicolons that end a statement. Naive but fine for our hand-written SQL.
    parts = [p.strip() for p in sql.split(";")]
    return [p for p in parts if p]


def run(sql: str) -> None:
    stmts = _split_statements(sql)
    with db.conn() as c:
        for i, s in enumerate(stmts, 1):
            print(f"\n--- statement {i}/{len(stmts)} ---")
            cur = c.execute(s)
            if cur.description:
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                print(" | ".join(cols))
                print("-" * 80)
                for r in rows:
                    print(" | ".join("" if v is None else str(v) for v in r))
                print(f"({len(rows)} row(s))")
            else:
                print("(no result set)")
    print("\nOK.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", help="Path to .sql file")
    ap.add_argument("-c", "--command", help="Inline SQL string")
    args = ap.parse_args()

    if args.command:
        sql = args.command
    elif args.file:
        with open(args.file, "r", encoding="utf-8-sig") as f:
            sql = f.read()
    else:
        ap.print_help()
        return 2

    try:
        run(sql)
        return 0
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
