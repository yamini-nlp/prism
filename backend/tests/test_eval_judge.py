from unittest.mock import MagicMock

import groq
import httpx
import pytest

from core.config import settings
from core.llm_config import DEFAULT_JUDGE_MODEL, DEFAULT_MODEL, judge_request_options
from eval import evaluate

ITEM = {"question": "Which gate entangles two qubits?", "expected_answer": "The CNOT gate."}


def reply(content):
    response = MagicMock()
    response.choices = [MagicMock(message=MagicMock(content=content))]
    return response


def install_judge(monkeypatch, outcome):
    calls = []

    async def create(*args, **kwargs):
        calls.append(kwargs)
        if isinstance(outcome, Exception):
            raise outcome
        return reply(outcome)

    monkeypatch.setattr(evaluate.client.chat.completions, "create", create)
    return calls


def api_error(cls, status):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls("rejected", response=httpx.Response(status, request=request), body=None)


def test_default_judge_differs_from_the_generator(monkeypatch):
    monkeypatch.setattr(settings, "eval_judge_model", DEFAULT_JUDGE_MODEL)
    models = evaluate.evaluation_models()
    assert models == {"generator": DEFAULT_MODEL, "verifier": DEFAULT_MODEL, "judge": DEFAULT_JUDGE_MODEL}
    assert models["judge"] != models["generator"]


@pytest.mark.parametrize("value", ["", "   ", DEFAULT_MODEL, DEFAULT_MODEL.upper()])
def test_empty_or_self_judging_configuration_is_rejected(monkeypatch, value):
    monkeypatch.setattr(settings, "eval_judge_model", value)
    with pytest.raises(ValueError, match="EVAL_JUDGE_MODEL"):
        evaluate.evaluation_models()


def test_request_options_match_the_model_family():
    assert judge_request_options("openai/gpt-oss-20b") == {"reasoning_effort": "low"}
    assert judge_request_options("qwen/qwen3.8-27b") == {"reasoning_effort": "none", "reasoning_format": "hidden"}
    assert judge_request_options("vendor/other-model") == {}


async def test_judge_calls_the_configured_model(monkeypatch):
    monkeypatch.setattr(settings, "eval_judge_model", "openai/gpt-oss-20b")
    calls = install_judge(monkeypatch, '{"verdict": "correct", "reason": "same fact"}')
    assert await evaluate._judge(ITEM, "CNOT.", evaluate._no_heartbeat) == ("correct", "same fact")
    assert calls[0]["model"] == "openai/gpt-oss-20b"
    assert calls[0]["extra_body"] == {"reasoning_effort": "low"}


@pytest.mark.parametrize(
    "cls,status",
    [(groq.NotFoundError, 404), (groq.BadRequestError, 400), (groq.AuthenticationError, 401), (groq.PermissionDeniedError, 403)],
)
async def test_a_rejected_judge_model_aborts_the_whole_run(monkeypatch, cls, status):
    monkeypatch.setattr(settings, "eval_judge_model", "vendor/retired-model")
    calls = install_judge(monkeypatch, api_error(cls, status))

    async def fake_generate(question, heartbeat):
        return {"answer": "The CNOT gate.", "citations": [], "grounding": [], "confidence_score": 0.0}

    async def fake_ingest(db):
        return [{"source": "quantum_computing.txt", "chunks": 1}]

    monkeypatch.setattr(evaluate, "_generate", fake_generate)
    monkeypatch.setattr(evaluate, "ingest_sample_docs", fake_ingest)
    dataset = [{**ITEM, "question": f"Question {i}?", "answerable": True, "expected_source": "quantum_computing.txt"} for i in range(12)]
    with pytest.raises(evaluate.JudgeUnavailableError, match=f"HTTP {status}"):
        await evaluate.run_evaluation(dataset=dataset)
    assert len(calls) <= evaluate.CONCURRENCY


async def test_report_and_metrics_record_the_models(monkeypatch):
    monkeypatch.setattr(settings, "eval_judge_model", "openai/gpt-oss-20b")
    install_judge(monkeypatch, '{"verdict": "correct", "reason": "ok"}')

    async def fake_generate(question, heartbeat):
        return {"answer": "The CNOT gate.", "citations": [], "grounding": [], "confidence_score": 0.0}

    async def fake_ingest(db):
        return [{"source": "quantum_computing.txt", "chunks": 1}]

    monkeypatch.setattr(evaluate, "_generate", fake_generate)
    monkeypatch.setattr(evaluate, "ingest_sample_docs", fake_ingest)
    report = await evaluate.run_evaluation(dataset=[{**ITEM, "answerable": True, "expected_source": "quantum_computing.txt"}])
    assert report["metrics"]["models"] == {"generator": DEFAULT_MODEL, "verifier": DEFAULT_MODEL, "judge": "openai/gpt-oss-20b"}
    assert "**Judge model**: openai/gpt-oss-20b" in report["content"]
    assert f"**Generator model**: {DEFAULT_MODEL}" in report["content"]
