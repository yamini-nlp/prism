from fastapi import APIRouter, Request, Depends
from groq import AsyncGroq
import json
import logging
from core.auth import get_current_user
from core.models import User
from core.limiter import limiter
from core.config import settings
from core.errors import ValidationAppError, AppError
from core import schemas

router = APIRouter()
logger = logging.getLogger("prism")
client = AsyncGroq(api_key=settings.groq_api_key, timeout=30.0, max_retries=1)

SUMMARY_MODEL = "openai/gpt-oss-120b"

SUMMARY_PROMPT = """You are a research summarization assistant. Given the text of a research document, produce a structured JSON summary with these exact keys:

- "tldr": A single sentence summary of the paper (max 60 words)
- "key_concepts": A list of 4-6 key technical concepts or terms (strings only)
- "methodology": 2-3 sentences describing the research methodology
- "results": 2-3 sentences describing the key results and findings
- "limitations": 1-2 sentences describing the study's limitations

Respond ONLY with valid JSON. No preamble, no markdown fences."""

def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return "" if value is None else str(value)


def parse_summary(raw: str) -> schemas.SummaryResult:
    try:
        data = json.loads(raw.replace("```json", "").replace("```", "").strip())
        if not isinstance(data, dict):
            raise ValueError("summary is not an object")
    except ValueError:
        data = {"tldr": "Summary could not be parsed. Please review manually.", "methodology": raw[:300]}
    concepts = data.get("key_concepts")
    return schemas.SummaryResult(
        tldr=_as_text(data.get("tldr")),
        key_concepts=[str(c) for c in concepts] if isinstance(concepts, list) else [],
        methodology=_as_text(data.get("methodology")),
        results=_as_text(data.get("results")),
        limitations=_as_text(data.get("limitations")),
    )


@router.post(
    "/",
    response_model=schemas.SummaryResponse,
    summary="Summarize a document",
    description="Generate a structured summary (tldr, key concepts, methodology, results, limitations) for a document's text.",
)
@limiter.limit("20/minute")
async def summarize(request: Request, body: schemas.SummaryRequest, current_user: User = Depends(get_current_user)):
    if len(body.text.strip()) < 100:
        raise ValidationAppError("Text too short to summarize.")

    truncated = body.text[:12000]

    try:
        response = await client.chat.completions.create(
            model=SUMMARY_MODEL,
            messages=[
                {"role": "system", "content": SUMMARY_PROMPT},
                {"role": "user", "content": f"Document: {body.source}\n\nText:\n{truncated}"},
            ],
            temperature=0.2,
            max_tokens=2048,
            extra_body={"reasoning_effort": "low"},
        )
    except Exception as exc:
        logger.exception("groq summarization request failed")
        raise AppError(
            "Failed to generate a summary right now. Please try again in a moment.",
            code="summary_generation_failed",
            status_code=502,
        ) from exc

    content = response.choices[0].message.content if response.choices else None
    if not content or not content.strip():
        raise AppError("The summarization model returned an empty response.", code="summary_generation_failed", status_code=502)

    return schemas.SummaryResponse(source=body.source, summary=parse_summary(content.strip()))
