import uuid

from tests.factories import create_document_with_chunk


async def test_delete_single_document_leaves_others_untouched(client, auth_headers, registered_user, db_session):
    session_id = f"user-{registered_user['user']['id']}"
    first, _ = await create_document_with_chunk(db_session, session_id, source="first.txt")
    second, _ = await create_document_with_chunk(db_session, session_id, source="second.txt")
    third, _ = await create_document_with_chunk(db_session, session_id, source="third.txt")

    response = await client.delete(f"/api/v1/documents/{second.id}", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"status": "deleted", "document_id": str(second.id)}

    listing = await client.get("/api/v1/documents/", headers=auth_headers)
    assert listing.status_code == 200
    remaining = {doc["id"] for doc in listing.json()}
    assert remaining == {str(first.id), str(third.id)}


async def test_delete_document_twice_returns_not_found(client, auth_headers, registered_user, db_session):
    session_id = f"user-{registered_user['user']['id']}"
    document, _ = await create_document_with_chunk(db_session, session_id, source="once.txt")

    first = await client.delete(f"/api/v1/documents/{document.id}", headers=auth_headers)
    second = await client.delete(f"/api/v1/documents/{document.id}", headers=auth_headers)
    assert first.status_code == 200
    assert second.status_code == 404
    assert second.json()["error"]["code"] == "not_found"


async def test_delete_document_of_another_user_is_not_found(client, auth_headers, second_auth_headers, registered_user, db_session):
    session_id = f"user-{registered_user['user']['id']}"
    document, _ = await create_document_with_chunk(db_session, session_id, source="private.txt")

    response = await client.delete(f"/api/v1/documents/{document.id}", headers=second_auth_headers)
    assert response.status_code == 404

    listing = await client.get("/api/v1/documents/", headers=auth_headers)
    assert [doc["id"] for doc in listing.json()] == [str(document.id)]


async def test_delete_document_invalid_id_is_not_found(client, auth_headers):
    response = await client.delete("/api/v1/documents/not-a-uuid", headers=auth_headers)
    assert response.status_code == 404
    missing = await client.delete(f"/api/v1/documents/{uuid.uuid4()}", headers=auth_headers)
    assert missing.status_code == 404


async def test_delete_document_requires_authentication(client):
    response = await client.delete(f"/api/v1/documents/{uuid.uuid4()}")
    assert response.status_code == 401
