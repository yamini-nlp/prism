import asyncio
import math
import statistics
import time
from datetime import datetime, timezone
from typing import AsyncIterator, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.db import AsyncSessionLocal
from core.embedder import (
    EMBED_MODEL_NAME,
    RERANKER_MODEL_NAME,
    _bm25_search,
    _dense_search,
    _fetch_all_chunks,
    _reciprocal_rank_fusion,
    chunk_text,
    embed_and_store,
    embed_query,
    hybrid_search,
    reset_storage,
)
from eval.evaluate import SAMPLE_DOCS_DIR, TOP_K, _ratio, load_dataset

BENCHMARK_SESSION_ID = "retrieval-benchmark"
CANDIDATE_K = TOP_K * 3
CUTOFFS = (1, 3, 5)

benchmark_lock = asyncio.Lock()


def _rank(sources: list[str], expected: str) -> Optional[int]:
    return sources.index(expected) + 1 if expected in sources else None


def _elapsed_ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def _percentile(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * pct / 100
    low = math.floor(position)
    high = math.ceil(position)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 1)


def random_hit_probability(total_chunks: int, relevant_chunks: int, k: int) -> float:
    if total_chunks <= 0 or relevant_chunks <= 0:
        return 0.0
    drawn = min(k, total_chunks)
    return 1.0 - math.comb(total_chunks - relevant_chunks, drawn) / math.comb(total_chunks, drawn)


def summarize_method(key: str, label: str, ranks: list[Optional[int]], latencies: list[float]) -> dict:
    total = len(ranks)
    return {
        "key": key,
        "label": label,
        "recall": {str(k): _ratio(sum(1 for r in ranks if r is not None and r <= k), total) for k in CUTOFFS},
        "mrr": round(statistics.fmean([1 / r if r else 0.0 for r in ranks]), 3) if ranks else None,
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
    }


def _method_labels() -> dict[str, str]:
    production = "Hybrid + reranker (live)" if settings.reranker_enabled else "Hybrid (live)"
    labels = {"bm25": "BM25 only", "dense": "Dense only"}
    if settings.reranker_enabled:
        labels["fusion"] = "Hybrid without reranker"
    labels["production"] = production
    return labels


async def _index_sample_docs(db: AsyncSession) -> dict[str, int]:
    paths = sorted(SAMPLE_DOCS_DIR.glob("*.txt"))
    if not paths:
        raise RuntimeError("No sample documents were found.")
    await reset_storage(db, BENCHMARK_SESSION_ID)
    counts: dict[str, int] = {}
    for path in paths:
        chunks = chunk_text(path.read_text(encoding="utf-8"))
        counts[path.name] = await embed_and_store(
            db, chunks, source=path.name, session_id=BENCHMARK_SESSION_ID, source_type="text", title=path.stem
        )
    return counts


async def _query_methods(db: AsyncSession, question: str) -> dict[str, tuple[list[str], float]]:
    results: dict[str, tuple[list[str], float]] = {}

    start = time.perf_counter()
    chunks = await _fetch_all_chunks(db, BENCHMARK_SESSION_ID)
    source_by_id = {c.id: c.source for c in chunks}
    bm25_ranked = _bm25_search(chunks, question, CANDIDATE_K)
    bm25_ms = _elapsed_ms(start)
    results["bm25"] = ([source_by_id[i] for i, _ in bm25_ranked[:TOP_K]], bm25_ms)

    start = time.perf_counter()
    dense = await _dense_search(db, BENCHMARK_SESSION_ID, question, CANDIDATE_K)
    dense_ms = _elapsed_ms(start)
    results["dense"] = ([chunk.source for chunk, _ in dense[:TOP_K]], dense_ms)

    if settings.reranker_enabled:
        start = time.perf_counter()
        fused = _reciprocal_rank_fusion([(chunk.id, score) for chunk, score in dense], bm25_ranked)
        fusion_ms = dense_ms + bm25_ms + _elapsed_ms(start)
        results["fusion"] = ([source_by_id[i] for i, _ in fused[:TOP_K] if i in source_by_id], fusion_ms)

    start = time.perf_counter()
    live = await hybrid_search(db, question, BENCHMARK_SESSION_ID, top_k=TOP_K)
    results["production"] = ([item["source"] for item in live], _elapsed_ms(start))
    return results


async def run_retrieval_benchmark() -> AsyncIterator[dict]:
    dataset = load_dataset()
    questions = [item for item in dataset if item["answerable"]]
    total = len(questions)
    labels = _method_labels()
    ranks: dict[str, list[Optional[int]]] = {key: [] for key in labels}
    latencies: dict[str, list[float]] = {key: [] for key in labels}
    cases: list[dict] = []
    started = time.perf_counter()

    async with benchmark_lock:
        yield {"type": "progress", "stage": "indexing", "completed": 0, "total": total}
        async with AsyncSessionLocal() as db:
            try:
                counts = await _index_sample_docs(db)
                total_chunks = sum(counts.values())
                await asyncio.to_thread(embed_query, "warmup")
                for position, item in enumerate(questions, start=1):
                    expected = item["expected_source"]
                    outcome = await _query_methods(db, item["question"])
                    case_ranks: dict[str, Optional[int]] = {}
                    for key, (sources, elapsed) in outcome.items():
                        rank = _rank(sources, expected)
                        ranks[key].append(rank)
                        latencies[key].append(elapsed)
                        case_ranks[key] = rank
                    cases.append({"question": item["question"], "expected_source": expected, "ranks": case_ranks})
                    yield {"type": "progress", "stage": "querying", "completed": position, "total": total}

                baseline = {
                    str(k): round(
                        statistics.fmean(
                            random_hit_probability(total_chunks, counts.get(item["expected_source"], 0), k) for item in questions
                        )
                        * 100,
                        1,
                    )
                    for k in CUTOFFS
                }
                result = {
                    "type": "result",
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "duration_seconds": round(time.perf_counter() - started, 1),
                    "questions": total,
                    "documents": len(counts),
                    "chunks": total_chunks,
                    "embedding_model": EMBED_MODEL_NAME,
                    "reranker_model": RERANKER_MODEL_NAME if settings.reranker_enabled else None,
                    "random_baseline": baseline,
                    "methods": [summarize_method(key, labels[key], ranks[key], latencies[key]) for key in labels],
                    "cases": cases,
                }
            finally:
                await db.rollback()
                await reset_storage(db, BENCHMARK_SESSION_ID)
        yield result