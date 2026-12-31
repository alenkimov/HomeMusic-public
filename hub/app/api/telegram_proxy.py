"""Internal HTTP proxy from the API process to `hub-worker` for `/api/telegram/*`.

Keeps `aiogram` (+130 MB RSS, ~3.5 s startup) out of the API container while preserving every `/api/telegram/*`
endpoint transparently for the PWA and mobile clients.
"""

from __future__ import annotations

import logging
import os

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/telegram", tags=["telegram"])
ext_router = APIRouter(prefix="/api/ext/v1", tags=["external"])

_FORWARD_REQ_HEADERS = (
    "cookie",
    "authorization",
    "content-type",
    "accept",
    "if-none-match",
    "origin",
    "referer",
    "user-agent",
    "x-forwarded-for",
    "x-forwarded-proto",
    "x-homemusic-account",
    "host",
)
_DROP_RESP_HEADERS = frozenset({
    "content-length",
    "content-encoding",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "x-homemusic-hub",
})


def _worker_base() -> str:
    return os.environ.get("HUB_WORKER_URL", "http://hub-worker:8080").rstrip("/")


async def _proxy_path(request: Request, target_path: str) -> Response:
    url = f"{_worker_base()}{target_path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    headers = {k: v for k, v in request.headers.items() if k.lower() in _FORWARD_REQ_HEADERS}
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=450.0, trust_env=False, follow_redirects=False) as client:
            upstream = await client.request(request.method, url, content=body, headers=headers)
    except httpx.HTTPError as exc:
        log.warning("telegram proxy %s %s failed: %r", request.method, url, exc)
        return JSONResponse({"detail": "Сервис Telegram временно недоступен"}, status_code=502)
    resp = Response(content=upstream.content, status_code=upstream.status_code)
    for k, v in upstream.headers.multi_items():
        if k.lower() not in _DROP_RESP_HEADERS:
            resp.headers.append(k, v)
    return resp


async def _proxy(request: Request, tail: str = "") -> Response:
    suffix = f"/{tail}" if tail else ""
    return await _proxy_path(request, f"/api/telegram{suffix}")


@router.api_route("", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
async def proxy_root(request: Request) -> Response:
    return await _proxy(request)


@router.api_route("/{tail:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
async def proxy_sub(request: Request, tail: str) -> Response:
    return await _proxy(request, tail)


@ext_router.post("/social/send-track", include_in_schema=False)
async def proxy_ext_send_track(request: Request) -> Response:
    return await _proxy_path(request, "/api/ext/v1/social/send-track")
