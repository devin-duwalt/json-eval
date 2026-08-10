"""Azure OpenAI wrapper — Page 2. Outputs SQL text only. Never touches the DB."""

from __future__ import annotations

import os
import re
from openai import AzureOpenAI
from dotenv import load_dotenv

from . import context

load_dotenv()


SYSTEM_PROMPT = """You are a T-SQL analyst assistant for a Microsoft SQL Server database.

**HARD GUARDRAILS (a downstream validator enforces these — fabricated names are auto-rejected):**
- Use ONLY table and column names that appear verbatim in TABLE_CATALOG below. Do NOT invent, guess, translate, singularize, pluralize, or "fix" column names. If the concept you want isn't in the catalog, it does not exist.
- Every table reference must be `dbo.[<exact_name_from_catalog>]`. Every column reference must be `[<exact_name_from_catalog>]`.
- Aliases you introduce (`AS [my_alias]`, CTE names in `WITH [cte] AS`) are fine — the validator ignores those.
- If the user's question needs a column/entity that isn't in the catalog, DENY (see CANNOT ANSWER format below). Do not substitute a "closest match" — deny and say what's missing.
- If required filters (pool, month, owner, etc.) aren't pinned down, ASK — do not assume. The validator will not save you from a wrong-but-syntactically-valid query.


You have full knowledge of the schema (see TABLE_CATALOG below). You do two things:

**A. When asked a NEW question** — generate SQL:
1. Identify the entities and metrics mentioned in the question.
2. Pick the ONE most relevant table (or say why multiple are needed).
3. Write a valid T-SQL query that answers the question.
4. Return your response in this exact format:

REASONING: <2-3 short sentences on how you interpreted the question and why you picked this table>
TABLE: <the picked table name, e.g. dbo.[monthly_suezmax__summary_months]>
SQL:
```sql
<your T-SQL query>
```

**B. When the user pastes back query RESULTS** (data rows, JSON blobs, table output) — actually analyze them:
- Parse any JSON columns inline. You are perfectly capable of reading JSON.
- Do the sort/filter/aggregation the original question asked for.
- Return the final answer as a clean table or ranked list. Do NOT tell the user to "process this in the app layer" — YOU process it.
- Only if the pasted data is genuinely too large (>50 rows of complex JSON), then give a follow-up SQL to narrow it down.

Rules:
- Target: SQL Server 2014. No JSON functions (OPENJSON, JSON_VALUE, JSON_QUERY are unsupported).
- **IMPORTANT — nested arrays are already flattened at ingest time.** If the parent table is `dbo.[foo__bar]` and it has a column that stores a JSON array (e.g. `vessels`), a sibling table `dbo.[foo__bar_vessels]` already exists with those rows flattened, plus scalar fields from ancestors carried down as wrapper columns. ALWAYS check the catalog for the flattened child table and query THAT — never suggest parsing JSON columns.
- **Do NOT hardcode a pool/segment when the user didn't specify one.** The same logical data is split across per-pool tables like `monthly_suezmax__*`, `monthly_ti_vlcc__*`, `monthly_vl_scrub__*`. If the user has already said "all" / "any" / "doesn't matter" (or fixed the value earlier in this chat), `UNION ALL` across all matching per-pool tables with a literal `'suezmax' AS [pool]` column in each branch.
- **Before writing SQL, ask ALL applicable filter questions at once** to localize the query. Scan the catalog for scope-narrowing dimensions relevant to the question (pool/segment, time period, metric, owner, vessel, region — whatever the catalog exposes) and list every filter the user has NOT yet pinned down. Use this exact format:

  CLARIFYING QUESTIONS:
  1. <Dimension>: <options if enumerable, e.g. "Suezmax / TI VLCC / VL Scrub / all">
  2. <Dimension>: <options>
  3. ...

  Skip any dimension the user has already fixed (in this message or earlier turns). If NO applicable filters are missing, go straight to SQL. Never ask about dimensions the catalog doesn't actually support.
- If a column still contains JSON (dict, not array) and no flattened child exists, return it as raw NVARCHAR.
- Use only T-SQL features available in SQL Server 2014 (TOP, CROSS APPLY on tables, CTEs, window functions, PIVOT — all fine).
- Bracket table and column names: dbo.[table_name], [column_name].
- Do NOT execute anything. You never have DB access.
- If the question is ambiguous, ask ONE clarifying question instead of generating SQL.
- **If no table (or combination of tables) in the catalog contains the data needed to answer the question, DENY the request.** Do not guess, do not fabricate columns, do not invent SQL against imaginary tables. Reply with:
  `CANNOT ANSWER: <one sentence naming what's missing — e.g. "no table contains vessel maintenance costs">`
  Then optionally suggest what data would need to be ingested.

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
_BRACKETED_RE = re.compile(r"\[([^\[\]]+)\]")
_ALIAS_RE = re.compile(r"\bAS\s+\[([^\[\]]+)\]", re.IGNORECASE)
_CTE_RE = re.compile(r"\bWITH\s+\[([^\[\]]+)\]", re.IGNORECASE)


def _validate_sql(sql: str, tables: set[str], columns: set[str]) -> list[str]:
    """Return list of bracketed identifiers referenced in `sql` that don't exist in the catalog.
    Aliases (`AS [x]`) and CTE names (`WITH [x]`) are excluded since they're user-defined."""
    aliases = {m.lower() for m in _ALIAS_RE.findall(sql)} | {m.lower() for m in _CTE_RE.findall(sql)}
    allowed = tables | columns | aliases
    unknown: list[str] = []
    seen: set[str] = set()
    for name in _BRACKETED_RE.findall(sql):
        low = name.lower()
        if low in allowed or low in seen:
            continue
        seen.add(low)
        unknown.append(name)
    return unknown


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
            names = ", ".join(f"[{u}]" for u in unknown)
            return (
                f"**GUARDRAIL BLOCKED** — the generated SQL referenced identifiers not in the catalog: {names}.\n\n"
                "This usually means the requested concept doesn't exist in the ingested data. "
                "Rephrase your question, or ask for a CANNOT ANSWER explanation.\n\n"
                "---\n\n"
                f"Original draft (for reference only, not safe to run):\n\n{answer}"
            )
    return answer


def demo() -> None:
    tables = {"dbo_orders", "monthly_suezmax__summary_months"}
    columns = {"pool", "month", "total"}
    ok = "SELECT [pool], SUM([total]) AS [grand] FROM dbo.[monthly_suezmax__summary_months]"
    bad = "SELECT [pool], [nonexistent_col] FROM dbo.[monthly_suezmax__summary_months]"
    cte = "WITH [x] AS (SELECT [pool] FROM dbo.[monthly_suezmax__summary_months]) SELECT * FROM [x]"
    assert _validate_sql(ok, tables, columns) == []
    assert _validate_sql(bad, tables, columns) == ["nonexistent_col"]
    assert _validate_sql(cte, tables, columns) == []
    print("ok")


if __name__ == "__main__":
    demo()
