import hmac
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core import eval_control, eval_runs
from core.auth import get_current_user
from core.config import EVAL_SCHEDULER_TOKEN_MIN_LENGTH, settings
from core.db import get_db
from core.errors import AppError, NotFoundError
from core.limiter import limiter
from core.models import Job, User
from eval import evaluate

logger = logging.getLogger("prism")

router = APIRouter()

trigger_scheme = HTTPBearer(auto_error=False)

TRIGGER_RATE_LIMIT = "30/minute"


def _parse_run_id(run_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(run_id)
    except ValueError:
        raise NotFoundError("Evaluation run not found")


@router.get(
    "/",
    summary="List evaluation runs",
    description="List stored evaluation runs, newest first. Default-dataset runs are visible to every user; runs of a custom question set are visible only to the person who started them.",
)
async def list_runs(
    dataset: str = Query("all", pattern="^(all|default|custom)$"),
    question_set_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None, pattern="^(pending|running|complete|failed|cancelled)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    set_uuid: Optional[uuid.UUID] = None
    if question_set_id is not None:
        try:
            set_uuid = uuid.UUID(question_set_id)
        except ValueError:
            raise NotFoundError("Question set not found")
    await eval_runs.settle_active_runs(db)
    rows, total = await eval_runs.list_visible_runs(
        db, current_user.id, dataset=dataset, question_set_id=set_uuid, status=status, limit=limit, offset=offset
    )
    return {"items": [eval_runs.serialize_run(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.post(
    "/trigger",
    summary="Trigger the scheduled evaluation from outside",
    description="Claim the current schedule slot and run the default evaluation in the background. Authenticate with the header 'Authorization: Bearer <EVAL_SCHEDULER_TOKEN>'. Safe to call repeatedly: a slot that was already claimed is not run again.",
)
@limiter.limit(TRIGGER_RATE_LIMIT)
async def trigger_scheduled_run(
    request: Request,
    background_tasks: BackgroundTasks,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(trigger_scheme),
):
    token = settings.eval_scheduler_token_clean
    if len(token) < EVAL_SCHEDULER_TOKEN_MIN_LENGTH:
        raise AppError(
            f"The external trigger is not configured. Set EVAL_SCHEDULER_TOKEN to a secret of at least {EVAL_SCHEDULER_TOKEN_MIN_LENGTH} characters.",
            code="trigger_not_configured",
            status_code=503,
        )
    supplied = credentials.credentials if credentials is not None else ""
    if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
        raise AppError("Invalid or missing trigger token.", code="invalid_trigger_token", status_code=401)
    if not settings.eval_schedule_enabled:
        raise AppError("Scheduled evaluation is turned off. Set EVAL_SCHEDULE_ENABLED=true to use the trigger.", code="schedule_disabled", status_code=503)
    result = await eval_control.claim_current_slot(eval_runs.TRIGGER_EXTERNAL)
    slot = eval_runs.slot_for(eval_runs.utcnow(), settings.eval_schedule_interval_minutes)
    body = {"slot": slot.key, "slot_start": slot.start.isoformat()}
    if result.outcome == eval_runs.CLAIMED and result.job_id is not None and result.run_id is not None:
        background_tasks.add_task(evaluate.run_eval_job, result.job_id)
        logger.info("external trigger claimed the evaluation slot", extra={"job_id": result.job_id})
        return JSONResponse(status_code=202, content={**body, "status": "started", "run_id": str(result.run_id)})
    if result.outcome == eval_runs.SLOT_TAKEN:
        return JSONResponse(status_code=200, content={**body, "status": "already_claimed"})
    return JSONResponse(status_code=200, content={**body, "status": "busy"})


@router.get(
    "/{run_id}",
    summary="Get one evaluation run",
    description="Return one stored run including its full metrics. Runs of someone else's custom question set return 404.",
)
async def get_run_detail(run_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    parsed = _parse_run_id(run_id)
    await eval_runs.settle_active_runs(db)
    run = await eval_runs.get_visible_run(db, current_user.id, parsed)
    if run is None:
        raise NotFoundError("Evaluation run not found")
    return eval_runs.serialize_run(run, detail=True)


@router.get(
    "/{run_id}/report",
    summary="Get the full report of one run",
    description="Return the report (markdown, metrics and per-question cases) stored for a completed run.",
)
async def get_run_report(run_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    parsed = _parse_run_id(run_id)
    run = await eval_runs.get_visible_run(db, current_user.id, parsed)
    if run is None:
        raise NotFoundError("Evaluation run not found")
    job = (await db.execute(select(Job).where(Job.id == run.job_id).execution_options(populate_existing=True))).scalar_one_or_none() if run.job_id is not None else None
    if run.status != eval_runs.STATUS_COMPLETE or job is None or not job.result:
        raise NotFoundError("No report is available for this run.")
    return {**job.result, "dataset": job.result.get("dataset") or eval_runs.dataset_descriptor(run), "run_id": str(run.id)}
