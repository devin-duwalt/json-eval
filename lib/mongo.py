"""Mongo backend — one collection of raw JSON sub-objects, hybrid search (text + vector).

- Walk each source JSON. Every object that lives inside an array becomes one doc.
- Doc = { _file, _path, ...original fields, embedding: [1536] }
- Two Atlas Search indexes:
    rows_search  : dynamic-mapping text index (lexical, $search)
    rows_vector  : vectorSearch index on `embedding` (semantic, $vectorSearch)
- search() fuses both via Reciprocal Rank Fusion — exact tokens still hit, vague intent still finds.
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

from . import embed

load_dotenv()

DB_NAME = os.environ.get("MONGO_DB", "json_eval")
COLLECTION = "rows"
SEARCH_INDEX = "rows_search"
VECTOR_INDEX = "rows_vector"
VECTOR_DIMS = 1536  # text-embedding-3-small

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


def ingest_file(filename: str, raw_bytes: bytes, log=None) -> int:
    log = log or (lambda _m: None)
    data = json.loads(raw_bytes.decode("utf-8-sig"))
    coll = rows()
    coll.delete_many({"_file": filename})
    docs = list(_walk(data, filename, []))
    if docs:
        log(f"  embedding {len(docs)} doc(s)...")
        texts = [embed.doc_to_text(d) for d in docs]
        vectors = embed.embed_batch(texts)
        for d, v in zip(docs, vectors):
            d["embedding"] = v
        log(f"  inserting {len(docs)} doc(s)")
        coll.insert_many(docs)
    coll.create_index("_file")
    return len(docs)


def list_files() -> list[dict]:
    return list(rows().aggregate([
        {"$group": {"_id": "$_file", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]))


def clear_all() -> int:
    n = rows().count_documents({})
    rows().drop()
    return n


# ---------- Atlas Search indexes ----------

def _index_exists(coll: Collection, name: str) -> bool:
    try:
        for idx in coll.list_search_indexes():
            if idx.get("name") == name:
                return True
    except OperationFailure:
        pass
    return False


def _wait_ready(coll: Collection, name: str, secs: int = 30) -> str:
    for _ in range(secs):
        for idx in coll.list_search_indexes():
            if idx.get("name") == name and idx.get("status") in ("READY", "STEADY"):
                return f"{name}: ready"
        time.sleep(1)
    return f"{name}: created (still building)"


def ensure_search_index() -> str:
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
    return _wait_ready(coll, SEARCH_INDEX)


def ensure_vector_index() -> str:
    coll = rows()
    if _index_exists(coll, VECTOR_INDEX):
        return f"{VECTOR_INDEX}: already exists"
    coll.database.command({
        "createSearchIndexes": COLLECTION,
        "indexes": [{
            "name": VECTOR_INDEX,
            "type": "vectorSearch",
            "definition": {
                "fields": [
                    {
                        "type": "vector",
                        "path": "embedding",
                        "numDimensions": VECTOR_DIMS,
                        "similarity": "cosine",
                    },
                    {"type": "filter", "path": "_file"},
                ]
            },
        }],
    })
    return _wait_ready(coll, VECTOR_INDEX)


# ---------- search ----------

_PROJECT_STAGE = {"$project": {"embedding": 0}}


def _text_search(terms: str, files: list[str] | None, limit: int) -> list[dict]:
    text_op: dict[str, Any] = {"query": terms, "path": {"wildcard": "*"}}
    stage: dict[str, Any] = {"index": SEARCH_INDEX, "text": text_op}
    if files:
        stage = {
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
        {"$search": stage},
        {"$addFields": {"_text_score": {"$meta": "searchScore"}}},
        {"$limit": limit},
        _PROJECT_STAGE,
    ]
    return list(rows().aggregate(pipeline))


def _vector_search(query_vec: list[float], files: list[str] | None, limit: int) -> list[dict]:
    stage: dict[str, Any] = {
        "index": VECTOR_INDEX,
        "path": "embedding",
        "queryVector": query_vec,
        "numCandidates": max(limit * 10, 100),
        "limit": limit,
    }
    if files:
        stage["filter"] = {"_file": {"$in": files}}
    pipeline = [
        {"$vectorSearch": stage},
        {"$addFields": {"_vector_score": {"$meta": "vectorSearchScore"}}},
        _PROJECT_STAGE,
    ]
    return list(rows().aggregate(pipeline))


def _rrf(text_docs: list[dict], vector_docs: list[dict], limit: int, k: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion. score(doc) = sum(1 / (k + rank_in_list))."""
    fused: dict[str, dict] = {}
    for rank, d in enumerate(text_docs):
        key = str(d["_id"])
        d["_id"] = key
        entry = fused.setdefault(key, {"doc": d, "score": 0.0})
        entry["score"] += 1.0 / (k + rank + 1)
    for rank, d in enumerate(vector_docs):
        key = str(d["_id"])
        d["_id"] = key
        entry = fused.get(key)
        if entry is None:
            entry = fused.setdefault(key, {"doc": d, "score": 0.0})
        else:
            # keep original doc but merge vector_score if present
            if "_vector_score" in d:
                entry["doc"]["_vector_score"] = d["_vector_score"]
        entry["score"] += 1.0 / (k + rank + 1)
    ranked = sorted(fused.values(), key=lambda e: e["score"], reverse=True)[:limit]
    out = []
    for e in ranked:
        d = e["doc"]
        d["_score"] = round(e["score"], 6)
        out.append(d)
    return out


def search(
    terms: str,
    query_embedding: list[float] | None = None,
    files: list[str] | None = None,
    limit: int = 20,
) -> list[dict]:
    """Hybrid text + vector search, fused with RRF. Pass query_embedding=None for text-only."""
    text_docs = _text_search(terms, files, limit) if terms.strip() else []
    vector_docs = _vector_search(query_embedding, files, limit) if query_embedding else []
    if not text_docs and not vector_docs:
        return []
    if not vector_docs:
        for d in text_docs:
            d["_id"] = str(d["_id"])
            d["_score"] = d.get("_text_score", 0.0)
        return text_docs[:limit]
    if not text_docs:
        for d in vector_docs:
            d["_id"] = str(d["_id"])
            d["_score"] = d.get("_vector_score", 0.0)
        return vector_docs[:limit]
    return _rrf(text_docs, vector_docs, limit)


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

    # RRF sanity: doc in both lists ranks higher than doc in only one.
    t = [{"_id": "a"}, {"_id": "b"}]
    v = [{"_id": "b"}, {"_id": "c"}]
    fused = _rrf(t, v, limit=5)
    ids = [d["_id"] for d in fused]
    assert ids[0] == "b", ids
    print("ok")


if __name__ == "__main__":
    demo()
