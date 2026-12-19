import asyncio
import json
from unittest.mock import MagicMock

import pytest

from core import rag
from core.rag import claim_support_strength, compute_confidence
from core.verifier import summarize_grounding, verify_claims, verify_claims_with_evidence

CHUNKS = [
    "Trapped ion systems achieve gate fidelities above 99.9 percent but operate more slowly than superconducting devices.",
    "Error rates on superconducting devices remain around 0.1 percent per gate.",
    "Photonic quantum computers operate at room temperature and rely on single photon detectors.",
]

SUPPORTED_CLAIM = "Trapped ion machines run more slowly than superconducting hardware."
CONTRADICTED_CLAIM = "Photonic quantum computers require cryogenic cooling."
UNVERIFIABLE_CLAIM = "Photonic quantum computers are cheaper to build than superconducting hardware."
CONFLICTING_SOURCE = "Independent benchmarks report that trapped ion machines run faster than superconducting hardware."


def position(passages, needle):
    for number, text in enumerate(passages, start=1):
        if needle in text:
            return number
    raise AssertionError(f"no passage contains {needle!r}")


def scripted(response):
    calls = []

    async def judge(claim, passages):
        calls.append((claim, list(passages)))
        return response(claim, passages) if callable(response) else response

    judge.calls = calls
    return judge


def supports_slower(claim, passages):
    return {
        "supporting": [position(passages, "more slowly")],
        "contradicting": [],
        "supporting_quote": "operate more slowly than superconducting devices",
        "contradicting_quote": "",
        "confidence": 0.93,
        "rationale": "The passage says trapped ion systems are slower.",
    }


def contradicts_cryogenic(claim, passages):
    return {
        "supporting": [],
        "contradicting": [position(passages, "room temperature")],
        "supporting_quote": "",
        "contradicting_quote": "Photonic quantum computers operate at room temperature",
        "confidence": 0.9,
        "rationale": "The passage states photonic machines run at room temperature.",
    }


def test_premise_claims_sit_in_the_uncertain_band():
    for claim in (SUPPORTED_CLAIM, CONTRADICTED_CLAIM, UNVERIFIABLE_CLAIM):
        assert verify_claims([claim], CHUNKS)[0]["label"] == "uncertain"


async def test_supported_claim_is_confirmed_with_verbatim_evidence():
    judge = scripted(supports_slower)
    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, judge=judge)
    assert result["label"] == "supported"
    assert result["verdict"] == "supported"
    assert result["verification_method"] == "llm"
    assert result["source_chunk_index"] == 0
    assert "more slowly" in result["supporting_chunk"]
    assert result["contradicting_chunk"] is None
    assert result["confidence"] == 93.0
    assert result["overlap_score"] == 57.1


async def test_contradicted_claim_is_labelled_contradicted_not_supported():
    judge = scripted(contradicts_cryogenic)
    [result] = await verify_claims_with_evidence([CONTRADICTED_CLAIM], CHUNKS, judge=judge)
    assert result["label"] == "contradicted"
    assert result["verdict"] == "contradicted"
    assert result["supporting_chunk"] is None
    assert result["source_chunk_index"] is None
    assert result["contradicting_chunk_index"] == 2
    assert "room temperature" in result["contradicting_chunk"]


async def test_unverifiable_claim_stays_uncertain_when_evidence_is_insufficient():
    judge = scripted({"supporting": [], "contradicting": [], "confidence": 0.8, "rationale": "Nothing about cost."})
    [result] = await verify_claims_with_evidence([UNVERIFIABLE_CLAIM], CHUNKS, judge=judge)
    assert result["label"] == "uncertain"
    assert result["verdict"] == "insufficient"
    assert result["verification_method"] == "llm"
    assert result["rationale"] == "Nothing about cost."


async def test_conflicting_sources_are_reported_not_resolved():
    chunks = CHUNKS + [CONFLICTING_SOURCE]

    def both_sides(claim, passages):
        return {
            "supporting": [position(passages, "more slowly")],
            "contradicting": [position(passages, "Independent benchmarks")],
            "supporting_quote": "operate more slowly than superconducting devices",
            "contradicting_quote": "trapped ion machines run faster than superconducting hardware",
            "confidence": 0.85,
            "rationale": "Sources disagree on relative speed.",
        }

    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], chunks, judge=scripted(both_sides))
    assert result["label"] == "uncertain"
    assert result["verdict"] == "conflicting"
    assert result["source_chunk_index"] == 0
    assert result["contradicting_chunk_index"] == 3
    assert result["supporting_chunk"] and result["contradicting_chunk"]


async def test_supported_claim_backed_by_several_sources_is_cross_checked():
    chunks = CHUNKS + [CONFLICTING_SOURCE]
    base = verify_claims([SUPPORTED_CLAIM], chunks)[0]
    assert base["label"] == "supported"
    judge = scripted(supports_slower)
    await verify_claims_with_evidence([SUPPORTED_CLAIM], chunks, judge=judge)
    assert len(judge.calls) == 1


async def test_fabricated_quote_cannot_produce_a_supported_verdict():
    def invented(claim, passages):
        return {
            "supporting": [1],
            "contradicting": [],
            "supporting_quote": "Trapped ion machines are definitely slower than every other platform",
            "confidence": 0.99,
            "rationale": "Obvious.",
        }

    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, judge=scripted(invented))
    assert result["label"] == "uncertain"
    assert result["verdict"] == "insufficient"
    assert "could not be verified" in result["rationale"]


async def test_low_confidence_judgment_does_not_resolve_the_claim():
    def hesitant(claim, passages):
        return {**supports_slower(claim, passages), "confidence": 0.3}

    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, judge=scripted(hesitant))
    assert result["label"] == "uncertain"
    assert result["verdict"] == "insufficient"


async def test_supported_verdict_requires_numbers_in_the_quoted_evidence():
    chunks = ["Error rates on superconducting devices remain low. Measured error rates are around 0.1 percent per gate."]
    claim = "Superconducting devices show error rates around 0.1 percent per gate on every platform."

    def wrong_quote(c, passages):
        return {
            "supporting": [1],
            "contradicting": [],
            "supporting_quote": "Error rates on superconducting devices remain low.",
            "confidence": 0.9,
            "rationale": "Low error rates.",
        }

    [result] = await verify_claims_with_evidence([claim], chunks, judge=scripted(wrong_quote), check_supported=True)
    assert result["label"] != "supported"


async def test_judge_failure_leaves_claims_unresolved_not_true_or_false():
    async def broken(claim, passages):
        raise RuntimeError("model down")

    results = await verify_claims_with_evidence([SUPPORTED_CLAIM, CONTRADICTED_CLAIM], CHUNKS, judge=broken)
    assert [r["label"] for r in results] == ["uncertain", "uncertain"]
    assert all(r["verification_method"] == "lexical_fallback" for r in results)
    assert all(r["verdict"] is None for r in results)


async def test_missing_judge_leaves_uncertain_claims_unresolved():
    results = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS)
    assert results[0]["label"] == "uncertain"
    assert results[0]["verification_method"] == "lexical_fallback"


async def test_slow_judge_hits_the_deadline_and_leaves_claims_unresolved():
    async def slow(claim, passages):
        await asyncio.sleep(5)
        return {}

    results = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, judge=slow, deadline_seconds=0.05)
    assert results[0]["label"] == "uncertain"
    assert results[0]["verification_method"] == "lexical_fallback"


async def test_only_uncertain_claims_are_sent_to_the_judge():
    claims = [
        "Error rates on superconducting devices remain around 0.1 percent per gate.",
        SUPPORTED_CLAIM,
        "Quantum annealers dominate the consumer smartphone market in Scandinavia.",
    ]
    base = verify_claims(claims, CHUNKS)
    assert [r["label"] for r in base] == ["supported", "uncertain", "unsupported"]

    judge = scripted(supports_slower)
    results = await verify_claims_with_evidence(claims, CHUNKS, judge=judge)
    assert [c for c, _ in judge.calls] == [SUPPORTED_CLAIM]
    assert results[0]["verification_method"] == "lexical"
    assert results[2]["label"] == "unsupported"
    assert results[2]["verification_method"] == "lexical"


async def test_claim_limit_leaves_the_rest_unresolved():
    judge = scripted(supports_slower)
    results = await verify_claims_with_evidence(
        [SUPPORTED_CLAIM, CONTRADICTED_CLAIM], CHUNKS, judge=judge, max_llm_claims=1
    )
    assert results[0]["label"] == "supported"
    assert results[1]["label"] == "uncertain"
    assert results[1]["verification_method"] == "lexical_fallback"
    assert len(judge.calls) == 1


async def test_lexically_supported_claim_with_flipped_negation_is_rechecked():
    chunks = ["Photonic quantum computers operate at room temperature and rely on single photon detectors."]
    claim = "Photonic quantum computers cannot operate at room temperature and rely on single photon detectors."
    base = verify_claims([claim], chunks)[0]
    assert base["label"] == "supported"

    def flipped(c, passages):
        return {
            "supporting": [],
            "contradicting": [1],
            "contradicting_quote": "Photonic quantum computers operate at room temperature",
            "confidence": 0.95,
            "rationale": "The passage says they do operate at room temperature.",
        }

    judge = scripted(flipped)
    [result] = await verify_claims_with_evidence([claim], chunks, judge=judge)
    assert len(judge.calls) == 1
    assert result["label"] == "contradicted"


async def test_check_supported_option_rechecks_lexically_supported_claims():
    claim = "Superconducting devices rely on single photon detectors."
    base = verify_claims([claim], CHUNKS)[0]
    assert base["label"] == "supported"

    def wrong_device(c, passages):
        return {"supporting": [], "contradicting": [], "confidence": 0.9, "rationale": "The detectors belong to photonic machines."}

    [result] = await verify_claims_with_evidence([claim], CHUNKS, judge=scripted(wrong_device), check_supported=True)
    assert result["label"] == "uncertain"
    assert result["verdict"] == "insufficient"


async def test_judge_returning_non_dict_is_treated_as_insufficient():
    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, judge=scripted(lambda c, p: "not json"))
    assert result["label"] == "uncertain"
    assert result["verdict"] == "insufficient"


async def test_client_backed_judge_parses_model_json_and_uses_configured_model():
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        message = MagicMock()
        message.content = "```json\n" + json.dumps(supports_slower(SUPPORTED_CLAIM, [CHUNKS[0]])) + "\n```"
        return MagicMock(choices=[MagicMock(message=message)])

    client = MagicMock()
    client.chat.completions.create = create
    [result] = await verify_claims_with_evidence([SUPPORTED_CLAIM], CHUNKS, client=client, model="test-model")
    assert result["label"] == "supported"
    assert captured["model"] == "test-model"
    assert captured["temperature"] == 0
    assert "Passages:" in captured["messages"][1]["content"]


def test_summary_counts_are_consistent_and_contradictions_are_not_grounded():
    results = [
        {"label": "supported", "verdict": "supported"},
        {"label": "contradicted", "verdict": "contradicted"},
        {"label": "uncertain", "verdict": "insufficient"},
        {"label": "uncertain", "verdict": "conflicting"},
        {"label": "uncertain", "verdict": None},
        {"label": "unsupported", "verdict": None},
    ]
    stats = summarize_grounding(results)
    assert stats["total_claims"] == 6
    assert stats["supported_count"] == 1
    assert stats["uncertain_count"] == 3
    assert stats["unsupported_count"] == 2
    assert stats["contradicted_count"] == 1
    assert stats["conflicting_count"] == 1
    assert stats["unverifiable_count"] == 2
    assert stats["supported_count"] + stats["uncertain_count"] + stats["unsupported_count"] == stats["total_claims"]
    assert stats["grounding_score"] == pytest.approx(16.7)


def test_confidence_credit_follows_the_evidence_verdict():
    base = {"claim": "x", "confidence": 50.0, "source_chunk_index": 0}
    chunks = [{"chunk": "x", "source": "d", "score": 0.9, "chunk_index": 0}]
    assert claim_support_strength({**base, "label": "contradicted", "verification_method": "llm"}) == 0.0
    assert claim_support_strength({**base, "label": "supported", "verification_method": "llm"}) == 1.0
    assert claim_support_strength({**base, "label": "uncertain", "verification_method": "llm", "verdict": "insufficient"}) == 0.0
    assert claim_support_strength({**base, "label": "uncertain", "verification_method": "llm", "verdict": "conflicting"}) == 0.0
    assert 0.0 < claim_support_strength({**base, "label": "uncertain", "verification_method": "lexical_fallback"}) <= 0.5
    contradicted = {**base, "label": "contradicted", "verification_method": "llm", "confidence": 95.0}
    verified = {**base, "label": "supported", "verification_method": "llm", "confidence": 95.0}
    assert compute_confidence(chunks, [contradicted]) == 0.0
    assert compute_confidence(chunks, [verified]) == 90.0


def judge_response(payload):
    message = MagicMock()
    message.content = json.dumps(payload)
    return MagicMock(choices=[MagicMock(message=message)])


async def test_verify_endpoint_returns_the_frontend_structure(client, auth_headers, monkeypatch):
    async def create(**kwargs):
        return judge_response(contradicts_cryogenic(CONTRADICTED_CLAIM, [CHUNKS[2]]))

    monkeypatch.setattr(rag.client.chat.completions, "create", create)
    body = {"answer": f"{CONTRADICTED_CLAIM} {SUPPORTED_CLAIM}", "context_chunks": CHUNKS}
    response = await client.post("/api/v1/verify/", headers=auth_headers, json=body)
    assert response.status_code == 200
    data = response.json()

    for key in ("claims", "total_claims", "supported_count", "uncertain_count", "unsupported_count",
                "contradicted_count", "conflicting_count", "unverifiable_count", "grounding_score"):
        assert key in data
    assert data["total_claims"] == data["supported_count"] + data["uncertain_count"] + data["unsupported_count"]

    first = data["claims"][0]
    for key in ("claim", "label", "confidence", "supporting_chunk", "source_chunk_index", "verdict",
                "verification_method", "rationale", "overlap_score", "contradicting_chunk", "contradicting_chunk_index"):
        assert key in first
    assert first["label"] == "contradicted"
    assert first["verdict"] == "contradicted"
    assert first["contradicting_chunk_index"] == 2
    assert data["contradicted_count"] == 1
    assert data["unsupported_count"] >= 1


async def test_verify_endpoint_never_resolves_uncertain_claims_when_the_model_fails(client, auth_headers, monkeypatch):
    async def create(**kwargs):
        raise RuntimeError("groq unavailable")

    monkeypatch.setattr(rag.client.chat.completions, "create", create)
    body = {"answer": UNVERIFIABLE_CLAIM, "context_chunks": CHUNKS}
    response = await client.post("/api/v1/verify/", headers=auth_headers, json=body)
    assert response.status_code == 200
    claim = response.json()["claims"][0]
    assert claim["label"] == "uncertain"
    assert claim["verification_method"] == "lexical_fallback"


async def test_stream_flags_contradicted_claims_as_hallucinations(monkeypatch):
    persisted = {}

    async def fake_search(db, query, session_id, top_k=5):
        return [{"chunk": text, "source": "doc.txt", "score": 0.9, "chunk_index": i} for i, text in enumerate(CHUNKS)]

    async def fake_persist(**kwargs):
        persisted.update(kwargs)
        return "generation-id"

    async def fake_completion(*args, **kwargs):
        if kwargs.get("stream"):
            async def token_stream():
                piece = MagicMock()
                piece.choices = [MagicMock(delta=MagicMock(content=f"{CONTRADICTED_CLAIM} [3]"))]
                yield piece
            return token_stream()
        return judge_response(contradicts_cryogenic(CONTRADICTED_CLAIM, [CHUNKS[2]]))

    monkeypatch.setattr(rag, "hybrid_search", fake_search)
    monkeypatch.setattr(rag, "persist_generation", fake_persist)
    monkeypatch.setattr(rag.client.chat.completions, "create", MagicMock(side_effect=fake_completion))

    events = [event async for event in rag.stream_rag("Do photonic machines need cooling?", "session-1")]
    done = json.loads(next(e for e in events if e.startswith("event: done")).split("data: ", 1)[1])
    assert done["grounding"][0]["label"] == "contradicted"
    assert done["hallucination_flags"] == [done["grounding"][0]["claim"]]
    assert done["confidence_score"] == 0.0
    assert persisted["grounding"][0]["verdict"] == "contradicted"
