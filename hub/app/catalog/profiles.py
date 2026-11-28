"""Artist profiles of the catalogs that are not shown among the search's artists.

Empty ones by themselves: a catalog keeps pages of an artist with no music at all (two «BONES» on Spotify beside
the real one, with no release). How many releases of its own a profile has is looked once — in the search, at once
and for a short while (`WAIT_S`; what is not answered by then is shown this once and kept when it comes) — and
again after `RECHECK_DAYS`. Any by hand: «Скрыть из поиска» (for the whole server). Neither is gone: the search
gives them apart, «Показать скрытые» shows them.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models import ArtistProfileCheck, HiddenArtistProfile, utcnow

log = logging.getLogger(__name__)

RECHECK_DAYS = 30
WAIT_S = 2.5  # the search waits for the answers this long
CHECKS = 24  # profiles looked at in one search (in the order given: the ones called as asked first)
_running: dict[str, asyncio.Task[None]] = {}


async def releases_of(ref: str) -> int | None:
    """How many releases of its own the profile has (None: not known — the catalog is away or did not finish)."""
    from app.services import svc

    source, _, id_ = ref.partition(":")
    if source == "sp" and svc.spotify is not None:
        page = await svc.spotify.artist_page(id_)
        if page.albums:
            return len(page.albums)
        albums, partial, pending = await svc.spotify.discography(id_)
        return None if partial or pending else len(albums)
    if source == "dz" and svc.deezer is not None:
        return len(await svc.deezer.get_artist_albums(id_, everyones=True))
    if source == "ym" and svc.yandex is not None:
        return len((await svc.yandex.get_artist(id_)).albums)
    return None


async def _check(ref: str) -> None:
    try:
        n = await releases_of(ref)
    except Exception as e:
        log.info("profiles: %s not looked at: %r", ref, e)
        return
    if n is None:
        return
    async with session_scope() as s:
        await s.execute(insert(ArtistProfileCheck).values(ref=ref, releases=n, checked_at=utcnow())
                        .on_conflict_do_update(index_elements=["ref"], set_={"releases": n, "checked_at": utcnow()}))


async def empty(s: AsyncSession, refs: list[str], *, look: bool) -> set[str]:
    """Of `refs`, the profiles with no release of their own. `look`: the ones not looked at lately are looked at
    now (at most `CHECKS`, waiting `WAIT_S`)."""
    refs = list(dict.fromkeys(refs))
    if not refs:
        return set()
    known = {r.ref: r for r in (await s.execute(
        select(ArtistProfileCheck).where(ArtistProfileCheck.ref.in_(refs)))).scalars()}
    if look:
        stale = utcnow() - timedelta(days=RECHECK_DAYS)
        due = [r for r in refs if r.partition(":")[0] in ("sp", "dz", "ym")
               and (r not in known or known[r].checked_at < stale)][:CHECKS]
        jobs = []
        for ref in due:
            if ref not in _running:
                _running[ref] = asyncio.create_task(_check(ref))
                _running[ref].add_done_callback(lambda _t, ref=ref: _running.pop(ref, None))
            jobs.append(_running[ref])
        if jobs:
            await asyncio.wait(jobs, timeout=WAIT_S)
            known = {r.ref: r for r in (await s.execute(
                select(ArtistProfileCheck).where(ArtistProfileCheck.ref.in_(refs))
                .execution_options(populate_existing=True))).scalars()}
    return {ref for ref, row in known.items() if row.releases == 0}


async def hidden(s: AsyncSession, refs: list[str]) -> set[str]:
    if not refs:
        return set()
    return set(await s.scalars(select(HiddenArtistProfile.ref).where(HiddenArtistProfile.ref.in_(refs))))


async def hide(s: AsyncSession, user_id: int, ref: str, name: str, picture_url: str | None) -> None:
    await s.execute(insert(HiddenArtistProfile).values(
        ref=ref, name=name, picture_url=picture_url, hidden_by=user_id, hidden_at=utcnow(),
    ).on_conflict_do_nothing())


async def show(s: AsyncSession, ref: str) -> None:
    row = await s.get(HiddenArtistProfile, ref)
    if row is not None:
        await s.delete(row)


async def listed(s: AsyncSession) -> list[HiddenArtistProfile]:
    return list((await s.execute(select(HiddenArtistProfile).order_by(HiddenArtistProfile.hidden_at.desc()))).scalars())
