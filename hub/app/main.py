"""HomeMusic Hub: combined FastAPI app (API + PWA + in-process job workers) for local dev, tests and OpenAPI spec."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import listen
from app import version as hub_version
from app.api.app_common import ForGood, HubMark, mount_http, start_common, stop_common
from app.api.main_worker import JOB_MODULES, start_worker_tasks
from app.api.routers import ROUTERS
from app.config import get_settings
from app.jobs.queue import WorkerPool
from app.mixes import smart, wave

log = logging.getLogger("app")

__all__ = ["JOB_MODULES", "ForGood", "HubMark", "app", "create_app"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    worker = s.hub_role != "api"
    await start_common(s, sweeping=worker)
    pool = WorkerPool(s.cfg.jobs.workers)
    tasks: list[asyncio.Task] = await start_worker_tasks(pool) if worker else []
    log.info("hub %s (%s) started (%s)", hub_version.version(), hub_version.build()["commit"] or "?", s.hub_role)
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pool.stop()
        await listen.reset()
        await wave.reset()
        await smart.reset()
        await stop_common()


def create_app() -> FastAPI:
    application = FastAPI(
        title="HomeMusic Hub",
        version=hub_version.version(),
        lifespan=lifespan,
        docs_url=None,
        openapi_url=None,
        redoc_url=None,
    )
    mount_http(application, ROUTERS, with_spa=True)
    return application


app = create_app()
