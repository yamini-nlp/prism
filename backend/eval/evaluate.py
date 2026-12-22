import asyncio
import json
import logging
import re
import statistics
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv

load_dotenv(BACKEND_DIR / ".env")

import groq
from groq.types.chat import ChatCompletionMessageParam
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from core import eval_runs
from core.config import settings
from core.db import AsyncSessionLocal, engine
from core.embedder import chunk_text, embed_and_store, reset_storage
from core.jobs import is_job_cancelled, set_job_error, set_job_progress, set_job_result, set_job_stage
from core.llm_config import VERIFIER_MODEL, judge_request_options
from core.models import EvaluationRun, Generation, Job, QuestionSet
from core.question_sets import validate_entries
from core.rag import DEFAULT_MODEL, client, stream_rag
from core.verifier import is_abstention

logger = logging.getLogger("prism")

EVAL_DIR = Path(__file__).resolve().parent
SAMPLE_DOCS_DIR = EVAL_DIR / "sample_docs"
DATASET_PATH = EVAL_DIR / "dataset.json"
REPORT_PATH = EVAL_DIR / "report.md"
SESSION_ID = "eval-session"

ACTIVE_STATUSES = frozenset({"pending", "processing"})

TOP_K = 5
CONCURRENCY = 3
STALE_AFTER = eval_runs.STALE_AFTER
STALE_MESSAGE = eval_runs.STALE_MESSAGE
GENERATION_ATTEMPTS = 3
JUDGE_ATTEMPTS = 3
RETRYABLE_CODES = frozenset({"generation_rate_limited", "generation_timeout", "retrieval_timeout"})
DEFAULT_RETRY_WAIT_SECONDS = 8.0
MAX_RETRY_WAIT_SECONDS = 60.0
DEFAULT_DATASET_INFO = {"kind": eval_runs.DATASET_DEFAULT, "name": eval_runs.DEFAULT_DATASET_NAME, "question_set_id": None}

JUDGE_PROMPT = (
    "You grade answers produced by a retrieval-augmented question answering system. "
    "You are given a question, the reference answer and the candidate answer. "
    "Reply with JSON only, in the form {\"verdict\": \"correct\" or \"incorrect\", \"reason\": \"one short sentence\"}. "
    "Use \"correct\" when the candidate states the same key facts as the reference answer, even if it is worded differently or is more detailed. "
    "Use \"incorrect\" when the candidate contradicts the reference answer, leaves out its key fact, or declines to answer. "
    "Do not add markdown fences or any text outside the JSON."
)

Heartbeat = Callable[[], Awaitable[None]]


class EvaluationCancelled(Exception):
    pass


class JudgeUnavailableError(RuntimeError):
    pass


JUDGE_FATAL_ERRORS = (
    groq.AuthenticationError,
    groq.BadRequestError,
    groq.NotFoundError,
    groq.PermissionDeniedError,
)


def evaluation_models() -> dict:
    judge = settings.eval_judge_model.strip()
    if not judge:
        raise ValueError("EVAL_JUDGE_MODEL is empty. Set it to a Groq model other than the generator.")
    if judge.lower() in {DEFAULT_MODEL.lower(), VERIFIER_MODEL.lower()}:
        raise ValueError(f"EVAL_JUDGE_MODEL is '{judge}', which also generates or verifies answers. Choose a different model.")
    return {"generator": DEFAULT_MODEL, "verifier": VERIFIER_MODEL, "judge": judge}


async def _ignore_progress(completed: int, total: int) -> None:
    return None


async def _no_heartbeat() -> None:
    return None


async def _never_cancelled() -> bool:
    return False


@dataclass
class EvalHooks:
    progress: Callable[[int, int], Awaitable[None]] = _ignore_progress
    heartbeat: Heartbeat = _no_heartbeat
    cancelled: Callable[[], Awaitable[bool]] = _never_cancelled


def _now() -> datetime:
    return datetime.now(timezone.utc)


def wilson_ci(successes: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 0.0)
    phat = successes / n
    denom = 1 + (z ** 2) / n
    center = phat + (z ** 2) / (2 * n)
    margin = z * (((phat * (1 - phat) / n) + (z ** 2 / (4 * n ** 2))) ** 0.5)
    lower = (center - margin) / denom
    upper = (center + margin) / denom
    return (max(0.0, lower), min(1.0, upper))


def _ratio(count: int, total: int) -> Optional[dict]:
    if total == 0:
        return None
    low, high = wilson_ci(count, total)
    return {
        "count": count,
        "total": total,
        "pct": round(count / total * 100, 1),
        "ci_low": round(low * 100, 1),
        "ci_high": round(high * 100, 1),
    }


def _mean(values: list[float]) -> Optional[float]:
    return round(statistics.fmean(values), 1) if values else None


def sample_sources() -> set[str]:
    return {path.name for path in SAMPLE_DOCS_DIR.glob("*.txt")}


def load_dataset() -> list[dict]:
    with open(DATASET_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list) or not raw:
        raise ValueError("The evaluation dataset must be a non-empty list of questions.")
    items, errors = validate_entries(raw, sample_sources())
    if errors:
        first = errors[0]
        where = f"Dataset entry {first['row']}" if first["row"] is not None else "The dataset"
        raise ValueError(f"{where}: {first['message']}")
    return items


async def ingest_sample_docs(db: AsyncSession) -> list[dict]:
    paths = sorted(SAMPLE_DOCS_DIR.glob("*.txt"))
    if not paths:
        raise RuntimeError(f"No sample documents were found in {SAMPLE_DOCS_DIR}.")
    await db.execute(delete(Generation).where(Generation.session_id == SESSION_ID))
    await reset_storage(db, SESSION_ID)
    ingested = []
    for path in paths:
        chunks = chunk_text(path.read_text(encoding="utf-8"))
        stored = await embed_and_store(db, chunks, source=path.name, session_id=SESSION_ID, source_type="text", title=path.stem)
        ingested.append({"source": path.name, "chunks": stored})
    return ingested


def _parse_sse(event: str) -> tuple[str, dict]:
    name = "message"
    data_lines = []
    for line in event.splitlines():
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
    payload = json.loads("\n".join(data_lines)) if data_lines else {}
    return name, payload


def _wait_seconds(retry_after: Any, attempt: int) -> float:
    try:
        wait = float(retry_after)
    except (TypeError, ValueError):
        wait = DEFAULT_RETRY_WAIT_SECONDS * attempt
    return min(max(wait, 1.0), MAX_RETRY_WAIT_SECONDS)


async def _stream_answer(question: str) -> dict:
    final: Optional[dict] = None
    async for event in stream_rag(question, SESSION_ID, top_k=TOP_K):
        name, payload = _parse_sse(event)
        if name == "done":
            final = payload
    if final is None:
        raise RuntimeError("The answer stream ended without a result.")
    return final


async def _generate(question: str, heartbeat: Heartbeat) -> dict:
    message = "The answer could not be generated."
    for attempt in range(1, GENERATION_ATTEMPTS + 1):
        payload = await _stream_answer(question)
        error = payload.get("error")
        if not error:
            return payload
        message = str(error.get("message") or message)
        if error.get("code") not in RETRYABLE_CODES or attempt == GENERATION_ATTEMPTS:
            break
        await heartbeat()
        await asyncio.sleep(_wait_seconds(error.get("retry_after"), attempt))
    raise RuntimeError(message)


def _parse_verdict(raw: str) -> tuple[str, str]:
    text = raw.replace("```json", "").replace("```", "").strip()
    data: Any = None
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except ValueError:
                data = None
    if not isinstance(data, dict):
        raise ValueError("the judge reply was not a JSON object")
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("correct", "incorrect"):
        raise ValueError(f"the judge returned an unknown verdict '{verdict}'")
    return verdict, str(data.get("reason", "")).strip()[:300]


async def _judge(item: dict, answer: str, heartbeat: Heartbeat) -> tuple[str, str]:
    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": JUDGE_PROMPT},
        {
            "role": "user",
            "content": (
                f"Question: {item['question']}\n\n"
                f"Reference answer: {item['expected_answer']}\n\n"
                f"Candidate answer: {answer}"
            ),
        },
    ]
    judge = evaluation_models()["judge"]
    last_error = "no reply"
    for attempt in range(1, JUDGE_ATTEMPTS + 1):
        try:
            response = await client.chat.completions.create(
                model=judge,
                messages=messages,
                temperature=0.0,
                max_tokens=1024,
                extra_body=judge_request_options(judge),
            )
            return _parse_verdict(response.choices[0].message.content or "")
        except groq.RateLimitError as exc:
            last_error = "the judge model is rate limited"
            if attempt < JUDGE_ATTEMPTS:
                await heartbeat()
                await asyncio.sleep(_wait_seconds(exc.response.headers.get("retry-after"), attempt))
        except JUDGE_FATAL_ERRORS as exc:
            raise JudgeUnavailableError(
                f"The judge model '{judge}' was rejected by Groq (HTTP {exc.status_code}). "
                "Check that EVAL_JUDGE_MODEL names a model your GROQ_API_KEY can use."
            ) from exc
        except ValueError as exc:
            last_error = str(exc)
    raise RuntimeError(f"The judge model did not return a usable verdict: {last_error}.")


async def _evaluate_item(index: int, item: dict, heartbeat: Heartbeat) -> dict:
    case: dict[str, Any] = {
        "index": index,
        "question": item["question"],
        "answerable": item["answerable"],
        "expected_source": item.get("expected_source"),
        "expected_answer": item.get("expected_answer"),
        "status": "failed",
        "error": None,
        "rank": None,
        "retrieved_sources": [],
        "answer": "",
        "abstained": False,
        "verdict": None,
        "verdict_reason": None,
        "confidence": 0.0,
        "total_claims": 0,
        "supported_claims": 0,
        "uncertain_claims": 0,
        "unsupported_claims": 0,
    }
    try:
        payload = await _generate(item["question"], heartbeat)
        answer = str(payload.get("answer") or "")
        sources = [str(c.get("source")) for c in payload.get("citations") or []]
        labels = [g.get("label") for g in payload.get("grounding") or []]
        abstained = is_abstention(answer)
        expected_source = item.get("expected_source")
        verdict: Optional[str] = None
        reason: Optional[str] = None
        if item["answerable"]:
            if abstained:
                verdict, reason = "incorrect", "The system declined to answer."
            else:
                verdict, reason = await _judge(item, answer, heartbeat)
        case.update({
            "status": "evaluated",
            "rank": sources.index(expected_source) + 1 if expected_source in sources else None,
            "retrieved_sources": sources,
            "answer": answer,
            "abstained": abstained,
            "verdict": verdict,
            "verdict_reason": reason,
            "confidence": float(payload.get("confidence_score") or 0.0),
            "total_claims": len(labels),
            "supported_claims": labels.count("supported"),
            "uncertain_claims": labels.count("uncertain"),
            "unsupported_claims": labels.count("unsupported") + labels.count("contradicted"),
        })
    except JudgeUnavailableError:
        raise
    except Exception as exc:
        case["error"] = str(exc) or exc.__class__.__name__
        logger.warning("evaluation question %s failed: %s", index, case["error"])
    return case


def compute_metrics(cases: list[dict], corpus: list[dict]) -> dict:
    evaluated = [c for c in cases if c["status"] == "evaluated"]
    answerable = [c for c in evaluated if c["answerable"]]
    unanswerable = [c for c in evaluated if not c["answerable"]]
    correct = [c for c in answerable if c["verdict"] == "correct"]
    not_correct = [c for c in answerable if c["verdict"] != "correct"]
    with_claims = [c for c in evaluated if c["total_claims"] > 0]
    hallucinated = [c for c in with_claims if c["unsupported_claims"] > 0]
    abstained = [c for c in unanswerable if c["abstained"]]

    def recall(k: int) -> Optional[dict]:
        hits = sum(1 for c in answerable if c["rank"] is not None and c["rank"] <= k)
        return _ratio(hits, len(answerable))

    reciprocal_ranks = [1 / c["rank"] if c["rank"] else 0.0 for c in answerable]
    return {
        "questions_total": len(cases),
        "questions_evaluated": len(evaluated),
        "questions_failed": len(cases) - len(evaluated),
        "corpus_documents": len(corpus),
        "corpus_chunks": sum(d["chunks"] for d in corpus),
        "recall_at_1": recall(1),
        "recall_at_3": recall(3),
        "recall_at_5": recall(5),
        "mrr": round(statistics.fmean(reciprocal_ranks), 3) if reciprocal_ranks else None,
        "answer_accuracy": _ratio(len(correct), len(answerable)),
        "groundedness": _ratio(sum(c["supported_claims"] for c in evaluated), sum(c["total_claims"] for c in evaluated)),
        "hallucination_rate": _ratio(len(hallucinated), len(with_claims)),
        "abstention_accuracy": _ratio(len(abstained), len(unanswerable)),
        "confidence": {
            "mean": _mean([c["confidence"] for c in evaluated]),
            "when_correct": _mean([c["confidence"] for c in correct]),
            "when_not_correct": _mean([c["confidence"] for c in not_correct]),
        },
    }


def _cell(value: Any) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def _ratio_row(label: str, ratio: Optional[dict], unit: str) -> str:
    if ratio is None:
        return f"| {label} | n/a | n/a | no data |"
    return f"| {label} | {ratio['pct']}% | {ratio['ci_low']}% – {ratio['ci_high']}% | {ratio['count']}/{ratio['total']} {unit} |"


def _dataset_label(dataset: Optional[dict]) -> str:
    if dataset is None or dataset.get("kind") != eval_runs.DATASET_CUSTOM:
        return "Default dataset (bundled with Prism)"
    return f"Custom question set \u201c{_cell(dataset.get('name') or 'Untitled')}\u201d"


def render_report(metrics: dict, cases: list[dict], generated_at: str, dataset: Optional[dict] = None) -> str:
    confidence = metrics["confidence"]
    models = metrics.get("models") or {}
    lines = [
        "# Prism Evaluation Report",
        "",
        f"Generated {generated_at}. {metrics['questions_evaluated']} of {metrics['questions_total']} questions evaluated "
        f"against a corpus of {metrics['corpus_documents']} documents ({metrics['corpus_chunks']} chunks).",
        "",
        f"**Question set**: {_dataset_label(dataset)}.",
        "",
        f"**Generator model**: {_cell(models.get('generator') or 'not recorded')}",
        "",
        f"**Judge model**: {_cell(models.get('judge') or 'not recorded')}",
        "",
        f"**Verifier model**: {_cell(models.get('verifier') or 'not recorded')}",
        "",
        "## Summary",
        "",
        "| Metric | Result | 95% CI (Wilson) | Basis |",
        "|--------|--------|-----------------|-------|",
        _ratio_row("Recall@1", metrics["recall_at_1"], "questions"),
        _ratio_row("Recall@3", metrics["recall_at_3"], "questions"),
        _ratio_row("Recall@5", metrics["recall_at_5"], "questions"),
        _ratio_row("Answer accuracy", metrics["answer_accuracy"], "answers"),
        _ratio_row("Groundedness", metrics["groundedness"], "claims"),
        _ratio_row("Hallucination rate", metrics["hallucination_rate"], "answers"),
        _ratio_row("Abstention accuracy", metrics["abstention_accuracy"], "unanswerable questions"),
        "",
        f"- **Mean reciprocal rank**: {metrics['mrr'] if metrics['mrr'] is not None else 'n/a'}",
        f"- **Mean confidence**: {confidence['mean'] if confidence['mean'] is not None else 'n/a'}% "
        f"(correct answers: {confidence['when_correct'] if confidence['when_correct'] is not None else 'n/a'}%, "
        f"other answers: {confidence['when_not_correct'] if confidence['when_not_correct'] is not None else 'n/a'}%)",
        "",
        "## Per-Question Results",
        "",
        "| # | Question | Expected Source | Rank | Verdict | Claims | Supported | Status |",
        "|---|----------|-----------------|------|---------|--------|-----------|--------|",
    ]
    for case in cases:
        if case["answerable"]:
            verdict = case["verdict"] or "-"
        else:
            verdict = "abstained" if case["abstained"] else "answered"
        lines.append(
            f"| {case['index']} | {_cell(case['question'])} | {_cell(case['expected_source'] or 'none (unanswerable)')} | "
            f"{case['rank'] if case['rank'] else '-'} | {verdict} | {case['total_claims']} | {case['supported_claims']} | {case['status']} |"
        )
    failed = [c for c in cases if c["status"] != "evaluated"]
    if failed:
        lines += ["", "## Failed Questions", ""]
        lines += [f"- Question {c['index']}: {_cell(c['error'])}" for c in failed]
    lines += [
        "",
        "## Definitions",
        "",
        "- **Recall@k**: share of answerable questions whose expected source appears in the top k retrieved chunks.",
        "- **Answer accuracy**: share of answerable questions whose generated answer the judge model named above, which is not the generator, marked correct against the reference answer.",
        "- **Groundedness**: share of claims in generated answers that the verifier labelled supported by the retrieved context.",
        "- **Hallucination rate**: share of answers containing at least one claim the verifier labelled unsupported.",
        "- **Abstention accuracy**: share of unanswerable questions where the system declined to answer.",
        "- **Verifier caveat**: groundedness and hallucination rate come from the verifier model, which is the same model as the generator, so they are not an independent check.",
        "",
    ]
    return "\n".join(lines)


async def run_evaluation(hooks: Optional[EvalHooks] = None, dataset: Optional[list[dict]] = None, dataset_info: Optional[dict] = None) -> dict:
    hooks = hooks or EvalHooks()
    dataset = dataset if dataset is not None else load_dataset()
    total = len(dataset)
    models = evaluation_models()
    async with AsyncSessionLocal() as db:
        corpus = await ingest_sample_docs(db)

    results: list[Optional[dict]] = [None] * total
    semaphore = asyncio.Semaphore(CONCURRENCY)
    stop = asyncio.Event()
    completed = 0
    judge_failures: list[JudgeUnavailableError] = []

    async def worker(position: int, item: dict) -> None:
        nonlocal completed
        async with semaphore:
            if stop.is_set():
                return
            if await hooks.cancelled():
                stop.set()
                return
            try:
                results[position] = await _evaluate_item(position + 1, item, hooks.heartbeat)
            except JudgeUnavailableError as exc:
                judge_failures.append(exc)
                stop.set()
                return
            completed += 1
            await hooks.progress(completed, total)

    await hooks.progress(0, total)
    await asyncio.gather(*(worker(position, item) for position, item in enumerate(dataset)))
    if judge_failures:
        raise judge_failures[0]
    if stop.is_set():
        raise EvaluationCancelled()

    cases = [c for c in results if c is not None]
    metrics = {**compute_metrics(cases, corpus), "models": models}
    if metrics["questions_evaluated"] == 0:
        first_error = next((c["error"] for c in cases if c["error"]), "unknown error")
        raise RuntimeError(f"No question could be evaluated. First error: {first_error}")

    generated_at = _now().isoformat()
    return {
        "content": render_report(metrics, cases, generated_at, dataset_info),
        "metrics": metrics,
        "cases": cases,
        "generated_at": generated_at,
    }


class _JobReporter:
    def __init__(self, db: AsyncSession, job_id: str, run_id: Optional[uuid.UUID] = None):
        self.db = db
        self.job_id = job_id
        self.run_id = run_id
        self.lock = asyncio.Lock()
        self.stage = "ingesting"
        self.progress = {"completed": 0, "total": 0}

    async def _publish(self) -> None:
        async with self.lock:
            await set_job_progress(
                self.db,
                self.job_id,
                self.stage,
                {"progress": dict(self.progress), "heartbeat": _now().isoformat()},
            )
            if self.run_id is not None:
                await eval_runs.touch_heartbeat(self.db, self.run_id)

    async def heartbeat(self) -> None:
        await self._publish()

    async def update(self, completed: int, total: int) -> None:
        self.stage = "evaluating"
        self.progress = {"completed": completed, "total": total}
        await self._publish()

    async def cancelled(self) -> bool:
        async with self.lock:
            return await is_job_cancelled(self.db, self.job_id)

    def hooks(self) -> EvalHooks:
        return EvalHooks(progress=self.update, heartbeat=self.heartbeat, cancelled=self.cancelled)


async def _resolve_dataset(db: AsyncSession, run: Optional[EvaluationRun]) -> tuple[list[dict], dict]:
    if run is None or run.dataset_kind != eval_runs.DATASET_CUSTOM:
        return load_dataset(), dict(DEFAULT_DATASET_INFO)
    question_set = await db.get(QuestionSet, run.question_set_id, populate_existing=True) if run.question_set_id is not None else None
    if question_set is None:
        raise ValueError("The question set was deleted before the evaluation could start.")
    items, errors = validate_entries(question_set.questions, sample_sources())
    if errors:
        first = errors[0]
        raise ValueError(f"The question set is no longer valid (row {first['row']}): {first['message']}")
    info = {"kind": eval_runs.DATASET_CUSTOM, "name": question_set.name, "question_set_id": str(question_set.id)}
    return items, info


async def _record_interruption(job_id: str, run_id: Optional[uuid.UUID]) -> None:
    async with AsyncSessionLocal() as db:
        await set_job_error(db, job_id, eval_runs.INTERRUPTED_MESSAGE)
        if run_id is not None:
            await eval_runs.mark_failed(db, run_id, eval_runs.INTERRUPTED_MESSAGE)


async def run_eval_job(job_id: str) -> None:
    run_id: Optional[uuid.UUID] = None
    try:
        async with AsyncSessionLocal() as db:
            run = await eval_runs.get_run_by_job(db, job_id)
            run_id = run.id if run is not None else None
            try:
                if await is_job_cancelled(db, job_id):
                    if run_id is not None:
                        await eval_runs.mark_cancelled(db, run_id)
                    return
                if not settings.groq_api_key:
                    message = "GROQ_API_KEY is not set on the server, so answers cannot be generated or graded."
                    await set_job_error(db, job_id, message)
                    if run_id is not None:
                        await eval_runs.mark_failed(db, run_id, message)
                    return
                if run_id is not None and not await eval_runs.mark_running(db, run_id):
                    return
                await set_job_stage(db, job_id, "ingesting")
                reporter = _JobReporter(db, job_id, run_id)
                await reporter.heartbeat()
                dataset, dataset_info = await _resolve_dataset(db, run)
                report = await run_evaluation(reporter.hooks(), dataset=dataset, dataset_info=dataset_info)
                if await is_job_cancelled(db, job_id):
                    if run_id is not None:
                        await eval_runs.mark_cancelled(db, run_id)
                    return
                stored = {**report, "dataset": dataset_info}
                await set_job_result(db, job_id, stored)
                if run_id is not None:
                    await eval_runs.mark_complete(db, run_id, report["metrics"])
            except EvaluationCancelled:
                if run_id is not None:
                    await eval_runs.mark_cancelled(db, run_id)
                return
            except Exception as exc:
                logger.exception("evaluation run failed", extra={"job_id": job_id})
                try:
                    await db.rollback()
                except Exception:
                    pass
                message = str(exc) or "The evaluation run failed unexpectedly."
                await set_job_error(db, job_id, message)
                if run_id is not None:
                    await eval_runs.mark_failed(db, run_id, message)
    except asyncio.CancelledError:
        await asyncio.shield(_record_interruption(job_id, run_id))
        raise


def _is_stale(job: Job) -> bool:
    if job.status not in ACTIVE_STATUSES:
        return False
    stamp = (job.result or {}).get("heartbeat")
    if not isinstance(stamp, str):
        return False
    try:
        last_seen = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    return _now() - last_seen > STALE_AFTER


async def latest_eval_job(db: AsyncSession) -> Optional[Job]:
    stmt = (
        select(Job)
        .where(Job.session_id.is_(None))
        .order_by(Job.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is not None and _is_stale(job):
        await set_job_error(db, str(job.id), STALE_MESSAGE)
        await db.refresh(job)
        await eval_runs.settle_active_runs(db)
    return job


async def latest_eval_report(db: AsyncSession) -> Optional[dict]:
    custom_jobs = select(EvaluationRun.job_id).where(
        EvaluationRun.dataset_kind == eval_runs.DATASET_CUSTOM,
        EvaluationRun.job_id.is_not(None),
    )
    stmt = (
        select(Job)
        .where(Job.session_id.is_(None), Job.status == "complete", Job.id.not_in(custom_jobs))
        .order_by(Job.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None or not job.result:
        return None
    return job.result


async def _run_cli() -> dict:
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY not set. Add it to backend/.env before running the eval.")

    async def progress(completed: int, total: int) -> None:
        if completed:
            print(f"[{completed}/{total}] questions evaluated")

    try:
        return await run_evaluation(EvalHooks(progress=progress))
    finally:
        await engine.dispose()


def main() -> None:
    try:
        report = asyncio.run(_run_cli())
    except Exception as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)
    REPORT_PATH.write_text(report["content"], encoding="utf-8")
    metrics = report["metrics"]
    for label, key in (("Recall@5", "recall_at_5"), ("Answer accuracy", "answer_accuracy"), ("Groundedness", "groundedness")):
        ratio = metrics[key]
        print(f"{label}: {ratio['count']}/{ratio['total']} ({ratio['pct']}%)" if ratio else f"{label}: no data")
    print(f"Mean MRR: {metrics['mrr']}")
    print(f"Generator model: {metrics['models']['generator']}")
    print(f"Judge model: {metrics['models']['judge']}")
    print(f"Report written to {REPORT_PATH}")


if __name__ == "__main__":
    main()