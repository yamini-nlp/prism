import uuid
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from core.auth import get_current_user, get_session_id
from core.db import get_db
from core.errors import NotFoundError
from core.models import Generation, User
from core import schemas

router = APIRouter()


def _serialize(generation: Generation) -> schemas.GenerationRecordResponse:
    verifications = sorted(generation.verifications, key=lambda v: v.created_at, reverse=True)
    latest = verifications[0] if verifications else None
    return schemas.GenerationRecordResponse(
        id=str(generation.id),
        query=generation.query,
        answer=generation.answer,
        model=generation.model,
        confidence_score=generation.confidence_score,
        citations=list(generation.citations or []),
        hallucination_flags=list(generation.hallucination_flags or []),
        grounding=list(latest.claims or []) if latest is not None else [],
        verification=schemas.GenerationVerificationSummary(
            id=str(latest.id),
            total_claims=latest.total_claims,
            supported_count=latest.supported_count,
            unsupported_count=latest.unsupported_count,
            grounding_score=latest.grounding_score,
            created_at=latest.created_at,
        ) if latest is not None else None,
        created_at=generation.created_at,
    )


@router.get(
    "/",
    response_model=list[schemas.GenerationRecordResponse],
    summary="List persisted generations",
    description="List the authenticated user's persisted generations (chat history) with their citations and claim-level grounding results, newest first.",
)
async def list_generations(
    response: Response,
    limit: int = Query(50, ge=1, le=200, description="Maximum number of generations to return"),
    offset: int = Query(0, ge=0, description="Number of generations to skip"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    session_id = get_session_id(current_user)
    total = (
        await db.execute(select(func.count(Generation.id)).where(Generation.session_id == session_id))
    ).scalar() or 0
    rows = (
        await db.execute(
            select(Generation)
            .where(Generation.session_id == session_id)
            .options(selectinload(Generation.verifications))
            .order_by(Generation.created_at.desc(), Generation.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Has-More"] = "true" if offset + len(rows) < total else "false"
    return [_serialize(row) for row in rows]


@router.get(
    "/{generation_id}",
    response_model=schemas.GenerationRecordResponse,
    summary="Get a persisted generation",
    description="Return one persisted generation with its citations and claim-level grounding results, scoped to the authenticated user.",
)
async def get_generation(generation_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        parsed_id = uuid.UUID(str(generation_id))
    except (ValueError, AttributeError, TypeError):
        raise NotFoundError("Generation not found", details={"generation_id": generation_id})
    session_id = get_session_id(current_user)
    generation = (
        await db.execute(
            select(Generation)
            .where(Generation.id == parsed_id, Generation.session_id == session_id)
            .options(selectinload(Generation.verifications))
        )
    ).scalar_one_or_none()
    if generation is None:
        raise NotFoundError("Generation not found", details={"generation_id": generation_id})
    return _serialize(generation)
