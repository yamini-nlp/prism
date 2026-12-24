import uuid

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.db import AsyncSessionLocal
from core.errors import ValidationAppError
from core.jobs import create_job, get_job
from core.models import RefreshToken
from core.security import hash_token
from routes import auth, ingest

PASSWORD = "correct-horse-battery"
PUBLIC = "http://93.184.216.34"
LONG_TEXT = "Glacier monitoring records show steady retreat across the northern valley over several decades. " * 3


def new_email():
    return f"hardening-{uuid.uuid4().hex}@example.com"


def cancel_after(monkeypatch, checks):
    answers = iter([False] * checks + [True])

    async def cancelled(db, job_id):
        return next(answers)

    monkeypatch.setattr(ingest, "is_job_cancelled", cancelled)


def serve(monkeypatch, handler):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(ingest.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))


async def new_job(db):
    session_id = f"hardening-{uuid.uuid4().hex[:8]}"
    return session_id, await create_job(db, session_id=session_id)


async def test_register_rejects_a_password_over_72_bytes(client):
    response = await client.post("/api/v1/auth/register", json={"email": new_email(), "password": "a" * 73})
    assert response.status_code == 400


async def test_register_refuses_an_unclaimed_admin_email(client, monkeypatch):
    email = new_email()
    monkeypatch.setattr(settings, "eval_admin_emails", email)
    response = await client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 403


async def test_register_reports_a_duplicate_created_at_the_same_moment(client, monkeypatch):
    async def conflict(self, *args, **kwargs):
        raise IntegrityError("insert", {}, Exception("duplicate"))

    monkeypatch.setattr(AsyncSession, "flush", conflict)
    response = await client.post("/api/v1/auth/register", json={"email": new_email(), "password": PASSWORD})
    assert response.status_code == 409


async def test_refresh_rejects_a_token_whose_user_is_missing(client, registered_user, monkeypatch):
    monkeypatch.setattr(auth, "decode_token", lambda token: {"type": "refresh", "sub": str(uuid.uuid4())})
    response = await client.post("/api/v1/auth/refresh", json={"refresh_token": registered_user["refresh_token"]})
    assert response.status_code == 401


async def test_refresh_refuses_a_token_claimed_by_another_request(client, registered_user, monkeypatch):
    token = registered_user["refresh_token"]
    real_get = AsyncSession.get

    async def get_after_rival(self, *args, **kwargs):
        async with AsyncSessionLocal() as rival:
            await rival.execute(
                update(RefreshToken)
                .where(RefreshToken.token_hash == hash_token(token))
                .values(revoked_at=RefreshToken.expires_at)
            )
            await rival.commit()
        return await real_get(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "get", get_after_rival)
    response = await client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    assert response.status_code == 401


async def test_password_change_rejects_a_password_over_72_bytes(client, register_user):
    user = await register_user(PASSWORD)
    response = await client.patch(
        "/api/v1/auth/password",
        headers={"Authorization": f"Bearer {user['access_token']}"},
        json={"current_password": PASSWORD, "new_password": "a" * 73},
    )
    assert response.status_code == 400


def test_ipv4_mapped_private_addresses_are_not_public():
    assert ingest._is_public_address("::ffff:127.0.0.1") is False


async def test_a_malformed_url_is_rejected():
    with pytest.raises(ValidationAppError, match="valid http"):
        await ingest.ensure_public_url("http://exa\x00mple.com")


async def test_an_unreachable_url_fails_with_a_safe_message(db_session, monkeypatch):
    def unreachable(request):
        raise httpx.ConnectError("internal detail", request=request)

    serve(monkeypatch, unreachable)
    session_id, job_id = await new_job(db_session)
    await ingest.process_url(job_id, PUBLIC, session_id)
    job = await get_job(db_session, job_id)
    assert job["status"] == "failed"
    assert "internal detail" not in job["error"]


async def test_text_ingestion_reports_application_errors(db_session, monkeypatch):
    async def reject(*args, **kwargs):
        raise ValidationAppError("That text is not allowed.")

    monkeypatch.setattr(ingest, "embed_and_store", reject)
    session_id, job_id = await new_job(db_session)
    await ingest.process_text(job_id, LONG_TEXT, "a.txt", session_id)
    assert (await get_job(db_session, job_id))["error"] == "That text is not allowed."


async def test_text_ingestion_stops_when_cancelled_before_embedding(db_session, monkeypatch):
    cancel_after(monkeypatch, 1)
    session_id, job_id = await new_job(db_session)
    await ingest.process_text(job_id, LONG_TEXT, "a.txt", session_id)
    assert (await get_job(db_session, job_id))["status"] != "complete"


@pytest.mark.parametrize("checks", [1, 2])
async def test_url_ingestion_stops_when_cancelled_midway(db_session, monkeypatch, checks):
    async def stored(*args, **kwargs):
        return 1

    serve(monkeypatch, lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=f"<main>{LONG_TEXT}</main>".encode()))
    monkeypatch.setattr(ingest, "embed_and_store", stored)
    cancel_after(monkeypatch, checks)
    session_id, job_id = await new_job(db_session)
    await ingest.process_url(job_id, PUBLIC, session_id)
    assert (await get_job(db_session, job_id))["status"] != "complete"
