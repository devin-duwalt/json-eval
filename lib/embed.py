"""Azure OpenAI embeddings + flat text rendering of Mongo docs."""

from __future__ import annotations

import json
import os

from dotenv import load_dotenv
from openai import AzureOpenAI

load_dotenv()

# text-embedding-3-small = 1536 dims. Change VECTOR_DIMS in lib/mongo.py if you swap models.
_EMBED_BATCH = 500

_client: AzureOpenAI | None = None


def _get_client() -> AzureOpenAI:
    global _client
    if _client is None:
        _client = AzureOpenAI(
            azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            api_version=os.environ["AZURE_OPENAI_API_VERSION"],
        )
    return _client


def _deployment() -> str:
    return os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"]


def doc_to_text(doc: dict) -> str:
    """Flat 'key: value; key: value; ...' rendering. Nested arrays/objects are JSON-stringified.
    Skips Mongo bookkeeping fields."""
    parts: list[str] = []
    for k, v in doc.items():
        if k in ("_id", "embedding") or k.startswith("_"):
            # keep _file / _path — they carry semantic signal
            if k in ("_file", "_path"):
                parts.append(f"{k[1:]}: {v}")
            continue
        if isinstance(v, (dict, list)):
            v = json.dumps(v, default=str, ensure_ascii=False)
        parts.append(f"{k}: {v}")
    return "; ".join(parts)


def embed(text: str) -> list[float]:
    resp = _get_client().embeddings.create(model=_deployment(), input=text or " ")
    return resp.data[0].embedding


def embed_batch(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), _EMBED_BATCH):
        chunk = [t or " " for t in texts[i : i + _EMBED_BATCH]]
        resp = _get_client().embeddings.create(model=_deployment(), input=chunk)
        out.extend(d.embedding for d in resp.data)
    return out
