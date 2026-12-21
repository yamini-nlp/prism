import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.jobs import set_job_error
from core.models import EvaluationRun, Job, QuestionSet

TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULED = "scheduled"
TRIGGER_EXTERNAL = "external"

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETE = "complete"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
ACTIVE_RUN_STATUSES = (STATUS_PENDING, STATUS_RUNNING)
ALL_RUN_STATUSES = (STATUS_PENDING, STATUS_RUNNING, STATUS_COMPLETE, STATUS_FAILED, STATUS_CANCELLED)

DATASET_DEFAULT = "default"
DATASET_CUSTOM = "custom"
DEFAULT_DATASET_NAME = "Default dataset"

CLAIMED = "claimed"
SLOT_TAKEN = "slot_taken"
BUSY = "busy"

STALE_AFTER = timedelta(minutes=15)
STALE_MESSAGE = "The evaluation run stopped responding, most likely because the server restarted. Run it again."
ORPHAN_MESSAGE = "The background job for this evaluation run no longer exists, so the run could not finish."
NO_REPORT_MESSAGE = "The evaluation job finished without producing a report."
INTERRUPTED_MESSAGE = "The server stopped while the evaluation was running. Run it again."
CANCELLED_MESSAGE = "Cancelled before the evaluation finished."

start_lock = asyncio.Lock()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Slot:
    index: int
    start: datetime
    key: str


def slot_for(now: datetime, interval_minutes: int) -> Slot:
    seconds = interval_minutes * 60
    index = int(now.timestamp()) // seconds
    start = datetime.fromtimestamp(index * seconds, tz=timezone.utc)
    return Slot(index=index, start=start, key=f"slot:{interval_minutes}:{index}")


def seconds_until_next_slot(now: datetime, interval_minutes: int) -> float:
    slot = slot_for(now, interval_minutes)
    return max(0.0, (slot.start + timedelta(minutes=interval_minutes) - now).total_seconds())


@dataclass
class ClaimResult:
    outcome: str
    run_id: Optional[uuid.UUID] = None
    job_id: Optional[str] = None


async def slot_exists(db: AsyncSession, slot_key: str) -> bool:
    stmt = select(EvaluationRun.id).where(EvaluationRun.slot_key == slot_key).limit(1)
    return (await db.execute(stmt)).first() is not None


async def get_active_run(db: AsyncSession) -> Optional[EvaluationRun]:
    stmt = (
        select(EvaluationRun)
        .where(EvaluationRun.status.in_(ACTIVE_RUN_STATUSES))
        .order_by(EvaluationRun.created_at)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_run(db: AsyncSession, run_id: uuid.UUID) -> Optional[EvaluationRun]:
    stmt = select(EvaluationRun).where(EvaluationRun.id == run_id).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_run_by_job(db: AsyncSession, job_id: str) -> Optional[EvaluationRun]:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return None
    stmt = select(EvaluationRun).where(EvaluationRun.job_id == job_uuid).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


async def claim_run(
    db: AsyncSession,
    *,
    trigger: str,
    slot_key: str,
    scheduled_for: Optional[datetime] = None,
    question_set: Optional[QuestionSet] = None,
    started_by_user_id: Optional[uuid.UUID] = None,
) -> ClaimResult:
    now = utcnow()
    job = Job(
        id=uuid.uuid4(),
        session_id=None,
        started_by_user_id=started_by_user_id,
        status="pending",
        stage="uploading",
        result=None,
        error=None,
        created_at=now,
    )
    run = EvaluationRun(
        id=uuid.uuid4(),
        slot_key=slot_key,
        trigger=trigger,
        status=STATUS_PENDING,
        dataset_kind=DATASET_CUSTOM if question_set is not None else DATASET_DEFAULT,
        question_set_id=question_set.id if question_set is not None else None,
        question_set_name=question_set.name if question_set is not None else None,
        started_by_user_id=started_by_user_id,
        job_id=job.id,
        scheduled_for=scheduled_for,
        created_at=now,
        heartbeat_at=now,
    )
    db.add(job)
    await db.flush()
    db.add(run)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await slot_exists(db, slot_key):
            return ClaimResult(SLOT_TAKEN)
        if await get_active_run(db) is not None:
            return ClaimResult(BUSY)
        raise
    return ClaimResult(CLAIMED, run_id=run.id, job_id=str(job.id))


async def _transition(db: AsyncSession, run_id: uuid.UUID, allowed_from: tuple[str, ...], **values: Any) -> bool:
    stmt = (
        update(EvaluationRun)
        .where(EvaluationRun.id == run_id, EvaluationRun.status.in_(allowed_from))
        .values(**values)
        .returning(EvaluationRun.id)
    )
    changed = (await db.execute(stmt)).first() is not None
    await db.commit()
    return changed


async def mark_running(db: AsyncSession, run_id: uuid.UUID) -> bool:
    now = utcnow()
    return await _transition(db, run_id, (STATUS_PENDING,), status=STATUS_RUNNING, started_at=now, heartbeat_at=now)


async def touch_heartbeat(db: AsyncSession, run_id: uuid.UUID) -> None:
    await _transition(db, run_id, ACTIVE_RUN_STATUSES, heartbeat_at=utcnow())


def _pct(metrics: dict, key: str) -> Optional[float]:
    ratio = metrics.get(key)
    if isinstance(ratio, dict) and isinstance(ratio.get("pct"), (int, float)):
        return float(ratio["pct"])
    return None


async def mark_complete(db: AsyncSession, run_id: uuid.UUID, metrics: dict) -> bool:
    return await _transition(
        db,
        run_id,
        ACTIVE_RUN_STATUSES,
        status=STATUS_COMPLETE,
        finished_at=utcnow(),
        recall_at_1=_pct(metrics, "recall_at_1"),
        recall_at_3=_pct(metrics, "recall_at_3"),
        recall_at_5=_pct(metrics, "recall_at_5"),
        groundedness=_pct(metrics, "groundedness"),
        metrics=metrics,
        error=None,
    )


async def mark_failed(db: AsyncSession, run_id: uuid.UUID, error: str) -> bool:
    return await _transition(db, run_id, ACTIVE_RUN_STATUSES, status=STATUS_FAILED, finished_at=utcnow(), error=error[:2000])


async def mark_cancelled(db: AsyncSession, run_id: uuid.UUID) -> bool:
    return await _transition(db, run_id, ACTIVE_RUN_STATUSES, status=STATUS_CANCELLED, finished_at=utcnow(), error=CANCELLED_MESSAGE)


async def settle_active_runs(db: AsyncSession, now: Optional[datetime] = None) -> int:
    now = now or utcnow()
    stmt = select(EvaluationRun).where(EvaluationRun.status.in_(ACTIVE_RUN_STATUSES)).execution_options(populate_existing=True)
    active = list((await db.execute(stmt)).scalars().all())
    settled = 0
    for run in active:
        job = await db.get(Job, run.job_id, populate_existing=True) if run.job_id is not None else None
        changed = False
        if job is None:
            changed = await mark_failed(db, run.id, ORPHAN_MESSAGE)
        elif job.status == "complete":
            metrics = (job.result or {}).get("metrics")
            if isinstance(metrics, dict):
                changed = await mark_complete(db, run.id, metrics)
            else:
                changed = await mark_failed(db, run.id, NO_REPORT_MESSAGE)
        elif job.status == "failed":
            changed = await mark_failed(db, run.id, job.error or "The evaluation run failed.")
        elif job.status == "cancelled":
            changed = await mark_cancelled(db, run.id)
        else:
            heartbeat = run.heartbeat_at or run.created_at
            if heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=timezone.utc)
            if now - heartbeat > STALE_AFTER:
                await set_job_error(db, str(job.id), STALE_MESSAGE)
                changed = await mark_failed(db, run.id, STALE_MESSAGE)
        if changed:
            settled += 1
    return settled


def visible_to(user_id: uuid.UUID):
    return or_(EvaluationRun.dataset_kind == DATASET_DEFAULT, EvaluationRun.started_by_user_id == user_id)


async def list_visible_runs(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    dataset: str = "all",
    question_set_id: Optional[uuid.UUID] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[EvaluationRun], int]:
    conditions = [visible_to(user_id)]
    if dataset == DATASET_DEFAULT:
        conditions.append(EvaluationRun.dataset_kind == DATASET_DEFAULT)
    elif dataset == DATASET_CUSTOM:
        conditions.append(EvaluationRun.dataset_kind == DATASET_CUSTOM)
    if question_set_id is not None:
        conditions.append(EvaluationRun.question_set_id == question_set_id)
    if status is not None:
        conditions.append(EvaluationRun.status == status)
    total = (await db.execute(select(func.count()).select_from(EvaluationRun).where(*conditions))).scalar_one()
    stmt = (
        select(EvaluationRun)
        .where(*conditions)
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id)
        .limit(limit)
        .offset(offset)
        .execution_options(populate_existing=True)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return rows, int(total)


async def get_visible_run(db: AsyncSession, user_id: uuid.UUID, run_id: uuid.UUID) -> Optional[EvaluationRun]:
    stmt = select(EvaluationRun).where(EvaluationRun.id == run_id, visible_to(user_id)).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def dataset_descriptor(run: EvaluationRun) -> dict:
    return {
        "kind": run.dataset_kind,
        "name": run.question_set_name or DEFAULT_DATASET_NAME,
        "question_set_id": str(run.question_set_id) if run.question_set_id is not None else None,
        "deleted": run.dataset_kind == DATASET_CUSTOM and run.question_set_id is None,
    }


def serialize_run(run: EvaluationRun, detail: bool = False) -> dict:
    metrics = run.metrics or {}
    data: dict[str, Any] = {
        "id": str(run.id),
        "trigger": run.trigger,
        "status": run.status,
        "dataset": dataset_descriptor(run),
        "scheduled_for": _iso(run.scheduled_for),
        "created_at": _iso(run.created_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "recall_at_1": run.recall_at_1,
        "recall_at_3": run.recall_at_3,
        "recall_at_5": run.recall_at_5,
        "groundedness": run.groundedness,
        "questions_total": metrics.get("questions_total"),
        "questions_evaluated": metrics.get("questions_evaluated"),
        "error": run.error,
    }
    if detail:
        data["metrics"] = run.metrics
        data["job_id"] = str(run.job_id) if run.job_id is not None else None
        data["report_available"] = run.status == STATUS_COMPLETE and run.job_id is not None
    return data
