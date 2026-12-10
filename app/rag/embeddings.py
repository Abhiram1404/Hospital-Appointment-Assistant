"""Embeddings via an OpenAI-compatible endpoint (OpenRouter by default).

Isolated from ingest/retrieve so the endpoint can be swapped (OpenRouter, OpenAI directly,
a self-hosted server) by changing env vars only — no local embedding model is loaded.
"""
from __future__ import annotations

import logging
import os

from openai import OpenAI, OpenAIError

logger = logging.getLogger(__name__)

_EMBED_MODEL = os.getenv("OPENROUTER_EMBED_MODEL", "openai/text-embedding-3-small")
_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            logger.error("OPENROUTER_API_KEY is not set")
            raise RuntimeError("OPENROUTER_API_KEY is not set; required to call the embedding model via OpenRouter")
        logger.debug("creating OpenRouter client (base_url=%s, model=%s)", _BASE_URL, _EMBED_MODEL)
        _client = OpenAI(api_key=api_key, base_url=_BASE_URL)
    return _client


def embed_texts(texts: list[str], batch_size: int = 64) -> list[list[float]]:
    client = _get_client()
    vectors: list[list[float]] = []
    total = len(texts)
    logger.info("embedding %d texts via %s (batch_size=%d)", total, _EMBED_MODEL, batch_size)
    for start in range(0, total, batch_size):
        batch = texts[start : start + batch_size]
        end = start + len(batch)
        logger.debug("requesting embeddings for batch %d-%d of %d", start, end, total)
        try:
            resp = client.embeddings.create(model=_EMBED_MODEL, input=batch)
        except OpenAIError as exc:
            logger.error("embedding request failed for batch %d-%d via %s: %s", start, end, _EMBED_MODEL, exc)
            raise RuntimeError(
                f"failed to embed texts {start}-{end} using model '{_EMBED_MODEL}' via OpenRouter: {exc}"
            ) from exc
        vectors.extend(item.embedding for item in resp.data)
    logger.info("received %d embedding vectors", len(vectors))
    return vectors
