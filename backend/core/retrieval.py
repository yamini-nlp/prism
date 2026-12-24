import asyncio
import re
from typing import Any, Awaitable, Callable

import numpy as np

from core import embedder
from core.config import settings

FULL_CONTEXT_WORD_BUDGET = 2400
EXPANDED_CONTEXT_WORD_BUDGET = 2400
MAX_SUB_QUERIES = 4
NEIGHBOR_RADIUS = 1

_SUB_QUERY_SPLIT_RE = re.compile(
    r"(?<=[?!.;])\s+|,?\s+\b(?:and|also)\b\s+(?=(?:how|what|where|when|who|which|why|is|are|does|do|can)\b)",
    re.IGNORECASE,
)

Search = Callable[..., Awaitable[list[dict]]]


def split_query(query: str) -> list[str]:
    full = query.strip()
    queries = [full]
    for part in _SUB_QUERY_SPLIT_RE.split(full):
        part = part.strip(" ,")
        if len(part.split()) >= 3 and part not in queries:
            queries.append(part)
    return queries[:MAX_SUB_QUERIES]


def _word_count(text: str) -> int:
    return len(text.split())


def _as_result(row: Any, score: float) -> dict:
    return {"chunk": row.chunk, "source": row.source, "score": score, "chunk_index": row.chunk_index}


async def _score_rows(queries: list[str], rows: list) -> list[float]:
    if not rows:
        return []
    if settings.reranker_enabled:
        documents = [row.chunk for row in rows]

        def rerank() -> np.ndarray:
            model = embedder._get_reranker_model()
            logits = np.array([list(model.rerank(query, documents)) for query in queries])
            return 1.0 / (1.0 + np.exp(-logits.max(axis=0)))

        return [float(score) for score in await asyncio.to_thread(rerank)]

    vectors = [(await asyncio.to_thread(embedder.embed_query, query))[0] for query in queries]
    return [
        max(float(np.dot(vector, np.asarray(row.embedding, dtype="float32"))) for vector in vectors)
        for row in rows
    ]


def _interleave(result_lists: list[list[dict]]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for rank in range(max((len(results) for results in result_lists), default=0)):
        for results in result_lists:
            if rank >= len(results):
                continue
            item = results[rank]
            key = (item["source"], item["chunk_index"], item["chunk"])
            if key not in merged or item["score"] > merged[key]["score"]:
                merged[key] = item
    return list(merged.values())


async def retrieve_context(db: Any, query: str, session_id: str, top_k: int, search: Search) -> list[dict]:
    queries = split_query(query)
    result_lists = []
    for sub_query in queries:
        result_lists.append(await search(db, sub_query, session_id, top_k=top_k))
    hits = _interleave(result_lists)
    if not hits:
        return []

    rows = list(await embedder._fetch_all_chunks(db, session_id))
    if not rows:
        return hits[:top_k]

    if sum(_word_count(row.chunk) for row in rows) <= FULL_CONTEXT_WORD_BUDGET:
        scores = await _score_rows(queries, rows)
        return [_as_result(row, score) for row, score in zip(rows, scores)]

    selected = hits[: max(top_k, len(queries))]
    by_position = {(row.document_id, row.chunk_index): row for row in rows}
    by_content = {(row.source, row.chunk_index, row.chunk): row for row in rows}
    seen = {(item["source"], item["chunk_index"], item["chunk"]) for item in selected}
    used_words = sum(_word_count(item["chunk"]) for item in selected)
    neighbors = []
    for item in selected:
        row = by_content.get((item["source"], item["chunk_index"], item["chunk"]))
        if row is None:
            continue
        for offset in range(-NEIGHBOR_RADIUS, NEIGHBOR_RADIUS + 1):
            neighbor = by_position.get((row.document_id, row.chunk_index + offset))
            if neighbor is None:
                continue
            key = (neighbor.source, neighbor.chunk_index, neighbor.chunk)
            words = _word_count(neighbor.chunk)
            if key in seen or used_words + words > EXPANDED_CONTEXT_WORD_BUDGET:
                continue
            seen.add(key)
            used_words += words
            neighbors.append(neighbor)
    scores = await _score_rows(queries, neighbors)
    return selected + [_as_result(row, score) for row, score in zip(neighbors, scores)]
