# How this app works (plain words)

## The three phases

### 1. JSON → Tables (ingest)
- You drop in a JSON file.
- The code walks the file top to bottom. **Every list of things becomes a table.** (List of vessels → `vessels` table. List of months inside each vessel → `vessels__months` table.)
- Stuff from the parent (like the vessel name) gets **copied onto every child row** so the child knows where it came from. No joins needed later.
- If a cell holds another list/object, we save it as JSON text AND make a separate table for it.
- The code guesses each column's type by looking at all the values (number? date? text?).
- Then: `CREATE TABLE` + `INSERT` into DuckDB. Done.

### 2. Teach the LLM what the tables mean (semantic context)
- For each new table, grab: the columns, 3 sample rows, and quick stats (min/max/average/distinct values).
- Ask the LLM: *"What does each column mean? What's it called in plain English? What unit? Is this column just other columns added up?"*
- The LLM answers in JSON.
- **The trust step:** if the LLM says "column X = column A + column B + column C", we actually run that SQL. If the math matches, we keep the claim. If not, we throw it away silently. **The LLM cannot lie about numbers because we check.**
- Save all this to `context_store/<table>.json`. Also save a tiny menu file listing every table + its one-line description.

### 3. User asks a question → get an answer
- Load every table's saved context, mash it into one big text block = the **catalog**.
- Send: `catalog + user's question` to the LLM. It writes SQL (or asks for clarification, or refuses).
- **Guard 1:** every table/column name in the SQL must exist in the catalog. Made-up names → blocked.
- **Guard 2:** must be a single `SELECT` with no dangerous words (no `DROP`, `INSERT`, etc.).
- Run the SQL on a **read-only** DuckDB connection.
- Send the rows back to the LLM to write a normal English answer.

## The diagram

```mermaid
flowchart TD
    U[User uploads JSON] --> W[Walk the JSON]
    W --> L[Find every list of objects = one table]
    L --> C[Copy parent info down onto each row]
    C --> T[Guess column types from the data]
    T --> DB[(DuckDB tables)]

    DB --> S[For each table: grab schema + 3 samples + stats]
    S --> A[Ask LLM: what does each column mean?]
    A --> R{LLM claims a column = sum of others?}
    R -- yes --> CHK[Run the SUM in SQL to check]
    CHK -- matches --> KEEP[Keep the claim]
    CHK -- doesnt match --> TOSS[Throw it away]
    R -- no claim --> SAVE
    KEEP --> SAVE
    TOSS --> SAVE
    SAVE[(Save context JSON per table)]
    SAVE --> MENU[Menu file: table + 1-line description]

    Q[User asks a question] --> CAT[Load all context = big catalog text]
    SAVE --> CAT
    CAT --> LLM[LLM writes SQL]
    Q --> LLM
    LLM --> D{What came back?}
    D -- clarifying questions --> ASK[Ask user]
    D -- cannot answer --> NO[Refuse]
    D -- SQL --> G1{All names real?}
    G1 -- no --> B1[Blocked]
    G1 -- yes --> G2{Safe read-only SELECT?}
    G2 -- no --> B2[Blocked]
    G2 -- yes --> RUN[Run on DuckDB read-only]
    DB --> RUN
    RUN --> ROWS[Result rows]
    ROWS --> SUM[LLM turns rows into plain English]
    SUM --> ANS[Answer shown to user]
```

## Why it works
- **Parent info copied down** = simple flat queries, no joins.
- **We verify LLM math** = it can't invent "total = A+B" wrongly.
- **Catalog = allowlist** = it can't invent column names.
- **Read-only DB** = it can't damage anything even if it tried.
