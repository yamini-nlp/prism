from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from core.verifier import split_into_claims, verify_claims_async, summarize_grounding
from core.rag import client as llm_client
from core.limiter import limiter
from core.auth import get_current_user, get_session_id
from core.models import User, Verification
from core.db import get_db, ensure_session
from core import schemas

router = APIRouter()

VERIFY_RATE_LIMIT = "30/minute"

@router.post(
    "/",
    response_model=schemas.VerifyResponse,
    summary="Verify claim grounding",
    description="Split a generated answer into claims and verify each claim against the provided context chunks. Claims that lexical matching cannot settle are checked against the evidence by a language model. Each claim is labelled supported, uncertain or unsupported, with a verdict of supported, contradicted, unverifiable, conflicting, ambiguous or uncertain.",
)
@limiter.limit(VERIFY_RATE_LIMIT)
async def verify(request: Request, body: schemas.VerifyRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = split_into_claims(body.answer)
    results = await verify_claims_async(claims, body.context_chunks, client=llm_client)
    stats = summarize_grounding(results)

    session_id = get_session_id(current_user)
    try:
        await ensure_session(db, session_id)
        db.add(Verification(
            session_id=session_id,
            answer=body.answer,
            claims=results,
            total_claims=stats["total_claims"],
            supported_count=stats["supported_count"],
            unsupported_count=stats["unsupported_count"],
            grounding_score=stats["grounding_score"],
        ))
        await db.commit()
    except Exception:
        await db.rollback()

    return schemas.VerifyResponse(
        claims=[schemas.ClaimResult(**r) for r in results],
        **stats,
    )
