"""Mongo backend — one collection of raw JSON sub-objects, Atlas Search wildcard index.

Design:
- Walk each source JSON. Every object that lives inside an array becomes one doc.
- Doc = { _file, _path, ...original fields untouched }
- Atlas Search index `rows_search` uses dynamic mapping so every string field is searchable
  without a schema. Add new JSON files with different shapes → still works.

Query surface:
- ingest_file(filename, raw_bytes) -> int (docs inserted)
- ensure_search_index() -> creates the index if missing (idempotent)
- search(terms, files=None, limit=20) -> list[dict] with a `_score` per doc
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Iterator

from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.errors import OperationFailure

load_dotenv()

DB_NAME = os.environ.get("MONGO_DB", "json_eval")
COLLECTION = "rows"
SEARCH_INDEX = "rows_search"

_client: MongoClient | None = None


def client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(os.environ.get(
            "MONGO_URI",
            "mongodb://localhost:27017/?directConnection=true",
        ))
    return _client


def rows() -> Collection:
    return client()[DB_NAME][COLLECTION]


def ping() -> str:
    info = client().server_info()
    uri = os.environ.get("MONGO_URI", "mongodb://localhost:27017/?directConnection=true")
    return f"MongoDB {info.get('version', '?')} @ {uri}"


# ---------- ingest ----------

def _walk(node: Any, file_name: str, path_parts: list[str]) -> Iterator[dict]:
    """Yield each object inside an array as a flat doc tagged with _file and _path.

    Non-array-of-objects children are traversed but only array-of-object leaves emit docs.
    Nested arrays/objects inside a row stay as-is inside `data` — the wildcard index still
    reaches them.
    """
    if isinstance(node, list) and node and all(isinstance(x, dict) for x in node):
        for i, item in enumerate(node):
            yield {
                "_file": file_name,
                "_path": f"{'.'.join(path_parts) or '$'}[{i}]",
                **item,
            }
            for k, v in item.items():
                if isinstance(v, (list, dict)):
                    yield from _walk(v, file_name, path_parts + [str(k), str(i)])
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (list, dict)):
                yield from _walk(v, file_name, path_parts + [str(k)])


def ingest_file(filename: str, raw_bytes: bytes) -> int:
    """Delete any existing docs for this file, then insert freshly-walked rows."""
    data = json.loads(raw_bytes.decode("utf-8-sig"))
    coll = rows()
    coll.delete_many({"_file": filename})
    docs = list(_walk(data, filename, []))
    if docs:
        coll.insert_many(docs)
    coll.create_index("_file")
    return len(docs)


def list_files() -> list[dict]:
    """Per-file doc counts, for the ingestion page."""
    return list(rows().aggregate([
        {"$group": {"_id": "$_file", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]))


def clear_all() -> int:
    n = rows().count_documents({})
    rows().drop()
    return n


# ---------- Atlas Search index ----------

def _index_exists(coll: Collection, name: str) -> bool:
    try:
        for idx in coll.list_search_indexes():
            if idx.get("name") == name:
                return True
    except OperationFailure:
        pass
    return False


def ensure_search_index() -> str:
    """Create the wildcard search index if missing. Returns status message."""
    coll = rows()
    if _index_exists(coll, SEARCH_INDEX):
        return f"{SEARCH_INDEX}: already exists"
    coll.database.command({
        "createSearchIndexes": COLLECTION,
        "indexes": [{
            "name": SEARCH_INDEX,
            "definition": {"mappings": {"dynamic": True}},
        }],
    })
    for _ in range(30):
        for idx in coll.list_search_indexes():
            if idx.get("name") == SEARCH_INDEX and idx.get("status") in ("READY", "STEADY"):
                return f"{SEARCH_INDEX}: ready"
        time.sleep(1)
    return f"{SEARCH_INDEX}: created (still building)"


# ---------- search ----------

def search(terms: str, files: list[str] | None = None, limit: int = 20) -> list[dict]:
    """Run $search with wildcard path; optional _file filter."""
    if not terms.strip():
        return []
    text_op: dict[str, Any] = {"query": terms, "path": {"wildcard": "*"}}
    search_stage: dict[str, Any] = {
        "index": SEARCH_INDEX,
        "text": text_op,
    }
    if files:
        search_stage = {
            "index": SEARCH_INDEX,
            "compound": {
                "must": [{"text": text_op}],
                "filter": [{"queryString": {
                    "defaultPath": "_file",
                    "query": " OR ".join(f'"{f}"' for f in files),
                }}],
            },
        }
    pipeline = [
        {"$search": search_stage},
        {"$addFields": {"_score": {"$meta": "searchScore"}}},
        {"$limit": limit},
    ]
    docs = list(rows().aggregate(pipeline))
    for d in docs:
        d["_id"] = str(d["_id"])
    return docs


# ---------- demo ----------

def demo() -> None:
    sample = {
        "months": [
            {"month": "2026-01", "owner": "ACME", "days": 10},
            {"month": "2026-02", "owner": "OMEGA", "days": 12},
        ],
    }
    walked = list(_walk(sample, "demo.json", []))
    assert len(walked) == 2, walked
    assert walked[0]["_file"] == "demo.json"
    assert walked[0]["_path"] == "months[0]"
    assert walked[0]["owner"] == "ACME"
    print("ok")


if __name__ == "__main__":
    demo()
