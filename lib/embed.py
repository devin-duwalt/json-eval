"""Azure OpenAI embeddings — one call for a query, batched calls for ingest."""

from __future__ import annotations

import os

from dotenv import load_dotenv
from openai import AzureOpenAI

load_dotenv()

DIMS = 1536  # text-embedding-3-small


def _client() -> AzureOpenAI:
    return AzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        api_version=os.environ["AZURE_OPENAI_API_VERSION"],
    )


def _deployment() -> str:
    return os.environ.get("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small")


def embed_many(texts: list[str], batch: int = 64) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        chunk = [t or " " for t in texts[i:i + batch]]  # API rejects empty strings
        resp = _client().embeddings.create(model=_deployment(), input=chunk)
        out.extend(d.embedding for d in resp.data)
    return out


def embed_one(text: str) -> list[float]:
    return embed_many([text])[0]
