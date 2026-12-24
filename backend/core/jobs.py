import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession

from core.models import Job
from core.db import ensure_session

TERMINAL_STATUSES = {"complete", "failed", "cancelled"}
INGEST_STALE_AFTER = timedelta(minutes=30)
INGEST_STALE_MESSAGE = "Processing stopped, most likely because the server restarted. Please try again."


async def create_job(db: AsyncSession, session_id: Optional[str] = None, started_by_user_id: Optional[uuid.UUID] = None) -> str:
    if session_id:
        await ensure_session(db, session_id)
    job = Job(
        id=uuid.uuid4(),
        session_id=session_id,
        started_by_user_id=started_by_user_id,
        status="pending",
        stage="uploading",
        result=None,
        error=None,
        created_at=datetime.now(timezone.utc),
    )
    db.add(job)
    await db.commit()
    return str(job.id)


async def set_job_stage(db: AsyncSession, job_id: str, stage: str) -> None:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is not None and job.status not in TERMINAL_STATUSES:
        job.stage = stage
        job.status = "processing"
        await db.commit()


async def set_job_progress(db: AsyncSession, job_id: str, stage: str, result: dict) -> None:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is not None and job.status not in TERMINAL_STATUSES:
        job.status = "processing"
        job.stage = stage
        job.result = result
        job.updated_at = datetime.now(timezone.utc)
        await db.commit()


async def set_job_result(db: AsyncSession, job_id: str, result) -> None:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is not None and job.status != "cancelled":
        job.status = "complete"
        job.stage = "ready"
        job.result = result
        await db.commit()


async def set_job_error(db: AsyncSession, job_id: str, error: str) -> None:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is not None and job.status != "cancelled":
        job.status = "failed"
        job.stage = "error"
        job.error = error
        await db.commit()


async def cancel_job(db: AsyncSession, job_id: str) -> Optional[dict]:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return None
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is None:
        return None
    if job.status not in TERMINAL_STATUSES:
        job.status = "cancelled"
        job.stage = "cancelled"
        job.error = job.error or "Cancelled by user."
        await db.commit()
    return {"status": job.status, "stage": job.stage, "result": job.result, "error": job.error}


async def is_job_cancelled(db: AsyncSession, job_id: str) -> bool:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return False
    job = await db.get(Job, job_uuid, populate_existing=True)
    return job is not None and job.status == "cancelled"


def _is_stale_ingest(job: Job) -> bool:
    if job.session_id is None or job.status in TERMINAL_STATUSES or job.updated_at is None:
        return False
    updated_at = job.updated_at if job.updated_at.tzinfo else job.updated_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - updated_at > INGEST_STALE_AFTER


async def get_job(db: AsyncSession, job_id: str):
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return None
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is None:
        return None
    if _is_stale_ingest(job):
        job.status = "failed"
        job.stage = "error"
        job.error = INGEST_STALE_MESSAGE
        await db.commit()
    return {"status": job.status, "stage": job.stage, "result": job.result, "error": job.error}


async def job_belongs_to_session(db: AsyncSession, job_id: str, session_id: str) -> Optional[bool]:
    try:
        job_uuid = uuid.UUID(job_id)
    except ValueError:
        return None
    job = await db.get(Job, job_uuid, populate_existing=True)
    if job is None:
        return None
    if job.session_id is not None:
        return job.session_id == session_id
    return job.started_by_user_id is not None and session_id == f"user-{job.started_by_user_id}"
