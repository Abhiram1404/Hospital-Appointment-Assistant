from __future__ import annotations

import os

from app.contract import traced_tool
from app.rag.embeddings import embed_texts
from app.rag.ingest import QDRANT_COLLECTION, current_edition_year


def _client():
    from qdrant_client import QdrantClient

    return QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"))


def _build_filter(filters: dict):
    from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

    must = []
    campus = filters.get("campus")
    if campus:
        # the prep guide is tagged campus="all" and applies everywhere
        must.append(FieldCondition(key="campus", match=MatchAny(any=[campus, "all"])))
    # Default to the current edition unless the caller asked for a specific year
    # (e.g. the patient explicitly asked about the 2025 rules).
    edition_year = filters.get("edition_year", current_edition_year())
    must.append(FieldCondition(key="edition_year", match=MatchValue(value=edition_year)))
    return Filter(must=must) if must else None


@traced_tool("retrieve")
def retrieve(query: str, filters: dict, top_k: int = 6) -> list[dict]:
    """Search handbook chunks. `filters` is recorded in the trace, so make it reflect the real filter you apply,
    e.g. {"campus": "Riverside", "edition_year": 2026}. edition_year defaults to the current edition
    when omitted; pass it explicitly only when the patient asks about a specific (e.g. superseded) year.

    Return [{"text", "source", "page", "section", "score", "chunk_id"}, ...]
    """
    vector = embed_texts([query])[0]
    hits = _client().query_points(
        collection_name=QDRANT_COLLECTION,
        query=vector,
        query_filter=_build_filter(filters),
        limit=top_k,
    ).points
    return [
        {
            "text": hit.payload["text"],
            "source": hit.payload["source"],
            "page": hit.payload["page"],
            "section": hit.payload.get("section"),
            "score": hit.score,
            "chunk_id": hit.payload.get("chunk_id"),
        }
        for hit in hits
    ]
