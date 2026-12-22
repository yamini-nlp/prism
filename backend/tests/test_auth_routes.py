import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from core.models import RefreshToken
from core.security import create_refresh_token, hash_token

PASSWORD = "SuperSecret123!"
NEW_PASSWORD = "AnotherSecret456!"


def email():
    return f"auth-{uuid.uuid4().hex[:12]}@example.com"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def refresh(client, token):
    return await client.post("/api/v1/auth/refresh", json={"refresh_token": token})


async def login(client, address, password):
    return await client.post("/api/v1/auth/login", json={"email": address, "password": password})


async def stored_token(db, token):
    stmt = select(RefreshToken).where(RefreshToken.token_hash == hash_token(token)).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


@pytest.mark.parametrize(
    "body,message",
    [
        ({"email": "not-an-email", "password": PASSWORD}, "valid email"),
        ({"email": "someone@example.com", "password": "short"}, "at least 8"),
    ],
)
async def test_register_rejects_bad_input(client, body, message):
    response = await client.post("/api/v1/auth/register", json=body)
    assert response.status_code == 400
    assert message in response.json()["error"]["message"]


async def test_register_normalises_email_and_rejects_duplicates(client, db_session):
    address = email()
    first = await client.post("/api/v1/auth/register", json={"email": f"  {address.upper()} ", "password": PASSWORD})
    assert first.status_code == 200
    data = first.json()
    assert data["user"]["email"] == address
    assert data["token_type"] == "bearer"
    assert await stored_token(db_session, data["refresh_token"]) is not None
    again = await client.post("/api/v1/auth/register", json={"email": address, "password": PASSWORD})
    assert again.status_code == 409


async def test_login_succeeds_and_failures_look_identical(client, registered_user):
    address = registered_user["user"]["email"]
    good = await login(client, address.upper(), PASSWORD)
    assert good.status_code == 200
    assert good.json()["user"]["id"] == registered_user["user"]["id"]
    wrong = await login(client, address, "not-the-password")
    unknown = await login(client, email(), PASSWORD)
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]


async def test_login_is_rate_limited(client):
    statuses = [(await login(client, email(), PASSWORD)).status_code for _ in range(6)]
    assert statuses == [401] * 5 + [429]


async def test_me_returns_the_current_user(client, registered_user):
    response = await client.get("/api/v1/auth/me", headers=bearer(registered_user["access_token"]))
    assert response.status_code == 200
    assert response.json()["id"] == registered_user["user"]["id"]
    assert response.json()["email"] == registered_user["user"]["email"]
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=bearer(registered_user["refresh_token"]))).status_code == 401


async def test_refresh_rotates_the_token_and_refuses_reuse(client, registered_user):
    old = registered_user["refresh_token"]
    first = await refresh(client, old)
    assert first.status_code == 200
    assert first.json()["refresh_token"] != old
    reused = await refresh(client, old)
    assert reused.status_code == 401
    assert "revoked" in reused.json()["error"]["message"]
    assert (await refresh(client, first.json()["refresh_token"])).status_code == 200


async def test_refresh_rejects_tokens_that_are_not_valid_refresh_tokens(client, registered_user):
    never_stored, _ = create_refresh_token(str(uuid.uuid4()))
    bad_subject, _ = create_refresh_token("not-a-uuid")
    for token in ("garbage", registered_user["access_token"], never_stored, bad_subject):
        assert (await refresh(client, token)).status_code == 401


async def test_refresh_rejects_a_token_expired_in_the_database(client, registered_user, db_session):
    token = registered_user["refresh_token"]
    stored = await stored_token(db_session, token)
    stored.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    await db_session.commit()
    response = await refresh(client, token)
    assert response.status_code == 401
    assert "expired" in response.json()["error"]["message"]


async def test_logout_revokes_and_is_safe_to_repeat(client, registered_user, db_session):
    token = registered_user["refresh_token"]
    for value in (token, token, "unknown-token"):
        response = await client.post("/api/v1/auth/logout", json={"refresh_token": value})
        assert response.status_code == 200
    assert (await stored_token(db_session, token)).revoked_at is not None
    assert (await refresh(client, token)).status_code == 401


@pytest.mark.parametrize(
    "current,new,status",
    [
        ("wrong-password", NEW_PASSWORD, 401),
        (PASSWORD, "short", 400),
        (PASSWORD, PASSWORD, 400),
    ],
)
async def test_password_change_rejections(client, registered_user, current, new, status):
    response = await client.patch(
        "/api/v1/auth/password",
        headers=bearer(registered_user["access_token"]),
        json={"current_password": current, "new_password": new},
    )
    assert response.status_code == status
    assert (await login(client, registered_user["user"]["email"], PASSWORD)).status_code == 200


async def test_password_change_revokes_every_refresh_token(client, registered_user):
    address = registered_user["user"]["email"]
    second_session = (await login(client, address, PASSWORD)).json()["refresh_token"]
    response = await client.patch(
        "/api/v1/auth/password",
        headers=bearer(registered_user["access_token"]),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert response.status_code == 200
    for token in (registered_user["refresh_token"], second_session):
        assert (await refresh(client, token)).status_code == 401
    assert (await login(client, address, PASSWORD)).status_code == 401
    assert (await login(client, address, NEW_PASSWORD)).status_code == 200
