import asyncio
import uuid

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

import main
from core.config import settings
from core.models import Base

SECRET = "s3cr3t-Passw0rd"


class RecordingLogger:
    def __init__(self):
        self.critical_messages = []
        self.info_messages = []

    def critical(self, message, *args, **kwargs):
        self.critical_messages.append(message)

    def info(self, message, *args, **kwargs):
        self.info_messages.append(message)


@pytest.fixture
def recorder(monkeypatch):
    recording = RecordingLogger()
    monkeypatch.setattr(main, "logger", recording)
    return recording


async def test_failed_migration_aborts_startup_with_an_actionable_message(monkeypatch, recorder):
    async def failing():
        raise RuntimeError(f"connection to postgresql+asyncpg://prism:{SECRET}@db.internal:5432/prism refused")

    monkeypatch.setattr(main, "_run_startup_migrations", failing)
    with pytest.raises(main.MigrationError) as excinfo:
        await main.apply_database_migrations()
    message = str(excinfo.value)
    assert "alembic upgrade head" in message
    assert "DATABASE_URL" in message
    assert "RuntimeError" in message
    assert SECRET not in message
    assert recorder.critical_messages
    assert SECRET not in recorder.critical_messages[0]


async def test_migration_timeout_aborts_startup(monkeypatch, recorder):
    async def hanging():
        await asyncio.sleep(5)

    monkeypatch.setattr(main, "_run_startup_migrations", hanging)
    monkeypatch.setattr(settings, "migration_timeout_seconds", 0.05)
    with pytest.raises(main.MigrationError) as excinfo:
        await main.apply_database_migrations()
    assert "timed out" in str(excinfo.value)
    assert "MIGRATION_TIMEOUT_SECONDS" in str(excinfo.value)


async def test_successful_migration_lets_startup_continue(monkeypatch, recorder):
    async def fine():
        return "schema already at revision 0004; nothing to apply"

    monkeypatch.setattr(main, "_run_startup_migrations", fine)
    await main.apply_database_migrations()
    assert recorder.critical_messages == []
    assert any("nothing to apply" in m for m in recorder.info_messages)


def test_redaction_hides_the_database_url_and_password(monkeypatch):
    url = f"postgresql+asyncpg://prism:{SECRET}@db.internal:5432/prism"
    monkeypatch.setattr(settings, "database_url", url)
    redacted = main._redact(f"failed for {url} and again with password {SECRET} via postgresql://u:{SECRET}@h/db")
    assert SECRET not in redacted
    assert url not in redacted
    assert "prism:" not in redacted


@pytest.fixture
async def scratch_database(monkeypatch):
    base = make_url(settings.database_url)
    name = f"prism_mig_{uuid.uuid4().hex[:10]}"
    admin = create_async_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:
        await admin.dispose()
        pytest.skip(f"cannot create a scratch database: {exc.__class__.__name__}")
    scratch_url = base.set(database=name).render_as_string(hide_password=False)
    scratch_engine = create_async_engine(scratch_url, pool_pre_ping=True)
    monkeypatch.setattr(settings, "database_url", scratch_url)
    monkeypatch.setattr(main, "engine", scratch_engine)
    try:
        yield scratch_engine
    finally:
        await scratch_engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


async def test_fresh_database_is_migrated_once_and_then_skipped(scratch_database, recorder):
    try:
        first = await main._run_startup_migrations()
    except Exception as exc:
        pytest.skip(f"database does not allow the pgvector extension: {exc.__class__.__name__}")
    assert "upgraded" in first
    async with scratch_database.connect() as conn:
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        tables = {r[0] for r in await conn.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'"))}
    assert version == ScriptDirectory.from_config(main._alembic_config()).get_current_head()
    assert {"users", "documents", "generations", "verifications"} <= tables

    second = await main._run_startup_migrations()
    assert "nothing to apply" in second

    await main.apply_database_migrations()
    assert recorder.critical_messages == []


async def test_unmigratable_database_blocks_startup_and_keeps_its_data(scratch_database, recorder):
    try:
        async with scratch_database.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("INSERT INTO users (id, email, created_at) VALUES (gen_random_uuid(), 'keep@example.com', now())"))
    except Exception as exc:
        pytest.skip(f"cannot prepare legacy schema: {exc.__class__.__name__}")

    with pytest.raises(main.MigrationError) as excinfo:
        await main.apply_database_migrations()
    assert "alembic stamp head" in str(excinfo.value)
    assert recorder.critical_messages

    async with scratch_database.connect() as conn:
        remaining = (await conn.execute(text("SELECT count(*) FROM users WHERE email='keep@example.com'"))).scalar()
    assert remaining == 1
