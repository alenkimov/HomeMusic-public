"""Looking into the Hub from outside, for whoever keeps it (`DIAG_TOKEN`): its state at a glance, its logs, read-only
queries of its database, a look-through started. What is needed to tell why something is so is asked here, not of
the person running the server.

`Authorization: Bearer <DIAG_TOKEN>`; with no token set there are no such endpoints (404). Every call is logged.
"""

from __future__ import annotations

import hmac
import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import QueuedOut
from app.config import get_settings
from app.db import get_session
from app.schema import Schema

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


def _plain(v: Any) -> Any:
    """A value of the database as JSON says it."""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, memoryview)):
        return f"<{len(bytes(v))} bytes>"
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v


# ---------------------------------------------------------------- the state at a glance


@router.get("/status")
async def status(s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, Any]:
    """The Hub as it is: its version, what it is set to (the AI), its library, its queue of jobs and the latest of
    their failures, «Наведение порядка» (the look-throughs, what waits by kind, «Доверие»)."""
    from app import version
    from app.ai.llm import configured
    from app.models import (
        Album,
        Artist,
        Job,
        RecordingLikeness,
        TidyProposal,
        TidyRun,
        Track,
        TrackFile,
    )
    from app.tidy import ai as tidy_ai
    from app.tidy import autopilot

    cfg = get_settings()
    alembic = (await s.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()

    async def count(model: Any, *where: Any) -> int:
        return int(await s.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    jobs = [{"kind": k, "status": st, "n": n} for k, st, n in (await s.execute(
        select(Job.kind, Job.status, func.count()).group_by(Job.kind, Job.status).order_by(Job.kind, Job.status))).all()]
    failed = [_plain({"id": j.id, "kind": j.kind, "error": (j.last_error or "")[:300], "at": j.updated_at})
              for j in (await s.execute(select(Job).where(Job.status == "failed").order_by(Job.id.desc()).limit(10))).scalars()]
    runs = [_plain({"id": r.id, "started_at": r.started_at, "finished_at": r.finished_at, "found": r.found,
                    "done": r.done})
            for r in (await s.execute(select(TidyRun).order_by(TidyRun.id.desc()).limit(5))).scalars()]
    open_by = [{"kind": k, "by": b, "sure": sure, "n": n} for k, b, sure, n in (await s.execute(
        select(TidyProposal.kind, TidyProposal.by, TidyProposal.sure, func.count())
        .where(TidyProposal.state == "open").group_by(TidyProposal.kind, TidyProposal.by, TidyProposal.sure)
        .order_by(TidyProposal.kind))).all()]
    trust = await autopilot.trust(s)
    return {
        "version": version.version(), **version.build(), "role": cfg.hub_role, "alembic": alembic,
        "ai": {"configured": configured(cfg), "base_url": cfg.llm_base_url, "model": cfg.llm_model,
               "price_in": cfg.llm_price_in, "price_out": cfg.llm_price_out,
               "available": tidy_ai.available(), "spent_month_usd": round(await tidy_ai.spent(s), 4),
               "limit_month_usd": cfg.tidy_ai_usd_month},
        "library": {"tracks": await count(Track), "files": await count(TrackFile), "albums": await count(Album),
                    "artists": await count(Artist, Artist.merged_into_id.is_(None)),
                    "files_compared": await count(TrackFile, TrackFile.compared),
                    "files_with_sound": await count(TrackFile, TrackFile.chroma.is_not(None)),
                    "likeness_pairs": await count(RecordingLikeness)},
        "jobs": jobs, "jobs_failed": failed,
        "tidy": {"runs": runs, "open": open_by, "trust": {"levels": trust.levels}},
    }


# ---------------------------------------------------------------- read-only queries


class SqlIn(Schema):
    sql: str = Field(min_length=1, max_length=20_000)
    limit: int = Field(default=500, ge=1, le=10_000)


@router.post("/sql")
async def sql(body: SqlIn, s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, Any]:
    """A query of the database, read-only (the transaction cannot write), a minute at the most: its columns and rows
    (`limit` at the most; `more`: there were more)."""
    await s.execute(text("SET TRANSACTION READ ONLY"))
    await s.execute(text("SET LOCAL statement_timeout = '60s'"))
    try:
        res = await s.execute(text(body.sql))
    except Exception as e:
        await s.rollback()
        raise HTTPException(400, f"{type(e).__name__}: {str(e).splitlines()[0][:500]}") from e
    if not res.returns_rows:
        await s.rollback()
        return {"columns": [], "rows": [], "more": False}
    columns = list(res.keys())
    rows = res.fetchmany(body.limit + 1)
    await s.rollback()
    return {"columns": columns, "rows": [[_plain(v) for v in r] for r in rows[:body.limit]], "more": len(rows) > body.limit}


# ---------------------------------------------------------------- the logs


@router.get("/logs")
async def logs(process: Literal["api", "worker", "all", "both"] = "both", lines: int = Query(200, ge=1, le=5000),
               level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO", contains: str | None = None,
               since_minutes: int | None = Query(None, ge=1)) -> dict[str, Any]:
    """The latest lines of the Hub's logs (`logs/<role>.log` on the data volume, rotated): of the api, the worker or
    both, from `level` up, with `contains` in them, of the last `since_minutes` — the newest last."""
    import asyncio

    from app.logging_setup import LOG_FILES, log_file

    cfg = get_settings()
    roles = {"both": ("api", "worker", "all"), "api": ("api",), "worker": ("worker",), "all": ("all",)}[process]
    rank = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    least = rank[level]
    since = (datetime.now().astimezone() - timedelta(minutes=since_minutes)) if since_minutes else None
    needle = contains.casefold() if contains else None

    def read() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for role in roles:
            base = log_file(cfg.data_dir, role)
            for k in range(LOG_FILES - 1, -1, -1):  # the oldest file first
                f = base if k == 0 else base.with_name(f"{base.name}.{k}")
                if not f.is_file():
                    continue
                for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        rec = json.loads(raw)
                    except ValueError:
                        continue
                    if rank.get(rec.get("level", "INFO"), 20) < least:
                        continue
                    if needle and needle not in raw.casefold():
                        continue
                    if since is not None:
                        try:
                            if datetime.fromisoformat(rec["ts"]) < since:
                                continue
                        except (KeyError, ValueError):
                            continue
                    rec["process"] = role
                    out.append(rec)
        out.sort(key=lambda r: r.get("ts", ""))
        return out[-lines:]

    found = await asyncio.to_thread(read)
    return {"lines": found, "levels": dict(Counter(r.get("level") for r in found))}


# ---------------------------------------------------------------- doing


@router.get("/timings")
async def timings(reset: bool = False, limit: int = Query(40, ge=1, le=200)) -> dict[str, Any]:
    """How long the Hub takes to answer what the app asks, by kind, the costliest all told first (`app/timings.py`);
    `reset`: told, then counted from now on."""
    from app import timings as t

    out = t.report(limit)
    if reset:
        t.reset()
    return out


@router.post("/tidy/scan")
async def tidy_scan(s: AsyncSession = Depends(get_session, scope="function")) -> QueuedOut:
    """A look-through of «Наведение порядка» queued now (as «Проверить сейчас»)."""
    from app.jobs.queue import notify
    from app.tidy import scan

    queued = await scan.request(s)
    await s.commit()
    notify()
    return QueuedOut(queued=queued)


async def _admin(s: AsyncSession):
    from app.models import User

    user = (await s.execute(select(User).where(User.is_admin).order_by(User.id).limit(1))).scalar_one_or_none()
    if user is None:
        raise HTTPException(409, "Нет администратора")
    return user


@router.post("/tidy/revert/{proposal_id}")
async def tidy_revert(proposal_id: int, reopen: bool = False,
                      s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, Any]:
    """A proposal of «Наведение порядка» taken back (as «Откатить» in the journal), by the admin's hands; `reopen`:
    and asked again («Вернуть на рассмотрение»)."""
    from app.jobs.queue import notify
    from app.models import TidyProposal
    from app.tidy import kinds

    p = await s.get(TidyProposal, proposal_id)
    if p is None:
        raise HTTPException(404, "Нет такого предложения")
    user = await _admin(s)
    try:
        after = await (kinds.review(s, user, p) if reopen else kinds.revert(s, user, p))
    except kinds.Changed as e:
        raise HTTPException(409, str(e)) from e
    if after is not None:
        await after.queue(s, user)
    await s.commit()
    notify()
    return {"reverted": proposal_id, "state": p.state}


@router.post("/tidy/revert-run/{run_id}")
async def tidy_revert_run(run_id: int, s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, Any]:
    """All a look-through did by itself taken back (as «Откатить всю проверку»)."""
    from app.jobs.queue import notify
    from app.tidy import autopilot

    user = await _admin(s)
    back, failed, after = await autopilot.revert_run(s, user, run_id)
    await after.queue(s, user)
    await s.commit()
    notify()
    return {"reverted": back, "failed": failed}


@router.get("/releases/compare")
async def releases_compare(a: str = Query(min_length=3), b: str = Query(min_length=3),
                           s: AsyncSession = Depends(get_session, scope="function")) -> dict[str, Any]:
    """Why two copies of a release are one or two (`catalog.release_matches`): both as their catalogs give them now
    (tracks fetched), what they say of themselves, every pair of their tracks, the covers, and each rule's answer."""
    import asyncio

    from app.catalog import release_matches as rm
    from app.catalog.identity import recording_evidence
    from app.catalog.release_records import get_album
    from app.identity.tracklists import TOLERANCE
    from app.library import artists

    left, right = await asyncio.gather(get_album(a), get_album(b))
    people = await artists.reader_of(s, [left, right])
    covers = await asyncio.gather(rm._cover(left), rm._cover(right))

    async def cover(album):
        return covers[0] if album is left else covers[1]

    def side(x) -> dict[str, Any]:
        return {"ref": x.ref, "title": x.title, "artist": x.artist, "artists": x.artists, "artist_refs": x.artist_refs,
                "type": x.record_type, "date": str(x.release_date), "explicit": x.explicit, "count": rm._count(x),
                "tracks": len(x.tracks or []), "upc": x.upc}

    pairs = []
    for x, y in zip(rm._ordered(left), rm._ordered(right), strict=False):
        e = recording_evidence(x, y, tolerance=TOLERANCE, people=people)
        pairs.append({"a": [x.title, x.duration_s, x.explicit, x.isrc, x.artists or x.artist],
                      "b": [y.title, y.duration_s, y.explicit, y.isrc, y.artists or y.artist],
                      "conflicts": list(e.conflicts), "same_recording": e.same_recording, "delta": e.duration_delta})
    verdict = await rm.same_release(left, right, cover, people)
    veto = rm._veto(left, right, people) or rm._tracklist_veto(left, right, people)
    return {
        "a": side(left), "b": side(right),
        "same_artist": rm._same_artist(left, right, people),
        "veto": [veto.rule, veto.why] if veto else None,
        "same_cover": rm.same_picture(*covers),
        "verdict": {"one": verdict.one, "rule": verdict.rule, "why": verdict.why},
        "track_pairs": pairs,
    }
