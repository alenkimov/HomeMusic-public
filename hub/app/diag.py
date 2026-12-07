"""The Hub looked into by whoever keeps it (the diag endpoints, read by scripts/diag.py): its state at a glance,
read-only queries of its database, its logs, why two copies of a release are one or two. Free-form reports: their
shape is for a person reading them, not for the web."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import version
from app.ai import llm
from app.catalog import release_matches as rm
from app.catalog import release_records
from app.catalog.identity import recording_evidence
from app.config import get_settings
from app.identity.tracklists import TOLERANCE
from app.library import artists
from app.logging_setup import LOG_FILES, log_file
from app.models.artists import Artist
from app.models.library import Album, RecordingLikeness, Track, TrackFile
from app.models.system import Job
from app.models.tidy import TidyProposal, TidyRun
from app.tidy import ai as tidy_ai
from app.tidy import autopilot

# a report read by a person (scripts/diag.py prints it): its shape is whatever tells the most, so it has none fixed
Report = dict[str, Any]
Process = Literal["api", "worker", "all", "both"]
Level = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class BadQuery(Exception):
    """The database refused a query: its words, for whoever asked."""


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


async def status(s: AsyncSession) -> Report:
    """The Hub as it is: its version, what it is set to (the AI), its library, its queue of jobs and the latest of
    their failures, «Наведение порядка» (the look-throughs, what waits by kind, «Доверие»)."""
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
        "ai": {"configured": llm.configured(cfg), "base_url": cfg.llm_base_url, "model": cfg.llm_model,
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


async def query(s: AsyncSession, sql: str, limit: int) -> Report:
    """A query of the database, read-only (the transaction cannot write), a minute at the most: its columns and rows
    (`limit` at the most; `more`: there were more)."""
    await s.execute(text("SET TRANSACTION READ ONLY"))
    await s.execute(text("SET LOCAL statement_timeout = '60s'"))
    try:
        res = await s.execute(text(sql))
    except SQLAlchemyError as e:
        await s.rollback()
        raise BadQuery(f"{type(e).__name__}: {str(e).splitlines()[0][:500]}") from e
    if not res.returns_rows:
        await s.rollback()
        return {"columns": [], "rows": [], "more": False}
    columns = list(res.keys())
    rows = res.fetchmany(limit + 1)
    await s.rollback()
    return {"columns": columns, "rows": [[_plain(v) for v in r] for r in rows[:limit]], "more": len(rows) > limit}


def logs(process: Process, lines: int, level: Level, contains: str | None, since_minutes: int | None) -> Report:
    """The latest lines of the Hub's logs (`logs/<role>.log` on the data volume, rotated): of the api, the worker or
    both, from `level` up, with `contains` in them, of the last `since_minutes` — the newest last. Reads files."""
    cfg = get_settings()
    roles = {"both": ("api", "worker", "all"), "api": ("api",), "worker": ("worker",), "all": ("all",)}[process]
    rank = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    least = rank[level]
    since = (datetime.now().astimezone() - timedelta(minutes=since_minutes)) if since_minutes else None
    needle = contains.casefold() if contains else None

    def parse_record(raw: str) -> Report | None:
        try:
            rec = json.loads(raw)
        except ValueError:
            return None
        return rec if isinstance(rec, dict) else None

    def parse_ts(raw_ts: object) -> datetime | None:
        if not isinstance(raw_ts, str):
            return None
        try:
            return datetime.fromisoformat(raw_ts)
        except ValueError:
            return None

    def read() -> list[Report]:
        out: list[Report] = []
        for role in roles:
            base = log_file(cfg.data_dir, role)
            for k in range(LOG_FILES - 1, -1, -1):  # the oldest file first
                f = base if k == 0 else base.with_name(f"{base.name}.{k}")
                if not f.is_file():
                    continue
                for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    rec = parse_record(raw)
                    if rec is None:
                        continue
                    if rank.get(rec.get("level", "INFO"), 20) < least:
                        continue
                    if needle and needle not in raw.casefold():
                        continue
                    if since is not None:
                        ts = parse_ts(rec.get("ts"))
                        if ts is None or ts < since:
                            continue
                    rec["process"] = role
                    out.append(rec)
        out.sort(key=lambda r: r.get("ts", ""))
        return out[-lines:]

    found = read()
    return {"lines": found, "levels": dict(Counter(r.get("level") for r in found))}


async def compare_releases(s: AsyncSession, a: str, b: str) -> Report:
    """Why two copies of a release are one or two (`catalog.release_matches`): both as their catalogs give them now
    (tracks fetched), what they say of themselves, every pair of their tracks, the covers, and each rule's answer."""
    left, right = await asyncio.gather(release_records.get_album(a), release_records.get_album(b))
    people = await artists.reader_of(s, [left, right])
    covers = await asyncio.gather(rm.cover_of(left), rm.cover_of(right))

    async def cover(album):
        return covers[0] if album is left else covers[1]

    def side(x) -> Report:
        return {"ref": x.ref, "title": x.title, "artist": x.artist, "artists": x.artists, "artist_refs": x.artist_refs,
                "type": x.record_type, "date": str(x.release_date), "explicit": x.explicit, "count": rm.track_count(x),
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
