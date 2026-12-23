import pytest
from sqlalchemy import delete

from core.config import settings
from core.jobs import create_job, set_job_result
from core.models import Job

METRICS_HEADERS = {"Authorization": "Bearer metrics-test-token-0123456789"}


@pytest.fixture
def metrics_enabled(monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", "metrics-test-token-0123456789")


async def test_health_check_returns_ok(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_metrics_endpoint_returns_prometheus_text(client, metrics_enabled):
    await client.get("/health")
    response = await client.get("/metrics", headers=METRICS_HEADERS)
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    body = response.text
    assert "prism_requests_total" in body
    assert "prism_request_latency_ms" in body


async def test_metrics_endpoint_reflects_recorded_requests(client, metrics_enabled):
    await client.get("/health")
    response = await client.get("/metrics", headers=METRICS_HEADERS)
    assert response.status_code == 200
    assert "prism_requests_in_total" in response.text


async def test_eval_report_not_found_when_absent(client, db_session, auth_headers):
    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()
    response = await client.get("/eval-report", headers=auth_headers)
    assert response.status_code == 404
    data = response.json()
    assert data["error"]["code"] == "not_found"
    assert "request_id" in data["error"]


async def test_eval_report_returns_latest_completed_run(client, db_session, auth_headers):
    job_id = await create_job(db_session, session_id=None)
    await set_job_result(db_session, job_id, {"content": "# Test Report", "metrics": {}, "cases": [], "generated_at": "2026-01-01T00:00:00+00:00"})
    response = await client.get("/eval-report", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["content"] == "# Test Report"
    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()


async def test_eval_report_rejects_unauthenticated_request(client, db_session):
    job_id = await create_job(db_session, session_id=None)
    await set_job_result(db_session, job_id, {"content": "# Secret Report", "metrics": {}, "cases": [], "generated_at": "2026-01-01T00:00:00+00:00"})
    try:
        response = await client.get("/eval-report")
        assert response.status_code == 401
        assert "Secret Report" not in response.text
        invalid = await client.get("/eval-report", headers={"Authorization": "Bearer garbage-token-value"})
        assert invalid.status_code == 401
        assert "Secret Report" not in invalid.text
    finally:
        await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
        await db_session.commit()
