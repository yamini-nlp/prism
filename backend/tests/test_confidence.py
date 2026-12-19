import json
from types import SimpleNamespace

import pytest

from core import rag
from core.rag import assess_confidence, compute_confidence, compute_retrieval_relevance

CHUNKS = [
    {"chunk": "Qubits can exist in a superposition of both zero and one simultaneously, unlike classical bits.", "source": "qubits.txt", "score": 0.91, "chunk_index": 0},
    {"chunk": "Quantum computers use qubits to perform certain calculations much faster than classical machines.", "source": "qc.txt", "score": 0.40, "chunk_index": 2},
]


def llm_supported(index):
    return {"label": "supported", "verdict": "supported", "method": "llm", "confidence": 50.0, "source_chunk_index": index}


def lexical_supported(index, overlap):
    return {"label": "supported", "verdict": "supported", "method": "lexical", "confidence": overlap, "source_chunk_index": index}


def unsupported(verdict="unverifiable"):
    return {"label": "unsupported", "verdict": verdict, "method": "lexical", "confidence": 10.0, "source_chunk_index": None}


def test_retrieval_only_confidence_uses_best_score_on_a_zero_to_hundred_scale():
    assert compute_confidence(CHUNKS) == 91.0
    assert compute_confidence([]) == 0.0
    assert compute_retrieval_relevance([{"score": 1.7}]) == 1.0
    assert compute_retrieval_relevance([{"score": -0.3}]) == 0.0


def test_relevant_but_unsupported_documents_do_not_produce_high_confidence():
    grounding = [unsupported(), unsupported(), unsupported("contradicted")]
    details = assess_confidence(CHUNKS, grounding)
    assert details["retrieval_relevance"] == 91.0
    assert details["score"] == 0.0


def test_fully_verified_answer_scores_the_relevance_of_its_evidence():
    details = assess_confidence(CHUNKS, [llm_supported(0), llm_supported(0)])
    assert details["claim_support"] == 100.0
    assert details["evidence_relevance"] == 91.0
    assert details["score"] == 91.0


def test_weakly_relevant_evidence_lowers_confidence():
    strong = assess_confidence(CHUNKS, [llm_supported(0)])["score"]
    weak = assess_confidence(CHUNKS, [llm_supported(1)])["score"]
    assert weak == 40.0
    assert weak < strong


def test_unverified_lexical_support_is_worth_less_than_verified_support():
    lexical = assess_confidence(CHUNKS, [lexical_supported(0, 65.0)])["score"]
    verified = assess_confidence(CHUNKS, [llm_supported(0)])["score"]
    assert lexical < verified


def test_unsupported_claims_reduce_confidence_proportionally():
    all_supported = assess_confidence(CHUNKS, [llm_supported(0), llm_supported(0)])["score"]
    half = assess_confidence(CHUNKS, [llm_supported(0), unsupported()])["score"]
    assert half == pytest.approx(all_supported / 2, abs=0.1)


def test_a_contradicted_claim_cancels_one_supported_claim():
    grounding = [llm_supported(0), llm_supported(0), unsupported("contradicted")]
    details = assess_confidence(CHUNKS, grounding)
    assert details["claim_support"] == pytest.approx(33.3, abs=0.1)
    assert details["claims_contradicted"] == 1
    clean = assess_confidence(CHUNKS, [llm_supported(0), llm_supported(0)])["score"]
    assert details["score"] < clean / 2


def test_contradictions_can_never_push_confidence_below_zero():
    grounding = [unsupported("contradicted"), unsupported("contradicted"), llm_supported(0)]
    assert assess_confidence(CHUNKS, grounding)["score"] == 0.0


def test_unresolved_claims_count_only_by_measured_overlap():
    unresolved = {"label": "uncertain", "verdict": "uncertain", "method": "llm_failed", "confidence": 50.0, "source_chunk_index": 0}
    details = assess_confidence(CHUNKS, [unresolved])
    assert details["score"] == pytest.approx(0.5 * 0.91 * 100, abs=0.1)
    assert details["claims_unresolved"] == 1
    conflicting = {"label": "uncertain", "verdict": "conflicting", "method": "llm", "confidence": 50.0, "source_chunk_index": 0}
    assert assess_confidence(CHUNKS, [conflicting])["score"] == 0.0


def test_missing_verification_is_reported_as_unverified_not_high_confidence():
    details = assess_confidence(CHUNKS, [])
    assert details["score"] == 0.0
    assert details["basis"] == "unverified"
    assert details["retrieval_relevance"] == 91.0


def test_score_is_always_on_the_same_bounded_scale():
    for grounding in (
        [llm_supported(0)],
        [llm_supported(0), unsupported("contradicted")],
        [lexical_supported(0, 100.0)],
        [unsupported()],
    ):
        score = assess_confidence([{"chunk": "x", "source": "s", "score": 5.0, "chunk_index": 0}], grounding)["score"]
        assert 0.0 <= score <= 100.0


def chat_client(answer, judge_payload=None, judge_error=None):
    calls = {"generation": [], "judge": []}

    async def create(*args, **kwargs):
        if kwargs.get("stream"):
            calls["generation"].append(kwargs)

            async def tokens():
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=answer))])

            return tokens()
        calls["judge"].append(kwargs)
        if judge_error is not None:
            raise judge_error
        content = json.dumps(judge_payload) if judge_payload is not None else "{}"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return create, calls


@pytest.fixture
def fake_retrieval(monkeypatch):
    seen = {}

    async def fake_hybrid_search(db, query, session_id, top_k=5):
        seen["top_k"] = top_k
        return [dict(c) for c in CHUNKS]

    monkeypatch.setattr("core.rag.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("core.rag.persist_generation", _no_persist)
    return seen


async def _no_persist(**kwargs):
    return None


async def collect(**kwargs):
    events = {}
    async for raw in rag.stream_rag(**kwargs):
        name = raw.split("\n")[0][len("event: "):]
        data = json.loads(raw.split("\n")[1][len("data: "):])
        events.setdefault(name, []).append(data)
    return events


async def test_end_to_end_relevant_but_unsupported_answer_has_low_confidence(fake_retrieval, monkeypatch):
    create, _ = chat_client("Photosynthesis converts sunlight into chemical energy inside chloroplasts.")
    monkeypatch.setattr("core.rag.client.chat.completions.create", create)
    events = await collect(query="q", session_id="s1", top_k=5)
    assert events["retrieval"][0]["confidence_score"] == 91.0
    assert events["retrieval"][0]["confidence_basis"] == "retrieval"
    done = events["done"][0]
    assert done["confidence_score"] == 0.0
    assert done["hallucination_flags"]
    assert done["confidence_details"]["retrieval_relevance"] == 91.0


async def test_end_to_end_supported_answer_scores_evidence_relevance(fake_retrieval, monkeypatch):
    create, calls = chat_client("Qubits can exist in a superposition of both zero and one simultaneously.")
    monkeypatch.setattr("core.rag.client.chat.completions.create", create)
    events = await collect(query="q", session_id="s1", top_k=5)
    done = events["done"][0]
    assert done["grounding"][0]["label"] == "supported"
    assert 60.0 <= done["confidence_score"] <= 91.0
    assert calls["judge"] == []


async def test_end_to_end_uncertain_claim_is_checked_against_evidence(fake_retrieval, monkeypatch):
    answer = "Qubits cannot exist in a superposition of zero and one, unlike classical bits."
    quote = "Qubits can exist in a superposition of both zero and one simultaneously, unlike classical bits."
    create, calls = chat_client(answer, {"verdict": "contradicted", "evidence_index": 1, "quote": quote})
    monkeypatch.setattr("core.rag.client.chat.completions.create", create)
    events = await collect(query="q", session_id="s1", top_k=5)
    done = events["done"][0]
    assert len(calls["judge"]) == 1
    assert done["grounding"][0]["verdict"] == "contradicted"
    assert done["hallucination_flags"] == [done["grounding"][0]["claim"]]
    assert done["confidence_score"] == 0.0


async def test_end_to_end_judge_failure_is_handled_safely(fake_retrieval, monkeypatch):
    answer = "Qubits cannot exist in a superposition of zero and one, unlike classical bits."
    create, _ = chat_client(answer, judge_error=RuntimeError("groq down"))
    monkeypatch.setattr("core.rag.client.chat.completions.create", create)
    events = await collect(query="q", session_id="s1", top_k=5)
    done = events["done"][0]
    assert "error" not in done
    assert done["grounding"][0]["label"] == "uncertain"
    assert done["grounding"][0]["method"] == "llm_failed"
    assert done["hallucination_flags"] == []
    assert done["confidence_score"] < 91.0


async def test_selected_model_and_top_k_reach_retrieval_and_generation(fake_retrieval, monkeypatch):
    create, calls = chat_client("Qubits can exist in a superposition of both zero and one simultaneously.")
    monkeypatch.setattr("core.rag.client.chat.completions.create", create)
    await collect(query="q", session_id="s1", top_k=7, model="openai/gpt-oss-20b")
    assert fake_retrieval["top_k"] == 7
    assert calls["generation"][0]["model"] == "openai/gpt-oss-20b"
