"""Build the handbook index.   uv run python -m app.rag.ingest [--dry-run]

One handbook page == one section (cover, appointments & cancellations, departments &
referrals, fees & insurance, arrival & visiting, telehealth & records — the brief's fixed
6-page layout), so each page becomes one text chunk. Tables (fees, referral rules, prep
steps) get an extra chunk each so a specific row is retrievable on its own instead of
buried in page prose.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
from datetime import datetime
from pathlib import Path

import fitz  # PyMuPDF

from app.rag.embeddings import embed_texts

logger = logging.getLogger(__name__)

HANDBOOK_DIR = Path(__file__).resolve().parents[2] / "data" / "handbooks"
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "handbooks")

NAME_RE = re.compile(
    r"^(?:(?P<campus>Northgate|Riverside|Eastfield)_Patient_Handbook|(?P<prep>Procedure_Prep_Guide))_(?P<year>\d{4})$"
)


def current_edition_year() -> int:
    """Current edition year, recomputed on every call instead of a hardcoded constant.

    Used by retrieve._build_filter() to default edition_year filters to "the current edition"
    when the caller doesn't ask for a specific year.
    """
    return datetime.now().year


def _parse_filename(stem: str) -> dict:
    m = NAME_RE.match(stem)
    if not m:
        logger.error("unrecognized handbook file name: %s", stem)
        raise ValueError(f"unrecognized handbook file name: {stem}")
    year = int(m.group("year"))
    return {
        "campus": m.group("campus") or "all",
        "edition_year": year,
        "doc_type": "prep_guide" if m.group("prep") else "handbook",
    }


def _table_to_markdown(rows: list[list[str | None]]) -> str:
    cleaned = [[(cell or "").strip() for cell in row] for row in rows if row]
    if not cleaned:
        return ""
    header, *body = cleaned
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(lines)


def _section_title(page_text: str) -> str:
    for line in page_text.splitlines():
        line = line.strip()
        if line:
            return line[:80]
    return "untitled"


def extract_chunks(pdf_path: Path) -> list[dict]:
    meta = _parse_filename(pdf_path.stem)
    chunks: list[dict] = []
    logger.info("extracting chunks from %s", pdf_path.name)
    try:
        with fitz.open(pdf_path) as doc:
            for page_index, page in enumerate(doc, start=1):
                text = page.get_text("text").strip()
                section = _section_title(text)
                if text:
                    chunks.append(
                        {
                            "chunk_id": f"{pdf_path.stem}_p{page_index}",
                            "text": text,
                            "source": pdf_path.name,
                            "page": page_index,
                            "section": section,
                            **meta,
                        }
                    )
                try:
                    tables = page.find_tables()
                except Exception as exc:
                    logger.warning("table detection failed on %s page %d: %s", pdf_path.name, page_index, exc)
                    tables = []
                for table_index, table in enumerate(tables, start=1):
                    markdown = _table_to_markdown(table.extract())
                    if not markdown:
                        continue
                    chunks.append(
                        {
                            "chunk_id": f"{pdf_path.stem}_p{page_index}_t{table_index}",
                            "text": f"Table ({section}):\n{markdown}",
                            "source": pdf_path.name,
                            "page": page_index,
                            "section": section,
                            **meta,
                        }
                    )
    except Exception as exc:
        logger.error("failed to extract chunks from %s: %s", pdf_path.name, exc)
        raise RuntimeError(f"failed to extract chunks from {pdf_path.name}: {exc}") from exc
    logger.debug("extracted %d chunks from %s", len(chunks), pdf_path.name)
    return chunks


def build_index(chunks: list[dict]) -> None:
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams

    vectors = embed_texts([c["text"] for c in chunks])
    dim = len(vectors[0])

    qdrant_url = os.getenv("QDRANT_URL", "http://localhost:6333")
    try:
        client = QdrantClient(url=qdrant_url)
        client.recreate_collection(
            collection_name=QDRANT_COLLECTION,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )
        points = [
            PointStruct(id=i, vector=vector, payload=chunk)
            for i, (vector, chunk) in enumerate(zip(vectors, chunks))
        ]
        client.upsert(collection_name=QDRANT_COLLECTION, points=points)
    except Exception as exc:
        logger.error("failed to index %d chunks into Qdrant at %s: %s", len(chunks), qdrant_url, exc)
        raise RuntimeError(f"failed to index chunks into Qdrant collection '{QDRANT_COLLECTION}' at {qdrant_url}: {exc}") from exc
    logger.info("indexed %d chunks (dim=%d) into Qdrant collection '%s'", len(chunks), dim, QDRANT_COLLECTION)


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run", action="store_true", help="extract and print chunk stats, skip embedding/indexing"
    )
    args = parser.parse_args()

    pdfs = sorted(HANDBOOK_DIR.glob("*.pdf"))
    logger.info("found %d handbook PDFs in %s", len(pdfs), HANDBOOK_DIR)

    chunks = [c for pdf in pdfs for c in extract_chunks(pdf)]
    table_chunks = sum(1 for c in chunks if "_t" in c["chunk_id"].rsplit("_p", 1)[-1])
    logger.info("extracted %d chunks (%d table chunks)", len(chunks), table_chunks)

    if args.dry_run:
        for c in chunks[:10]:
            logger.info("%s %s %s - %s", c["chunk_id"], c["campus"], c["edition_year"], c["section"])
        return

    build_index(chunks)


if __name__ == "__main__":
    main()
