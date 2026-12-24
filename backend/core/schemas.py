from datetime import datetime
from typing import Annotated, Any
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.llm_config import DEFAULT_MODEL, SUPPORTED_MODELS, TOP_K_DEFAULT, TOP_K_MAX, TOP_K_MIN


class JobAcceptedResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    job_id: str


class TextIngestRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    text: str = Field(max_length=500_000)
    source: str = Field(default="Manual Input", max_length=255)


class URLIngestRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    url: str = Field(max_length=2048)


class RetrievedChunk(BaseModel):
    model_config = ConfigDict(strict=True)

    chunk: str
    source: str
    score: float
    chunk_index: int


class RetrieveResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    query: str
    top_k: int
    results: list[RetrievedChunk]
    count: int


class GenerateRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    query: str = Field(max_length=4000)
    top_k: int = Field(default=TOP_K_DEFAULT, ge=TOP_K_MIN, le=TOP_K_MAX)
    model: str = DEFAULT_MODEL
    regenerate: bool = False

    @field_validator("model")
    @classmethod
    def _model_must_be_supported(cls, value: str) -> str:
        if value not in SUPPORTED_MODELS:
            allowed = ", ".join(SUPPORTED_MODELS)
            raise ValueError(f"Unsupported model. Choose one of: {allowed}")
        return value


class ModelOption(BaseModel):
    id: str
    label: str


class TopKLimits(BaseModel):
    min: int
    max: int
    default: int


class GenerateOptionsResponse(BaseModel):
    models: list[ModelOption]
    default_model: str
    top_k: TopKLimits


class SummaryRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    text: str = Field(max_length=500_000)
    source: str = Field(default="Document", max_length=2048)


class SummaryResult(BaseModel):
    model_config = ConfigDict(strict=True)

    tldr: str
    key_concepts: list[str]
    methodology: str
    results: str
    limitations: str


class SummaryResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    source: str
    summary: SummaryResult


class VerifyRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    answer: str = Field(max_length=20_000)
    context_chunks: list[Annotated[str, Field(max_length=20_000)]] = Field(max_length=50)


class ClaimResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    claim: str
    label: str
    confidence: float = 0.0
    supporting_chunk: str | None = None
    source_chunk_index: int | None = None
    verdict: str | None = None
    method: str | None = None
    contradicting_chunk: str | None = None
    note: str | None = None


class VerifyResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    claims: list[ClaimResult]
    total_claims: int
    supported_count: int
    unsupported_count: int
    uncertain_count: int = 0
    contradicted_count: int = 0
    unverifiable_count: int = 0
    grounding_score: float



class GenerationVerificationSummary(BaseModel):
    id: str
    total_claims: int
    supported_count: int
    unsupported_count: int
    grounding_score: float
    created_at: datetime


class GenerationRecordResponse(BaseModel):
    id: str
    query: str
    answer: str
    model: str
    confidence_score: float
    citations: list[dict[str, Any]]
    hallucination_flags: list[str]
    grounding: list[dict[str, Any]]
    verification: GenerationVerificationSummary | None
    created_at: datetime
