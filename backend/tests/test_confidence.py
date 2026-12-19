import json
from unittest.mock import MagicMock

import pytest

from core import rag
from core.rag import claim_support_strength, compute_confidence, retrieval_relevance
from core.verifier import (
    SUPPORTED_THRESHOLD,
    UNCERTAIN_THRESHOLD,
    split_into_claims,
    verify_claims,
)


def chunk(score, text="Placeholder chunk text.", index=0):
    return {"chunk": text, "source": "doc.txt", "score": score, "chunk_index": index}


def claim(label, overlap_pct, source_chunk_index=0):
    return {
        "claim": "A claim.",
        "label": label,
        "confidence": overlap_pct,
        "supporting_chunk": None if label == "unsupported" else "evidence",
        "source_chunk_index": None if label == "unsupported" else source_chunk_index,
    }


SUPPORTED = claim("supported", 100.0)
UNSUPPORTED = claim("unsupported", 12.0)


# --- retrieval-only (no answer yet) -------------------------------------------------


def test_no_chunks_gives_zero_confidence():
    assert compute_confidence([]) == 0.0
    assert compute_confidence([], [SUPPORTED]) == 0.0


def test_retrieval_only_confidence_is_best_score_on_percent_scale():
    assert compute_confidence([chunk(0.42), chunk(0.91), chunk(0.30)]) == 91.0


def test_retrieval_relevance_is_clamped_to_unit_interval():
    assert retrieval_relevance([chunk(-0.4)]) == 0.0
    assert retrieval_relevance([chunk(1.7)]) == 1.0
    assert retrieval_relevance([chunk(float("nan"))]) == 0.0
    assert retrieval_relevance([chunk(None)]) == 0.0
    assert retrieval_relevance([]) == 0.0


# --- claim support combined with retrieval ------------------------------------------


def test_relevant_and_fully_supported_keeps_the_retrieval_confidence():
    assert compute_confidence([chunk(0.95)], [SUPPORTED, SUPPORTED]) == 95.0


def test_relevant_but_completely_unsupported_scores_zero():
    chunks = [chunk(0.97)]
    assert compute_confidence(chunks) == 97.0
    assert compute_confidence(chunks, [UNSUPPORTED, UNSUPPORTED]) == 0.0


def test_partially_supported_answer_sits_between_the_extremes():
    chunks = [chunk(0.9)]
    full = compute_confidence(chunks, [SUPPORTED, SUPPORTED])
    half = compute_confidence(chunks, [SUPPORTED, UNSUPPORTED])
    none = compute_confidence(chunks, [UNSUPPORTED, UNSUPPORTED])
    assert none < half < full
    assert half == pytest.approx(full / 2, abs=0.1)


def test_supported_but_irrelevant_retrieval_stays_low():
    assert compute_confidence([chunk(0.08)], [SUPPORTED, SUPPORTED]) == 8.0


def test_confidence_rises_monotonically_with_relevance():
    scores = [0.1, 0.3, 0.5, 0.7, 0.9]
    values = [compute_confidence([chunk(s)], [SUPPORTED]) for s in scores]
    assert values == sorted(values)
    assert len(set(values)) == len(values)


def test_confidence_rises_monotonically_with_claim_support():
    chunks = [chunk(0.9)]
    overlaps = [UNCERTAIN_THRESHOLD, 0.42, 0.5, 0.58, SUPPORTED_THRESHOLD]
    values = [compute_confidence(chunks, [claim("uncertain", o * 100)]) for o in overlaps]
    assert values == sorted(values)
    assert values[0] == 0.0
    assert values[-1] == 90.0


def test_uncertain_claim_earns_partial_credit_between_unsupported_and_supported():
    chunks = [chunk(0.9)]
    midpoint = (UNCERTAIN_THRESHOLD + SUPPORTED_THRESHOLD) / 2 * 100
    uncertain = compute_confidence(chunks, [claim("uncertain", midpoint)])
    assert compute_confidence(chunks, [UNSUPPORTED]) < uncertain < compute_confidence(chunks, [SUPPORTED])


def test_claim_is_weighted_by_the_chunk_that_actually_supports_it():
    chunks = [chunk(0.95, index=0), chunk(0.40, index=1)]
    backed_by_best = compute_confidence(chunks, [claim("supported", 100.0, source_chunk_index=0)])
    backed_by_weak = compute_confidence(chunks, [claim("supported", 100.0, source_chunk_index=1)])
    assert backed_by_best == 95.0
    assert backed_by_weak == 40.0


def test_each_claim_counts_equally_regardless_of_order():
    chunks = [chunk(0.8)]
    assert compute_confidence(chunks, [SUPPORTED, UNSUPPORTED]) == compute_confidence(chunks, [UNSUPPORTED, SUPPORTED])


def test_verified_answer_with_no_checkable_claims_has_no_evidence():
    assert compute_confidence([chunk(0.95)], []) == 0.0


def test_claim_pointing_at_a_missing_chunk_contributes_nothing():
    chunks = [chunk(0.9)]
    assert compute_confidence(chunks, [claim("supported", 100.0, source_chunk_index=7)]) == 0.0
    assert compute_confidence(chunks, [claim("supported", 100.0, source_chunk_index=None)]) == 0.0
    assert compute_confidence(chunks, [claim("supported", 100.0, source_chunk_index=-1)]) == 0.0


def test_malformed_claim_confidence_is_treated_as_no_support():
    chunks = [chunk(0.9)]
    broken = {"claim": "x", "label": "supported", "confidence": None, "source_chunk_index": 0}
    assert compute_confidence(chunks, [broken]) == 0.0


def test_claim_support_strength_follows_the_verifier_thresholds():
    assert claim_support_strength(claim("unsupported", 99.0)) == 0.0
    assert claim_support_strength(claim("uncertain", UNCERTAIN_THRESHOLD * 100)) == 0.0
    assert claim_support_strength(claim("supported", SUPPORTED_THRESHOLD * 100)) == 1.0
    assert claim_support_strength(claim("supported", 100.0)) == 1.0
    assert 0.0 < claim_support_strength(claim("uncertain", 47.5)) < 1.0


@pytest.mark.parametrize("score", [-3.0, -0.2, 0.0, 0.5, 1.0, 4.2])
@pytest.mark.parametrize("grounding", [None, [], [SUPPORTED], [UNSUPPORTED], [SUPPORTED, claim("uncertain", 45.0)]])
def test_confidence_always_stays_on_the_zero_to_one_hundred_scale(score, grounding):
    value = compute_confidence([chunk(score)], grounding)
    assert 0.0 <= value <= 100.0
    assert value == round(value, 1)


# --- against the real verifier ------------------------------------------------------

QUBIT_TEXT = (
    "Qubits can exist in a superposition of both zero and one simultaneously, unlike classical bits. "
    "Quantum computers use interference to amplify correct answers and cancel wrong ones."
)


def confidence_for_answer(answer, score=0.95):
    chunks = [chunk(score, QUBIT_TEXT)]
    grounding = verify_claims(split_into_claims(answer), [c["chunk"] for c in chunks])
    return compute_confidence(chunks, grounding), grounding


def test_grounded_answer_keeps_high_confidence():
    value, grounding = confidence_for_answer(
        "Qubits can exist in a superposition of both zero and one simultaneously [1]. "
        "Quantum computers use interference to amplify correct answers [1]."
    )
    assert all(g["label"] == "supported" for g in grounding)
    assert value == 95.0


def test_paraphrased_but_supported_answer_is_not_penalised():
    value, grounding = confidence_for_answer("A qubit can be zero and one at once, which classical bits cannot do [1].")
    assert grounding[0]["label"] == "supported"
    assert value == 95.0


def test_invented_answer_from_a_highly_relevant_chunk_gets_no_confidence():
    value, grounding = confidence_for_answer(
        "Qubits are manufactured from gallium arsenide wafers cooled with liquid helium [1]. "
        "Commercial machines ship with 4096 logical qubits [1]."
    )
    assert all(g["label"] == "unsupported" for g in grounding)
    assert value == 0.0


def test_mixed_answer_scores_below_grounded_and_above_invented():
    grounded, _ = confidence_for_answer("Qubits can exist in a superposition of both zero and one simultaneously [1].")
    mixed, _ = confidence_for_answer(
        "Qubits can exist in a superposition of both zero and one simultaneously [1]. "
        "Commercial machines ship with 4096 logical qubits [1]."
    )
    invented, _ = confidence_for_answer("Commercial machines ship with 4096 logical qubits [1].")
    assert invented < mixed < grounded


def test_supported_answer_from_weakly_retrieved_chunk_is_capped_by_relevance():
    value, _ = confidence_for_answer("Qubits can exist in a superposition of both zero and one simultaneously [1].", score=0.30)
    assert value == 30.0


# --- end to end through stream_rag --------------------------------------------------


def parse_sse(raw_events):
    parsed = []
    for raw in raw_events:
        event = raw.split("event: ", 1)[1].split("\n", 1)[0]
        data = json.loads(raw.split("data: ", 1)[1].strip())
        parsed.append((event, data))
    return parsed


@pytest.fixture
def pipeline(monkeypatch):
    state = {"answer": "", "chunks": [], "persisted": None}

    async def fake_search(db, query, session_id, top_k=5):
        return [dict(c) for c in state["chunks"]]

    async def fake_persist(**kwargs):
        state["persisted"] = kwargs
        return "generation-id"

    async def fake_completion(*args, **kwargs):
        async def token_stream():
            piece = MagicMock()
            piece.choices = [MagicMock(delta=MagicMock(content=state["answer"]))]
            yield piece
        return token_stream()

    monkeypatch.setattr(rag, "hybrid_search", fake_search)
    monkeypatch.setattr(rag, "persist_generation", fake_persist)
    monkeypatch.setattr(rag.client.chat.completions, "create", MagicMock(side_effect=fake_completion))
    return state


async def run_pipeline(state, answer, chunks=None):
    state["answer"] = answer
    state["chunks"] = chunks if chunks is not None else [chunk(0.95, QUBIT_TEXT)]
    events = [event async for event in rag.stream_rag("What is a qubit?", "session-1")]
    by_name = dict(parse_sse(events))
    return by_name["retrieval"], by_name["done"]


async def test_stream_grounded_answer_keeps_retrieval_level_confidence(pipeline):
    retrieval, done = await run_pipeline(
        pipeline, "Qubits can exist in a superposition of both zero and one simultaneously [1]."
    )
    assert retrieval["confidence_score"] == 95.0
    assert done["confidence_score"] == 95.0
    assert done["hallucination_flags"] == []
    assert pipeline["persisted"]["confidence"] == 95.0


async def test_stream_unsupported_answer_does_not_inherit_retrieval_confidence(pipeline):
    retrieval, done = await run_pipeline(
        pipeline, "Commercial machines ship with 4096 logical qubits made of gallium arsenide wafers [1]."
    )
    assert retrieval["confidence_score"] == 95.0
    assert done["confidence_score"] == 0.0
    assert len(done["hallucination_flags"]) == 1
    assert pipeline["persisted"]["confidence"] == 0.0


async def test_stream_partially_supported_answer_lands_between(pipeline):
    _, done = await run_pipeline(
        pipeline,
        "Qubits can exist in a superposition of both zero and one simultaneously [1]. "
        "Commercial machines ship with 4096 logical qubits [1].",
    )
    assert 0.0 < done["confidence_score"] < 95.0


async def test_stream_abstention_still_reports_zero_confidence(pipeline):
    _, done = await run_pipeline(pipeline, "The context does not contain enough information to answer this question.")
    assert done["abstained"] is True
    assert done["confidence_score"] == 0.0


async def test_stream_falls_back_to_retrieval_confidence_when_verification_fails(pipeline, monkeypatch):
    async def broken_verifier(claims, chunk_texts, **kwargs):
        raise RuntimeError("verifier unavailable")

    monkeypatch.setattr(rag, "verify_claims_with_evidence", broken_verifier)
    _, done = await run_pipeline(
        pipeline, "Qubits can exist in a superposition of both zero and one simultaneously [1]."
    )
    assert done["grounding"] == []
    assert done["confidence_score"] == 95.0


async def test_stream_claim_support_uses_the_deduplicated_chunk_order(pipeline):
    duplicate = chunk(0.50, QUBIT_TEXT, index=3)
    other = chunk(0.90, "Superconducting circuits are cooled close to absolute zero in dilution refrigerators.", index=1)
    _, done = await run_pipeline(
        pipeline,
        "Qubits can exist in a superposition of both zero and one simultaneously [1].",
        chunks=[chunk(0.95, QUBIT_TEXT), other, duplicate],
    )
    assert done["confidence_score"] == 95.0
