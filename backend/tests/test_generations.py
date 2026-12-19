import json
import uuid

import pytest

from core.db import AsyncSessionLocal, ensure_session
from core.models import Generation, Verification

RETRIEVED = [
    {
        "chunk": "Qubits can exist in a superposition of both zero and one simultaneously, unlike classical bits.",
        "source": "qubits.txt",
        "score": 0.91,
        "chunk_index": 0,
    },
    {
        "chunk": "Quantum computers use qubits to perform certain calculations much faster than classical machines.",
        "source": "qc.txt",
        "score": 0.83,
        "chunk_index": 2,
    },
]


@pytest.fixture
def fake_retrieval(monkeypatch):
    async def _fake_hybrid_search(db, query, session_id, top_k=5):
        return [dict(chunk) for chunk in RETRIEVED]

    monkeypatch.setattr("core.rag.hybrid_search", _fake_hybrid_search)


def _parse_done(text: str) -> dict:
    blocks = [block for block in text.split("\n\n") if block.startswith("event: done")]
    assert len(blocks) == 1
    data_line = next(line for line in blocks[0].split("\n") if line.startswith("data: "))
    return json.loads(data_line[len("data: "):])


async def _seed_generation(db, session_id: str, query: str, claim: str = "Qubits use superposition."):
    generation = Generation(
        session_id=session_id,
        query=query,
        answer=f"Answer to {query}",
        model="openai/gpt-oss-120b",
        confidence_score=87.5,
        citations=[{"id": "c1", "text": "chunk text", "source": "seed.txt", "score": 0.9, "chunk_index": 3}],
        hallucination_flags=[],
    )
    db.add(generation)
    await db.flush()
    db.add(Verification(
        generation_id=generation.id,
        session_id=session_id,
        answer=generation.answer,
        claims=[{"claim": claim, "label": "supported", "confidence": 93.0, "supporting_chunk": "chunk text", "source_chunk_index": 0}],
        total_claims=1,
        supported_count=1,
        unsupported_count=0,
        grounding_score=100.0,
    ))
    await db.commit()
    return generation


async def test_generations_require_authentication(client):
    assert (await client.get("/api/v1/generations/")).status_code == 401
    assert (await client.get(f"/api/v1/generations/{uuid.uuid4()}")).status_code == 401


async def test_generations_empty_for_new_user(client, auth_headers):
    response = await client.get("/api/v1/generations/", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == []
    assert response.headers["X-Total-Count"] == "0"


async def test_generations_return_persisted_chat_and_grounding(client, auth_headers, registered_user):
    session_id = f"user-{registered_user['user']['id']}"
    async with AsyncSessionLocal() as db:
        await ensure_session(db, session_id)
        older = await _seed_generation(db, session_id, "older question")
        newer = await _seed_generation(db, session_id, "newer question", claim="Newer claim.")

    response = await client.get("/api/v1/generations/", headers=auth_headers)
    assert response.status_code == 200
    items = response.json()
    assert [item["id"] for item in items] == [str(newer.id), str(older.id)]
    top = items[0]
    assert top["query"] == "newer question"
    assert top["answer"] == "Answer to newer question"
    assert top["confidence_score"] == 87.5
    assert top["citations"][0]["source"] == "seed.txt"
    assert top["grounding"][0]["claim"] == "Newer claim."
    assert top["grounding"][0]["source_chunk_index"] == 0
    assert top["verification"]["total_claims"] == 1
    assert top["verification"]["grounding_score"] == 100.0
    assert top["created_at"].endswith("+00:00") or top["created_at"].endswith("Z")
    assert response.headers["X-Total-Count"] == "2"

    single = await client.get(f"/api/v1/generations/{older.id}", headers=auth_headers)
    assert single.status_code == 200
    assert single.json()["id"] == str(older.id)
    assert single.json()["grounding"][0]["claim"] == "Qubits use superposition."


async def test_generations_pagination(client, auth_headers, registered_user):
    session_id = f"user-{registered_user['user']['id']}"
    async with AsyncSessionLocal() as db:
        await ensure_session(db, session_id)
        for index in range(3):
            await _seed_generation(db, session_id, f"question {index}")

    first = await client.get("/api/v1/generations/?limit=2", headers=auth_headers)
    assert first.status_code == 200
    assert len(first.json()) == 2
    assert first.headers["X-Total-Count"] == "3"
    assert first.headers["X-Has-More"] == "true"

    second = await client.get("/api/v1/generations/?limit=2&offset=2", headers=auth_headers)
    assert len(second.json()) == 1
    assert second.headers["X-Has-More"] == "false"
    assert {item["id"] for item in first.json()}.isdisjoint({item["id"] for item in second.json()})

    invalid = await client.get("/api/v1/generations/?limit=0", headers=auth_headers)
    assert invalid.status_code == 422


async def test_generations_are_isolated_between_users(client, auth_headers, second_auth_headers, registered_user):
    session_id = f"user-{registered_user['user']['id']}"
    async with AsyncSessionLocal() as db:
        await ensure_session(db, session_id)
        private = await _seed_generation(db, session_id, "private question")

    other_list = await client.get("/api/v1/generations/", headers=second_auth_headers)
    assert other_list.status_code == 200
    assert other_list.json() == []

    other_get = await client.get(f"/api/v1/generations/{private.id}", headers=second_auth_headers)
    assert other_get.status_code == 404
    assert other_get.json()["error"]["code"] == "not_found"

    owner_get = await client.get(f"/api/v1/generations/{private.id}", headers=auth_headers)
    assert owner_get.status_code == 200


async def test_generation_invalid_id_is_not_found(client, auth_headers):
    response = await client.get("/api/v1/generations/not-a-uuid", headers=auth_headers)
    assert response.status_code == 404
    missing = await client.get(f"/api/v1/generations/{uuid.uuid4()}", headers=auth_headers)
    assert missing.status_code == 404


async def test_generate_persists_and_serves_history_across_sessions(client, auth_headers, registered_user, fake_retrieval):
    first = await client.post("/api/v1/generate/", headers=auth_headers, json={"query": "What is a qubit?", "top_k": 5})
    assert first.status_code == 200
    done = _parse_done(first.text)
    generation_id = done["generation_id"]
    assert generation_id

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": registered_user["user"]["email"], "password": "SuperSecret123!"},
    )
    assert login.status_code == 200
    fresh_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listing = await client.get("/api/v1/generations/", headers=fresh_headers)
    assert listing.status_code == 200
    items = listing.json()
    assert len(items) == 1
    record = items[0]
    assert record["id"] == generation_id
    assert record["query"] == "What is a qubit?"
    assert record["answer"] == done["answer"]
    assert record["confidence_score"] == done["confidence_score"]
    assert [c["source"] for c in record["citations"]] == ["qubits.txt", "qc.txt"]
    assert [c["chunk_index"] for c in record["citations"]] == [0, 2]
    assert record["grounding"] == done["grounding"]
    assert len(record["grounding"]) >= 1
    assert record["verification"]["total_claims"] == len(done["grounding"])


async def test_cached_generation_is_recorded_as_its_own_turn(client, auth_headers, fake_retrieval):
    body = {"query": "What is a qubit?", "top_k": 5}
    first = _parse_done((await client.post("/api/v1/generate/", headers=auth_headers, json=body)).text)
    second = _parse_done((await client.post("/api/v1/generate/", headers=auth_headers, json=body)).text)

    assert first["generation_id"]
    assert second["generation_id"]
    assert first["generation_id"] != second["generation_id"]
    assert second["answer"] == first["answer"]

    listing = await client.get("/api/v1/generations/", headers=auth_headers)
    items = listing.json()
    assert {item["id"] for item in items} == {first["generation_id"], second["generation_id"]}
    for item in items:
        assert item["grounding"] == first["grounding"]
        assert item["verification"] is not None


async def test_generate_without_documents_is_not_persisted(client, auth_headers, monkeypatch):
    async def _empty_search(db, query, session_id, top_k=5):
        return []

    monkeypatch.setattr("core.rag.hybrid_search", _empty_search)
    response = await client.post("/api/v1/generate/", headers=auth_headers, json={"query": "Anything?", "top_k": 5})
    assert response.status_code == 200
    assert "No relevant documents found" in response.text
    listing = await client.get("/api/v1/generations/", headers=auth_headers)
    assert listing.json() == []
