import asyncio
import json
import logging
import re
from typing import Any

from core.llm_config import VERIFIER_MODEL

logger = logging.getLogger("prism")

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_LIST_MARKER_RE = re.compile(r"(?m)^[ \t]*(?:\d{1,3}[.)]|[-*•])[ \t]+")
_HAS_CONTENT_RE = re.compile(r"[A-Za-z]{2,}|\d{2,}")
_CITATION_RE = re.compile(r"\s*\[\s*\d+(?:\s*,\s*\d+)*\s*\]")
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_ABSTENTION_RE = re.compile(
    r"(?:\b(?:context|documents?|sources?|passages?|excerpts?|chunks?|provided (?:text|information|material))\b[^.!?]{0,60}?"
    r"\b(?:does not|do not|doesn't|don't|did not|cannot|can't)\b[^.!?]{0,20}?"
    r"\b(?:contain|provide|mention|include|specify|state|say|discuss|address|describe|indicate|give|offer)\w*)"
    r"|(?:\b(?:not|no) (?:enough|sufficient) information\b)"
    r"|(?:\bno (?:information|mention|data|details?)\b[^.!?]{0,60}?\b(?:context|documents?|sources?|provided)\b)"
    r"|(?:\b(?:cannot|can't|unable to) (?:be )?(?:determined?|answer(?:ed)?)\b)"
    r"|(?:\bnot (?:mentioned|specified|stated|provided|discussed|included|given|available) in (?:the )?(?:provided )?"
    r"(?:context|documents?|sources?|text|passages?)\b)"
    r"|(?:\bno relevant documents found\b)",
    re.IGNORECASE,
)
_CONTRAST_RE = re.compile(r"\b(?:but|however|although|though|whereas)\b", re.IGNORECASE)

_STOPWORDS = frozenset(
    "a an and are as at be been being but by can could did do does for from had has have he her his how i if in "
    "into is it its may might more most no not of on or our she should so some such than that the their them "
    "then there these they this those through to was we were what when where which while who whom why will with "
    "within would you your also about after all any because before between both each few other over same only "
    "very based according context source document".split()
)

SUPPORTED_THRESHOLD = 0.6
UNCERTAIN_THRESHOLD = 0.35

JUDGE_MAX_PASSAGES = 3
JUDGE_PASSAGE_CHARS = 3500
JUDGE_CALL_TIMEOUT_SECONDS = 12.0
JUDGE_OVERALL_TIMEOUT_SECONDS = 20.0
JUDGE_CONCURRENCY = 3
JUDGE_MAX_CLAIMS = 8
JUDGE_MAX_TOKENS = 1024
MIN_QUOTE_TOKENS = 3
EVIDENCE_SPAN_CHARS = 240

_JUDGE_VERDICTS = frozenset({"supported", "contradicted", "insufficient", "conflicting", "ambiguous"})
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_QUOTE_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|none|nothing|neither|nor|cannot|without|unable to|fails? to|lack(?:s|ed|ing)?)\b|n['\u2019]t\b",
    re.IGNORECASE,
)

_VERDICT_BY_LABEL = {"supported": "supported", "uncertain": "uncertain", "unsupported": "unverifiable"}

_JUDGE_SYSTEM_PROMPT = """You are a strict verification judge for a retrieval-augmented system. You receive one CLAIM and numbered EVIDENCE passages retrieved from the user's own documents. Decide using only the evidence. Never use outside knowledge.

Verdicts:
- supported: a passage states or directly entails every part of the claim, including all numbers, names, dates and qualifiers.
- contradicted: a passage states something that directly conflicts with the claim.
- insufficient: the passages are on topic but do not establish or refute the claim.
- conflicting: one passage supports the claim and another passage contradicts it.
- ambiguous: the claim is too vague or underspecified to be checked against the passages.

Respond with one JSON object and nothing else, using exactly these keys:
{"verdict": "supported" | "contradicted" | "insufficient" | "conflicting" | "ambiguous", "evidence_index": <integer passage number or null>, "quote": "<one sentence copied word for word from that passage, or null>"}

For supported and contradicted, evidence_index and quote are required, and the quote must be copied word for word from the numbered passage. For every other verdict use null for both."""


def strip_citations(text: str) -> str:
    return _CITATION_RE.sub("", text or "")


def _is_abstention_sentence(sentence: str) -> bool:
    return bool(_ABSTENTION_RE.search(sentence)) and not _CONTRAST_RE.search(sentence)


def _split_sentences(text: str) -> list[str]:
    raw = _SENTENCE_SPLIT_RE.split((text or "").strip())
    return [s.strip() for s in raw if s.strip()]


def _content_sentences(answer: str) -> list[str]:
    text = _LIST_MARKER_RE.sub("", strip_citations(answer).strip())
    sentences: list[str] = []
    for line in text.split("\n"):
        sentences.extend(s for s in _split_sentences(line) if _HAS_CONTENT_RE.search(s))
    return sentences


def is_abstention(answer: str) -> bool:
    sentences = _content_sentences(answer)
    return bool(sentences) and _is_abstention_sentence(sentences[0]) and all(
        _is_abstention_sentence(s) for s in sentences[:2]
    )


def split_into_claims(answer: str) -> list[str]:
    return [s for s in _content_sentences(answer) if not _is_abstention_sentence(s)]


def _stem(token: str) -> str:
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _tokenize(text: str) -> set[str]:
    normalized = _THOUSANDS_RE.sub("", (text or "").lower())
    return {_stem(w) for w in _WORD_RE.findall(normalized) if w not in _STOPWORDS}


def _numbers(tokens: set[str]) -> set[str]:
    return {t for t in tokens if t.isdigit()}


def _score(claim_tokens: set[str], chunk_tokens: set[str]) -> float:
    if not claim_tokens:
        return 0.0
    ratio = len(claim_tokens & chunk_tokens) / len(claim_tokens)
    if _numbers(claim_tokens) - chunk_tokens:
        ratio = min(ratio, UNCERTAIN_THRESHOLD - 0.01)
    return ratio


def _best_match(claim_tokens: set[str], context_chunks: list[str]) -> tuple[int, float]:
    best_index = -1
    best_ratio = 0.0
    for i, chunk in enumerate(context_chunks):
        ratio = _score(claim_tokens, _tokenize(chunk))
        if ratio > best_ratio:
            best_ratio = ratio
            best_index = i
    return best_index, best_ratio


def _trim_span(text: str) -> str:
    if len(text) > EVIDENCE_SPAN_CHARS:
        return text[:EVIDENCE_SPAN_CHARS].strip() + "..."
    return text


def _has_negation(text: str) -> bool:
    return bool(_NEGATION_RE.search(text or ""))


def _best_sentence(claim_tokens: set[str], chunk_text: str) -> str | None:
    sentences = _split_sentences(chunk_text)
    if not sentences:
        return None
    return max(sentences, key=lambda s: len(claim_tokens & _tokenize(s)))


def _extract_evidence_span(claim_tokens: set[str], chunk_text: str) -> str | None:
    sentence = _best_sentence(claim_tokens, chunk_text)
    return _trim_span(sentence) if sentence else None


def verify_claims(claims: list[str], context_chunks: list[str]) -> list[dict]:
    results = []
    for claim in claims:
        claim_tokens = _tokenize(strip_citations(claim))
        best_index, ratio = _best_match(claim_tokens, context_chunks)

        if ratio >= SUPPORTED_THRESHOLD:
            label = "supported"
        elif ratio >= UNCERTAIN_THRESHOLD:
            label = "uncertain"
        else:
            label = "unsupported"

        evidence = None
        note = None
        if best_index >= 0 and label != "unsupported":
            best_sentence = _best_sentence(claim_tokens, context_chunks[best_index])
            evidence = _trim_span(best_sentence) if best_sentence else None
            if (
                label == "supported"
                and best_sentence is not None
                and _has_negation(strip_citations(claim)) != _has_negation(best_sentence)
            ):
                label = "uncertain"
                note = "The claim and the closest source sentence differ in polarity, so the match needs an evidence check."

        results.append({
            "claim": claim,
            "label": label,
            "verdict": _VERDICT_BY_LABEL[label],
            "method": "lexical",
            "confidence": round(min(ratio, 1.0) * 100, 1),
            "supporting_chunk": evidence,
            "contradicting_chunk": None,
            "source_chunk_index": best_index if best_index >= 0 and label != "unsupported" else None,
            "note": note,
        })
    return results


def _rank_passages(claim_tokens: set[str], context_chunks: list[str]) -> list[int]:
    if not claim_tokens:
        return []
    scored = []
    for index, chunk in enumerate(context_chunks):
        overlap = len(claim_tokens & _tokenize(chunk)) / len(claim_tokens)
        if overlap > 0:
            scored.append((overlap, index))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [index for _, index in scored[:JUDGE_MAX_PASSAGES]]


def _build_judge_messages(claim: str, passages: list[str]) -> list[dict]:
    evidence = "\n\n".join(f"[{position}] {passage}" for position, passage in enumerate(passages, start=1))
    return [
        {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": f"CLAIM:\n{claim}\n\nEVIDENCE:\n{evidence}"},
    ]


def _parse_judgement(raw: Any) -> dict | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = _CODE_FENCE_RE.sub("", raw.strip()).strip()
    match = _JSON_OBJECT_RE.search(text)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    verdict = data.get("verdict")
    if not isinstance(verdict, str):
        return None
    verdict = verdict.strip().lower()
    if verdict not in _JUDGE_VERDICTS:
        return None
    index = data.get("evidence_index")
    if isinstance(index, bool):
        index = None
    elif isinstance(index, str) and index.strip().isdigit():
        index = int(index.strip())
    elif isinstance(index, float) and index.is_integer():
        index = int(index)
    elif not isinstance(index, int):
        index = None
    quote = data.get("quote")
    quote = quote.strip() if isinstance(quote, str) and quote.strip() else None
    return {"verdict": verdict, "evidence_index": index, "quote": quote}


def _normalize_for_quote(text: str) -> str:
    return " " + _QUOTE_NORMALIZE_RE.sub(" ", (text or "").lower()).strip() + " "


def _quote_in_passage(quote: str, passage: str) -> bool:
    normalized_quote = _normalize_for_quote(quote)
    if len(normalized_quote.split()) < MIN_QUOTE_TOKENS:
        return False
    return normalized_quote in _normalize_for_quote(passage)


def _keep_lexical_result(result: dict, method: str, note: str) -> dict:
    updated = dict(result)
    updated.update({"method": method, "note": note})
    return updated


def _apply_judgement(result: dict, judgement: dict, context_chunks: list[str], passage_indices: list[int]) -> dict:
    verdict = judgement["verdict"]
    updated = dict(result)
    updated["method"] = "llm"
    updated["note"] = None

    if verdict in ("supported", "contradicted"):
        position = judgement["evidence_index"]
        quote = judgement["quote"]
        valid_position = position is not None and 1 <= position <= len(passage_indices)
        if not valid_position or quote is None:
            return _keep_lexical_result(
                result,
                "llm_unverified",
                "The verification model did not cite a source passage, so its verdict was not used.",
            )
        chunk_index = passage_indices[position - 1]
        if not _quote_in_passage(quote, context_chunks[chunk_index]):
            return _keep_lexical_result(
                result,
                "llm_unverified",
                "The verification model's quote was not found in the retrieved source, so its verdict was not used.",
            )
        span = _trim_span(quote)
        if verdict == "supported":
            updated.update({
                "label": "supported",
                "verdict": "supported",
                "supporting_chunk": span,
                "contradicting_chunk": None,
                "source_chunk_index": chunk_index,
            })
        else:
            updated.update({
                "label": "unsupported",
                "verdict": "contradicted",
                "supporting_chunk": None,
                "contradicting_chunk": span,
                "source_chunk_index": chunk_index,
                "note": "A retrieved source states something that conflicts with this claim.",
            })
        return updated

    if verdict == "insufficient":
        updated.update({
            "label": "unsupported",
            "verdict": "unverifiable",
            "supporting_chunk": None,
            "contradicting_chunk": None,
            "source_chunk_index": None,
            "note": "The retrieved sources are on topic but do not establish or refute this claim.",
        })
        return updated

    if verdict == "conflicting":
        updated.update({
            "label": "uncertain",
            "verdict": "conflicting",
            "note": "The retrieved sources disagree about this claim.",
        })
        return updated

    updated.update({
        "label": "uncertain",
        "verdict": "ambiguous",
        "note": "The claim is too vague to be checked against the retrieved sources.",
    })
    return updated


async def _call_judge(client: Any, model: str, claim: str, passages: list[str], timeout: float) -> dict | None:
    response = await asyncio.wait_for(
        client.chat.completions.create(
            model=model,
            messages=_build_judge_messages(claim, passages),
            temperature=0.0,
            max_tokens=JUDGE_MAX_TOKENS,
            extra_body={"reasoning_effort": "low"},
        ),
        timeout=timeout,
    )
    choices = getattr(response, "choices", None)
    if not choices:
        return None
    message = getattr(choices[0], "message", None)
    return _parse_judgement(getattr(message, "content", None))


async def _resolve_claim(client: Any, model: str, result: dict, context_chunks: list[str], call_timeout: float) -> dict:
    claim = result["claim"]
    claim_tokens = _tokenize(strip_citations(claim))
    passage_indices = _rank_passages(claim_tokens, context_chunks)
    if not passage_indices:
        return result
    passages = [context_chunks[i][:JUDGE_PASSAGE_CHARS] for i in passage_indices]
    try:
        judgement = await _call_judge(client, model, strip_citations(claim), passages, call_timeout)
    except Exception as exc:
        logger.warning("claim verification judge call failed", extra={"error_type": exc.__class__.__name__})
        return _keep_lexical_result(
            result,
            "llm_failed",
            "The verification model was unavailable, so the lexical result was kept.",
        )
    if judgement is None:
        return _keep_lexical_result(
            result,
            "llm_failed",
            "The verification model returned an unusable response, so the lexical result was kept.",
        )
    return _apply_judgement(result, judgement, context_chunks, passage_indices)


async def verify_claims_async(
    claims: list[str],
    context_chunks: list[str],
    client: Any,
    model: str = VERIFIER_MODEL,
    overall_timeout: float = JUDGE_OVERALL_TIMEOUT_SECONDS,
    call_timeout: float = JUDGE_CALL_TIMEOUT_SECONDS,
    concurrency: int = JUDGE_CONCURRENCY,
) -> list[dict]:
    results = verify_claims(claims, context_chunks)
    if client is None:
        return results

    candidates = []
    for i, r in enumerate(results):
        if r["label"] == "supported":
            continue
        if not _rank_passages(_tokenize(strip_citations(r["claim"])), context_chunks):
            continue
        candidates.append((0 if r["label"] == "uncertain" else 1, -float(r["confidence"]), i))
    candidates.sort()
    pending_indices = [i for _, _, i in candidates[:JUDGE_MAX_CLAIMS]]
    if not pending_indices:
        return results

    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def run(index: int) -> dict:
        async with semaphore:
            return await _resolve_claim(client, model, results[index], context_chunks, call_timeout)

    tasks = {asyncio.create_task(run(i)): i for i in pending_indices}
    try:
        done, still_running = await asyncio.wait(set(tasks), timeout=overall_timeout)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()

    if still_running:
        await asyncio.gather(*still_running, return_exceptions=True)

    for task in done:
        index = tasks[task]
        try:
            results[index] = task.result()
        except Exception as exc:
            logger.warning("claim verification task failed", extra={"error_type": exc.__class__.__name__})
            results[index] = _keep_lexical_result(
                results[index],
                "llm_failed",
                "The verification model was unavailable, so the lexical result was kept.",
            )
    for task in still_running:
        results[tasks[task]] = _keep_lexical_result(
            results[tasks[task]],
            "llm_failed",
            "Verification timed out, so the lexical result was kept.",
        )
    return results


def claim_support_weight(result: dict) -> float:
    verdict = result.get("verdict")
    method = result.get("method")
    overlap = max(0.0, min(float(result.get("confidence") or 0.0) / 100.0, 1.0))
    if verdict == "supported":
        return 1.0 if method == "llm" else overlap
    if verdict == "contradicted":
        return -1.0
    if verdict == "uncertain":
        return overlap
    return 0.0


def summarize_grounding(results: list[dict]) -> dict:
    total = len(results)
    supported = sum(1 for r in results if r["label"] == "supported")
    uncertain = sum(1 for r in results if r["label"] == "uncertain")
    return {
        "total_claims": total,
        "supported_count": supported,
        "uncertain_count": uncertain,
        "unsupported_count": total - supported - uncertain,
        "contradicted_count": sum(1 for r in results if r.get("verdict") == "contradicted"),
        "unverifiable_count": sum(1 for r in results if r.get("verdict") == "unverifiable"),
        "grounding_score": round(supported / total * 100, 1) if total else 0.0,
    }
