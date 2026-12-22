import json

import numpy as np
import pytest

from core import embedder
from core.verifier import verify_claims
from eval.retrieval_benchmark import random_hit_probability, summarize_method


def test_random_hit_probability():
    assert random_hit_probability(10, 1, 1) == pytest.approx(0.1)
    assert random_hit_probability(10, 2, 5) == pytest.approx(1 - 56 / 252)
    assert random_hit_probability(3, 1, 5) == 1.0
    assert random_hit_probability(0, 0, 5) == 0.0


def test_summarize_method_counts_ranks():
    summary = summarize_method("x", "X", [1, 3, None, 5], [10.0, 20.0, 30.0, 40.0])
    assert summary["recall"]["1"]["count"] == 1
    assert summary["recall"]["3"]["count"] == 2
    assert summary["recall"]["5"]["count"] == 3
    assert summary["mrr"] == round((1 + 1 / 3 + 0 + 1 / 5) / 4, 3)
    assert summary["latency_p50_ms"] == 25.0


@pytest.fixture
def hashed_embeddings(monkeypatch):
    class Model:
        def embed(self, texts, batch_size=1):
            for text in texts:
                vector = np.zeros(embedder.EMBED_DIM, dtype="float32")
                for token in embedder._tokenize(text):
                    vector[hash(token) % embedder.EMBED_DIM] += 1.0
                yield vector

    monkeypatch.setattr(embedder, "_get_embedding_model", lambda: Model())


async def test_benchmark_streams_computed_results(client, auth_headers, without_reranker, hashed_embeddings, mock_groq):
    response = await client.post("/api/v1/analytics/retrieval-benchmark", headers=auth_headers)
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line]
    result = events[-1]
    assert result["type"] == "result"
    assert [m["key"] for m in result["methods"]] == ["bm25", "dense", "production"]
    for method in result["methods"]:
        hits = sum(1 for c in result["cases"] if c["ranks"][method["key"]] == 1)
        assert method["recall"]["1"]["count"] == hits
        assert method["recall"]["1"]["total"] == result["questions"]
    assert mock_groq.call_count == 0


async def test_benchmark_requires_authentication(client):
    response = await client.post("/api/v1/analytics/retrieval-benchmark")
    assert response.status_code == 401


async def test_quality_is_empty_for_a_new_user(client, auth_headers):
    response = await client.get("/api/v1/analytics/quality", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["answers"] == 0
    assert body["supported_rate"] is None


def test_quality_counts_latest_verification_per_answer():
    from datetime import datetime

    from routes.analytics import summarize_quality

    claims = verify_claims(["Bread needs yeast to rise."], ["Bread needs yeast to rise."])
    generations = [("Bread needs yeast to rise.", 80.0, [{"id": "c1"}], datetime(2026, 1, 2))]
    verifications = [("a", claims, datetime(2026, 1, 1)), ("a", claims, datetime(2026, 1, 2))]
    result = summarize_quality(generations, verifications)
    assert result["claims"]["total"] == 1
    assert result["claims"]["supported"] == 1
    assert result["supported_rate"] == 100.0
    assert result["mean_confidence"] == 80.0
