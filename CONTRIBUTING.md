# Contributing

## One-time local setup (macOS)

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install pre-commit
cd ..
pre-commit install
pre-commit install --hook-type pre-push
```

This installs two automatic checks:

- On every `git commit`, Ruff lints and auto-fixes the backend code. If Ruff changes a file, the commit stops; review the change, `git add` it and commit again.
- On every `git push`, the import integrity check runs. It stops the push if a backend module cannot be imported, or if a test imports a name or patches a target that no longer exists.

The push hook uses `backend/.venv`, so create the virtual environment at that path.

## Run the checks by hand

```bash
cd backend
source .venv/bin/activate
ruff check .
mypy .
python scripts/check_integrity.py
pytest
```

`pytest` needs Postgres with the pgvector extension and Redis running. Use the same settings as CI:

```bash
export DATABASE_URL=postgresql+asyncpg://prism:prism@localhost:5432/prism_test
export REDIS_URL=redis://localhost:6379/1
export ENVIRONMENT=development GROQ_API_KEY=test-groq-key JWT_SECRET_KEY=test-jwt-secret-key-for-ci-only OTEL_TRACES_ENABLED=false
```

Frontend:

```bash
cd frontend
npm ci
npm run lint
npx tsc --noEmit
npm run test
npm run build
```

## Require green CI before anything reaches main

Do this once on GitHub so a broken change cannot be merged:

1. Open the repository, then **Settings**, then **Rules**, then **Rulesets**, then **New ruleset**, then **New branch ruleset**.
2. Name it `protect-main`, set **Enforcement status** to **Active**, and under **Target branches** choose **Include default branch**.
3. Turn on **Require a pull request before merging**.
4. Turn on **Require status checks to pass**, then add these checks: `backend-tests`, `frontend-checks` and `frontend-tests`. A check only appears in the search box after it has run at least once.
5. Turn on **Block force pushes**.
6. Click **Create**.

From then on, work on a branch, open a pull request, and merge only when all checks are green. If you are the only contributor and need an emergency direct push, add yourself under **Bypass list** in the same ruleset.