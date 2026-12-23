import asyncio

import pytest

from core.config import settings
from core.verifier import is_abstention, split_into_claims, verify_claims
from eval import evaluate

pytestmark = pytest.mark.usefixtures("without_reranker")


def test_wrong_number_is_not_supported():
    chunk = "Under the emperor Trajan in 117 CE the Roman Empire reached its height."
    assert verify_claims(["The Roman Empire reached its height under Trajan in 117 CE."], [chunk])[0]["label"] == "supported"
    assert verify_claims(["The Roman Empire reached its height under Trajan in 212 CE."], [chunk])[0]["label"] == "unsupported"


def test_abstention_is_not_counted_as_a_claim():
    answer = "The context does not contain information about liquid nitrogen."
    assert is_abstention(answer)
    assert split_into_claims(answer) == []


def test_dataset_is_valid():
    assert len(evaluate.load_dataset()) > 40


async def test_eval_run_endpoint_completes_and_reports(client, registered_user, auth_headers, mock_groq, monkeypatch, db_session, clean_eval_jobs):
    async def fake_judge(item, answer, heartbeat):
        return "correct", "ok"

    monkeypatch.setattr(evaluate, "_judge", fake_judge)
    monkeypatch.setattr(settings, "eval_admin_emails", registered_user["user"]["email"])
    started = await client.post("/eval-report/run", headers=auth_headers)
    assert started.status_code == 202
    for _ in range(100):
        status = (await client.get("/eval-report/status", headers=auth_headers)).json()["job"]
        if status["status"] not in ("pending", "processing"):
            break
        await asyncio.sleep(0.2)
    assert status["status"] == "complete", status
    assert (await client.get("/eval-report")).status_code == 401
    report = (await client.get("/eval-report", headers=auth_headers)).json()
    assert report["metrics"]["questions_evaluated"] == report["metrics"]["questions_total"]
    assert report["metrics"]["corpus_chunks"] == 25
