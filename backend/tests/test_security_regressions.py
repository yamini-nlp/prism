import uuid

import httpx
import pytest

from core.config import Settings, settings
from core.jobs import create_job, job_belongs_to_session
from core.metrics import reset_metrics
from routes import ingest

METRICS_TOKEN = "metrics-test-token-0123456789"


async def test_eval_job_is_private_to_its_starter(db_session, registered_user, second_registered_user):
    owner = uuid.UUID(registered_user["user"]["id"])
    other = second_registered_user["user"]["id"]
    job_id = await create_job(db_session, started_by_user_id=owner)
    assert await job_belongs_to_session(db_session, job_id, f"user-{owner}") is True
    assert await job_belongs_to_session(db_session, job_id, f"user-{other}") is False


async def test_job_without_owner_or_starter_is_closed(client, db_session, auth_headers):
    job_id = await create_job(db_session)
    assert (await client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers)).status_code == 404
    assert (await client.delete(f"/api/v1/jobs/{job_id}", headers=auth_headers)).status_code == 404


async def test_metrics_are_off_without_a_token(client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", None)
    assert (await client.get("/metrics")).status_code == 404


async def test_metrics_need_the_token_and_hide_ids(client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", METRICS_TOKEN)
    reset_metrics()
    secret_id = str(uuid.uuid4())
    await client.get(f"/api/v1/jobs/{secret_id}")
    assert (await client.get("/metrics")).status_code == 401
    response = await client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
    assert response.status_code == 200
    assert secret_id not in response.text
    assert "/api/v1/jobs/{job_id}" in response.text


async def test_route_latency_is_for_admins_only(client, registered_user, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "eval_admin_emails", "")
    hidden = (await client.get("/api/v1/analytics/summary", headers=auth_headers)).json()
    assert hidden["requests"]["by_route"] == []
    monkeypatch.setattr(settings, "eval_admin_emails", registered_user["user"]["email"])
    shown = (await client.get("/api/v1/analytics/summary", headers=auth_headers)).json()
    assert shown["requests"]["by_route"]


@pytest.mark.parametrize("value", ["", "dev-insecure-secret-change-me", "change_this_to_a_long_random_secret"])
def test_unsafe_jwt_secrets_are_replaced(value):
    first = Settings(JWT_SECRET_KEY=value).jwt_secret_key
    second = Settings(JWT_SECRET_KEY=value).jwt_secret_key
    assert first != value
    assert first != second
    assert len(first) >= 32


async def test_fetch_connects_to_the_validated_address(monkeypatch):
    resolved = []
    seen = []

    async def fake_resolve(url):
        resolved.append(url)
        return ["93.184.216.34"]

    def handler(request):
        seen.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"ok")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ingest, "resolve_public_url", fake_resolve)
    monkeypatch.setattr(ingest.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    response = await ingest.fetch_url("https://example.com/page")
    assert seen == [("93.184.216.34", "example.com", "example.com")]
    assert resolved == ["https://example.com/page"]
    assert str(response.request.url) == "https://example.com/page"
