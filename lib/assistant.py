"""Assistant flow: user query -> LLM rewrites into search terms + optional file scope
   -> Mongo $search over the raw-JSON collection -> LLM writes a natural-language answer."""

from __future__ import annotations

import json
import os

from dotenv import load_dotenv
from openai import AzureOpenAI

from . import blurbs, embed, mongo

load_dotenv()


REWRITE_SYSTEM = """You turn an analyst's natural-language question into a Mongo Atlas Search query.

You are given long semantic blurbs for each source JSON file. Every JSON record from those files
is stored in a single Mongo collection; each record has a `_file` tag identifying its source.
An Atlas Search wildcard index means every string field is searchable by full-text.

Your job: emit a compact JSON object (and nothing else) of the form:

{
  "terms": "<space-separated keywords, entity names, month labels, owner/vessel names, etc.>",
  "files": ["<file names to restrict search to, or [] for no restriction>"],
  "notes": "<one short line explaining the rewrite; optional>"
}

Rules:
- Include SPECIFIC identifier tokens the user mentioned (owner names, vessel names, month labels
  like 'Jan 2026', pool codes like 'Suezmax', 'TI VLCC', 'VL Scrub'). Atlas Search tokenizes on
  whitespace, so multiple words = OR match.
- Pick `files` only when the question is clearly scoped to one or two files based on the blurbs.
  When in doubt, leave `files` empty — the search will span all files.
- If the question is a pure aggregation over the whole file with no filter keywords (e.g.
  "total earnings for 2026"), still emit at least the key entity/metric words from the blurbs
  (e.g. "earnings 2026 monthly summary") so search returns the right records.
- Emit ONLY the JSON object. No prose, no code fence."""


ANSWER_SYSTEM = """You are a data analyst. You are given:
- the user's original question
- the semantic blurbs of the source JSON files
- the top matching records returned from a Mongo Atlas Search (each record is a raw JSON
  sub-object tagged with `_file` and `_path`, plus a `_score`)

Write a concise plain-English answer.

Rules:
- Cite specific numbers, names, and dates from the records. Do the arithmetic/aggregation
  yourself if the question asks for a total, average, ranking, etc.
- If the returned records do not contain what the user asked for, say so plainly and suggest
  which file/entity they might have meant based on the blurbs.
- Do NOT fabricate values that aren't in the records.
- Do NOT dump raw JSON; summarise.
- 2–6 sentences, or a short bullet/table where it genuinely helps. No preamble."""


def _client() -> AzureOpenAI:
    return AzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        api_version=os.environ["AZURE_OPENAI_API_VERSION"],
    )


def _model() -> str:
    return os.environ["AZURE_OPENAI_DEPLOYMENT"]


def rewrite_query(user_query: str, blurb_block: str) -> dict:
    resp = _client().chat.completions.create(
        model=_model(),
        messages=[
            {"role": "system", "content": REWRITE_SYSTEM},
            {"role": "user", "content": f"FILE BLURBS:\n\n{blurb_block}\n\nQUESTION:\n{user_query}"},
        ],
        temperature=0.1,
        response_format={"type": "json_object"},
    )
    raw = resp.choices[0].message.content or "{}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {}
    return {
        "terms": (parsed.get("terms") or user_query).strip(),
        "files": [f for f in (parsed.get("files") or []) if isinstance(f, str)],
        "notes": (parsed.get("notes") or "").strip(),
    }


_MAX_ROWS = 30


def summarize(user_query: str, blurb_block: str, docs: list[dict]) -> str:
    payload = {
        "question": user_query,
        "row_count": len(docs),
        "rows": docs[:_MAX_ROWS],
    }
    resp = _client().chat.completions.create(
        model=_model(),
        messages=[
            {"role": "system", "content": ANSWER_SYSTEM},
            {"role": "user", "content": f"FILE BLURBS:\n\n{blurb_block}\n\nDATA:\n{json.dumps(payload, default=str, ensure_ascii=False)}"},
        ],
        temperature=0.1,
    )
    return (resp.choices[0].message.content or "").strip()


def ask_and_run(user_query: str) -> dict:
    """Rewrite → search → summarize. Returns dict with terms/files/notes/docs/answer."""
    out: dict = {}
    blurb_block = blurbs.as_prompt_block()

    try:
        rw = rewrite_query(user_query, blurb_block)
    except Exception as e:
        out["answer"] = f"**Query rewrite failed:** {e}"
        return out
    out.update(rw)

    try:
        query_vec = embed.embed(f"{user_query}\n{rw['terms']}")
    except Exception as e:
        out["exec_error"] = f"embedding: {e}"
        query_vec = None

    try:
        docs = mongo.search(
            rw["terms"],
            query_embedding=query_vec,
            files=rw["files"] or None,
            limit=_MAX_ROWS,
        )
    except Exception as e:
        out["exec_error"] = str(e)
        out["answer"] = f"**Search failed:** {e}"
        return out
    out["docs"] = docs

    if not docs:
        out["answer"] = (
            "No records matched that query. Try naming a specific owner, vessel, "
            "month, or pool (Suezmax / TI VLCC / VL Scrub)."
        )
        return out

    try:
        out["answer"] = summarize(user_query, blurb_block, docs)
    except Exception as e:
        out["answer"] = f"Search returned {len(docs)} record(s) but summarizer failed: {e}"
    return out
