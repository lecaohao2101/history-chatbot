"""Re-embed the already merged lessons with the current MODEL_EMBEDDING and make sure the Atlas
Vector Search index exists and matches. Use after changing MODEL_EMBEDDING / EMBEDDING_DIM.

    python -m app.chunk_embedding.reembed

Existing chunks are updated in place (upsert on doc_id + content_text); no extraction or
re-merge is done, so it only costs the embedding calls.
"""
import json
import logging
import time

from app.chunk_embedding.gemini_embedder import embed_and_store_lessons_gemini
from app.databases.vector_store import ensure_vector_search_index, get_vector_collection
from app.orchestrator.retriever import search_knowledge
from app.utils.config import (
    EMBEDDING_DIM,
    MODEL_EMBEDDING,
    MONGO_VECTOR_COLLECTION_GEMINI,
    OUTPUT_JSON_CHUNK_EMBEDDING_GEMINI,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("reembed")

SMOKE_QUERIES = ["Ngô Quyền và chiến thắng Bạch Đằng năm 938", "ý nghĩa chiến thắng Điện Biên Phủ 1954"]


def main() -> None:
    with open(OUTPUT_JSON_CHUNK_EMBEDDING_GEMINI, encoding="utf-8") as f:
        merged = json.load(f)
    logger.info("Re-embedding %s lessons with %s (%s dims)", len(merged.get("lessons") or []), MODEL_EMBEDDING, EMBEDDING_DIM)

    started = time.monotonic()
    embed_and_store_lessons_gemini(merged, mongo_collection_name=MONGO_VECTOR_COLLECTION_GEMINI)
    logger.info("Embedding done in %.0fs", time.monotonic() - started)

    col = get_vector_collection(MONGO_VECTOR_COLLECTION_GEMINI)
    by_model = list(col.aggregate([{"$group": {"_id": "$embedding_model", "n": {"$sum": 1}}}]))
    logger.info("Chunks by embedding model: %s", by_model)

    status = ensure_vector_search_index(MONGO_VECTOR_COLLECTION_GEMINI)
    logger.info("Vector Search index status: %s", status)

    for query in SMOKE_QUERIES:
        docs = search_knowledge(query, limit=3)
        logger.info("Smoke %r -> %s", query, [(d.get("topic"), round(d.get("score") or 0, 3)) for d in docs])


if __name__ == "__main__":
    main()
