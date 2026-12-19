import logging
from typing import List, Sequence, Tuple

from app.utils.config import CHUNK_OVERLAP, CHUNK_SIZE

logger = logging.getLogger(__name__)


def chunk_spans(text: str) -> List[Tuple[str, int, int]]:
    """Chunks of the whitespace-normalized text as (chunk, start, end); offsets index the normalized text."""
    normalized = " ".join((text or "").split())
    if len(normalized) <= CHUNK_SIZE:
        return [(normalized, 0, len(normalized))]

    chunks: List[Tuple[str, int, int]] = []
    start = 0
    while start < len(normalized):
        end = min(len(normalized), start + CHUNK_SIZE)
        chunks.append((normalized[start:end], start, end))
        if end == len(normalized):
            break
        start = max(0, end - CHUNK_OVERLAP)
    return chunks


def chunk_text(text: str) -> List[str]:
    return [chunk for chunk, _, _ in chunk_spans(text)]


def pages_for_span(page_spans: Sequence[Sequence[int]], start: int, end: int) -> List[int]:
    """Textbook pages a chunk [start, end) really comes from, given [page_id, start, end] spans of the lesson text."""
    pages: List[int] = []
    for page_id, p_start, p_end in page_spans:
        if p_start < end and p_end > start and page_id not in pages:
            pages.append(page_id)
    return pages



