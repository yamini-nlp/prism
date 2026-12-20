import math
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.errors import AppError
from core.models import Job, User

HOUR = timedelta(hours=1)
DAY = timedelta(hours=24)


class EvalForbiddenError(AppError):
    status_code = 403
    code = "evaluation_forbidden"


class EvalQuotaError(AppError):
    status_code = 429
    code = "evaluation_quota_exceeded"


def is_eval_admin(user: User) -> bool:
    email = (user.email or "").strip().lower()
    return bool(email) and email in settings.eval_admin_email_set


def require_eval_admin(user: User) -> None:
    if not is_eval_admin(user):
        raise EvalForbiddenError(
            "Starting an evaluation run is restricted to approved accounts. Ask the Prism administrator for access.",
            details={"reason": "not_authorized"},
        )


def _humanize(seconds: int) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


async def _recent_run_starts(db: AsyncSession, now: datetime) -> list[tuple[datetime, Optional[object]]]:
    stmt = (
        select(Job.created_at, Job.started_by_user_id)
        .where(Job.session_id.is_(None), Job.created_at >= now - DAY)
        .order_by(Job.created_at)
    )
    return [(row[0], row[1]) for row in (await db.execute(stmt)).all()]


def _find_blocks(rows: list[tuple[datetime, Optional[object]]], user: User, now: datetime) -> list[dict]:
    day_times = [created for created, _ in rows]
    hour_times = [created for created, starter in rows if starter == user.id and created >= now - HOUR]
    per_user_limit = settings.eval_user_max_runs_per_hour
    daily_cap = settings.eval_daily_cap
    blocks: list[dict] = []
    if len(hour_times) >= per_user_limit:
        frees_at = hour_times[len(hour_times) - per_user_limit] + HOUR
        blocks.append({
            "scope": "per_user_hourly",
            "limit": per_user_limit,
            "wait": frees_at - now,
            "message": f"You can start at most {per_user_limit} evaluation run(s) per hour.",
        })
    if len(day_times) >= daily_cap:
        frees_at = day_times[len(day_times) - daily_cap] + DAY
        blocks.append({
            "scope": "daily_cap",
            "limit": daily_cap,
            "wait": frees_at - now,
            "message": f"The limit of {daily_cap} evaluation run(s) in 24 hours has been reached.",
        })
    return blocks


async def enforce_eval_quota(db: AsyncSession, user: User, now: Optional[datetime] = None) -> None:
    now = now or datetime.now(timezone.utc)
    rows = await _recent_run_starts(db, now)
    blocks = _find_blocks(rows, user, now)
    if not blocks:
        return
    binding = max(blocks, key=lambda block: block["wait"])
    seconds = max(1, math.ceil(binding["wait"].total_seconds()))
    raise EvalQuotaError(
        f"{binding['message']} Try again in about {_humanize(seconds)}.",
        details={"scope": binding["scope"], "limit": binding["limit"], "retry_after_seconds": seconds},
    )


async def describe_eval_access(db: AsyncSession, user: User, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    rows = await _recent_run_starts(db, now)
    blocks = _find_blocks(rows, user, now)
    authorized = is_eval_admin(user)
    if not authorized:
        reason: Optional[str] = "not_authorized"
    elif blocks:
        reason = max(blocks, key=lambda block: block["wait"])["scope"]
    else:
        reason = None
    return {
        "can_run": authorized and not blocks,
        "reason": reason,
        "runs_last_24h": len(rows),
        "daily_cap": settings.eval_daily_cap,
        "user_runs_last_hour": sum(1 for created, starter in rows if starter == user.id and created >= now - HOUR),
        "user_hourly_limit": settings.eval_user_max_runs_per_hour,
    }
