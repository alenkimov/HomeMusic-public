"""Looking into the Hub from outside, for whoever keeps it (`DIAG_TOKEN`): its state at a glance, its logs, read-only
queries of its database, a look-through started. What is needed to tell why something is so is asked here, not of
the person running the server.

`Authorization: Bearer <DIAG_TOKEN>`; with no token set there are no such endpoints (404). Every call is logged.
"""

from __future__ import annotations

import asyncio
import hmac
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, diag
from app import timings as t
from app.api.schemas.common import QueuedOut
from app.config import get_settings
from app.db import get_session
from app.jobs.queue import notify
from app.models.accounts import User
from app.models.tidy import TidyProposal
from app.schema import Schema
from app.tidy import autopilot, kinds, outcome, scan

log = logging.getLogger(__name__)


def access(request: Request) -> None:
    token = get_settings().diag_token
    if not token:
        raise HTTPException(404, "Not Found")
    said = request.headers.get("authorization", "")
    if not hmac.compare_digest(said.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Нужен токен диагностики")
    log.info("diag: %s %s", request.method, request.url.path)


# not the web's API: free-form reports for scripts/diag.py, left out of the OpenAPI the web is typed by
router = APIRouter(prefix="/api/diag", tags=["diag"], dependencies=[Depends(access)], include_in_schema=False)


# ---------------------------------------------------------------- the state at a glance


@router.get("/status")
async def status(s: AsyncSession = Depends(get_session, scope="function")) -> diag.Report:
    return await diag.status(s)


# ---------------------------------------------------------------- read-only queries


class SqlIn(Schema):
    sql: str = Field(min_length=1, max_length=20_000)
    limit: int = Field(default=500, ge=1, le=10_000)


@router.post("/sql")
async def sql(body: SqlIn, s: AsyncSession = Depends(get_session, scope="function")) -> diag.Report:
    try:
        return await diag.query(s, body.sql, body.limit)
    except diag.BadQuery as e:
        raise HTTPException(400, str(e)) from e


# ---------------------------------------------------------------- the logs


@router.get("/logs")
async def logs(process: diag.Process = "both", lines: int = Query(200, ge=1, le=5000),
               level: diag.Level = "INFO", contains: str | None = None,
               since_minutes: int | None = Query(None, ge=1)) -> diag.Report:
    return await asyncio.to_thread(diag.logs, process, lines, level, contains, since_minutes)


# ---------------------------------------------------------------- doing


@router.get("/timings")
async def timings(reset: bool = False, limit: int = Query(40, ge=1, le=200)) -> diag.Report:
    """How long the Hub takes to answer what the app asks, by kind, the costliest all told first (`app/timings.py`);
    `reset`: told, then counted from now on."""

    out = t.report(limit)
    if reset:
        t.reset()
    return out


@router.post("/tidy/scan")
async def tidy_scan(s: AsyncSession = Depends(get_session, scope="function")) -> QueuedOut:
    """A look-through of «Наведение порядка» queued now (as «Проверить сейчас»)."""

    queued = await scan.request(s)
    await s.commit()
    notify()
    return QueuedOut(queued=queued)


async def _admin(s: AsyncSession) -> User:
    user = await accounts.first_admin(s)
    if user is None:
        raise HTTPException(409, "Нет администратора")
    return user


@router.post("/tidy/revert/{proposal_id}")
async def tidy_revert(proposal_id: int, reopen: bool = False,
                      s: AsyncSession = Depends(get_session, scope="function")) -> diag.Report:
    """A proposal of «Наведение порядка» taken back (as «Откатить» in the journal), by the admin's hands; `reopen`:
    and asked again («Вернуть на рассмотрение»)."""

    p = await s.get(TidyProposal, proposal_id)
    if p is None:
        raise HTTPException(404, "Нет такого предложения")
    user = await _admin(s)
    try:
        after = await (kinds.review(s, user, p) if reopen else kinds.revert(s, user, p))
    except outcome.Changed as e:
        raise HTTPException(409, str(e)) from e
    if after is not None:
        await after.queue(s, user)
    await s.commit()
    notify()
    return {"reverted": proposal_id, "state": p.state}


@router.post("/tidy/revert-run/{run_id}")
async def tidy_revert_run(run_id: int, s: AsyncSession = Depends(get_session, scope="function")) -> diag.Report:
    """All a look-through did by itself taken back (as «Откатить всю проверку»)."""

    user = await _admin(s)
    back, failed, after = await autopilot.revert_run(s, user, run_id)
    await after.queue(s, user)
    await s.commit()
    notify()
    return {"reverted": back, "failed": failed}


@router.get("/releases/compare")
async def releases_compare(a: str = Query(min_length=3), b: str = Query(min_length=3),
                           s: AsyncSession = Depends(get_session, scope="function")) -> diag.Report:
    return await diag.compare_releases(s, a, b)
