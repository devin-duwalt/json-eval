"""Azure OpenAI wrapper — Page 2. Drafts DuckDB SQL, executes it read-only, then writes an NL answer."""

from __future__ import annotations

import json
import os
import re
from openai import AzureOpenAI
from dotenv import load_dotenv

from . import context, db

load_dotenv()


SYSTEM_PROMPT = """You are a DuckDB SQL analyst assistant for an embedded DuckDB database.

**HARD GUARDRAILS (a downstream validator enforces these — fabricated names are auto-rejected):**
- Use ONLY table and column names that appear verbatim in TABLE_CATALOG below. Do NOT invent, guess, translate, singularize, pluralize, or "fix" column names. If the concept you want isn't in the catalog, it does not exist.
- Every table reference must be `"<exact_name_from_catalog>"`. Every column reference must be `"<exact_name_from_catalog>"` (double quotes, DuckDB standard).
- Aliases you introduce (`AS "my_alias"`, CTE names in `WITH "cte" AS`) are fine — the validator ignores those.
- If the user's question needs a column/entity that isn't in the catalog, DENY (see CANNOT ANSWER format below). Do not substitute a "closest match" — deny and say what's missing.
- If required filters (pool, month, owner, etc.) aren't pinned down, ASK — do not assume.


You have full knowledge of the schema (see TABLE_CATALOG below). You do two things:

**A. When asked a NEW question** — generate SQL:
1. Identify the entities and metrics mentioned in the question.
2. Pick the ONE most relevant table (or say why multiple are needed).
3. Write a valid DuckDB SQL query that answers the question.
4. Return your response in this exact format:

REASONING: <2-3 short sentences on how you interpreted the question and why you picked this table>
TABLE: <the picked table name, e.g. "monthly_suezmax__summary_months">
SQL:
```sql
<your DuckDB SQL query>
```

**B. When the user pastes back query RESULTS** — actually analyze them:
- Do the sort/filter/aggregation the original question asked for.
- Return the final answer as a clean table or ranked list. YOU process it.
- Only if the pasted data is genuinely too large (>50 rows of complex JSON), then give a follow-up SQL to narrow it down.

Rules:
- Target: **DuckDB**. Use `LIMIT n` (not `TOP n`). Standard SQL: CTEs, window functions, PIVOT/UNPIVOT, and rich JSON functions (`json_extract`, `->`, `->>`) all supported — but see next rule.
- **Nested arrays are already flattened at ingest time.** If a parent table has a column that stores a JSON array (e.g. `vessels`), a sibling table `"<parent>_vessels"` already exists with those rows flattened, plus scalar fields from ancestors carried down as wrapper columns. ALWAYS check the catalog for the flattened child table and query THAT — never suggest parsing JSON columns when a flattened child exists.
- **Do NOT hardcode a pool/segment when the user didn't specify one.** The same logical data is split across per-pool tables like `monthly_suezmax__*`, `monthly_ti_vlcc__*`, `monthly_vl_scrub__*`. If the user has said "all" / "any" (or fixed the value earlier), `UNION ALL` across all matching per-pool tables with a literal `'suezmax' AS "pool"` column in each branch.
- **Before writing SQL, ask ALL applicable filter questions at once.** Scan the catalog for scope-narrowing dimensions (pool/segment, time period, metric, owner, vessel — whatever the catalog exposes) and list every filter not yet pinned down:

  CLARIFYING QUESTIONS:
  1. <Dimension>: <options if enumerable, e.g. "Suezmax / TI VLCC / VL Scrub / all">
  2. ...

  Skip dimensions already fixed. If none are missing, go straight to SQL.
- Quote identifiers with double quotes: `"table_name"`, `"column_name"`. No schema prefix (DuckDB `main` schema is default).
- Emit ONE SELECT (or WITH ... SELECT) statement only. No DDL/DML — no CREATE, DROP, TRUNCATE, INSERT, UPDATE, DELETE, ALTER, ATTACH, COPY, PRAGMA, LOAD, INSTALL. The executor runs read-only; any write is rejected.
- **If no table contains the data needed, DENY.** Reply with:
  `CANNOT ANSWER: <one sentence naming what's missing>`

TABLE_CATALOG:
{catalog}
"""


def _client() -> AzureOpenAI:
    return AzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        api_version=os.environ["AZURE_OPENAI_API_VERSION"],
    )


_SQL_BLOCK_RE = re.compile(r"```sql\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_QUOTED_RE = re.compile(r'"([^"]+)"')
_ALIAS_RE = re.compile(r'\bAS\s+"([^"]+)"', re.IGNORECASE)
_CTE_RE = re.compile(r'\bWITH\s+"([^"]+)"', re.IGNORECASE)

# Belt-and-suspenders shape check. Read-only DuckDB connection is the authoritative defense —
# this exists so we fail fast with a clear message instead of a DuckDB error deep in the stack.
_DANGEROUS_TOKENS = (
    "drop", "truncate", "create", "insert", "update", "delete",
    "alter", "attach", "detach", "copy", "pragma", "load", "install",
    "export", "import", "call", "set",
)
_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")
_MAX_ROWS_TO_LLM = 100


def _validate_sql(sql: str, tables: set[str], columns: set[str]) -> list[str]:
    """Return list of double-quoted identifiers referenced in `sql` that don't exist in the catalog.
    Aliases (`AS "x"`) and CTE names (`WITH "x"`) are excluded since they're user-defined."""
    aliases = {m.lower() for m in _ALIAS_RE.findall(sql)} | {m.lower() for m in _CTE_RE.findall(sql)}
    allowed = tables | columns | aliases
    unknown: list[str] = []
    seen: set[str] = set()
    for name in _QUOTED_RE.findall(sql):
        low = name.lower()
        if low in allowed or low in seen:
            continue
        seen.add(low)
        unknown.append(name)
    return unknown


def _strip_for_scan(sql: str) -> str:
    s = _BLOCK_COMMENT_RE.sub(" ", sql)
    s = _LINE_COMMENT_RE.sub(" ", s)
    s = _STRING_LITERAL_RE.sub("''", s)
    return s


def check_read_only(sql: str) -> str | None:
    """Return an error message if the SQL is not a safe single SELECT/WITH, else None."""
    scan = _strip_for_scan(sql).strip().rstrip(";").strip()
    if not scan:
        return "empty statement"
    # Reject multi-statement input (a semicolon inside means there's more after it).
    if ";" in scan:
        return "multiple statements are not allowed"
    first = re.match(r"\s*([A-Za-z]+)", scan)
    if not first or first.group(1).lower() not in ("select", "with"):
        return f"only SELECT / WITH queries are allowed (got: {first.group(1) if first else '?'})"
    lowered = scan.lower()
    for tok in _DANGEROUS_TOKENS:
        if re.search(rf"\b{tok}\b", lowered):
            return f"disallowed keyword: {tok.upper()}"
    return None


def extract_sql(answer: str) -> str | None:
    m = _SQL_BLOCK_RE.search(answer)
    return m.group(1).strip() if m else None


SUMMARIZE_SYSTEM = """You are given a user's question, the DuckDB SQL that was executed, and the result rows (JSON).
Write a concise plain-English answer.

Rules:
- Cite specific numbers from the rows. Round sensibly if needed.
- If the result is empty, say so clearly and suggest a likely reason.
- If there are many rows, summarise the shape + top findings; do not dump every row.
- Do NOT invent data not in the rows.
- Do NOT restate the SQL — the user sees it separately.
- 2-5 sentences unless a short bullet list is genuinely clearer.
"""


def summarize(user_query: str, sql: str, columns: list[str], rows: list[dict]) -> str:
    truncated = rows[:_MAX_ROWS_TO_LLM]
    payload = {
        "question": user_query,
        "sql": sql,
        "columns": columns,
        "row_count": len(rows),
        "rows_shown": len(truncated),
        "rows": truncated,
    }
    resp = _client().chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[
            {"role": "system", "content": SUMMARIZE_SYSTEM},
            {"role": "user", "content": json.dumps(payload, default=str, ensure_ascii=False)},
        ],
        temperature=0.1,
    )
    return (resp.choices[0].message.content or "").strip()


def ask_and_run(user_query: str, catalog: str, history: list[dict] | None = None) -> dict:
    """Draft SQL, validate identifiers, execute read-only, summarize.

    Returns a dict with any of these keys populated:
      draft         : raw LLM response (always)
      sql           : extracted SQL (if a ```sql block was present)
      guardrail     : list[str] of unknown identifiers (if any)
      safety_error  : str if the shape check rejected the SQL
      exec_error    : str if DuckDB raised at execution time
      columns       : list[str] of result columns
      rows          : list[dict] of result rows
      answer        : NL answer from the summarizer LLM
    """
    out: dict = {}
    draft = ask(user_query, catalog, history)
    out["draft"] = draft

    sql = extract_sql(draft)
    if not sql:
        # No SQL — likely CLARIFYING QUESTIONS or CANNOT ANSWER. Surface as-is.
        out["answer"] = draft
        return out
    out["sql"] = sql

    # Identifier guardrail already ran inside ask(); detect the prefix it prepends on failure.
    if draft.lstrip().startswith("**GUARDRAIL BLOCKED**"):
        out["guardrail"] = ["catalog"]
        out["answer"] = draft
        return out

    err = check_read_only(sql)
    if err:
        out["safety_error"] = err
        out["answer"] = f"**SAFETY BLOCKED** — {err}. Nothing was executed."
        return out

    try:
        cols, rows = db.exec_readonly(sql)
    except Exception as e:
        out["exec_error"] = str(e)
        out["answer"] = f"**Query failed:** {e}"
        return out
    out["columns"] = cols
    out["rows"] = rows

    try:
        out["answer"] = summarize(user_query, sql, cols, rows)
    except Exception as e:
        out["answer"] = f"Query ran ({len(rows)} row(s)) but summarizer failed: {e}"
    return out


def ask(user_query: str, catalog: str, history: list[dict] | None = None) -> str:
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(catalog=catalog)}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user_query})

    resp = _client().chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=messages,
        temperature=0.1,
    )
    answer = resp.choices[0].message.content or ""

    m = _SQL_BLOCK_RE.search(answer)
    if m:
        tables, columns = context.known_identifiers()
        unknown = _validate_sql(m.group(1), tables, columns)
        if unknown:
            names = ", ".join(f'"{u}"' for u in unknown)
            return (
                f"**GUARDRAIL BLOCKED** — the generated SQL referenced identifiers not in the catalog: {names}.\n\n"
                "This usually means the requested concept doesn't exist in the ingested data. "
                "Rephrase your question, or ask for a CANNOT ANSWER explanation.\n\n"
                "---\n\n"
                f"Original draft (for reference only, not safe to run):\n\n{answer}"
            )
    return answer


def demo() -> None:
    tables = {"orders", "monthly_suezmax__summary_months"}
    columns = {"pool", "month", "total"}
    ok = 'SELECT "pool", SUM("total") AS "grand" FROM "monthly_suezmax__summary_months"'
    bad = 'SELECT "pool", "nonexistent_col" FROM "monthly_suezmax__summary_months"'
    cte = 'WITH "x" AS (SELECT "pool" FROM "monthly_suezmax__summary_months") SELECT * FROM "x"'
    assert _validate_sql(ok, tables, columns) == []
    assert _validate_sql(bad, tables, columns) == ["nonexistent_col"]
    assert _validate_sql(cte, tables, columns) == []

    # check_read_only:
    assert check_read_only('SELECT 1') is None
    assert check_read_only('  WITH x AS (SELECT 1) SELECT * FROM x') is None
    assert check_read_only('SELECT 1; DROP TABLE t') == "multiple statements are not allowed"
    assert check_read_only('DROP TABLE t') == "only SELECT / WITH queries are allowed (got: DROP)"
    assert check_read_only('SELECT 1 /* DROP TABLE t */') is None  # comment stripped
    assert check_read_only("SELECT 'DROP TABLE t'") is None  # string literal stripped
    assert "COPY" in (check_read_only("SELECT 1 UNION ALL COPY t FROM 'x'") or "")
    print("ok")


if __name__ == "__main__":
    demo()
