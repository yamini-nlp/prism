import asyncio
import io
import socket
import uuid

import httpx
import pytest
from pypdf import PdfWriter
from sqlalchemy import select

from core.config import settings
from core.errors import ValidationAppError
from core.jobs import cancel_job, create_job, get_job
from core.models import Document
from routes import ingest

PUBLIC = "http://93.184.216.34"
LONG_TEXT = "Glacier monitoring records show steady retreat across the northern valley over several decades of observation. " * 3


def serve(monkeypatch, handler):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(ingest.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))


def response_for(content, content_type="text/html"):
    return httpx.Response(200, headers={"content-type": content_type}, content=content, request=httpx.Request("GET", PUBLIC))


async def documents_for(db, session_id):
    return (await db.execute(select(Document).where(Document.session_id == session_id))).scalars().all()


async def session_job(db, name):
    session_id = f"ingest-{name}-{uuid.uuid4().hex[:8]}"
    return session_id, await create_job(db, session_id=session_id)


@pytest.mark.parametrize("url", ["ftp://93.184.216.34/file", "not a url", "http://"])
async def test_only_http_urls_with_a_host_are_accepted(url):
    with pytest.raises(ValidationAppError, match="valid http"):
        await ingest.ensure_public_url(url)


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/"],
)
async def test_private_and_local_addresses_are_blocked(url):
    with pytest.raises(ValidationAppError, match="private or local"):
        await ingest.ensure_public_url(url)


async def test_a_public_address_is_allowed():
    await ingest.ensure_public_url(PUBLIC)


async def test_an_unresolvable_host_is_reported(monkeypatch):
    async def fail(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail)
    with pytest.raises(ValidationAppError, match="resolve"):
        await ingest.ensure_public_url("http://missing.invalid/")


async def test_fetch_follows_a_public_redirect(monkeypatch):
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/end"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"arrived")

    serve(monkeypatch, handler)
    response = await ingest.fetch_url(f"{PUBLIC}/start")
    assert response.status_code == 200
    assert response.content == b"arrived"


async def test_fetch_blocks_a_redirect_to_a_private_address(monkeypatch):
    requested = []

    def handler(request):
        requested.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    serve(monkeypatch, handler)
    with pytest.raises(ValidationAppError, match="private or local"):
        await ingest.fetch_url(PUBLIC)
    assert requested == ["93.184.216.34"]


async def test_fetch_gives_up_after_too_many_redirects(monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(302, headers={"location": "/again"}))
    with pytest.raises(ValidationAppError, match="too many times"):
        await ingest.fetch_url(PUBLIC)


async def test_fetch_rejects_an_oversized_page(monkeypatch):
    monkeypatch.setattr(settings, "max_upload_size_bytes", 10)
    serve(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 11))
    with pytest.raises(ValidationAppError, match="too large"):
        await ingest.fetch_url(PUBLIC)


async def test_fetch_raises_on_an_error_status(monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await ingest.fetch_url(PUBLIC)


def test_html_extraction_drops_page_furniture():
    html = b"<html><header>Menu</header><nav>Links</nav><script>var a=1</script><main>Real content</main><footer>Legal</footer></html>"
    assert ingest.extract_url_text(response_for(html)) == "Real content"


def test_pdf_responses_are_read_as_pdf_even_with_a_wrong_content_type():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    assert ingest.extract_url_text(response_for(buffer.getvalue(), "text/html")) == ""


async def test_process_text_stores_a_document(db_session):
    session_id, job_id = await session_job(db_session, "text-ok")
    await ingest.process_text(job_id, LONG_TEXT, "glacier.txt", session_id)
    job = await get_job(db_session, job_id)
    assert job["status"] == "complete"
    assert job["result"]["chunks_created"] == 1
    assert job["result"]["preview"] == LONG_TEXT
    assert [d.source for d in await documents_for(db_session, session_id)] == ["glacier.txt"]


async def test_process_text_fails_when_there_is_nothing_to_chunk(db_session):
    session_id, job_id = await session_job(db_session, "text-short")
    await ingest.process_text(job_id, "tiny", "tiny.txt", session_id)
    job = await get_job(db_session, job_id)
    assert job["status"] == "failed"
    assert "too short" in job["error"]


async def test_process_text_records_an_embedding_failure(db_session, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("embedding exploded")

    monkeypatch.setattr(ingest, "embed_and_store", boom)
    session_id, job_id = await session_job(db_session, "text-boom")
    await ingest.process_text(job_id, LONG_TEXT, "a.txt", session_id)
    assert (await get_job(db_session, job_id))["error"] == "The text could not be processed. Please try again."


async def test_cancelled_jobs_are_not_processed(db_session, monkeypatch):
    async def never(*args, **kwargs):
        raise AssertionError("a cancelled job must not be processed")

    monkeypatch.setattr(ingest, "fetch_url", never)
    monkeypatch.setattr(ingest, "embed_and_store", never)
    session_id, job_id = await session_job(db_session, "cancelled")
    await cancel_job(db_session, job_id)
    await ingest.process_text(job_id, LONG_TEXT, "a.txt", session_id)
    await ingest.process_url(job_id, PUBLIC, session_id)
    assert (await get_job(db_session, job_id))["status"] == "cancelled"


async def test_process_url_stores_the_extracted_text(db_session, monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=f"<main>{LONG_TEXT}</main>".encode()))
    session_id, job_id = await session_job(db_session, "url-ok")
    await ingest.process_url(job_id, PUBLIC, session_id)
    job = await get_job(db_session, job_id)
    assert job["status"] == "complete"
    assert job["result"]["source"] == PUBLIC
    assert job["result"]["characters_extracted"] == len(LONG_TEXT.strip())
    assert [d.source_type for d in await documents_for(db_session, session_id)] == ["url"]


@pytest.mark.parametrize(
    "name,handler,message",
    [
        ("url-thin", lambda request: httpx.Response(200, content=b"<p>too little</p>"), "sufficient text"),
        ("url-error", lambda request: httpx.Response(404), "404"),
    ],
)
async def test_process_url_records_failures(db_session, monkeypatch, name, handler, message):
    serve(monkeypatch, handler)
    session_id, job_id = await session_job(db_session, name)
    await ingest.process_url(job_id, PUBLIC, session_id)
    job = await get_job(db_session, job_id)
    assert job["status"] == "failed"
    assert message in job["error"]


async def test_url_ingest_of_a_private_address_fails_the_job(client, auth_headers):
    accepted = await client.post("/api/v1/ingest/url", headers=auth_headers, json={"url": "http://127.0.0.1/"})
    assert accepted.status_code == 202
    job = (await client.get(f"/api/v1/jobs/{accepted.json()['job_id']}", headers=auth_headers)).json()
    assert job["status"] == "failed"
    assert "private or local" in job["error"]
