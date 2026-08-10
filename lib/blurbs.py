"""Per-file semantic blurbs — long paragraphs of business context, one per source JSON.

Handed to the query-rewriting LLM so it knows which entities/metrics live in which file.
Persisted to context_store/_files.json so we don't regenerate on every query.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import AzureOpenAI

from . import mongo

load_dotenv()

CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context_store"
BLURBS_PATH = CONTEXT_DIR / "_files.json"

_BLURB_SYSTEM = """You are a data analyst producing a rich business-language description of a
JSON dataset. You are given the file name, a list of every distinct field name found across all
records in the file, and a handful of sample records.

Write ONE long paragraph (roughly 150–250 words) that a query router can use to decide whether
a user question should be answered from this file. Cover:

- What business domain / operational area this file covers
- What entities appear (owners, vessels, months, quarters, pools, etc.) — name them explicitly
- What metrics/measures are recorded (earnings, days, rates, costs, allocations, ...)
- The time grain (monthly? quarterly? single-period?)
- Concrete example identifier values from the samples (owner names, vessel names, month labels, pool codes) — these are gold for keyword matching
- The kinds of questions this file can answer

Be concrete. Prefer specific business terms and identifier values over generic phrases. Do NOT
wrap in markdown, do NOT use bullet lists, do NOT add a heading. Just the paragraph."""


def _client() -> AzureOpenAI:
    return AzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        api_version=os.environ["AZURE_OPENAI_API_VERSION"],
    )


def _schema_sketch(file_name: str, sample_n: int = 8) -> dict:
    coll = mongo.rows()
    distinct_keys: set[str] = set()
    for doc in coll.find({"_file": file_name}, limit=200):
        distinct_keys.update(k for k in doc.keys() if not k.startswith("_") and k != "_id")
    samples = list(coll.aggregate([
        {"$match": {"_file": file_name}},
        {"$sample": {"size": sample_n}},
        {"$project": {"_id": 0, "_score": 0}},
    ]))
    return {"file": file_name, "keys": sorted(distinct_keys), "samples": samples}


def generate_for_file(file_name: str) -> str:
    sketch = _schema_sketch(file_name)
    payload = json.dumps(sketch, default=str, ensure_ascii=False)
    resp = _client().chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[
            {"role": "system", "content": _BLURB_SYSTEM},
            {"role": "user", "content": payload},
        ],
        temperature=0.2,
    )
    return (resp.choices[0].message.content or "").strip()


def regenerate_all(log=None) -> list[dict]:
    log = log or (lambda _m: None)
    CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
    files = [f["_id"] for f in mongo.list_files()]
    out: list[dict] = []
    for f in files:
        log(f"blurb: {f}")
        out.append({"file": f, "blurb": generate_for_file(f)})
    BLURBS_PATH.write_text(json.dumps({"files": out}, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"wrote {BLURBS_PATH.name} ({len(out)} file(s))")
    return out


def load() -> list[dict]:
    if not BLURBS_PATH.exists():
        return []
    return json.loads(BLURBS_PATH.read_text(encoding="utf-8")).get("files", [])


def as_prompt_block() -> str:
    entries = load()
    if not entries:
        return "(no file blurbs available)"
    parts = []
    for e in entries:
        parts.append(f"### {e['file']}\n{e['blurb']}")
    return "\n\n".join(parts)
