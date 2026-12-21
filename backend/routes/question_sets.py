import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core import eval_control, question_sets as qs
from core.auth import get_current_user
from core.db import get_db
from core.errors import AppError, NotFoundError
from core.models import QuestionSet, User
from eval import evaluate

router = APIRouter()

MAX_SETS_PER_USER = 20


def _summary(item: QuestionSet) -> dict:
    return {
        "id": str(item.id),
        "name": item.name,
        "source_format": item.source_format,
        "question_count": item.question_count,
        "unanswerable_count": sum(1 for q in (item.questions or []) if q.get("answerable") is False),
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


async def _owned_set(db: AsyncSession, user: User, set_id: str) -> QuestionSet:
    try:
        parsed = uuid.UUID(set_id)
    except ValueError:
        raise NotFoundError("Question set not found")
    stmt = select(QuestionSet).where(QuestionSet.id == parsed, QuestionSet.owner_id == user.id).execution_options(populate_existing=True)
    found: Optional[QuestionSet] = (await db.execute(stmt)).scalar_one_or_none()
    if found is None:
        raise NotFoundError("Question set not found")
    return found


@router.get(
    "/",
    summary="List my question sets",
    description="List the custom question sets owned by the current user.",
)
async def list_question_sets(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    stmt = select(QuestionSet).where(QuestionSet.owner_id == current_user.id).order_by(QuestionSet.created_at.desc())
    return [_summary(item) for item in (await db.execute(stmt)).scalars().all()]


@router.post(
    "/",
    status_code=201,
    summary="Create a question set from a file",
    description="Upload a JSON file (same format as eval/dataset.json) or a CSV file with the columns question, expected_answer, expected_source and optional answerable and topic. Nothing is saved unless every question is valid.",
)
async def create_question_set(
    name: str = Form(...),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    clean_name = qs.normalize_name(name)
    content = await file.read(qs.MAX_FILE_BYTES + 1)
    fmt, items = qs.parse_question_file(file.filename or "", content, evaluate.sample_sources())
    existing = (await db.execute(select(func.count()).select_from(QuestionSet).where(QuestionSet.owner_id == current_user.id))).scalar_one()
    if existing >= MAX_SETS_PER_USER:
        raise AppError(f"You can keep at most {MAX_SETS_PER_USER} question sets. Delete one first.", code="question_set_limit", status_code=409)
    item = QuestionSet(owner_id=current_user.id, name=clean_name, source_format=fmt, question_count=len(items), questions=items)
    db.add(item)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError("You already have a question set with this name.", code="duplicate_name", status_code=409)
    await db.refresh(item)
    return _summary(item)


@router.get(
    "/{set_id}",
    summary="Get a question set",
    description="Return one question set with its questions. Only the owner can read it; everyone else receives 404.",
)
async def get_question_set(set_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    item = await _owned_set(db, current_user, set_id)
    return {**_summary(item), "questions": item.questions}


@router.delete(
    "/{set_id}",
    summary="Delete a question set",
    description="Delete a question set. Past runs keep their results and are labelled with the set's name.",
)
async def delete_question_set(set_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    item = await _owned_set(db, current_user, set_id)
    await db.delete(item)
    await db.commit()
    return {"status": "deleted", "id": set_id}


@router.post(
    "/{set_id}/run",
    status_code=202,
    summary="Evaluate a question set",
    description="Start an evaluation of this question set against the shared sample corpus. Restricted to accounts in EVAL_ADMIN_EMAILS and subject to the same quotas as the default evaluation.",
)
async def run_question_set(
    set_id: str,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    item = await _owned_set(db, current_user, set_id)
    started = await eval_control.start_manual_run(db, current_user, item)
    if started.already_running:
        raise AppError("An evaluation is already running. Wait for it to finish, then try again.", code="evaluation_in_progress", status_code=409, details={"job_id": started.job_id})
    background_tasks.add_task(evaluate.run_eval_job, started.job_id)
    return {"job_id": started.job_id, "run_id": started.run_id}
