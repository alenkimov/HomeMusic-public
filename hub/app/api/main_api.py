"""API-only FastAPI entrypoint (`uvicorn app.api.main_api:app`).

Serves all HTTP endpoints (with `/api/telegram/*` proxied to `hub-worker`) without importing `aiogram`,
`JOB_MODULES`, or background worker loops. Keeps `yt_dlp` for online streaming.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import listen
from app import version as hub_version
from app.api.app_common import mount_http, start_common, stop_common
from app.api.core_routers import CORE_ROUTERS, TELEGRAM_ROUTER_INDEX
from app.api.telegram_proxy import ext_router as external_telegram_proxy_router
from app.api.telegram_proxy import router as telegram_proxy_router
from app.config import get_settings
from app.mixes import smart, wave

log = logging.getLogger("app")

API_ROUTERS = (
    *CORE_ROUTERS[:TELEGRAM_ROUTER_INDEX],
    telegram_proxy_router,
    *CORE_ROUTERS[TELEGRAM_ROUTER_INDEX:],
    external_telegram_proxy_router,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    await start_common(s, sweeping=False)
    log.info("hub %s (%s) started (%s)", hub_version.version(), hub_version.build()["commit"] or "?", s.hub_role)
    try:
        yield
    finally:
        await listen.reset()
        await wave.reset()
        await smart.reset()
        await stop_common()


def create_api_app() -> FastAPI:
    application = FastAPI(
        title="HomeMusic Hub",
        version=hub_version.version(),
        lifespan=lifespan,
        docs_url=None,
        openapi_url=None,
        redoc_url=None,
    )
    mount_http(application, API_ROUTERS, with_spa=True)
    return application


app = create_api_app()
