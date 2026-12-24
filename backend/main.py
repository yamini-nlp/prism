import hmac
import time
import uuid
import re
import asyncio
import contextlib
from pathlib import Path
from datetime import datetime
from typing import AsyncIterator, Optional
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import APIRouter, FastAPI, Depends, Request, Query, Response, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from routes import upload, ingest, retrieve, generate, generations, summary, verify, analytics, question_sets, eval_runs as eval_runs_routes, auth as auth_routes
from core import embedder, eval_control
from core.embedder import warm_models
from core.auth import get_current_user, get_session_id
from core.models import User
from core.limiter import limiter
from core.jobs import get_job, cancel_job, job_belongs_to_session
from core.db import get_db, engine
from core.config import settings, METRICS_TOKEN_MIN_LENGTH
from core.security import decode_token
from core.logging_config import setup_logging, log_request
from core.metrics import record_request, generate_prometheus_metrics
from core.tracing import setup_tracing
from core.errors import AppError, NotFoundError, register_exception_handlers
from core.eval_guard import describe_eval_access
from eval import evaluate as eval_module

API_VERSION = "1.0.0"

MIGRATION_ADVISORY_LOCK_ID = 7274301001
MIN_REDACTED_SECRET_LENGTH = 3
_URL_CREDENTIALS_RE = re.compile(r"://[^/\s@]*@")

NO_TIMEOUT_PATH_PREFIXES = ("/api/v1/generate",)

openapi_tags = [
    {"name": "auth", "description": "Account registration, login, token refresh, and session identity."},
    {"name": "upload", "description": "Upload documents (PDF, DOCX, TXT) for asynchronous ingestion."},
    {"name": "ingest", "description": "Ingest raw text or a URL for asynchronous processing into the knowledge base."},
    {"name": "retrieve", "description": "Hybrid dense and lexical retrieval over ingested document chunks."},
    {"name": "generate", "description": "Streamed, retrieval-augmented answer generation with citations."},
    {"name": "generations", "description": "Persisted chat history and claim-level grounding results for the authenticated user."},
    {"name": "summary", "description": "Structured summarization of a research document."},
    {"name": "verify", "description": "Claim-level grounding verification of a generated answer against context."},
    {"name": "jobs", "description": "Status polling for background ingestion jobs."},
    {"name": "documents", "description": "Listing and resetting of ingested documents for a session."},
    {"name": "analytics", "description": "Aggregate, read-only analytics computed from existing session and operational data."},
    {"name": "question-sets", "description": "Owner-only custom question sets for the evaluation harness."},
    {"name": "eval-runs", "description": "Stored evaluation runs, trends, and the external scheduled-evaluation trigger."},
    {"name": "operational", "description": "Unversioned operational endpoints: health, metrics, and evaluation reports."},
]

@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await apply_database_migrations()
    warmup_task = asyncio.create_task(_warm_ml_models_background())
    scheduler_task: Optional[asyncio.Task] = None
    if settings.eval_schedule_enabled:
        scheduler_task = asyncio.create_task(eval_control.run_scheduler_loop())
    try:
        yield
    finally:
        warmup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await warmup_task
        if scheduler_task is not None:
            scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler_task


app = FastAPI(
    title="Prism Backend",
    version=API_VERSION,
    description="Prism is a retrieval-augmented research intelligence API providing document ingestion, hybrid retrieval, grounded generation, summarization, and claim verification.",
    contact={"name": "Prism Team", "url": "https://prism-nine-tau.vercel.app"},
    openapi_tags=openapi_tags,
    lifespan=lifespan,
)
app.state.limiter = limiter

register_exception_handlers(app)

logger = setup_logging()

setup_tracing(app)

allowed_origins = settings.allowed_origins_list

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=settings.allowed_origin_regex,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Session-Id"],
    expose_headers=["X-Request-ID", "X-Total-Count", "X-Has-More", "X-Next-Cursor"],
)


def _origin_is_allowed(origin: str) -> bool:
    if origin in allowed_origins:
        return True
    if settings.allowed_origin_regex and re.fullmatch(settings.allowed_origin_regex, origin):
        return True
    return False


def _safe_error_response(request: Request, status_code: int, code: str, message: str) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    response = JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "request_id": request_id, "details": None}},
    )
    origin = request.headers.get("origin")
    if origin and _origin_is_allowed(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Vary"] = "Origin"
    return response


class CoreMiddleware:
    def __init__(self, app, max_body_bytes: int, timeout_seconds: float):
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.timeout_seconds = timeout_seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        path = scope.get("path", "")
        is_streaming_route = path.startswith(NO_TIMEOUT_PATH_PREFIXES)

        headers = dict(scope.get("headers") or [])
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_body_bytes:
                    response = _safe_error_response(
                        Request(scope),
                        413,
                        "payload_too_large",
                        "Request body exceeds the maximum allowed size.",
                    )
                    await response(scope, receive, send)
                    return
            except ValueError:
                pass

        received_bytes = 0

        async def limited_receive():
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_body_bytes:
                    raise AppError("Request body exceeds the maximum allowed size.", code="payload_too_large", status_code=413)
            return message

        start = time.perf_counter()
        status_holder = {"status_code": 500, "started": False, "finished_at": None}
        response_started = asyncio.Event()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status_code"] = message["status"]
                status_holder["started"] = True
                response_started.set()
                extra_headers = [
                    (b"strict-transport-security", b"max-age=63072000; includeSubDomains; preload"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'"),
                    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
                    (b"x-request-id", request_id.encode("latin-1")),
                ]
                message = {**message, "headers": list(message.get("headers", [])) + extra_headers}
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                status_holder["finished_at"] = time.perf_counter()

        app_task = None
        try:
            if is_streaming_route:
                await self.app(scope, limited_receive, send_wrapper)
            else:
                app_task = asyncio.create_task(self.app(scope, limited_receive, send_wrapper))
                started_task = asyncio.create_task(response_started.wait())
                try:
                    done, _ = await asyncio.wait(
                        {app_task, started_task}, timeout=self.timeout_seconds, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    started_task.cancel()
                if not done:
                    app_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await app_task
                    if not status_holder["started"]:
                        response = _safe_error_response(Request(scope), 504, "request_timeout", "The request timed out.")
                        await response(scope, receive, send_wrapper)
                else:
                    await app_task
        except Exception:
            logger.exception("unhandled exception in CoreMiddleware")
            if not status_holder["started"]:
                response = _safe_error_response(Request(scope), 500, "internal_error", "An unexpected error occurred.")
                await response(scope, receive, send_wrapper)
        finally:
            if app_task is not None and not app_task.done():
                app_task.cancel()
            finished_at = status_holder["finished_at"] or time.perf_counter()
            latency_ms = round((finished_at - start) * 1000, 2)
            route = path
            matched_route = scope.get("route")
            metric_label = getattr(matched_route, "path", None) or "unmatched"
            session_id = headers.get(b"x-session-id")
            session_id = session_id.decode("latin-1") if session_id else None
            try:
                user_id = _extract_user_id_from_headers(headers)
                record_request(metric_label, latency_ms, status_holder["status_code"])
                log_request(
                    logger,
                    request_id=request_id,
                    route=route,
                    latency_ms=latency_ms,
                    status_code=status_holder["status_code"],
                    session_id=session_id,
                    user_id=user_id,
                )
            except Exception:
                logger.exception("observability logging failed")


def _extract_user_id_from_headers(headers: dict) -> Optional[str]:
    auth_header = headers.get(b"authorization")
    if auth_header:
        auth_header = auth_header.decode("latin-1")
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
            payload = decode_token(token)
            if payload and payload.get("type") == "access" and payload.get("sub"):
                return payload["sub"]
    return None


app.add_middleware(
    CoreMiddleware,
    max_body_bytes=settings.max_request_body_bytes,
    timeout_seconds=settings.request_timeout_seconds,
)


class MigrationError(RuntimeError):
    pass


def _alembic_config() -> AlembicConfig:
    backend_dir = Path(__file__).resolve().parent
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    return alembic_cfg


def _run_migrations_sync() -> None:
    command.upgrade(_alembic_config(), "head")


def _redact(message: str) -> str:
    redacted = message
    secrets = [settings.database_url]
    try:
        password = make_url(settings.database_url).password
    except Exception:
        password = None
    if password and len(password) >= MIN_REDACTED_SECRET_LENGTH:
        secrets.append(password)
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***")
    redacted = _URL_CREDENTIALS_RE.sub("://***@", redacted)
    return " ".join(redacted.split())[:600]


def _migration_failure_message(reason: str) -> str:
    return (
        f"Startup aborted: database migrations failed. Reason: {reason}. "
        "The application will not start until this is fixed. The startup check only upgrades the schema and never deletes data. "
        "What to do: (1) confirm DATABASE_URL points to the correct, reachable database; "
        "(2) from the backend folder run 'alembic upgrade head' to see the full error; "
        "(3) if this database already has the tables but was created before migrations were introduced, run 'alembic stamp head' once and restart; "
        "(4) if the database is slow to wake up, raise MIGRATION_TIMEOUT_SECONDS."
    )


async def _current_and_head_revisions(connection) -> tuple[Optional[str], Optional[str]]:
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    current = await connection.run_sync(lambda sync_conn: MigrationContext.configure(sync_conn).get_current_revision())
    return current, head


async def _run_startup_migrations() -> str:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": MIGRATION_ADVISORY_LOCK_ID})
        current, head = await _current_and_head_revisions(connection)
        if current == head:
            return f"schema already at revision {head}; nothing to apply"
        await asyncio.to_thread(_run_migrations_sync)
        return f"schema upgraded from {current or 'empty database'} to {head}"


async def apply_database_migrations() -> None:
    timeout = settings.migration_timeout_seconds
    try:
        outcome = await asyncio.wait_for(_run_startup_migrations(), timeout=timeout)
    except asyncio.TimeoutError:
        reason = f"timed out after {timeout:g} seconds"
    except Exception as exc:
        reason = _redact(f"{exc.__class__.__name__}: {exc}")
    else:
        logger.info(f"Database migrations checked: {outcome}")
        return
    logger.critical(f"Database migration failed on startup: {reason}")
    raise MigrationError(_migration_failure_message(reason))


async def _warm_ml_models_background() -> None:
    try:
        await asyncio.wait_for(warm_models(), timeout=120)
    except asyncio.TimeoutError:
        logger.error("Model warmup timed out after 120s; models will load lazily on first request instead.")
    except Exception as exc:
        logger.error(f"Model warmup failed on startup: {exc}")


api_v1 = APIRouter()

api_v1.include_router(auth_routes.router, prefix="/auth", tags=["auth"])
api_v1.include_router(upload.router,   prefix="/upload",   tags=["upload"])
api_v1.include_router(ingest.router,   prefix="/ingest",   tags=["ingest"])
api_v1.include_router(retrieve.router, prefix="/retrieve", tags=["retrieve"])
api_v1.include_router(generate.router, prefix="/generate", tags=["generate"])
api_v1.include_router(generations.router, prefix="/generations", tags=["generations"])
api_v1.include_router(summary.router,  prefix="/summary",  tags=["summary"])
api_v1.include_router(verify.router,   prefix="/verify",   tags=["verify"])
api_v1.include_router(analytics.router, prefix="/analytics", tags=["analytics"])
api_v1.include_router(question_sets.router, prefix="/question-sets", tags=["question-sets"])
api_v1.include_router(eval_runs_routes.router, prefix="/eval-runs", tags=["eval-runs"])


@api_v1.get(
    "/jobs/{job_id}",
    tags=["jobs"],
    summary="Get background job status",
    description="Poll the status of a background ingestion job (upload, text ingest, or URL ingest) by job id.",
)
async def get_job_status(job_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)
    owned = await job_belongs_to_session(db, job_id, session_id)
    if not owned:
        raise NotFoundError("Job not found", details={"job_id": job_id})
    job = await get_job(db, job_id)
    if job is None:
        raise NotFoundError("Job not found", details={"job_id": job_id})
    return job


@api_v1.delete(
    "/jobs/{job_id}",
    tags=["jobs"],
    summary="Cancel a background job",
    description="Cancel a background ingestion job (upload, text ingest, or URL ingest) by job id if it has not already reached a terminal state.",
)
async def cancel_job_status(job_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)
    owned = await job_belongs_to_session(db, job_id, session_id)
    if not owned:
        raise NotFoundError("Job not found", details={"job_id": job_id})
    job = await cancel_job(db, job_id)
    if job is None:
        raise NotFoundError("Job not found", details={"job_id": job_id})
    return job


@api_v1.get(
    "/documents/",
    tags=["documents"],
    summary="List ingested documents",
    description="List documents ingested for the current session, ordered by ingestion time. Supports full-text search, filtering, sorting, and pagination via query parameters; with no query parameters supplied it returns the full unfiltered list as before.",
)
async def get_documents(
    response: Response,
    q: Optional[str] = Query(None, description="Full-text search over document title and content"),
    source_type: Optional[str] = Query(None, description="Filter by document source/type"),
    status: Optional[str] = Query(None, description="Filter by document status"),
    date_from: Optional[datetime] = Query(None, description="Only include documents ingested on or after this timestamp"),
    date_to: Optional[datetime] = Query(None, description="Only include documents ingested on or before this timestamp"),
    sort_by: str = Query("ingested_at", description="Field to sort by: title, ingested_at, updated_at, chunk_count, size_bytes"),
    sort_dir: str = Query("asc", description="Sort direction: asc or desc"),
    limit: Optional[int] = Query(None, ge=1, le=200, description="Maximum number of documents to return"),
    offset: int = Query(0, ge=0, description="Number of documents to skip"),
    cursor: Optional[str] = Query(None, description="Opaque pagination cursor, alternative to offset"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    session_id = get_session_id(current_user)
    has_query_params = any(
        v is not None
        for v in (q, source_type, status, date_from, date_to, limit, cursor)
    ) or sort_by != "ingested_at" or sort_dir != "asc" or offset != 0

    if not has_query_params:
        return await embedder.get_documents(db, session_id)

    result = await embedder.list_documents(
        db,
        session_id,
        q=q,
        source_type=source_type,
        status=status,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
    response.headers["X-Total-Count"] = str(result["total"])
    response.headers["X-Has-More"] = "true" if result["has_more"] else "false"
    if result["next_cursor"]:
        response.headers["X-Next-Cursor"] = result["next_cursor"]
    return result["items"]


@api_v1.delete(
    "/documents/{document_id}",
    tags=["documents"],
    summary="Delete a single document",
    description="Delete one ingested document and its chunks, scoped to the current session, without affecting other documents.",
)
async def delete_document(document_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await embedder.delete_document(db, get_session_id(current_user), document_id)
    return {"status": "deleted", "document_id": document_id}


@api_v1.delete(
    "/reset/",
    tags=["documents"],
    summary="Reset session documents",
    description="Delete all ingested documents and chunks for the current session.",
)
async def reset(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await embedder.reset_storage(db, get_session_id(current_user))
    return {"status": "reset complete"}


app.include_router(api_v1, prefix="/api/v1")


@app.get(
    "/health",
    tags=["operational"],
    summary="Health check",
    description="Liveness probe for the Prism backend service.",
)
def health():
    return {"status": "ok"}


@app.get(
    "/metrics",
    tags=["operational"],
    summary="Service metrics",
    description="Aggregate request and cache metrics collected since process start, in Prometheus text exposition format. Authenticate with the header 'Authorization: Bearer <METRICS_TOKEN>'.",
)
def metrics(request: Request):
    token = settings.metrics_token_clean
    if len(token) < METRICS_TOKEN_MIN_LENGTH:
        raise NotFoundError("Metrics are not enabled.")
    supplied = request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied.encode("utf-8"), f"Bearer {token}".encode("utf-8")):
        raise AppError("A valid metrics token is required.", code="unauthorized", status_code=401)
    return PlainTextResponse(generate_prometheus_metrics(), media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get(
    "/eval-report",
    tags=["operational"],
    summary="Evaluation report",
    description="Return the most recent completed evaluation run.",
)
async def get_eval_report(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    report = await eval_module.latest_eval_report(db)
    if report is None:
        raise NotFoundError("No evaluation has completed yet. Start one with POST /eval-report/run.")
    return report


@app.get(
    "/eval-report/status",
    tags=["operational"],
    summary="Latest evaluation run status",
    description="Return the status and progress of the most recent evaluation run.",
)
async def get_eval_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    access = await describe_eval_access(db, current_user)
    job = await eval_module.latest_eval_job(db)
    if job is None:
        return {"job": None, "access": access}
    progress = (job.result or {}).get("progress") if job.status in eval_module.ACTIVE_STATUSES else None
    return {"job": {"job_id": str(job.id), "status": job.status, "error": job.error, "progress": progress}, "access": access}


@app.post(
    "/eval-report/run",
    tags=["operational"],
    status_code=202,
    summary="Run the evaluation harness",
    description="Start the evaluation as a background job, or return the job that is already running. Restricted to accounts listed in EVAL_ADMIN_EMAILS, with a per-user hourly limit and a rolling 24-hour cap.",
)
async def run_eval_report(background_tasks: BackgroundTasks, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    started = await eval_control.start_manual_run(db, current_user)
    if started.already_running:
        return {"job_id": started.job_id}
    logger.info(f"evaluation run {started.job_id} started by user {current_user.id}", extra={"user_id": str(current_user.id)})
    background_tasks.add_task(eval_module.run_eval_job, started.job_id)
    return {"job_id": started.job_id}
