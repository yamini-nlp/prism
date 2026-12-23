import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from core.auth import get_current_user, get_session_id
from core.models import User, Document, Job, Generation, Verification
from core.db import get_db
from core.config import settings
from core.metrics import get_metrics, get_route_metrics
from core.errors import AppError
from core.limiter import limiter
from core.verifier import is_abstention, summarize_grounding
from eval.retrieval_benchmark import benchmark_lock, run_retrieval_benchmark

logger = logging.getLogger("prism")

router = APIRouter()

BENCHMARK_RATE_LIMIT = "4/minute"


def summarize_quality(generations, verifications) -> dict:
    latest: dict = {}
    for generation_id, claims, created_at in verifications:
        current = latest.get(generation_id)
        if current is None or created_at >= current[1]:
            latest[generation_id] = (claims or [], created_at)
    claims = [claim for items, _ in latest.values() for claim in items]
    stats = summarize_grounding(claims)
    answers_with_claims = [items for items, _ in latest.values() if items]
    flagged = sum(1 for items in answers_with_claims if any(c.get("label") == "unsupported" for c in items))
    abstained = sum(1 for answer, _, _, _ in generations if is_abstention(answer))
    scored = [float(score) for answer, score, _, _ in generations if not is_abstention(answer)]
    cited = sum(1 for _, _, citations, _ in generations if citations)

    def share(count: int, total: int):
        return round(count / total * 100, 1) if total else None

    return {
        "answers": len(generations),
        "answers_with_claims": len(answers_with_claims),
        "answers_with_unsupported_claim": flagged,
        "unsupported_answer_rate": share(flagged, len(answers_with_claims)),
        "abstained": abstained,
        "abstention_rate": share(abstained, len(generations)),
        "answers_with_citations": cited,
        "citation_rate": share(cited, len(generations)),
        "mean_confidence": round(sum(scored) / len(scored), 1) if scored else None,
        "claims": {
            "total": stats["total_claims"],
            "supported": stats["supported_count"],
            "uncertain": stats["uncertain_count"],
            "unsupported": stats["unsupported_count"],
            "contradicted": stats["contradicted_count"],
            "model_checked": sum(1 for c in claims if c.get("method") == "llm"),
        },
        "supported_rate": share(stats["supported_count"], stats["total_claims"]),
        "last_answer_at": max((created for _, _, _, created in generations), default=None),
    }


@router.get(
    "/quality",
    summary="Answer quality from your own questions",
    description="Claim support, abstention, citation and confidence figures computed from the stored answers of the current user.",
)
async def get_answer_quality(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)
    generations = (
        await db.execute(
            select(Generation.answer, Generation.confidence_score, Generation.citations, Generation.created_at)
            .where(Generation.session_id == session_id)
        )
    ).all()
    verifications = (
        await db.execute(
            select(Verification.generation_id, Verification.claims, Verification.created_at)
            .where(Verification.session_id == session_id, Verification.generation_id.is_not(None))
        )
    ).all()
    result = summarize_quality(generations, verifications)
    if result["last_answer_at"] is not None:
        result["last_answer_at"] = result["last_answer_at"].isoformat()
    return result


@router.post(
    "/retrieval-benchmark",
    summary="Measure retrieval on the bundled dataset",
    description="Index the bundled sample documents, run every answerable question through the retrieval methods and stream progress and results as newline-delimited JSON. No language model is called.",
)
@limiter.limit(BENCHMARK_RATE_LIMIT)
async def retrieval_benchmark(request: Request, current_user: User = Depends(get_current_user)):
    if benchmark_lock.locked():
        raise AppError("A benchmark is already running. Try again when it finishes.", code="benchmark_busy", status_code=409)

    async def stream():
        try:
            async for event in run_retrieval_benchmark():
                yield json.dumps(event) + "\n"
        except Exception:
            logger.exception("retrieval benchmark failed")
            yield json.dumps({"type": "error", "message": "The benchmark failed on the server. Check the server logs."}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


def _average_by_date(rows):
    buckets: dict[str, list[float]] = {}
    for ts, score in rows:
        buckets.setdefault(ts.date().isoformat(), []).append(float(score))
    return [
        {"date": date, "count": len(scores), "average_score": round(sum(scores) / len(scores), 1)}
        for date, scores in sorted(buckets.items())
    ]


def _bucket_by_date(timestamps):
    buckets: dict[str, int] = {}
    for ts in timestamps:
        key = ts.date().isoformat()
        buckets[key] = buckets.get(key, 0) + 1
    return [{"date": date, "count": count} for date, count in sorted(buckets.items())]


@router.get(
    "/summary",
    summary="Aggregate analytics summary",
    description="Aggregate document, generation, verification, and background job figures for the current session. Server-wide request latency is included only for accounts in EVAL_ADMIN_EMAILS.",
)
async def get_analytics_summary(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)

    document_timestamps = (
        await db.execute(select(Document.ingested_at).where(Document.session_id == session_id))
    ).scalars().all()

    generation_stats = (
        await db.execute(
            select(func.count(Generation.id), func.avg(Generation.confidence_score))
            .where(Generation.session_id == session_id)
        )
    ).one()
    generation_timestamps = (
        await db.execute(select(Generation.created_at).where(Generation.session_id == session_id))
    ).scalars().all()

    verification_stats = (
        await db.execute(
            select(func.count(Verification.id), func.avg(Verification.grounding_score))
            .where(Verification.session_id == session_id)
        )
    ).one()
    verification_rows = (
        await db.execute(
            select(Verification.created_at, Verification.grounding_score).where(Verification.session_id == session_id)
        )
    ).all()

    active_jobs_count = (
        await db.execute(
            select(func.count(Job.id)).where(
                Job.session_id == session_id, Job.status.in_(["pending", "processing"])
            )
        )
    ).scalar() or 0

    is_admin = (current_user.email or "").lower() in settings.eval_admin_email_set
    route_metrics = get_route_metrics() if is_admin else {}
    overall_metrics = get_metrics() if is_admin else {"total_requests": 0, "average_latency_ms": 0.0}
    latency_by_route = [
        {
            "route": route,
            "request_count": data["request_count"],
            "error_count": data["error_count"],
            "p50_latency_ms": data["p50_latency_ms"],
            "p95_latency_ms": data["p95_latency_ms"],
            "p99_latency_ms": data["p99_latency_ms"],
        }
        for route, data in sorted(route_metrics.items())
    ]

    return {
        "documents": {
            "total": len(document_timestamps),
            "over_time": _bucket_by_date(document_timestamps),
        },
        "generations": {
            "total": generation_stats[0] or 0,
            "average_confidence": round(float(generation_stats[1]), 1) if generation_stats[1] is not None else None,
            "over_time": _bucket_by_date(generation_timestamps),
        },
        "verifications": {
            "total": verification_stats[0] or 0,
            "average_grounding_score": round(float(verification_stats[1]), 1) if verification_stats[1] is not None else None,
            "over_time": _average_by_date(verification_rows),
        },
        "active_jobs": active_jobs_count,
        "requests": {
            "total_requests": overall_metrics["total_requests"],
            "average_latency_ms": overall_metrics["average_latency_ms"],
            "by_route": latency_by_route,
        },
    }
