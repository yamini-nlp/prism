import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from core import eval_control, eval_runs
from core.config import settings
from core.db import AsyncSessionLocal
from core.jobs import create_job, set_job_result
from core.models import EvaluationRun, Job, QuestionSet
from eval import evaluate

pytestmark = pytest.mark.usefixtures("without_reranker")

TOKEN = "t" * 32


def bearer(user):
    return {"Authorization": f"Bearer {user['access_token']}"}


def allow(monkeypatch, *users):
    monkeypatch.setattr(settings, "eval_admin_emails", ",".join(u["user"]["email"] for u in users))


async def fresh_run(db, run_id):
    return (await db.execute(select(EvaluationRun).where(EvaluationRun.id == run_id).execution_options(populate_existing=True))).scalar_one()


async def wait_for_run(db, run_id, timeout=60.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        run = await fresh_run(db, run_id)
        if run.status not in eval_runs.ACTIVE_RUN_STATUSES:
            return run
        assert asyncio.get_event_loop().time() < deadline, f"run still {run.status}"
        await asyncio.sleep(0.2)


async def claim(db, key, **kwargs):
    return await eval_runs.claim_run(db, trigger=kwargs.pop("trigger", eval_runs.TRIGGER_MANUAL), slot_key=key, **kwargs)


@pytest.fixture
def judge_ok(monkeypatch):
    async def fake_judge(item, answer, heartbeat):
        return "correct", "ok"

    monkeypatch.setattr(evaluate, "_judge", fake_judge)


@pytest.fixture
def recorded_runs(monkeypatch):
    calls = []

    async def recording(job_id):
        calls.append(job_id)

    monkeypatch.setattr(evaluate, "run_eval_job", recording)
    return calls


def test_slot_math_is_aligned_and_stable():
    at = datetime(2026, 12, 21, 13, 45, tzinfo=timezone.utc)
    daily = eval_runs.slot_for(at, 1440)
    assert daily.start == datetime(2026, 12, 21, tzinfo=timezone.utc)
    assert daily.key == eval_runs.slot_for(at + timedelta(hours=9), 1440).key
    assert daily.key != eval_runs.slot_for(at + timedelta(hours=11), 1440).key
    assert eval_runs.slot_for(at, 60).start == datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    assert eval_runs.slot_for(at, 60).key != daily.key
    assert eval_runs.seconds_until_next_slot(at, 60) == 15 * 60


async def test_only_one_of_many_simultaneous_claims_for_a_slot_wins(clean_eval_runs):
    async def attempt():
        async with AsyncSessionLocal() as db:
            return (await claim(db, "slot:race:1", trigger=eval_runs.TRIGGER_SCHEDULED)).outcome

    outcomes = await asyncio.gather(*(attempt() for _ in range(6)))
    assert outcomes.count(eval_runs.CLAIMED) == 1
    assert set(outcomes) <= {eval_runs.CLAIMED, eval_runs.SLOT_TAKEN, eval_runs.BUSY}
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(EvaluationRun).where(EvaluationRun.slot_key == "slot:race:1"))).scalars().all()
        jobs = (await db.execute(select(Job).where(Job.session_id.is_(None)))).scalars().all()
    assert len(rows) == 1 and len(jobs) == 1


async def test_runs_are_mutually_exclusive_until_the_active_one_ends(db_session, clean_eval_runs):
    first = await claim(db_session, "manual:a")
    assert first.outcome == eval_runs.CLAIMED
    second = await claim(db_session, "manual:b")
    assert second.outcome == eval_runs.BUSY
    assert (await claim(db_session, "manual:a")).outcome == eval_runs.SLOT_TAKEN
    assert await eval_runs.mark_failed(db_session, first.run_id, "boom")
    third = await claim(db_session, "manual:c")
    assert third.outcome == eval_runs.CLAIMED


async def test_a_failed_run_is_recorded_and_never_touches_earlier_rows(db_session, clean_eval_runs):
    metrics = {"questions_total": 4, "questions_evaluated": 4, "recall_at_1": {"pct": 25.0}, "recall_at_3": {"pct": 50.0}, "recall_at_5": {"pct": 75.0}, "groundedness": {"pct": 90.0}}
    done = await claim(db_session, "manual:done")
    await eval_runs.mark_running(db_session, done.run_id)
    assert await eval_runs.mark_complete(db_session, done.run_id, metrics)
    before = eval_runs.serialize_run(await fresh_run(db_session, done.run_id), detail=True)

    bad = await claim(db_session, "manual:bad")
    assert await eval_runs.mark_failed(db_session, bad.run_id, "The judge exploded.")
    failed = await fresh_run(db_session, bad.run_id)
    assert failed.status == "failed" and failed.error == "The judge exploded." and failed.finished_at is not None
    assert failed.recall_at_5 is None and failed.metrics is None

    after = eval_runs.serialize_run(await fresh_run(db_session, done.run_id), detail=True)
    assert after == before
    assert before["recall_at_1"] == 25.0 and before["groundedness"] == 90.0 and before["metrics"] == metrics
    assert not await eval_runs.mark_complete(db_session, bad.run_id, metrics)
    assert (await fresh_run(db_session, bad.run_id)).status == "failed"


async def test_stale_run_is_failed_and_frees_the_slot(db_session, clean_eval_runs):
    stuck = await claim(db_session, "manual:stuck")
    await eval_runs.mark_running(db_session, stuck.run_id)
    later = datetime.now(timezone.utc) + timedelta(minutes=16)
    assert await eval_runs.settle_active_runs(db_session, later) == 1
    run = await fresh_run(db_session, stuck.run_id)
    assert run.status == "failed" and "restarted" in run.error
    job = await db_session.get(Job, uuid.UUID(stuck.job_id), populate_existing=True)
    assert job.status == "failed"
    assert (await claim(db_session, "manual:next")).outcome == eval_runs.CLAIMED


async def test_fresh_run_is_left_alone_by_settle(db_session, clean_eval_runs):
    live = await claim(db_session, "manual:live")
    assert await eval_runs.settle_active_runs(db_session) == 0
    assert (await fresh_run(db_session, live.run_id)).status == "pending"


async def test_settle_follows_the_job_when_it_ended_without_the_run_knowing(db_session, clean_eval_runs):
    done = await claim(db_session, "manual:j1")
    metrics = {"questions_total": 1, "questions_evaluated": 1, "recall_at_5": {"pct": 100.0}}
    await set_job_result(db_session, done.job_id, {"metrics": metrics, "content": "", "cases": [], "generated_at": "x"})
    assert await eval_runs.settle_active_runs(db_session) == 1
    run = await fresh_run(db_session, done.run_id)
    assert run.status == "complete" and run.recall_at_5 == 100.0

    empty = await claim(db_session, "manual:j2")
    await set_job_result(db_session, empty.job_id, None)
    await eval_runs.settle_active_runs(db_session)
    assert (await fresh_run(db_session, empty.run_id)).status == "failed"

    gone = await claim(db_session, "manual:j3")
    await db_session.delete(await db_session.get(Job, uuid.UUID(gone.job_id)))
    await db_session.commit()
    await eval_runs.settle_active_runs(db_session)
    assert "no longer exists" in (await fresh_run(db_session, gone.run_id)).error


async def test_default_run_through_the_existing_endpoint_is_stored_and_the_old_report_still_works(client, registered_user, auth_headers, monkeypatch, db_session, judge_ok, clean_eval_runs):
    allow(monkeypatch, registered_user)
    started = await client.post("/eval-report/run", headers=auth_headers)
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    run = await eval_runs.get_run_by_job(db_session, job_id)
    assert run.trigger == "manual" and run.dataset_kind == "default" and str(run.started_by_user_id) == registered_user["user"]["id"]
    run = await wait_for_run(db_session, run.id)
    assert run.status == "complete", run.error
    report = (await client.get("/eval-report", headers=auth_headers)).json()
    assert report["dataset"] == {"kind": "default", "name": "Default dataset", "question_set_id": None}
    assert "Default dataset" in report["content"]
    assert run.recall_at_5 == report["metrics"]["recall_at_5"]["pct"]
    assert run.recall_at_1 == report["metrics"]["recall_at_1"]["pct"]
    assert run.recall_at_3 == report["metrics"]["recall_at_3"]["pct"]
    assert run.groundedness == report["metrics"]["groundedness"]["pct"]
    assert run.metrics == report["metrics"] and run.finished_at is not None and run.started_at is not None
    listed = (await client.get("/api/v1/eval-runs/?dataset=default&status=complete", headers=auth_headers)).json()
    assert listed["total"] == 1 and listed["items"][0]["dataset"]["kind"] == "default"
    assert listed["items"][0]["recall_at_5"] == run.recall_at_5
    stored = (await client.get(f"/api/v1/eval-runs/{run.id}/report", headers=auth_headers)).json()
    assert stored["metrics"] == report["metrics"] and stored["run_id"] == str(run.id)


async def upload_set(client, headers, name="Custom A"):
    content = json.dumps([
        {"question": "What enzyme fixes carbon dioxide in the Calvin cycle?", "expected_answer": "RuBisCO.", "expected_source": "photosynthesis.txt"},
        {"question": "Who was the first Roman emperor?", "expected_answer": "Augustus.", "expected_source": "roman_empire.txt"},
        {"question": "What is the boiling point of liquid nitrogen?", "answerable": False},
    ])
    response = await client.post("/api/v1/question-sets/", headers=headers, data={"name": name}, files={"file": ("set.json", content, "application/json")})
    assert response.status_code == 201
    return response.json()


async def test_custom_run_is_linked_labelled_private_and_kept_out_of_the_default_report(client, registered_user, second_registered_user, auth_headers, second_auth_headers, monkeypatch, db_session, judge_ok, clean_eval_runs):
    allow(monkeypatch, registered_user, second_registered_user)
    default_start = await client.post("/eval-report/run", headers=auth_headers)
    default_run = await wait_for_run(db_session, (await eval_runs.get_run_by_job(db_session, default_start.json()["job_id"])).id)
    assert default_run.status == "complete"
    default_report = (await client.get("/eval-report", headers=auth_headers)).json()

    qset = await upload_set(client, auth_headers)
    started = await client.post(f"/api/v1/question-sets/{qset['id']}/run", headers=auth_headers)
    assert started.status_code == 202
    run_id = uuid.UUID(started.json()["run_id"])
    run = await wait_for_run(db_session, run_id)
    assert run.status == "complete", run.error
    assert run.dataset_kind == "custom" and str(run.question_set_id) == qset["id"] and run.question_set_name == "Custom A"
    assert run.metrics["questions_total"] == 3

    again = (await client.get("/eval-report", headers=second_auth_headers)).json()
    assert again["generated_at"] == default_report["generated_at"] and again["metrics"]["questions_total"] == 64

    mine = (await client.get(f"/api/v1/eval-runs/{run_id}/report", headers=auth_headers)).json()
    assert mine["dataset"]["kind"] == "custom" and mine["dataset"]["name"] == "Custom A"
    assert "Custom question set" in mine["content"] and len(mine["cases"]) == 3
    assert (await client.get(f"/api/v1/eval-runs/{run_id}", headers=auth_headers)).json()["dataset"]["kind"] == "custom"

    assert (await client.get(f"/api/v1/eval-runs/{run_id}", headers=second_auth_headers)).status_code == 404
    assert (await client.get(f"/api/v1/eval-runs/{run_id}/report", headers=second_auth_headers)).status_code == 404
    theirs = (await client.get("/api/v1/eval-runs/", headers=second_auth_headers)).json()
    assert [i["dataset"]["kind"] for i in theirs["items"]] == ["default"]
    ours = (await client.get("/api/v1/eval-runs/", headers=auth_headers)).json()
    assert {i["dataset"]["kind"] for i in ours["items"]} == {"default", "custom"}
    filtered = (await client.get(f"/api/v1/eval-runs/?question_set_id={qset['id']}", headers=auth_headers)).json()
    assert [i["id"] for i in filtered["items"]] == [str(run_id)]
    assert (await client.get("/api/v1/eval-runs/?dataset=custom", headers=second_auth_headers)).json()["total"] == 0

    await client.delete(f"/api/v1/question-sets/{qset['id']}", headers=auth_headers)
    kept = (await client.get(f"/api/v1/eval-runs/{run_id}", headers=auth_headers)).json()
    assert kept["dataset"] == {"kind": "custom", "name": "Custom A", "question_set_id": None, "deleted": True}
    assert kept["recall_at_5"] == run.recall_at_5


async def test_running_a_set_needs_admin_and_refuses_while_another_run_is_active(client, registered_user, auth_headers, monkeypatch, recorded_runs, clean_eval_runs):
    qset = await upload_set(client, auth_headers)
    monkeypatch.setattr(settings, "eval_admin_emails", "nobody@example.com")
    forbidden = await client.post(f"/api/v1/question-sets/{qset['id']}/run", headers=auth_headers)
    assert forbidden.status_code == 403 and recorded_runs == []
    allow(monkeypatch, registered_user)
    first = await client.post(f"/api/v1/question-sets/{qset['id']}/run", headers=auth_headers)
    assert first.status_code == 202 and recorded_runs == [first.json()["job_id"]]
    second = await client.post(f"/api/v1/question-sets/{qset['id']}/run", headers=auth_headers)
    assert second.status_code == 409 and second.json()["error"]["code"] == "evaluation_in_progress"
    default = await client.post("/eval-report/run", headers=auth_headers)
    assert default.status_code == 202 and default.json()["job_id"] == first.json()["job_id"]
    assert len(recorded_runs) == 1


async def test_run_of_a_deleted_set_or_without_groq_key_is_recorded_as_failed(registered_user, db_session, monkeypatch, clean_eval_runs):
    async with AsyncSessionLocal() as db:
        item = QuestionSet(owner_id=uuid.UUID(registered_user["user"]["id"]), name="Gone", source_format="json", question_count=1, questions=[{"question": "Q?", "answerable": False}])
        db.add(item)
        await db.commit()
        await db.refresh(item)
    started = await claim(db_session, "manual:gone", question_set=item, started_by_user_id=item.owner_id)
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(QuestionSet, item.id))
        await db.commit()
    await evaluate.run_eval_job(started.job_id)
    run = await fresh_run(db_session, started.run_id)
    assert run.status == "failed" and "deleted" in run.error and run.dataset_kind == "custom" and run.question_set_name == "Gone"
    job = await db_session.get(Job, uuid.UUID(started.job_id), populate_existing=True)
    assert job.status == "failed"

    monkeypatch.setattr(settings, "groq_api_key", None)
    nokey = await claim(db_session, "manual:nokey")
    await evaluate.run_eval_job(nokey.job_id)
    assert "GROQ_API_KEY" in (await fresh_run(db_session, nokey.run_id)).error


async def test_a_cancelled_job_marks_its_run_cancelled(db_session, monkeypatch, clean_eval_runs):
    started = await claim(db_session, "manual:cancel")
    from core.jobs import cancel_job

    await cancel_job(db_session, started.job_id)
    await evaluate.run_eval_job(started.job_id)
    assert (await fresh_run(db_session, started.run_id)).status == "cancelled"


async def test_server_shutdown_mid_run_records_a_failed_run(db_session, monkeypatch, clean_eval_runs):
    started = await claim(db_session, "manual:shutdown")
    gate = asyncio.Event()

    async def never_finishes(*args, **kwargs):
        gate.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(evaluate, "run_evaluation", never_finishes)
    task = asyncio.create_task(evaluate.run_eval_job(started.job_id))
    await asyncio.wait_for(gate.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    run = await fresh_run(db_session, started.run_id)
    assert run.status == "failed" and run.error == eval_runs.INTERRUPTED_MESSAGE
    assert (await db_session.get(Job, uuid.UUID(started.job_id), populate_existing=True)).status == "failed"


def trigger_headers(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


async def test_trigger_rejects_bad_callers_and_reports_misconfiguration(client, monkeypatch, recorded_runs, clean_eval_runs):
    monkeypatch.setattr(settings, "eval_schedule_enabled", True)
    monkeypatch.setattr(settings, "eval_scheduler_token", None)
    unset = await client.post("/api/v1/eval-runs/trigger")
    assert unset.status_code == 503 and unset.json()["error"]["code"] == "trigger_not_configured"
    monkeypatch.setattr(settings, "eval_scheduler_token", "short")
    assert (await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers("short"))).status_code == 503
    monkeypatch.setattr(settings, "eval_scheduler_token", TOKEN)
    assert (await client.post("/api/v1/eval-runs/trigger")).status_code == 401
    assert (await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers("x" * 32))).status_code == 401
    monkeypatch.setattr(settings, "eval_schedule_enabled", False)
    off = await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers())
    assert off.status_code == 503 and off.json()["error"]["code"] == "schedule_disabled"
    assert recorded_runs == []


async def test_trigger_claims_the_slot_once_and_is_safe_to_repeat(client, monkeypatch, db_session, recorded_runs, clean_eval_runs):
    monkeypatch.setattr(settings, "eval_schedule_enabled", True)
    monkeypatch.setattr(settings, "eval_scheduler_token", TOKEN)
    first = await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers())
    assert first.status_code == 202 and first.json()["status"] == "started"
    assert len(recorded_runs) == 1
    run = await fresh_run(db_session, uuid.UUID(first.json()["run_id"]))
    assert run.trigger == "external" and run.slot_key == first.json()["slot"] and run.dataset_kind == "default" and run.scheduled_for is not None
    again = await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers())
    assert again.status_code == 200 and again.json()["status"] == "already_claimed"
    assert len(recorded_runs) == 1
    count = len((await db_session.execute(select(EvaluationRun))).scalars().all())
    assert count == 1


async def test_trigger_reports_busy_without_using_up_the_slot(client, monkeypatch, db_session, recorded_runs, clean_eval_runs):
    monkeypatch.setattr(settings, "eval_schedule_enabled", True)
    monkeypatch.setattr(settings, "eval_scheduler_token", TOKEN)
    other = await claim(db_session, "manual:other")
    busy = await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers())
    assert busy.status_code == 200 and busy.json()["status"] == "busy" and recorded_runs == []
    await eval_runs.mark_failed(db_session, other.run_id, "done")
    retry = await client.post("/api/v1/eval-runs/trigger", headers=trigger_headers())
    assert retry.status_code == 202


async def test_scheduler_and_trigger_never_both_run_the_same_slot(client, monkeypatch, db_session, clean_eval_runs):
    monkeypatch.setattr(settings, "eval_schedule_enabled", True)
    monkeypatch.setattr(settings, "eval_scheduler_token", TOKEN)
    monkeypatch.setattr(settings, "eval_schedule_interval_minutes", 525600)
    executed = []

    async def recording(job_id):
        executed.append(job_id)
        async with AsyncSessionLocal() as db:
            await eval_runs.mark_failed(db, (await eval_runs.get_run_by_job(db, job_id)).id, "stub")

    monkeypatch.setattr(evaluate, "run_eval_job", recording)
    moment = eval_runs.utcnow()
    await asyncio.gather(
        eval_control.run_scheduler_tick(moment),
        eval_control.run_scheduler_tick(moment),
        client.post("/api/v1/eval-runs/trigger", headers=trigger_headers()),
    )
    slot = eval_runs.slot_for(moment, 525600)
    rows = (await db_session.execute(select(EvaluationRun).where(EvaluationRun.slot_key == slot.key))).scalars().all()
    assert len(rows) == 1
    assert len(executed) == 1
    assert await eval_control.run_scheduler_tick(moment) == eval_runs.SLOT_TAKEN
    later = moment + timedelta(days=400)
    assert await eval_control.run_scheduler_tick(later) == eval_runs.CLAIMED
    assert await eval_control.run_scheduler_tick(later) == eval_runs.SLOT_TAKEN
    assert len(executed) == 2
    assert len({r.slot_key for r in (await db_session.execute(select(EvaluationRun))).scalars().all()}) == 2


async def test_a_busy_scheduler_tick_does_not_use_up_its_slot(db_session, monkeypatch, clean_eval_runs):
    blocker = await claim(db_session, "manual:blocker")
    assert await eval_control.run_scheduler_tick() == eval_runs.BUSY
    await eval_runs.mark_failed(db_session, blocker.run_id, "done")
    ran = []

    async def recording(job_id):
        ran.append(job_id)
        async with AsyncSessionLocal() as db:
            await eval_runs.mark_failed(db, (await eval_runs.get_run_by_job(db, job_id)).id, "stub")

    monkeypatch.setattr(evaluate, "run_eval_job", recording)
    assert await eval_control.run_scheduler_tick() == eval_runs.CLAIMED
    assert len(ran) == 1


async def test_scheduler_loop_survives_errors_and_stops_on_cancel(monkeypatch):
    ticks = []

    async def flaky():
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("database hiccup")
        return eval_runs.SLOT_TAKEN

    monkeypatch.setattr(eval_control, "SCHEDULER_START_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(eval_control, "SCHEDULER_POLL_SECONDS", 0.01)
    monkeypatch.setattr(eval_control, "run_scheduler_tick", flaky)
    task = asyncio.create_task(eval_control.run_scheduler_loop())
    for _ in range(100):
        if len(ticks) >= 3:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(ticks) >= 3


async def test_lifespan_starts_the_loop_only_when_enabled_and_stops_it(monkeypatch):
    import main

    state = {"started": 0, "cancelled": 0}

    async def fake_loop():
        state["started"] += 1
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] += 1
            raise

    async def nothing():
        return None

    monkeypatch.setattr(main, "apply_database_migrations", nothing)
    monkeypatch.setattr(main, "_warm_ml_models_background", nothing)
    monkeypatch.setattr(main.eval_control, "run_scheduler_loop", fake_loop)
    monkeypatch.setattr(settings, "eval_schedule_enabled", False)
    async with main.lifespan(main.app):
        await asyncio.sleep(0.02)
    assert state == {"started": 0, "cancelled": 0}
    monkeypatch.setattr(settings, "eval_schedule_enabled", True)
    async with main.lifespan(main.app):
        await asyncio.sleep(0.02)
        assert state["started"] == 1
    assert state["cancelled"] == 1


async def test_list_validates_filters(client, auth_headers, clean_eval_runs):
    assert (await client.get("/api/v1/eval-runs/?dataset=weird", headers=auth_headers)).status_code == 422
    assert (await client.get("/api/v1/eval-runs/?status=weird", headers=auth_headers)).status_code == 422
    assert (await client.get("/api/v1/eval-runs/?question_set_id=nope", headers=auth_headers)).status_code == 404
    assert (await client.get("/api/v1/eval-runs/not-a-uuid", headers=auth_headers)).status_code == 404
    assert (await client.get("/api/v1/eval-runs/")).status_code == 401
    empty = (await client.get("/api/v1/eval-runs/", headers=auth_headers)).json()
    assert empty == {"items": [], "total": 0, "limit": 50, "offset": 0}
    missing = await client.get(f"/api/v1/eval-runs/{uuid.uuid4()}/report", headers=auth_headers)
    assert missing.status_code == 404


async def test_create_job_helper_still_works_alongside_runs(db_session, clean_eval_runs):
    job_id = await create_job(db_session, session_id=None)
    assert await eval_runs.get_run_by_job(db_session, job_id) is None
    assert await eval_runs.get_run_by_job(db_session, "not-a-uuid") is None
