from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from core import rag
from core.verifier import split_into_claims, verify_claims_with_evidence, summarize_grounding
from core.auth import get_current_user, get_session_id
from core.models import User, Verification
from core.db import get_db, ensure_session
from core import schemas

router = APIRouter()

@router.post(
    "/",
    response_model=schemas.VerifyResponse,
    summary="Verify claim grounding",
    description="Split a generated answer into claims and verify each against the provided context chunks. Claims in the uncertain band are checked by an evidence judge that returns supported, contradicted, conflicting or insufficient verdicts with verbatim evidence.",
)
async def verify(body: schemas.VerifyRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = split_into_claims(body.answer)
    results = await verify_claims_with_evidence(claims, body.context_chunks, client=rag.client)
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
