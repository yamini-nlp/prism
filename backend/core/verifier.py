
import re

_SENTENCE_SPLIT_RE = re.compile(r"(?&lt;=[.!?])\s+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_LIST_MARKER_RE = re.compile(r"(?m)^[ \t]*(?:\d{1,3}[.)]|[-*•])[ \t]+")
_HAS_CONTENT_RE = re.compile(r"[A-Za-z]{2,}|\d{2,}")
_CITATION_RE = re.compile(r"\s*\[\s*\d+(?:\s*,\s*\d+)*\s*\]")
_THOUSANDS_RE = re.compile(r"(?&lt;=\d),(?=\d{3}(?!\d))")
_ABSTENTION_RE = re.compile(
    r"(?:\b(?:context|documents?|sources?|passages?|provided (?:text|information|material))\b[^.!?]{0,60}?"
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


def strip_citations(text: str) -&gt; str:
    return _CITATION_RE.sub("", text or "")


def _is_abstention_sentence(sentence: str) -&gt; bool:
    return bool(_ABSTENTION_RE.search(sentence)) and not _CONTRAST_RE.search(sentence)


def _split_sentences(text: str) -&gt; list[str]:
    raw = _SENTENCE_SPLIT_RE.split((text or "").strip())
    return [s.strip() for s in raw if s.strip()]


def _content_sentences(answer: str) -&gt; list[str]:
    text = _LIST_MARKER_RE.sub("", strip_citations(answer).strip())
    sentences: list[str] = []
    for line in text.split("\n"):
        sentences.extend(s for s in _split_sentences(line) if _HAS_CONTENT_RE.search(s))
    return sentences


def is_abstention(answer: str) -&gt; bool:
    sentences = _content_sentences(answer)
    return bool(sentences) and _is_abstention_sentence(sentences[0]) and all(
        _is_abstention_sentence(s) for s in sentences[:2]
    )


def split_into_claims(answer: str) -&gt; list[str]:
    return [s for s in _content_sentences(answer) if not _is_abstention_sentence(s)]


def _stem(token: str) -&gt; str:
    if len(token) &gt; 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _tokenize(text: str) -&gt; set[str]:
    normalized = _THOUSANDS_RE.sub("", (text or "").lower())
    return {_stem(w) for w in _WORD_RE.findall(normalized) if w not in _STOPWORDS}


def _numbers(tokens: set[str]) -&gt; set[str]:
    return {t for t in tokens if t.isdigit()}


def _score(claim_tokens: set[str], chunk_tokens: set[str]) -&gt; float:
    if not claim_tokens:
        return 0.0
    ratio = len(claim_tokens &amp; chunk_tokens) / len(claim_tokens)
    if _numbers(claim_tokens) - chunk_tokens:
        ratio = min(ratio, UNCERTAIN_THRESHOLD - 0.01)
    return ratio


def _best_match(claim_tokens: set[str], context_chunks: list[str]) -&gt; tuple[int, float]:
    best_index = -1
    best_ratio = 0.0
    for i, chunk in enumerate(context_chunks):
        ratio = _score(claim_tokens, _tokenize(chunk))
        if ratio &gt; best_ratio:
            best_ratio = ratio
            best_index = i
    return best_index, best_ratio


def _extract_evidence_span(claim_tokens: set[str], chunk_text: str) -&gt; str | None:
    sentences = _split_sentences(chunk_text)
    if not sentences:
        return None
    best_sentence = max(sentences, key=lambda s: len(claim_tokens &amp; _tokenize(s)))
    if len(best_sentence) &gt; 240:
        return best_sentence[:240].strip() + "..."
    return best_sentence


def verify_claims(claims: list[str], context_chunks: list[str]) -&gt; list[dict]:
    results = []
    for claim in claims:
        claim_tokens = _tokenize(strip_citations(claim))
        best_index, ratio = _best_match(claim_tokens, context_chunks)

        if ratio &gt;= SUPPORTED_THRESHOLD:
            label = "supported"
        elif ratio &gt;= UNCERTAIN_THRESHOLD:
            label = "uncertain"
        else:
            label = "unsupported"

        evidence = None
        if best_index &gt;= 0 and label != "unsupported":
            evidence = _extract_evidence_span(claim_tokens, context_chunks[best_index])

        results.append({
            "claim": claim,
            "label": label,
            "confidence": round(min(ratio, 1.0) * 100, 1),
            "supporting_chunk": evidence,
            "source_chunk_index": best_index if best_index &gt;= 0 and label != "unsupported" else None,
        })
    return results


def summarize_grounding(results: list[dict]) -&gt; dict:
    total = len(results)
    supported = sum(1 for r in results if r["label"] == "supported")
    uncertain = sum(1 for r in results if r["label"] == "uncertain")
    return {
        "total_claims": total,
        "supported_count": supported,
        "uncertain_count": uncertain,
        "unsupported_count": total - supported - uncertain,
        "grounding_score": round(supported / total * 100, 1) if total else 0.0,
    }
