"""Run a .sql file (or inline SQL) against the DB configured in .env.

Uses lib/db.py (pymssql) — no system ODBC driver required.

Usage:
    python run_sql.py query.sql
    python run_sql.py -c "SELECT TOP 5 name FROM sys.tables"
    python run_sql.py query.sql --no-split
"""

from __future__ import annotations

import argparse
import re
import sys

from lib import db


GO_SPLIT = re.compile(r"^\s*GO\s*(?:--.*)?$", re.IGNORECASE | re.MULTILINE)


def split_batches(sql: str) -> list[str]:
    parts = [p.strip() for p in GO_SPLIT.split(sql)]
    return [p for p in parts if p]


def run(sql: str, split: bool = True) -> None:
    batches = split_batches(sql) if split else [sql.strip()]
    with db.conn() as c:
        cur = c.cursor()
        for i, batch in enumerate(batches, 1):
            print(f"\n--- batch {i}/{len(batches)} ---")
            cur.execute(batch)
            while True:
                if cur.description:
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                    print(" | ".join(cols))
                    print("-" * 80)
                    for r in rows:
                        print(" | ".join("" if v is None else str(v) for v in r))
                    print(f"({len(rows)} row(s))")
                else:
                    print(f"({cur.rowcount} row(s) affected)")
                if not cur.nextset():
                    break
        c.commit()
    print("\nOK.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", help="Path to .sql file")
    ap.add_argument("-c", "--command", help="Inline SQL string")
    ap.add_argument("--no-split", action="store_true", help="Do not split on GO")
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
        run(sql, split=not args.no_split)
        return 0
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
