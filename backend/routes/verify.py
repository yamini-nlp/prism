from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from core.verifier import split_into_claims, verify_claims, summarize_grounding
from core.auth import get_current_user, get_session_id
from core.models import User, Verification
from core.db import get_db, ensure_session
from core import schemas

router = APIRouter()

@router.post(
    "/",
    response_model=schemas.VerifyResponse,
    summary="Verify claim grounding",
    description="Split a generated answer into claims and verify each claim against the provided context chunks, returning a grounding score.",
)
async def verify(body: schemas.VerifyRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = split_into_claims(body.answer)
    results = verify_claims(claims, body.context_chunks)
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
