import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from core import eval_runs
from core.config import settings
from core.db import AsyncSessionLocal
from core.eval_guard import enforce_eval_quota, require_eval_admin
from core.models import QuestionSet, User
from eval import evaluate

logger = logging.getLogger("prism")

SCHEDULER_START_DELAY_SECONDS = 90.0
SCHEDULER_POLL_SECONDS = 300.0


@dataclass
class StartResult:
    job_id: str
    run_id: Optional[str]
    already_running: bool


async def start_manual_run(db: AsyncSession, user: User, question_set: Optional[QuestionSet] = None) -> StartResult:
    require_eval_admin(user)
    async with eval_runs.start_lock:
        job = await evaluate.latest_eval_job(db)
        if job is not None and job.status in evaluate.ACTIVE_STATUSES:
            active = await eval_runs.get_run_by_job(db, str(job.id))
            return StartResult(str(job.id), str(active.id) if active is not None else None, True)
        await eval_runs.settle_active_runs(db)
        await enforce_eval_quota(db, user)
        claim = await eval_runs.claim_run(
            db,
            trigger=eval_runs.TRIGGER_MANUAL,
            slot_key=f"manual:{uuid.uuid4()}",
            question_set=question_set,
            started_by_user_id=user.id,
        )
        if claim.outcome == eval_runs.CLAIMED and claim.run_id is not None and claim.job_id is not None:
            return StartResult(claim.job_id, str(claim.run_id), False)
        active_run = await eval_runs.get_active_run(db)
        if active_run is not None and active_run.job_id is not None:
            return StartResult(str(active_run.job_id), str(active_run.id), True)
        raise RuntimeError("Could not start an evaluation run because another run holds the evaluation lock.")


async def claim_current_slot(trigger: str, now: Optional[datetime] = None) -> eval_runs.ClaimResult:
    now = now or eval_runs.utcnow()
    slot = eval_runs.slot_for(now, settings.eval_schedule_interval_minutes)
    async with AsyncSessionLocal() as db:
        await eval_runs.settle_active_runs(db, now)
        if await eval_runs.slot_exists(db, slot.key):
            return eval_runs.ClaimResult(eval_runs.SLOT_TAKEN)
        result = await eval_runs.claim_run(db, trigger=trigger, slot_key=slot.key, scheduled_for=slot.start)
    return result


async def run_scheduler_tick(now: Optional[datetime] = None) -> str:
    result = await claim_current_slot(eval_runs.TRIGGER_SCHEDULED, now)
    if result.outcome == eval_runs.CLAIMED and result.job_id is not None:
        logger.info("scheduled evaluation claimed its slot and is starting", extra={"job_id": result.job_id})
        await evaluate.run_eval_job(result.job_id)
    return result.outcome


async def run_scheduler_loop() -> None:
    await asyncio.sleep(SCHEDULER_START_DELAY_SECONDS)
    while True:
        try:
            await run_scheduler_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("scheduled evaluation tick failed")
        wait = eval_runs.seconds_until_next_slot(eval_runs.utcnow(), settings.eval_schedule_interval_minutes) + 1.0
        await asyncio.sleep(min(wait, SCHEDULER_POLL_SECONDS))
