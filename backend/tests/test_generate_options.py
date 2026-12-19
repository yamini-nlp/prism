from core.llm_config import DEFAULT_MODEL, SUPPORTED_MODELS, TOP_K_DEFAULT, TOP_K_MAX, TOP_K_MIN


async def test_options_requires_authentication(client):
    response = await client.get("/api/v1/generate/options")
    assert response.status_code == 401


async def test_options_lists_backend_models_and_limits(client, auth_headers):
    response = await client.get("/api/v1/generate/options", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert {m["id"] for m in data["models"]} == set(SUPPORTED_MODELS)
    assert all(m["label"] for m in data["models"])
    assert data["default_model"] == DEFAULT_MODEL
    assert data["top_k"] == {"min": TOP_K_MIN, "max": TOP_K_MAX, "default": TOP_K_DEFAULT}


async def test_unsupported_model_is_rejected_not_silently_replaced(client, auth_headers):
    response = await client.post("/api/v1/generate/", headers=auth_headers, json={"query": "hello", "model": "made/up-model"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_top_k_outside_backend_limits_is_rejected(client, auth_headers):
    for bad in (TOP_K_MIN - 1, TOP_K_MAX + 1):
        response = await client.post("/api/v1/generate/", headers=auth_headers, json={"query": "hello", "top_k": bad})
        assert response.status_code == 422


async def test_every_advertised_model_and_limit_is_accepted(client, auth_headers):
    for model in SUPPORTED_MODELS:
        for top_k in (TOP_K_MIN, TOP_K_MAX):
            response = await client.post("/api/v1/generate/", headers=auth_headers, json={"query": "hello", "model": model, "top_k": top_k})
            assert response.status_code == 200
