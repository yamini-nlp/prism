import asyncio

import pytest

import main


async def _drive_lifespan(application):
    inbox: asyncio.Queue = asyncio.Queue()
    sent: list[dict] = []

    async def receive():
        return await inbox.get()

    async def send(message):
        sent.append(message)

    task = asyncio.create_task(application({"type": "lifespan"}, receive, send))
    await inbox.put({"type": "lifespan.startup"})
    for _ in range(100):
        if sent:
            break
        await asyncio.sleep(0.01)
    startup_reply = sent[0] if sent else None
    await inbox.put({"type": "lifespan.shutdown"})
    await asyncio.wait_for(task, timeout=5)
    return startup_reply, sent


def test_app_uses_a_lifespan_and_no_deprecated_event_handlers():
    assert main.app.router.on_startup == []
    assert main.app.router.on_shutdown == []
    assert main.app.router.lifespan_context is main.lifespan


async def test_lifespan_migrates_before_warming_models(monkeypatch):
    order: list[str] = []

    async def fake_migrate():
        order.append("migrate")

    async def fake_warm():
        order.append("warm")

    monkeypatch.setattr(main, "apply_database_migrations", fake_migrate)
    monkeypatch.setattr(main, "_warm_ml_models_background", fake_warm)
    async with main.lifespan(main.app):
        await asyncio.sleep(0)
        assert order == ["migrate", "warm"]


async def test_failed_migration_aborts_startup_without_warming_models(monkeypatch):
    warmed: list[str] = []

    async def failing():
        raise RuntimeError("connection refused")

    async def fake_warm():
        warmed.append("warm")

    monkeypatch.setattr(main, "_run_startup_migrations", failing)
    monkeypatch.setattr(main, "_warm_ml_models_background", fake_warm)
    with pytest.raises(main.MigrationError):
        async with main.lifespan(main.app):
            pass
    await asyncio.sleep(0)
    assert warmed == []


async def test_shutdown_cancels_a_warmup_that_is_still_running(monkeypatch):
    state = {"started": False, "cancelled": False}

    async def fake_migrate():
        return None

    async def slow_warm():
        state["started"] = True
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr(main, "apply_database_migrations", fake_migrate)
    monkeypatch.setattr(main, "_warm_ml_models_background", slow_warm)
    async with main.lifespan(main.app):
        await asyncio.sleep(0.05)
        assert state["started"] is True
    assert state["cancelled"] is True


async def test_asgi_lifespan_protocol_completes_through_the_middleware_stack(monkeypatch):
    calls: list[str] = []

    async def fake_migrate():
        calls.append("migrate")

    async def fake_warm():
        calls.append("warm")

    monkeypatch.setattr(main, "apply_database_migrations", fake_migrate)
    monkeypatch.setattr(main, "_warm_ml_models_background", fake_warm)
    startup_reply, sent = await _drive_lifespan(main.app)
    assert startup_reply == {"type": "lifespan.startup.complete"}
    assert sent[-1] == {"type": "lifespan.shutdown.complete"}
    assert calls == ["migrate", "warm"]
