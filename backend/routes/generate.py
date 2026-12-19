import hashlib
import json
import logging
from fastapi import APIRouter, Request, Depends
from fastapi.responses import StreamingResponse
from core.rag import stream_rag, persist_generation
from core.auth import get_current_user, get_session_id
from core.models import User
from core.limiter import limiter, GENERATE_RATE_LIMIT
from core.errors import ValidationAppError
from core.cache import get_cache, set_cache
from core.llm_config import DEFAULT_MODEL, SUPPORTED_MODELS, TOP_K_DEFAULT, TOP_K_MAX, TOP_K_MIN
from core.metrics import record_cache_hit, record_cache_miss
from core import schemas

router = APIRouter()
logger = logging.getLogger("prism")

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}

GENERATION_CACHE_TTL_SECONDS = 3600

def _generation_cache_key(session_id: str, query: str, top_k: int, model: str) -> str:
    digest = hashlib.sha256(f"{model}:{top_k}:{query.strip().lower()}".encode("utf-8")).hexdigest()
    return f"generate:{session_id}:{digest}"

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"

def _extract_done_payload(sse_event: str):
    if not sse_event.startswith("event: done\n"):
        return None
    for line in sse_event.split("\n"):
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
    return None

async def _cached_stream(cached_result: dict, session_id: str, query: str, model: str):
    yield _sse("retrieval", {
        "citations": cached_result.get("citations", []),
        "confidence_score": cached_result.get("confidence_score", 0.0),
    })
    yield _sse("token", {"token": cached_result.get("answer", "")})
    payload = dict(cached_result)
    if cached_result.get("generation_id"):
        payload["generation_id"] = await persist_generation(
            session_id=session_id,
            query=query,
            model=model,
            answer=cached_result.get("answer", ""),
            confidence=cached_result.get("confidence_score", 0.0),
            citations=cached_result.get("citations", []),
            hallucination_flags=cached_result.get("hallucination_flags", []),
            grounding=cached_result.get("grounding", []),
        )
    yield _sse("done", payload)

async def _live_stream(cache_key: str, query: str, session_id: str, top_k: int, model: str):
    final_payload = None
    try:
        async for event in stream_rag(query=query, session_id=session_id, top_k=top_k, model=model):
            payload = _extract_done_payload(event)
            if payload is not None:
                final_payload = payload
            yield event
    except Exception:
        logger.exception("unhandled error while streaming generation", extra={"session_id": session_id})
        message = "Something went wrong while generating the answer. Please try again."
        yield _sse("error", {"message": message, "code": "stream_failed"})
        yield _sse("done", {
            "answer": message,
            "citations": [],
            "confidence_score": 0.0,
            "hallucination_flags": [],
            "grounding": [],
            "error": {"code": "stream_failed", "message": message},
        })
        return

    if final_payload is not None and not final_payload.get("error"):
        await set_cache(cache_key, final_payload, GENERATION_CACHE_TTL_SECONDS)

@router.get(
    "/options",
    response_model=schemas.GenerateOptionsResponse,
    summary="Get supported generation settings",
    description="Return the models the backend accepts for generation and the allowed range for the top-k retrieval setting.",
)
async def generate_options(current_user: User = Depends(get_current_user)):
    return schemas.GenerateOptionsResponse(
        models=[schemas.ModelOption(id=model_id, label=label) for model_id, label in SUPPORTED_MODELS.items()],
        default_model=DEFAULT_MODEL,
        top_k=schemas.TopKLimits(min=TOP_K_MIN, max=TOP_K_MAX, default=TOP_K_DEFAULT),
    )


@router.post(
    "/",
    summary="Generate a grounded answer",
    description="Stream a retrieval-augmented answer as server-sent events (retrieval, token, done), including citations and grounding verification.",
    responses={200: {"content": {"text/event-stream": {}}, "description": "Server-sent event stream"}},
)
@limiter.limit(GENERATE_RATE_LIMIT)
async def generate(request: Request, body: schemas.GenerateRequest, current_user: User = Depends(get_current_user)):
    if not body.query.strip():
        raise ValidationAppError("Query cannot be empty.")

    session_id = get_session_id(current_user)
    cache_key = _generation_cache_key(session_id, body.query, body.top_k, body.model)
    cached_result = None if body.regenerate else await get_cache(cache_key)

    if cached_result is not None:
        record_cache_hit(cache_key)
        return StreamingResponse(_cached_stream(cached_result, session_id, body.query, body.model), media_type="text/event-stream", headers=SSE_HEADERS)

    record_cache_miss(cache_key)
    return StreamingResponse(
        _live_stream(cache_key, body.query, session_id, body.top_k, body.model),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
