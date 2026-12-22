import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from core.embedder import chunk_text
from core.jobs import create_job, set_job_progress
from core.models import Job
from eval import evaluate

pytestmark = pytest.mark.usefixtures("without_reranker")


def make_case(index, answerable=True, rank=1, verdict="correct", abstained=False, confidence=80.0, total=2, supported=2, unsupported=0, status="evaluated"):
    return {
        "index": index,
        "question": f"Question {index}",
        "answerable": answerable,
        "expected_source": "a.txt" if answerable else None,
        "expected_answer": "x" if answerable else None,
        "status": status,
        "error": None if status == "evaluated" else "boom",
        "rank": rank,
        "retrieved_sources": [],
        "answer": "",
        "abstained": abstained,
        "verdict": verdict,
        "verdict_reason": None,
        "confidence": confidence,
        "total_claims": total,
        "supported_claims": supported,
        "uncertain_claims": 0,
        "unsupported_claims": unsupported,
    }


def test_wilson_ci_handles_empty_and_bounds():
    assert evaluate.wilson_ci(0, 0) == (0.0, 0.0)
    low, high = evaluate.wilson_ci(8, 10)
    assert 0.0 <= low < 0.8 < high <= 1.0
    assert evaluate.wilson_ci(10, 10)[1] == 1.0


def test_compute_metrics_values():
    cases = [
        make_case(1, rank=1, verdict="correct", confidence=90.0),
        make_case(2, rank=2, verdict="incorrect", confidence=50.0, supported=1, unsupported=1),
        make_case(3, rank=None, verdict="incorrect", confidence=30.0, total=0, supported=0),
        make_case(4, answerable=False, rank=None, verdict=None, abstained=True, confidence=0.0, total=0, supported=0),
        make_case(5, answerable=False, rank=None, verdict=None, abstained=False, confidence=60.0, total=1, supported=0, unsupported=1),
        make_case(6, status="failed", rank=None, verdict=None, total=0, supported=0),
    ]
    metrics = evaluate.compute_metrics(cases, [{"source": "a.txt", "chunks": 1}, {"source": "b.txt", "chunks": 2}])

    assert metrics["questions_total"] == 6
    assert metrics["questions_evaluated"] == 5
    assert metrics["questions_failed"] == 1
    assert metrics["corpus_documents"] == 2
    assert metrics["corpus_chunks"] == 3
    assert metrics["recall_at_1"]["count"] == 1 and metrics["recall_at_1"]["total"] == 3
    assert metrics["recall_at_3"]["count"] == 2
    assert metrics["recall_at_5"]["pct"] == 66.7
    assert metrics["mrr"] == 0.5
    assert metrics["answer_accuracy"]["count"] == 1 and metrics["answer_accuracy"]["total"] == 3
    assert metrics["groundedness"]["count"] == 3 and metrics["groundedness"]["total"] == 5
    assert metrics["hallucination_rate"]["count"] == 2 and metrics["hallucination_rate"]["total"] == 3
    assert metrics["abstention_accuracy"]["count"] == 1 and metrics["abstention_accuracy"]["total"] == 2
    assert metrics["confidence"]["when_correct"] == 90.0
    assert metrics["confidence"]["when_not_correct"] == 40.0


def test_compute_metrics_without_data_returns_none_ratios():
    metrics = evaluate.compute_metrics([make_case(1, status="failed")], [])
    assert metrics["recall_at_5"] is None
    assert metrics["mrr"] is None
    assert metrics["answer_accuracy"] is None
    assert metrics["confidence"] == {"mean": None, "when_correct": None, "when_not_correct": None}


def test_render_report_escapes_table_cells_and_lists_failures():
    cases = [make_case(1), make_case(2, status="failed", rank=None, verdict=None)]
    cases[0]["question"] = "Is a | b\nvalid?"
    metrics = evaluate.compute_metrics(cases, [{"source": "a.txt", "chunks": 1}])
    content = evaluate.render_report(metrics, cases, "2026-01-01T00:00:00+00:00")
    assert content.startswith("# Prism Evaluation Report")
    assert "Is a \\| b valid?" in content
    assert "## Failed Questions" in content
    assert "Question 2: boom" in content


def test_load_dataset_rejects_unknown_expected_source(tmp_path, monkeypatch):
    bad = tmp_path / "dataset.json"
    bad.write_text(json.dumps([{"question": "Q?", "expected_answer": "A", "expected_source": "missing.txt"}]))
    monkeypatch.setattr(evaluate, "DATASET_PATH", bad)
    with pytest.raises(ValueError):
        evaluate.load_dataset()


def test_load_dataset_marks_unanswerable_entries():
    items = evaluate.load_dataset()
    assert sum(1 for i in items if not i["answerable"]) == 14
    assert all(i["answerable"] for i in items if i.get("expected_source"))


def test_corpus_has_more_chunks_than_top_k_so_recall_can_fail():
    chunks = {path.name: len(chunk_text(path.read_text(encoding="utf-8"))) for path in evaluate.SAMPLE_DOCS_DIR.glob("*.txt")}
    assert chunks["reservoir_field_notes.txt"] > 1
    assert chunks["bakery_manual_scan.txt"] > 1
    assert sum(chunks.values()) > evaluate.TOP_K


def test_every_sample_document_is_covered_by_both_question_kinds():
    items = evaluate.load_dataset()
    assert {i["expected_source"] for i in items if i["answerable"]} == evaluate.sample_sources()
    assert {i["topic"] for i in items if not i["answerable"]} == evaluate.sample_sources()


def test_parse_verdict_accepts_fenced_and_rejects_unknown():
    assert evaluate._parse_verdict('```json\n{"verdict": "Correct", "reason": "ok"}\n```') == ("correct", "ok")
    with pytest.raises(ValueError):
        evaluate._parse_verdict('{"verdict": "maybe"}')
    with pytest.raises(ValueError):
        evaluate._parse_verdict("no json here")


async def test_full_run_returns_the_shape_the_evaluation_page_reads(mock_groq, monkeypatch):
    async def fake_judge(item, answer, heartbeat):
        return "correct", "ok"

    monkeypatch.setattr(evaluate, "_judge", fake_judge)
    seen = []

    async def progress(completed, total):
        seen.append((completed, total))

    report = await evaluate.run_evaluation(evaluate.EvalHooks(progress=progress))
    metrics = report["metrics"]

    assert set(report) == {"content", "metrics", "cases", "generated_at"}
    assert seen[0] == (0, 64) and seen[-1] == (64, 64)
    assert metrics["questions_total"] == 64
    assert metrics["recall_at_5"]["total"] == 50
    assert metrics["abstention_accuracy"]["total"] == 14
    for key in ("recall_at_1", "recall_at_3", "recall_at_5", "answer_accuracy", "groundedness", "hallucination_rate", "abstention_accuracy"):
        ratio = metrics[key]
        if ratio is not None:
            assert set(ratio) == {"count", "total", "pct", "ci_low", "ci_high"}
    assert set(metrics["confidence"]) == {"mean", "when_correct", "when_not_correct"}
    assert [c["index"] for c in report["cases"]] == list(range(1, 65))
    assert all({"index", "status", "total_claims", "supported_claims"} <= set(c) for c in report["cases"])


async def test_cancelled_job_stops_the_run(mock_groq, monkeypatch):
    async def fake_judge(item, answer, heartbeat):
        return "correct", "ok"

    async def cancelled():
        return True

    monkeypatch.setattr(evaluate, "_judge", fake_judge)
    with pytest.raises(evaluate.EvaluationCancelled):
        await evaluate.run_evaluation(evaluate.EvalHooks(cancelled=cancelled))


async def test_stale_running_job_is_marked_failed(db_session):
    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()
    job_id = await create_job(db_session, session_id=None)
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    await set_job_progress(db_session, job_id, "evaluating", {"progress": {"completed": 3, "total": 45}, "heartbeat": old})

    job = await evaluate.latest_eval_job(db_session)
    assert job is not None and str(job.id) == job_id
    assert job.status == "failed"
    assert "restarted" in job.error

    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()


async def test_recent_running_job_is_left_alone(db_session):
    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()
    job_id = await create_job(db_session, session_id=None)
    fresh = datetime.now(timezone.utc).isoformat()
    await set_job_progress(db_session, job_id, "evaluating", {"progress": {"completed": 3, "total": 45}, "heartbeat": fresh})

    job = await evaluate.latest_eval_job(db_session)
    assert job is not None and job.status == "processing"

    await db_session.execute(delete(Job).where(Job.session_id.is_(None)))
    await db_session.commit()
