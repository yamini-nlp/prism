import asyncio
import json
from types import SimpleNamespace

from core import verifier
from core.verifier import (
    claim_support_weight,
    summarize_grounding,
    verify_claims,
    verify_claims_async,
)

QUBIT_CHUNK = "Qubits can exist in a superposition of both zero and one simultaneously, unlike classical bits."
ROMAN_CHUNK = "The Roman Empire reached its greatest territorial extent under the emperor Trajan, who ruled from 98 to 117 CE."
UNCERTAIN_CLAIM = "The Roman Empire was largest under Trajan after he took power."
UNCERTAIN_QUOTE = "The Roman Empire reached its greatest territorial extent under the emperor Trajan"


class FakeCompletions:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return await self.handler(kwargs)


def make_client(handler):
    completions = FakeCompletions(handler)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def reply(payload):
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def static(payload):
    async def handler(kwargs):
        return reply(payload)

    return handler


async def run_one(handler, claim=UNCERTAIN_CLAIM, chunks=None, **kwargs):
    client, completions = make_client(handler)
    results = await verify_claims_async([claim], chunks or [ROMAN_CHUNK], client=client, **kwargs)
    return results[0], completions


def test_claim_is_in_the_uncertain_band():
    assert verify_claims([UNCERTAIN_CLAIM], [ROMAN_CHUNK])[0]["label"] == "uncertain"


def test_negated_claim_is_not_lexically_supported():
    result = verify_claims(["Qubits cannot exist in superposition, unlike classical bits."], [QUBIT_CHUNK])[0]
    assert result["label"] == "uncertain"
    assert result["verdict"] == "uncertain"


def test_faithful_claim_stays_lexically_supported():
    result = verify_claims(["Qubits can exist in a superposition of zero and one."], [QUBIT_CHUNK])[0]
    assert result["label"] == "supported"
    assert result["verdict"] == "supported"
    assert result["method"] == "lexical"


async def test_supported_verdict_with_real_quote_is_supported():
    result, completions = await run_one(static({"verdict": "supported", "evidence_index": 1, "quote": UNCERTAIN_QUOTE}))
    assert result["label"] == "supported"
    assert result["verdict"] == "supported"
    assert result["method"] == "llm"
    assert result["supporting_chunk"] == UNCERTAIN_QUOTE
    assert result["source_chunk_index"] == 0
    assert len(completions.calls) == 1


async def test_prompt_contains_the_retrieved_evidence_and_the_claim():
    _, completions = await run_one(static({"verdict": "insufficient", "evidence_index": None, "quote": None}))
    user_message = completions.calls[0]["messages"][1]["content"]
    assert ROMAN_CHUNK in user_message
    assert UNCERTAIN_CLAIM in user_message
    assert completions.calls[0]["temperature"] == 0.0


async def test_contradicted_verdict_is_distinguished_from_unverifiable():
    contradicted, _ = await run_one(static({"verdict": "contradicted", "evidence_index": 1, "quote": UNCERTAIN_QUOTE}))
    assert contradicted["label"] == "unsupported"
    assert contradicted["verdict"] == "contradicted"
    assert contradicted["supporting_chunk"] is None
    assert contradicted["contradicting_chunk"] == UNCERTAIN_QUOTE
    assert contradicted["source_chunk_index"] == 0

    unverifiable, _ = await run_one(static({"verdict": "insufficient", "evidence_index": None, "quote": None}))
    assert unverifiable["label"] == "unsupported"
    assert unverifiable["verdict"] == "unverifiable"
    assert unverifiable["supporting_chunk"] is None
    assert unverifiable["contradicting_chunk"] is None
    assert unverifiable["source_chunk_index"] is None


async def test_conflicting_and_ambiguous_stay_uncertain():
    conflicting, _ = await run_one(static({"verdict": "conflicting", "evidence_index": None, "quote": None}))
    assert (conflicting["label"], conflicting["verdict"]) == ("uncertain", "conflicting")
    ambiguous, _ = await run_one(static({"verdict": "ambiguous", "evidence_index": None, "quote": None}))
    assert (ambiguous["label"], ambiguous["verdict"]) == ("uncertain", "ambiguous")


async def test_fabricated_quote_is_not_accepted_as_evidence():
    fabricated = {"verdict": "supported", "evidence_index": 1, "quote": "Trajan personally founded the city of Alexandria in 331 BCE."}
    result, _ = await run_one(static(fabricated))
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_unverified"
    assert result["verdict"] == "uncertain"


async def test_supported_verdict_without_a_quote_is_not_accepted():
    result, _ = await run_one(static({"verdict": "supported", "evidence_index": None, "quote": None}))
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_unverified"


async def test_out_of_range_evidence_index_is_not_accepted():
    result, _ = await run_one(static({"verdict": "contradicted", "evidence_index": 9, "quote": UNCERTAIN_QUOTE}))
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_unverified"


async def test_llm_exception_leaves_claim_uncertain():
    async def boom(kwargs):
        raise RuntimeError("rate limited")

    result, _ = await run_one(boom)
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_failed"
    assert result["note"]


async def test_unparseable_response_leaves_claim_uncertain():
    for bad in ["I think it is supported.", "", "{not json", json.dumps({"verdict": "maybe"}), json.dumps([1, 2])]:
        result, _ = await run_one(static(bad))
        assert result["label"] == "uncertain", bad
        assert result["method"] == "llm_failed", bad


async def test_json_wrapped_in_code_fence_is_parsed():
    fenced = "```json\n" + json.dumps({"verdict": "supported", "evidence_index": "1", "quote": UNCERTAIN_QUOTE}) + "\n```"
    result, _ = await run_one(static(fenced))
    assert result["verdict"] == "supported"


async def test_call_timeout_leaves_claim_uncertain():
    async def slow(kwargs):
        await asyncio.sleep(5)

    result, _ = await run_one(slow, call_timeout=0.05)
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_failed"


async def test_overall_timeout_returns_lexical_results_for_pending_claims():
    async def slow(kwargs):
        await asyncio.sleep(5)

    result, _ = await run_one(slow, overall_timeout=0.05, call_timeout=10)
    assert result["label"] == "uncertain"
    assert result["method"] == "llm_failed"
    assert "timed out" in result["note"]


async def test_lexically_supported_claims_do_not_call_the_model():
    client, completions = make_client(static({"verdict": "supported", "evidence_index": 1, "quote": "x"}))
    results = await verify_claims_async(["Qubits can exist in a superposition of zero and one."], [QUBIT_CHUNK], client=client)
    assert results[0]["label"] == "supported"
    assert completions.calls == []


async def test_claims_with_no_overlap_do_not_call_the_model():
    client, completions = make_client(static({"verdict": "insufficient", "evidence_index": None, "quote": None}))
    results = await verify_claims_async(["Zebras graze on the savanna."], [QUBIT_CHUNK], client=client)
    assert results[0]["label"] == "unsupported"
    assert results[0]["verdict"] == "unverifiable"
    assert completions.calls == []


async def test_empty_context_never_calls_the_model():
    client, completions = make_client(static({"verdict": "supported", "evidence_index": 1, "quote": "x"}))
    results = await verify_claims_async(["Trajan ruled the Roman Empire."], [], client=client)
    assert results[0]["label"] == "unsupported"
    assert completions.calls == []


async def test_without_a_client_results_stay_lexical():
    results = await verify_claims_async([UNCERTAIN_CLAIM], [ROMAN_CHUNK], client=None)
    assert results[0]["label"] == "uncertain"
    assert results[0]["method"] == "lexical"


async def test_wrong_number_claim_is_resolved_as_contradicted():
    claim = "The Roman Empire reached its height under Trajan in 212 CE."
    chunk = "Under the emperor Trajan in 117 CE the Roman Empire reached its height."
    quote = "Under the emperor Trajan in 117 CE the Roman Empire reached its height."
    assert verify_claims([claim], [chunk])[0]["label"] == "unsupported"
    result, completions = await run_one(static({"verdict": "contradicted", "evidence_index": 1, "quote": quote}), claim=claim, chunks=[chunk])
    assert result["verdict"] == "contradicted"
    assert len(completions.calls) == 1


async def test_failed_check_keeps_lexical_unsupported_label():
    claim = "The Roman Empire reached its height under Trajan in 212 CE."
    chunk = "Under the emperor Trajan in 117 CE the Roman Empire reached its height."

    async def boom(kwargs):
        raise RuntimeError("down")

    result, _ = await run_one(boom, claim=claim, chunks=[chunk])
    assert result["label"] == "unsupported"
    assert result["verdict"] == "unverifiable"
    assert result["method"] == "llm_failed"


async def test_one_failure_does_not_affect_other_claims():
    claims = [UNCERTAIN_CLAIM, "Trajan was the Roman emperor who ruled at the empire's greatest extent."]
    state = {"n": 0}

    async def flaky(kwargs):
        state["n"] += 1
        if "after he took power" in kwargs["messages"][1]["content"]:
            raise RuntimeError("boom")
        return reply({"verdict": "insufficient", "evidence_index": None, "quote": None})

    client, _ = make_client(flaky)
    results = await verify_claims_async(claims, [ROMAN_CHUNK], client=client)
    assert results[0]["method"] == "llm_failed"
    assert results[1]["method"] in ("llm", "lexical")


def test_summary_counts_distinguish_verdicts():
    results = [
        {"label": "supported", "verdict": "supported"},
        {"label": "unsupported", "verdict": "contradicted"},
        {"label": "unsupported", "verdict": "unverifiable"},
        {"label": "uncertain", "verdict": "conflicting"},
    ]
    stats = summarize_grounding(results)
    assert stats["total_claims"] == 4
    assert stats["supported_count"] == 1
    assert stats["uncertain_count"] == 1
    assert stats["unsupported_count"] == 2
    assert stats["contradicted_count"] == 1
    assert stats["unverifiable_count"] == 1
    assert stats["grounding_score"] == 25.0


def test_support_weights():
    assert claim_support_weight({"verdict": "supported", "method": "llm", "confidence": 40.0}) == 1.0
    assert claim_support_weight({"verdict": "supported", "method": "lexical", "confidence": 80.0}) == 0.8
    assert claim_support_weight({"verdict": "contradicted", "method": "llm", "confidence": 90.0}) == -1.0
    assert claim_support_weight({"verdict": "uncertain", "method": "llm_failed", "confidence": 50.0}) == 0.5
    assert claim_support_weight({"verdict": "unverifiable", "method": "llm", "confidence": 50.0}) == 0.0
    assert claim_support_weight({"verdict": "conflicting", "method": "llm", "confidence": 50.0}) == 0.0
    assert claim_support_weight({"verdict": "ambiguous", "method": "llm", "confidence": 50.0}) == 0.0


def test_quote_matching_ignores_case_and_punctuation_but_not_content():
    assert verifier._quote_in_passage("the roman empire reached its greatest extent", "The Roman Empire reached its greatest extent, under Trajan.")
    assert not verifier._quote_in_passage("empire", "The Roman Empire reached its greatest extent.")
    assert not verifier._quote_in_passage("The Roman Empire collapsed in 117 CE", ROMAN_CHUNK)
