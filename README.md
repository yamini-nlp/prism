<div align="center">

# Prism

A question answering application for your own research documents, with cited answers and claim-by-claim checks against the retrieved text.

[Live demo](https://prism-nine-tau.vercel.app) · [Source](https://github.com/yamini-nlp/prism) · [Architecture](#architecture) · [Evaluation](#evaluation) · [Limitations](#limitations)

[![CI](https://github.com/yamini-nlp/prism/actions/workflows/ci.yml/badge.svg)](https://github.com/yamini-nlp/prism/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11-blue)
![Next.js](https://img.shields.io/badge/Next.js-16-black)
![FastAPI](https://img.shields.io/badge/FastAPI-0.136-teal)
![License](https://img.shields.io/badge/License-MIT-green)

</div>

---

## 🖼️ Screenshots

Captured using the bundled sample documents.

| Workspace | Source Trace |
|---|---|
| ![Cited answer with claim checks](docs/screenshots/workspace.png) | ![Cited passages and scores](docs/screenshots/source-trace.png) |

| Verification | Evaluation |
|---|---|
| ![Claim labels for an answer](docs/screenshots/verification.png) | ![Retrieval benchmark results](docs/screenshots/evaluation.png) |

---

## 🎯 Motivation

A fluent answer is not necessarily a supported one. Prism is meant for students and researchers who want to question a set of documents, see which passages an answer relied on, and see which of its statements those passages do or do not support.

<a id="features"></a>
## ✨ Features

**Building a library**
- Upload PDF, DOCX or TXT files, fetch a URL (HTML or PDF), or paste text. Ingestion runs as a background job with visible stages and cancellation.
- Search, filter, sort and delete documents.

**Asking and checking**
- Streamed answers with numbered citations, using GPT-OSS 120B (default) or GPT-OSS 20B through Groq.
- Claims are labelled supported, uncertain or unsupported, and contradictions with the retrieved sources are marked.
- A confidence score from 0 to 100, derived from claim support and retrieval scores ([formula](CONFIDENCE.md)).
- Saved answers with their citations and claim results.
- Structured summaries: TL;DR, key concepts, methodology, results and limitations.

**Measuring**
- A retrieval benchmark comparing BM25, dense and hybrid search on a bundled question set.
- Claim support, abstention and citation figures computed from your own saved answers.
- An answer-level evaluation harness, run from the command line or API.

| Page | What it is for |
|---|---|
| Dashboard | Activity counts and trends |
| Ingest, Library | Adding and managing documents |
| Paper Summary | A structured brief of one paper or passage |
| Workspace | Asking questions and reading cited answers |
| Source Trace, Verification | Inspecting cited passages and claim results of saved answers |
| Evaluation | Retrieval benchmark and figures from your saved answers |
| Settings | Model, number of passages, password, notifications, data reset |

<a id="architecture"></a>
## 🏗️ Architecture

```mermaid
flowchart TD
    UI[Next.js app] -->|REST and server-sent events| API[FastAPI]
    API --> ING[Ingestion job: parse, chunk, embed]
    ING --> DB[(PostgreSQL + pgvector)]
    API --> SPLIT[Split multi-part questions]
    SPLIT --> DENSE[Dense search]
    SPLIT --> BM25[BM25 search]
    DB --> DENSE
    DB --> BM25
    DENSE --> RRF[Reciprocal rank fusion]
    BM25 --> RRF
    RRF --> RERANK[Cross-encoder reranker, optional]
    RERANK --> CTX[Context assembly]
    CTX --> GEN[Groq: cited answer]
    GEN --> VER[Claim verification]
    VER --> DB
    API -.-> REDIS[(Redis cache)]
```

| Stage | Implementation |
|---|---|
| Chunking | 160 words with 30 words of overlap |
| Embeddings | `all-MiniLM-L6-v2` (384 dimensions) through `fastembed` |
| Candidates | Dense and BM25 each return `top_k × 3`, fused with RRF (`k = 60`) |
| Reranking | `ms-marco-MiniLM-L-6-v2`; on by default in code, off in `render.yaml` |
| Generation | Temperature 0.1, up to 2,048 tokens, default `top_k` of 5 (range 1 to 20) |

**Context assembly.** A question with several parts is split into up to four search queries. If the whole library is at most 2,400 words, every chunk is sent to the model. Otherwise the top results are kept and neighbouring chunks are added while the total stays within 2,400 words. `top_k` is therefore not a strict cap on what the model reads.

| Path | Query splitting and context assembly | Used by |
|---|---|---|
| Answer pipeline | Yes | Workspace, evaluation harness |
| Plain hybrid search | No | `/retrieve/` API, retrieval benchmark |

Claim verification has two steps:

| Step | Method | Applies to |
|---|---|---|
| Lexical screen | Word overlap, with number and negation checks | Every claim |
| Model check | An LLM verdict; "supported" or "contradicted" is accepted only if its quote exists in the passage | Up to 8 claims not settled by the screen |

## 🔧 Engineering notes

- **Accounts and isolation.** Passwords are hashed with bcrypt. Access tokens last 30 minutes and are held in memory. Refresh tokens last 30 days, rotate on use, are stored as hashes on the server and are kept in an httpOnly cookie. Documents, jobs and answers are filtered by user.
- **URL ingestion.** Hosts that resolve to private or local addresses are rejected, the connection is made to the checked address, and each redirect is checked again.
- **Uploads.** File contents are checked against the extension, with a 20 MB default limit.
- **Request handling.** Rate limits on the main write and model routes, request size limits, timeouts outside streaming generation, security headers, request IDs and structured logs.
- **Database.** Alembic migrations run at startup under an advisory lock.
- **Degraded services.** If Redis fails, the request continues without cache. If the verification call fails or times out, the lexical result is kept.
- **Observability.** Optional OpenTelemetry tracing and a token-protected `/metrics` endpoint.

<a id="evaluation"></a>
## 📊 Evaluation

**No evaluation results are committed to this repository, so no accuracy or latency figures are claimed here.** The tooling is included so that results can be produced and checked.

The bundled dataset has 64 questions (50 answerable, 14 unanswerable) over 7 short text documents: 2,908 words, or 25 chunks.

| Tool | Measures | Calls an LLM | Run from |
|---|---|---|---|
| Retrieval benchmark | Recall@1/3/5, MRR, p50 and p95 latency, random-guess baseline | No | Evaluation page |
| Answer harness | Recall, MRR, answer accuracy, groundedness, unsupported-claim rate, abstention accuracy, with 95% Wilson intervals | Yes | CLI or API |

How to read the results:
- The corpus is small, so compare retrieval scores with the random-guess baseline.
- The retrieval benchmark does not cover query splitting or context assembly.
- Answer accuracy is graded by a different model (`qwen/qwen3.8-27b` by default), not by people.
- Groundedness comes from the verifier, which uses the same model as the generator, so it is not an independent check.
- The confidence score has not been calibrated against labelled outcomes.

To run the answer harness (needs PostgreSQL, Redis and a Groq API key; writes `backend/eval/report.md`):

```bash
cd backend
python -m eval.evaluate
```

**Automated tests** (counted on 25 December 2026):

| Suite | Tests |
|---|---|
| Backend (`pytest`) | 298 |
| Frontend unit and component (`vitest`) | 108 |
| End to end (`playwright`, mocked API) | 12 |

These are test counts, not a measure of answer quality. CI also runs `ruff`, `mypy`, ESLint, a TypeScript check and a production build, and requires at least 86% backend coverage on `core` and `routes`, and 95% across the auth, ingest and summary routes.

## 🧰 Tech stack

| Layer | Tools |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript, Tailwind CSS 4, TanStack Query, Zustand, Recharts |
| Backend | Python 3.11, FastAPI, SQLAlchemy (async), Alembic, slowapi |
| Retrieval and models | fastembed, rank-bm25, pgvector, Groq |
| Data | PostgreSQL 16, Redis 7 |
| Delivery | Docker, GitHub Actions, GitHub Container Registry |

## 📁 Project structure

```text
Prism
├── backend/
│   ├── core/          retrieval, generation, verification, auth, jobs
│   ├── routes/        API routers
│   ├── eval/          dataset, sample documents, evaluation harnesses
│   ├── alembic/       database migrations
│   ├── tests/
│   └── main.py
├── frontend/
│   ├── src/app/       pages and auth route handlers
│   ├── src/components/
│   ├── src/lib/       API client, state, queries
│   └── e2e/
├── .github/workflows/
├── CONFIDENCE.md
├── docker-compose.yml
└── render.yaml
```

## 🚀 Getting started

**Prerequisites:** a [Groq API key](https://console.groq.com), and either Docker with Compose, or Python 3.11, Node.js 20.9 or newer, PostgreSQL with pgvector, and Redis. The embedding and reranker models are downloaded during the Docker build, or on first use otherwise.

```bash
git clone https://github.com/yamini-nlp/prism.git
cd prism
cp backend/.env.example .env
cp backend/.env.example backend/.env
```

Set `GROQ_API_KEY` and a long random `JWT_SECRET_KEY` in both files.

**With Docker**

```bash
docker compose up --build
```

The app is at `http://localhost:3000`, the API at `http://localhost:8000` and Jaeger at `http://localhost:16686`.

**Running the application code without Docker**

```bash
docker compose up -d postgres redis
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
OTEL_TRACES_ENABLED=false uvicorn main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | Required for generation, verification and summaries |
| `DATABASE_URL`, `REDIS_URL` | Data stores |
| `JWT_SECRET_KEY` | Token signing |
| `ALLOWED_ORIGINS` | CORS allow-list |
| `RERANKER_ENABLED` | Turns the cross-encoder on or off |
| `EVAL_ADMIN_EMAILS` | Accounts allowed to start evaluation runs (register the account first, then add it) |
| `EVAL_JUDGE_MODEL` | Model that grades evaluation answers |
| `NEXT_PUBLIC_API_URL` | Backend address for the frontend (defaults to `http://localhost:8000`) |

See [`backend/.env.example`](backend/.env.example) for the remaining settings.

## 🔌 API overview

Routes are under `/api/v1` unless shown otherwise. The OpenAPI schema is served at `/openapi.json`.

| Routes | Purpose |
|---|---|
| `/auth/*` | Register, log in, refresh, log out, change password |
| `/upload/`, `/ingest/text`, `/ingest/url` | Add documents |
| `/jobs/{id}` | Job status and cancellation |
| `/documents/`, `/reset/` | List, delete, clear |
| `/retrieve/`, `/generate/`, `/generate/options` | Search and answer |
| `/generations/`, `/verify/`, `/summary/` | History, verification, summaries |
| `/analytics/*` | Summary, answer quality, retrieval benchmark |
| `/question-sets/*`, `/eval-runs/*` | Custom question sets and stored runs |
| `/health`, `/metrics`, `/eval-report*` (no prefix) | Operations and latest evaluation report |

<a id="limitations"></a>
## ⚠️ Limitations

- No benchmark results are published yet.
- Claims that pass the lexical screen are not re-checked by the model, so a claim that reuses the source's words but changes its meaning can be marked supported.
- A "supported" label means supported by the retrieved passages, not that the statement is true.
- Starting evaluation runs, managing question sets and browsing run history have no user interface.
- Vector search is an exact scan and the BM25 index is rebuilt for each search. This has not been load-tested and is unlikely to suit large libraries.
- Ingestion jobs run inside the API process, so a restart interrupts them.
- Scanned or image-only PDFs are not supported (no OCR). Legacy binary `.doc` files are rejected.
- Summaries use only the first 12,000 characters.
- The embedding and reranker models were trained mainly on English text.
- Text from your documents is sent to Groq when you ask a question, verify an answer or request a summary.
- Rate limits and metrics are kept in process memory.
- The refresh token passes through browser JavaScript before it is stored in the httpOnly cookie, so a malicious script in the page could read it.
- There is no password reset, email verification or document sharing between accounts.


---

<div align="center">

Built by [Yamini G](https://github.com/yamini-nlp)

</div>
