import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, update

from core.config import settings
from core.eval_guard import EvalQuotaError, describe_eval_access, enforce_eval_quota
from core.models import Job, User
from eval import evaluate


@pytest.fixture
def start_calls(monkeypatch):
    calls: list[str] = []

    async def recording_run(job_id):
        calls.append(job_id)

    monkeypatch.setattr(evaluate, "run_eval_job", recording_run)
    return calls


def allow(monkeypatch, *users):
    monkeypatch.setattr(settings, "eval_admin_emails", ",".join(user["user"]["email"] for user in users))


def bearer(user):
    return {"Authorization": f"Bearer {user['access_token']}"}


async def eval_job_count(db_session):
    return (await db_session.execute(select(func.count()).select_from(Job).where(Job.session_id.is_(None)))).scalar_one()


async def finish(db_session, job_id):
    await db_session.execute(update(Job).where(Job.id == uuid.UUID(job_id)).values(status="complete", stage="ready"))
    await db_session.commit()


async def insert_run(db_session, user_id, created_at, status="complete"):
    db_session.add(Job(id=uuid.uuid4(), session_id=None, status=status, stage="ready", started_by_user_id=uuid.UUID(user_id), created_at=created_at))
    await db_session.commit()


def user_row(user):
    return User(id=uuid.UUID(user["user"]["id"]), email=user["user"]["email"])


def test_allow_list_parsing_ignores_case_spaces_and_blanks(monkeypatch):
    monkeypatch.setattr(settings, "eval_admin_emails", " Admin@Example.com , ,other@example.com,")
    assert settings.eval_admin_email_set == frozenset({"admin@example.com", "other@example.com"})


async def test_unauthenticated_request_is_rejected(client, start_calls, clean_eval_jobs):
    response = await client.post("/eval-report/run")
    assert response.status_code == 401
    assert start_calls == []


async def test_nobody_can_start_a_run_when_the_allow_list_is_empty(client, registered_user, auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    monkeypatch.setattr(settings, "eval_admin_emails", "")
    response = await client.post("/eval-report/run", headers=auth_headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "evaluation_forbidden"
    assert start_calls == []
    assert await eval_job_count(db_session) == 0


async def test_user_outside_the_allow_list_cannot_start_a_run(client, registered_user, second_registered_user, auth_headers, monkeypatch, db_session, start_calls, mock_groq, clean_eval_jobs):
    allow(monkeypatch, second_registered_user)
    response = await client.post("/eval-report/run", headers=auth_headers)
    assert response.status_code == 403
    assert start_calls == []
    assert mock_groq.call_count == 0
    assert await eval_job_count(db_session) == 0


async def test_user_outside_the_allow_list_can_still_read_status_and_sees_why_they_cannot_run(client, registered_user, auth_headers, monkeypatch, start_calls, clean_eval_jobs):
    monkeypatch.setattr(settings, "eval_admin_emails", "someone-else@example.com")
    response = await client.get("/eval-report/status", headers=auth_headers)
    assert response.status_code == 200
    access = response.json()["access"]
    assert access["can_run"] is False
    assert access["reason"] == "not_authorized"


async def test_allow_listed_user_starts_a_run_and_is_recorded_as_its_starter(client, registered_user, auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_admin_emails", registered_user["user"]["email"].upper())
    response = await client.post("/eval-report/run", headers=auth_headers)
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert start_calls == [job_id]
    job = await db_session.get(Job, uuid.UUID(job_id), populate_existing=True)
    assert job is not None
    assert str(job.started_by_user_id) == registered_user["user"]["id"]
    assert job.session_id is None


async def test_status_reports_remaining_capacity_for_an_allowed_user(client, registered_user, auth_headers, monkeypatch, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 3)
    monkeypatch.setattr(settings, "eval_daily_cap", 7)
    access = (await client.get("/eval-report/status", headers=auth_headers)).json()["access"]
    assert access == {
        "can_run": True,
        "reason": None,
        "runs_last_24h": 0,
        "daily_cap": 7,
        "user_runs_last_hour": 0,
        "user_hourly_limit": 3,
    }


async def test_per_user_hourly_limit_blocks_a_second_run_and_creates_no_job(client, registered_user, auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 1)
    first = await client.post("/eval-report/run", headers=auth_headers)
    assert first.status_code == 202
    await finish(db_session, first.json()["job_id"])
    second = await client.post("/eval-report/run", headers=auth_headers)
    assert second.status_code == 429
    error = second.json()["error"]
    assert error["code"] == "evaluation_quota_exceeded"
    assert error["details"]["scope"] == "per_user_hourly"
    assert 3500 <= error["details"]["retry_after_seconds"] <= 3600
    assert "Try again in about" in error["message"]
    assert len(start_calls) == 1
    assert await eval_job_count(db_session) == 1


async def test_hourly_limit_is_per_user(client, registered_user, second_registered_user, auth_headers, second_auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user, second_registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 1)
    monkeypatch.setattr(settings, "eval_daily_cap", 10)
    first = await client.post("/eval-report/run", headers=auth_headers)
    assert first.status_code == 202
    await finish(db_session, first.json()["job_id"])
    other = await client.post("/eval-report/run", headers=second_auth_headers)
    assert other.status_code == 202
    assert len(start_calls) == 2


async def test_daily_cap_counts_runs_from_every_user(client, registered_user, second_registered_user, auth_headers, second_auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user, second_registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 5)
    monkeypatch.setattr(settings, "eval_daily_cap", 2)
    for headers in (auth_headers, second_auth_headers):
        started = await client.post("/eval-report/run", headers=headers)
        assert started.status_code == 202
        await finish(db_session, started.json()["job_id"])
    blocked = await client.post("/eval-report/run", headers=auth_headers)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["details"]["scope"] == "daily_cap"
    assert len(start_calls) == 2
    assert await eval_job_count(db_session) == 2


async def test_asking_while_a_run_is_active_returns_it_and_uses_no_quota(client, registered_user, auth_headers, monkeypatch, db_session, start_calls, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 1)
    monkeypatch.setattr(settings, "eval_daily_cap", 1)
    first = await client.post("/eval-report/run", headers=auth_headers)
    again = await client.post("/eval-report/run", headers=auth_headers)
    assert first.status_code == 202 and again.status_code == 202
    assert again.json()["job_id"] == first.json()["job_id"]
    assert len(start_calls) == 1
    assert await eval_job_count(db_session) == 1


async def test_quota_windows_only_count_recent_runs(registered_user, db_session, monkeypatch, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 1)
    monkeypatch.setattr(settings, "eval_daily_cap", 2)
    user = user_row(registered_user)
    now = datetime.now(timezone.utc)
    await insert_run(db_session, registered_user["user"]["id"], now - timedelta(hours=25))
    await enforce_eval_quota(db_session, user, now)

    await insert_run(db_session, registered_user["user"]["id"], now - timedelta(hours=2))
    await enforce_eval_quota(db_session, user, now)

    await insert_run(db_session, registered_user["user"]["id"], now - timedelta(minutes=10))
    with pytest.raises(EvalQuotaError) as hourly:
        await enforce_eval_quota(db_session, user, now)
    assert hourly.value.details["scope"] == "daily_cap"
    assert hourly.value.details["retry_after_seconds"] == int((timedelta(hours=22)).total_seconds())


async def test_the_longer_wait_is_reported_when_both_limits_apply(registered_user, db_session, monkeypatch, clean_eval_jobs):
    allow(monkeypatch, registered_user)
    monkeypatch.setattr(settings, "eval_user_max_runs_per_hour", 1)
    monkeypatch.setattr(settings, "eval_daily_cap", 1)
    now = datetime.now(timezone.utc)
    await insert_run(db_session, registered_user["user"]["id"], now - timedelta(minutes=30))
    with pytest.raises(EvalQuotaError) as raised:
        await enforce_eval_quota(db_session, user_row(registered_user), now)
    assert raised.value.details["scope"] == "daily_cap"
    assert raised.value.details["retry_after_seconds"] == int(timedelta(hours=23, minutes=30).total_seconds())
    access = await describe_eval_access(db_session, user_row(registered_user), now)
    assert access["can_run"] is False
    assert access["reason"] == "daily_cap"
    assert access["runs_last_24h"] == 1
    assert access["user_runs_last_hour"] == 1
