import asyncio
import json
import logging
import re
from typing import cast, Iterable
from core.embedder import hybrid_search
from core.retrieval import retrieve_context
from core.verifier import split_into_claims, verify_claims_async, summarize_grounding, is_abstention, claim_support_weight
from core.llm_config import DEFAULT_MODEL, SUPPORTED_MODELS, TOP_K_DEFAULT, TOP_K_MAX, TOP_K_MIN, VERIFIER_MODEL
from core.db import AsyncSessionLocal, ensure_session
from core.models import Generation, Verification
from core.config import settings
import groq
from groq import AsyncGroq
from groq.types.chat import ChatCompletionMessageParam

logger = logging.getLogger("prism")

client = AsyncGroq(api_key=settings.groq_api_key, timeout=45.0, max_retries=1)

RETRIEVAL_TIMEOUT_SECONDS = 30.0
FIRST_TOKEN_TIMEOUT_SECONDS = 30.0
STREAM_IDLE_TIMEOUT_SECONDS = 20.0
POST_PROCESS_TIMEOUT_SECONDS = 15.0

SYSTEM_PROMPT = """You are Prism, a research intelligence assistant. Your job is to answer questions strictly based on the provided context chunks from research documents.

Rules:
- Only use information present in the provided context.
- Read every source before answering. A fact needed for one part of a question may appear in a different source from the rest.
- Answer every part of the question separately. If only some parts are answerable, answer those and name the parts that are not.
- You may combine facts across sources and apply simple reasoning, such as comparing a number of attendees with room capacities, then following the chosen item to its location.
- Treat abbreviations and full names as the same entity when the context makes the link clear.
- Match each number to the exact item it describes. Never transfer a limit, period or count from one item or category to another.
- If sources disagree, state both values with their citations and say which one the text marks as current, if it does.
- If the context does not contain enough information to answer, say so clearly.
- Always be precise and academic in tone.
- Do not hallucinate facts, numbers, or claims not present in the context.
- Structure your answer clearly with numbered points when listing multiple findings.
- Do not use markdown asterisks for bold — write plainly and clearly.
- Every context chunk you are given is labeled with a source number, e.g. "[Source 2: ...]". Whenever you state a fact drawn from a specific source, immediately append a bracketed citation marker with that source number, e.g. [2]. Use multiple markers back to back like [1][3] when a statement draws on more than one source.
- Write citation markers with plain ASCII square brackets only.
- Only use marker numbers that correspond to a source actually provided in the context. Never invent a marker number beyond the number of sources given.
"""

VALID_MODELS = set(SUPPORTED_MODELS)


def build_context(chunks: list[dict]) -> str:
    parts = []
    for i, chunk in enumerate(chunks):
        parts.append(
            f"[Source {i+1}: {chunk['source']} | Similarity: {chunk['score']:.2f}]\n{chunk['chunk']}"
        )
    return "\n\n---\n\n".join(parts)


def _clamp_unit(value: float) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 0.0


def compute_retrieval_relevance(chunks: list[dict]) -> float:
    if not chunks:
        return 0.0
    return _clamp_unit(max(c["score"] for c in chunks))


def assess_confidence(chunks: list[dict], grounding: list[dict]) -> dict:
    retrieval_relevance = round(compute_retrieval_relevance(chunks) * 100, 1)
    unverified = {
        "score": 0.0,
        "basis": "unverified",
        "retrieval_relevance": retrieval_relevance,
        "evidence_relevance": 0.0,
        "claim_support": 0.0,
        "claims_assessed": 0,
        "claims_supported": 0,
        "claims_contradicted": 0,
        "claims_unresolved": 0,
    }
    if not grounding:
        return unverified

    weights = [claim_support_weight(claim) for claim in grounding]
    claim_count = len(grounding)
    positive_weight = sum(w for w in weights if w > 0)
    net_support = max(0.0, sum(weights)) / claim_count

    weighted_relevance = 0.0
    for claim, weight in zip(grounding, weights):
        if weight <= 0:
            continue
        index = claim.get("source_chunk_index")
        if isinstance(index, int) and 0 <= index < len(chunks):
            weighted_relevance += weight * _clamp_unit(chunks[index]["score"])
    evidence_relevance = weighted_relevance / positive_weight if positive_weight > 0 else 0.0

    score = _clamp_unit(net_support * evidence_relevance)
    return {
        "score": round(score * 100, 1),
        "basis": "claim_support",
        "retrieval_relevance": retrieval_relevance,
        "evidence_relevance": round(evidence_relevance * 100, 1),
        "claim_support": round(net_support * 100, 1),
        "claims_assessed": claim_count,
        "claims_supported": sum(1 for c in grounding if c.get("label") == "supported"),
        "claims_contradicted": sum(1 for c in grounding if c.get("verdict") == "contradicted"),
        "claims_unresolved": sum(1 for c in grounding if c.get("label") == "uncertain"),
    }


def compute_confidence(chunks: list[dict], grounding: list[dict] | None = None) -> float:
    if grounding is None:
        return round(compute_retrieval_relevance(chunks) * 100, 1)
    return assess_confidence(chunks, grounding)["score"]


def build_citations(chunks: list[dict]) -> list[dict]:
    return [
        {
            "id": f"c{i+1}",
            "text": chunk["chunk"][:280] + ("..." if len(chunk["chunk"]) > 280 else ""),
            "source": chunk["source"],
            "score": chunk["score"],
            "chunk_index": chunk["chunk_index"],
        }
        for i, chunk in enumerate(chunks)
    ]


def _dedupe_chunks(chunks: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    order: list[str] = []
    for chunk in chunks:
        key = " ".join(chunk["chunk"].split()).strip().lower()
        existing = seen.get(key)
        if existing is None:
            seen[key] = chunk
            order.append(key)
        elif chunk["score"] > existing["score"]:
            seen[key] = chunk
    return [seen[key] for key in order]


_CITATION_VARIANT_RE = re.compile(r"【\s*(?:Source\s*)?(\d+)[^】]*】|\[\s*Source\s+(\d+)[^\]]*\]", re.IGNORECASE)


def normalize_citations(answer: str) -> str:
    return _CITATION_VARIANT_RE.sub(lambda m: f"[{m.group(1) or m.group(2)}]", answer)


def _retry_after_seconds(exc: groq.APIStatusError) -> float | None:
    try:
        return float(exc.response.headers.get("retry-after"))
    except (TypeError, ValueError, AttributeError):
        return None


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _error_payload(message: str, code: str) -> dict:
    return {
        "answer": message,
        "citations": [],
        "confidence_score": 0.0,
        "hallucination_flags": [],
        "grounding": [],
        "error": {"code": code, "message": message},
    }


async def persist_generation(
    session_id: str,
    query: str,
    model: str,
    answer: str,
    confidence: float,
    citations: list[dict],
    hallucination_flags: list[str],
    grounding: list[dict],
) -> str | None:
    stats = summarize_grounding(grounding)
    try:
        async with AsyncSessionLocal() as db:
            await asyncio.wait_for(ensure_session(db, session_id), timeout=POST_PROCESS_TIMEOUT_SECONDS)
            generation = Generation(
                session_id=session_id,
                query=query,
                answer=answer,
                model=model,
                confidence_score=confidence,
                citations=citations,
                hallucination_flags=hallucination_flags,
            )
            db.add(generation)
            await db.flush()
            if grounding:
                db.add(Verification(
                    generation_id=generation.id,
                    session_id=session_id,
                    answer=answer,
                    claims=grounding,
                    total_claims=stats["total_claims"],
                    supported_count=stats["supported_count"],
                    unsupported_count=stats["unsupported_count"],
                    grounding_score=stats["grounding_score"],
                ))
            await db.commit()
            return str(generation.id)
    except Exception:
        logger.exception("failed to persist generation/verification", extra={"session_id": session_id})
        return None


async def stream_rag(query: str, session_id: str, top_k: int = TOP_K_DEFAULT, model: str = DEFAULT_MODEL):
    if model not in VALID_MODELS:
        model = DEFAULT_MODEL
    top_k = max(TOP_K_MIN, min(int(top_k), TOP_K_MAX))

    try:
        async with AsyncSessionLocal() as db:
            retrieved = await asyncio.wait_for(
                retrieve_context(db, query, session_id, top_k, search=hybrid_search),
                timeout=RETRIEVAL_TIMEOUT_SECONDS,
            )
    except asyncio.TimeoutError:
        logger.error("hybrid_search timed out", extra={"session_id": session_id})
        message = "Retrieval is taking too long right now. Please try again in a moment."
        yield _sse("retrieval", {"citations": [], "confidence_score": 0.0})
        yield _sse("error", {"message": message, "code": "retrieval_timeout"})
        yield _sse("done", _error_payload(message, "retrieval_timeout"))
        return
    except Exception:
        logger.exception("hybrid_search failed", extra={"session_id": session_id})
        message = "Something went wrong while searching your documents. Please try again."
        yield _sse("retrieval", {"citations": [], "confidence_score": 0.0})
        yield _sse("error", {"message": message, "code": "retrieval_failed"})
        yield _sse("done", _error_payload(message, "retrieval_failed"))
        return

    if not retrieved:
        yield _sse("retrieval", {"citations": [], "confidence_score": 0.0})
        message = "No relevant documents found. Please ingest some research papers first."
        yield _sse("token", {"token": message})
        yield _sse("done", {
            "answer": message,
            "citations": [],
            "confidence_score": 0.0,
            "hallucination_flags": [],
            "grounding": [],
        })
        return

    retrieved = _dedupe_chunks(retrieved)

    context = build_context(retrieved)
    retrieval_confidence = compute_confidence(retrieved)
    citations = build_citations(retrieved)
    chunk_texts = [c["chunk"] for c in retrieved]

    yield _sse("retrieval", {
        "citations": citations,
        "confidence_score": retrieval_confidence,
        "confidence_basis": "retrieval",
    })

    messages = [
        {
            "role": "user",
            "content": (
                f"Context:\n{context}\n\n"
                f"Question: {query}\n\n"
                f"Answer based strictly on the context above. "
                f"Do not use ** for bold text — write in plain prose. "
                f"Cite the source number in brackets, e.g. [1], right after each fact you draw from it."
            ),
        }
    ]

    answer_parts: list[str] = []
    try:
        stream = await asyncio.wait_for(
            client.chat.completions.create(
                model=model,
                messages=cast(Iterable[ChatCompletionMessageParam], [{"role": "system", "content": SYSTEM_PROMPT}] + messages),
                temperature=0.1,
                max_tokens=2048,
                stream=True,
                extra_body={"reasoning_effort": "medium"},
            ),
            timeout=FIRST_TOKEN_TIMEOUT_SECONDS,
        )

        stream_iter = stream.__aiter__()
        while True:
            try:
                chunk = await asyncio.wait_for(stream_iter.__anext__(), timeout=STREAM_IDLE_TIMEOUT_SECONDS)
            except StopAsyncIteration:
                break
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            token = getattr(delta, "content", None)
            if token:
                answer_parts.append(token)
                yield _sse("token", {"token": token})
    except asyncio.TimeoutError:
        logger.error("groq stream timed out", extra={"session_id": session_id})
        message = "The model took too long to respond. Please try again."
        yield _sse("error", {"message": message, "code": "generation_timeout"})
        payload = _error_payload(message, "generation_timeout")
        if answer_parts:
            payload.update({
                "answer": normalize_citations("".join(answer_parts)),
                "citations": citations,
                "confidence_score": 0.0,
            })
        yield _sse("done", payload)
        return
    except groq.AuthenticationError as exc:
        logger.error(
            "groq authentication failed",
            extra={"session_id": session_id, "status_code": exc.status_code, "body": exc.body},
        )
        message = "The language model rejected the API key. Check GROQ_API_KEY on the server."
        yield _sse("error", {"message": message, "code": "generation_auth_failed"})
        yield _sse("done", _error_payload(message, "generation_auth_failed"))
        return
    except groq.RateLimitError as exc:
        logger.error(
            "groq rate limit exceeded",
            extra={"session_id": session_id, "status_code": exc.status_code, "body": exc.body},
        )
        message = "The model is receiving too many requests right now. Please wait a moment and try again."
        payload = _error_payload(message, "generation_rate_limited")
        payload["error"]["retry_after"] = _retry_after_seconds(exc)
        yield _sse("error", {"message": message, "code": "generation_rate_limited"})
        yield _sse("done", payload)
        return
    except groq.NotFoundError as exc:
        logger.error(
            "groq model not found",
            extra={"session_id": session_id, "model": model, "status_code": exc.status_code, "body": exc.body},
        )
        message = "The model failed to generate a response. Please try again."
        yield _sse("error", {"message": message, "code": "generation_failed"})
        yield _sse("done", _error_payload(message, "generation_failed"))
        return
    except groq.APIStatusError as exc:
        logger.error(
            "groq api returned an error status",
            extra={"session_id": session_id, "status_code": exc.status_code, "body": exc.body},
        )
        message = "The model failed to generate a response. Please try again."
        yield _sse("error", {"message": message, "code": "generation_failed"})
        yield _sse("done", _error_payload(message, "generation_failed"))
        return
    except groq.APIConnectionError as exc:
        logger.error(
            "could not reach groq api",
            extra={"session_id": session_id, "error": str(exc)},
        )
        message = "The model failed to generate a response. Please try again."
        yield _sse("error", {"message": message, "code": "generation_failed"})
        yield _sse("done", _error_payload(message, "generation_failed"))
        return
    except Exception:
        logger.exception("groq generation failed", extra={"session_id": session_id})
        message = "The model failed to generate a response. Please try again."
        yield _sse("error", {"message": message, "code": "generation_failed"})
        yield _sse("done", _error_payload(message, "generation_failed"))
        return

    answer = normalize_citations("".join(answer_parts)).strip()
    if not answer:
        message = "The model returned an empty response. Please try again."
        yield _sse("error", {"message": message, "code": "generation_empty"})
        yield _sse("done", _error_payload(message, "generation_empty"))
        return

    abstained = is_abstention(answer)

    try:
        claims = split_into_claims(answer)
        grounding = await verify_claims_async(claims, chunk_texts, client=client, model=VERIFIER_MODEL)
    except Exception:
        logger.exception("claim verification failed", extra={"session_id": session_id})
        grounding = []

    confidence_details = assess_confidence(retrieved, grounding)
    if abstained:
        confidence_details = {**confidence_details, "score": 0.0, "basis": "abstained"}
    confidence = confidence_details["score"]

    hallucination_flags = [g["claim"] for g in grounding if g["label"] == "unsupported"]
    generation_id = await persist_generation(
        session_id=session_id,
        query=query,
        model=model,
        answer=answer,
        confidence=confidence,
        citations=citations,
        hallucination_flags=hallucination_flags,
        grounding=grounding,
    )

    yield _sse("done", {
        "answer": answer,
        "citations": citations,
        "confidence_score": confidence,
        "hallucination_flags": hallucination_flags,
        "grounding": grounding,
        "confidence_details": confidence_details,
        "abstained": abstained,
        "generation_id": generation_id,
    })
