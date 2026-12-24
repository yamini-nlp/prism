import asyncio
import io
import ipaddress
import logging
import socket
from typing import Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Request, Depends, BackgroundTasks
from pypdf import PdfReader
from sqlalchemy.ext.asyncio import AsyncSession

from core.embedder import chunk_text, embed_and_store
from core.auth import get_current_user, get_session_id
from core.models import User
from core.limiter import limiter
from core.jobs import create_job, set_job_result, set_job_error, set_job_stage, is_job_cancelled
from core.db import get_db, AsyncSessionLocal
from core.errors import AppError, ValidationAppError
from core.config import settings
from core import schemas

router = APIRouter()
logger = logging.getLogger("prism")

MAX_REDIRECTS = 5


def _is_public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


async def resolve_public_url(url: str) -> list[str]:
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValidationAppError("Enter a valid http or https URL.")
    if target.scheme not in ("http", "https") or not target.host:
        raise ValidationAppError("Enter a valid http or https URL.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(target.raw_host.decode("ascii"), None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ValidationAppError("Could not resolve the URL's host name.")
    addresses = list(dict.fromkeys(info[4][0].split("%")[0] for info in infos))
    if not addresses or not all(_is_public_address(address) for address in addresses):
        raise ValidationAppError("URLs pointing to private or local network addresses are not allowed.")
    return addresses


async def ensure_public_url(url: str) -> None:
    await resolve_public_url(url)


async def _fetch_from_address(url: str, address: str) -> tuple[Optional[str], Optional[httpx.Response]]:
    target = httpx.URL(url)
    headers = {"User-Agent": "Mozilla/5.0", "Host": target.netloc.decode("ascii")}
    extensions = {"sni_hostname": target.raw_host.decode("ascii")}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, trust_env=False) as client:
        async with client.stream("GET", target.copy_with(host=address), headers=headers, extensions=extensions) as response:
            location = response.headers.get("location")
            if response.is_redirect and location:
                return urljoin(url, location), None
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > settings.max_upload_size_bytes:
                    raise ValidationAppError("The page at this URL is too large to ingest.")
            content_type = {"content-type": response.headers.get("content-type", "")}
            request = httpx.Request("GET", url)
            return None, httpx.Response(response.status_code, headers=content_type, content=bytes(body), request=request)


async def fetch_url(url: str) -> httpx.Response:
    for _ in range(MAX_REDIRECTS + 1):
        addresses = await resolve_public_url(url)
        for position, address in enumerate(addresses, start=1):
            try:
                redirect, response = await _fetch_from_address(url, address)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if position == len(addresses):
                    raise
        if response is not None:
            return response
        if redirect is not None:
            url = redirect
    raise ValidationAppError("The URL redirected too many times.")


def extract_url_text(response: httpx.Response) -> str:
    content_type = response.headers.get("content-type", "").lower()
    if "application/pdf" in content_type or response.content[:5] == b"%PDF-":
        reader = PdfReader(io.BytesIO(response.content))
        return "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True)


async def process_text(job_id: str, text: str, source: str, session_id: str):
    async with AsyncSessionLocal() as db:
        try:
            if await is_job_cancelled(db, job_id):
                return

            await set_job_stage(db, job_id, "parsing")
            title = text.strip()[:60]

            await set_job_stage(db, job_id, "chunking")
            chunks = chunk_text(text)
            if not chunks:
                await set_job_error(db, job_id, "The text is too short to ingest.")
                return

            await set_job_stage(db, job_id, "embedding")
            count = await embed_and_store(
                db, chunks, source=source, session_id=session_id, source_type="text", title=title,
                should_abort=lambda: is_job_cancelled(db, job_id),
            )

            if await is_job_cancelled(db, job_id):
                return

            await set_job_result(db, job_id, {
                "status": "success",
                "source": source,
                "chunks_created": count,
                "characters": len(text),
                "preview": text[:500] + ("..." if len(text) > 500 else ""),
                "summary_text": text[:12000],
            })
        except AppError as e:
            await db.rollback()
            await set_job_error(db, job_id, e.message)
        except Exception:
            logger.exception("text ingestion failed")
            await db.rollback()
            await set_job_error(db, job_id, "The text could not be processed. Please try again.")


async def process_url(job_id: str, url: str, session_id: str):
    async with AsyncSessionLocal() as db:
        try:
            if await is_job_cancelled(db, job_id):
                return

            await set_job_stage(db, job_id, "parsing")
            response = await fetch_url(url)
            text = await asyncio.to_thread(extract_url_text, response)

            if await is_job_cancelled(db, job_id):
                return

            if len(text.strip()) < 100:
                await set_job_error(db, job_id, "Could not extract sufficient text from URL.")
                return

            await set_job_stage(db, job_id, "chunking")
            chunks = chunk_text(text)

            await set_job_stage(db, job_id, "embedding")
            count = await embed_and_store(
                db, chunks, source=url, session_id=session_id, source_type="url", title=url[:60],
                should_abort=lambda: is_job_cancelled(db, job_id),
            )

            if await is_job_cancelled(db, job_id):
                return

            await set_job_result(db, job_id, {
                "status": "success",
                "source": url,
                "chunks_created": count,
                "characters_extracted": len(text),
                "preview": text[:500] + ("..." if len(text) > 500 else ""),
                "summary_text": text[:12000],
            })
        except httpx.HTTPStatusError as e:
            await db.rollback()
            await set_job_error(db, job_id, f"The page could not be fetched (HTTP {e.response.status_code}).")
        except AppError as e:
            await db.rollback()
            await set_job_error(db, job_id, e.message)
        except Exception:
            logger.exception("url ingestion failed")
            await db.rollback()
            await set_job_error(db, job_id, "The URL could not be fetched or read. Check the address and try again.")


@router.post(
    "/text",
    response_model=schemas.JobAcceptedResponse,
    status_code=202,
    summary="Ingest raw text",
    description="Accept raw text and process it into embedded chunks in the background. Returns a job id for status polling.",
)
@limiter.limit("10/minute")
async def ingest_text(request: Request, background_tasks: BackgroundTasks, body: schemas.TextIngestRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)
    if len(body.text.strip()) < 50:
        raise ValidationAppError("Text is too short to ingest.")
    job_id = await create_job(db, session_id=session_id)
    background_tasks.add_task(process_text, job_id, body.text, body.source, session_id)
    return schemas.JobAcceptedResponse(job_id=job_id)


@router.post(
    "/url",
    response_model=schemas.JobAcceptedResponse,
    status_code=202,
    summary="Ingest a URL",
    description="Fetch a URL, extract its main text content, and process it into embedded chunks in the background. Returns a job id for status polling.",
)
@limiter.limit("10/minute")
async def ingest_url(request: Request, background_tasks: BackgroundTasks, body: schemas.URLIngestRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session_id = get_session_id(current_user)
    job_id = await create_job(db, session_id=session_id)
    background_tasks.add_task(process_url, job_id, body.url, session_id)
    return schemas.JobAcceptedResponse(job_id=job_id)
