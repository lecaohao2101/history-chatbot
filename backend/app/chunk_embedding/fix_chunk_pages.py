"""Correct the page numbers of the chunks already stored in Mongo, WITHOUT re-embedding.

Older runs stored every page of a lesson on every chunk (`page_ids` = the whole lesson, `page_id` = its first page),
so citations like "trang 146, 147, 150" were only approximate. This rebuilds the lessons from the extracted pages,
maps each chunk to the pages it really covers (chunking.pages_for_span) and updates `page_ids` / `page_id` of the
matching stored chunk (matched on doc_id + content_text; the text and the vector are never touched).

    python -m app.chunk_embedding.fix_chunk_pages            # dry run: reads Mongo, prints a report, writes nothing
    python -m app.chunk_embedding.fix_chunk_pages --apply    # performs the updates
"""
from __future__ import annotations

import argparse
import logging
import statistics
from typing import Any, Dict, List

from pymongo import UpdateOne

from app.chunk_embedding.chunking import chunk_spans, pages_for_span
from app.chunk_embedding.preprocessing import merge_lessons_from_history_db
from app.databases.database import get_collection
from app.utils.config import MONGO_VECTOR_COLLECTION_GEMINI, OUTPUT_JSON_DATA

logger = logging.getLogger(__name__)


def plan_updates(collection) -> Dict[str, Any]:
    lessons = merge_lessons_from_history_db(OUTPUT_JSON_DATA)["lessons"]
    stored = {
        (d["doc_id"], d["content_text"]): d.get("page_ids") or []
        for d in collection.find({}, {"doc_id": 1, "content_text": 1, "page_ids": 1})
    }
    ops: List[UpdateOne] = []
    before: List[int] = []
    after: List[int] = []
    unmatched = unchanged = 0
    for lesson in lessons:
        for chunk, start, end in chunk_spans(str(lesson.get("merged_text") or "").strip()):
            if len(chunk.strip()) <= 20:
                continue
            key = (lesson["lesson_key"], chunk)
            if key not in stored:
                unmatched += 1
                continue
            pages = pages_for_span(lesson["page_spans"], start, end) or list(lesson["page_ids"])
            before.append(len(stored[key]))
            after.append(len(pages))
            if stored[key] == pages:
                unchanged += 1
                continue
            ops.append(UpdateOne({"doc_id": key[0], "content_text": key[1]}, {"$set": {"page_ids": pages, "page_id": pages[0]}}))
    return {
        "ops": ops, "stored": len(stored), "unmatched_rebuilt_chunks": unmatched, "unchanged": unchanged,
        "pages_per_chunk_before": (statistics.median(before), max(before)) if before else None,
        "pages_per_chunk_after": (statistics.median(after), max(after)) if after else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the corrections (default: dry run)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    collection = get_collection(MONGO_VECTOR_COLLECTION_GEMINI)
    plan = plan_updates(collection)
    ops = plan.pop("ops")
    print({**plan, "to_update": len(ops)})
    if not args.apply:
        print("DRY RUN: nothing was written. Re-run with --apply to update the stored chunks.")
        return
    if ops:
        result = collection.bulk_write(ops, ordered=False)
        print("updated:", result.modified_count)


if __name__ == "__main__":
    main()
