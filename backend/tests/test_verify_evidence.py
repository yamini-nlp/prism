import json
from types import SimpleNamespace

CHUNK = "Under the emperor Trajan in 117 CE the Roman Empire reached its height."


def fake_judge(payload=None, error=None):
    async def create(*args, **kwargs):
        if error is not None:
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))])

    return create


async def test_verify_route_distinguishes_contradicted_claims(client, auth_headers, monkeypatch):
    monkeypatch.setattr(
        "core.rag.client.chat.completions.create",
        fake_judge({"verdict": "contradicted", "evidence_index": 1, "quote": CHUNK}),
    )
    body = {"answer": "The Roman Empire reached its height under Trajan in 212 CE.", "context_chunks": [CHUNK]}
    response = await client.post("/api/v1/verify/", headers=auth_headers, json=body)
    assert response.status_code == 200
    data = response.json()
    claim = data["claims"][0]
    assert claim["verdict"] == "contradicted"
    assert claim["label"] == "unsupported"
    assert claim["contradicting_chunk"] == CHUNK
    assert data["contradicted_count"] == 1
    assert data["unsupported_count"] == 1
    assert data["supported_count"] == 0
    assert data["grounding_score"] == 0.0


async def test_verify_route_survives_model_failure(client, auth_headers, monkeypatch):
    monkeypatch.setattr("core.rag.client.chat.completions.create", fake_judge(error=RuntimeError("down")))
    body = {"answer": "The Roman Empire reached its height under Trajan in 212 CE.", "context_chunks": [CHUNK]}
    response = await client.post("/api/v1/verify/", headers=auth_headers, json=body)
    assert response.status_code == 200
    claim = response.json()["claims"][0]
    assert claim["method"] == "llm_failed"
    assert claim["label"] == "unsupported"


async def test_verify_route_keeps_supported_claims_without_calling_the_model(client, auth_headers, monkeypatch):
    calls = []

    async def spy(*args, **kwargs):
        calls.append(kwargs)
        raise AssertionError("model should not be called")

    monkeypatch.setattr("core.rag.client.chat.completions.create", spy)
    body = {"answer": "The Roman Empire reached its height under Trajan in 117 CE.", "context_chunks": [CHUNK]}
    response = await client.post("/api/v1/verify/", headers=auth_headers, json=body)
    assert response.status_code == 200
    assert response.json()["claims"][0]["label"] == "supported"
    assert calls == []
