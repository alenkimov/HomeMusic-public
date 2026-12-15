"""Artist profiles of the catalogs that have no music of their own: kept out of the search, never tied to an artist.

A catalog keeps pages of an artist with no music at all (two «BONES» on Spotify beside the real one, with no release;
«Почти счастье» beside «почтисчастье»). How many releases a profile has of its own (as the main artist: a guest's
appearance or another's release on it is not its own) is known:

- of a profile tied to an artist of the library — for nothing: its page is put together every few days anyway
  (`app.artist_pages`), and what it says is written down (`record`); an empty one is untied by «Наведение порядка»
  (`app.tidy.scan_artists.find_profiles`) and is no longer asked for with the page;
- of one in the search — looked at once, at once and for a short while (`WAIT_S`; what is not answered by then is
  shown this once and kept when it comes), and again only when it is in the search again and its answer is old:
  `RECHECK_DAYS` of one with music, ever longer of an empty one (`AGAIN_DAYS`) — an empty page in the search of
  «Bones» costs a request a year, and nothing if nobody looks for that name.

Neither is gone: the search gives them apart («Показать скрытые»), a profile untied is tied again when it has music.
Any profile may also be hidden from the search by hand («Скрыть из поиска», for the whole server).
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.cache import drop_artist_pages
from app.catalog.models import CatalogAlbum, CatalogNotFound
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.models.artists import ArtistProfileCheck, ArtistRef, HiddenArtistProfile
from app.models.base import utcnow
from app.services import svc

log = logging.getLogger(__name__)

RECHECK_DAYS = 30  # a profile with music: looked at again after this, when it is in the search
AGAIN_DAYS = (30, 90, 180, 365)  # an empty one: after the first, second, third and every later looking in a row
WAIT_S = 2.5  # the search waits for the answers this long
CHECKS = 24  # profiles looked at in one search (in the order given: the ones called as asked first)
_running: dict[str, asyncio.Task[None]] = {}


async def releases_of(ref: str) -> int | None:
    """How many releases of its own the profile has (None: not known — the catalog is away or did not finish)."""

    source, _, id_ = ref.partition(":")
    if source == "sp" and svc.spotify is not None:
        page = await svc.spotify.artist_page(id_)
        if n := own(ref, page.albums):
            return n
        albums, partial, pending = await svc.spotify.discography(id_)
        return None if partial or pending else own(ref, albums)
    if source == "dz" and svc.deezer is not None:
        return own(ref, await svc.deezer.get_artist_albums(id_, everyones=True))
    if source == "ym" and svc.yandex is not None:
        return own(ref, (await svc.yandex.get_artist(id_)).albums)
    return None


def own(ref: str, albums: Iterable[CatalogAlbum]) -> int:
    """How many of the releases are the profile's own: it is their main artist (one with no artist said counts)."""
    return sum(1 for a in albums if (a.artist_refs[0] if a.artist_refs else a.artist_ref) in (ref, None))


def _again(row: ArtistProfileCheck) -> timedelta:
    if row.releases:
        return timedelta(days=RECHECK_DAYS)
    return timedelta(days=AGAIN_DAYS[min(max(row.empty_streak, 1), len(AGAIN_DAYS)) - 1])


async def record(s: AsyncSession, ref: str, releases: int) -> None:
    """What a looking at the profile found: its own releases (an empty one in a row looked at again ever later)."""
    streak = 0
    if not releases:
        streak = (await s.scalar(select(ArtistProfileCheck.empty_streak).where(ArtistProfileCheck.ref == ref)) or 0) + 1
    await s.execute(insert(ArtistProfileCheck).values(ref=ref, releases=releases, checked_at=utcnow(), empty_streak=streak)
                    .on_conflict_do_update(index_elements=["ref"], set_={"releases": releases, "checked_at": utcnow(),
                                                                         "empty_streak": streak}))


async def known_empty(s: AsyncSession, refs: Iterable[str]) -> set[str]:
    """Of `refs`, the ones last found with no music of their own (however long ago)."""
    refs = list(set(refs))
    if not refs:
        return set()
    return set(await s.scalars(select(ArtistProfileCheck.ref).where(
        ArtistProfileCheck.ref.in_(refs), ArtistProfileCheck.releases == 0)))


async def _check(ref: str) -> None:
    try:
        n = await releases_of(ref)
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
        log.info("profiles: %s not looked at: %r", ref, e)
        return
    if n is None:
        return
    async with session_scope() as s:
        await record(s, ref, n)


async def empty(s: AsyncSession, refs: list[str], *, look: bool) -> set[str]:
    """Of `refs`, the profiles with no release of their own. `look`: the ones not looked at lately are looked at
    now (at most `CHECKS`, waiting `WAIT_S`)."""
    refs = list(dict.fromkeys(refs))
    if not refs:
        return set()
    known = {r.ref: r for r in (await s.execute(
        select(ArtistProfileCheck).where(ArtistProfileCheck.ref.in_(refs)))).scalars()}
    if look:
        now = utcnow()
        due = [r for r in refs if r.partition(":")[0] in ("sp", "am", "dz", "ym")
               and (r not in known or known[r].checked_at + _again(known[r]) < now)][:CHECKS]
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


async def tie_profile(s: AsyncSession, artist_id: int, ref: str) -> None:
    """Associate an independently verified profile without moving someone else's profile — never one last found
    with no music of its own (`known_empty`): an empty page is nobody's, and is tied again once it has music."""
    if await known_empty(s, [ref]):
        return
    await s.execute(insert(ArtistRef).values(ref=ref, artist_id=artist_id).on_conflict_do_nothing())
    await drop_artist_pages(s, artist_id)


async def apart_in_a_catalog(s: AsyncSession, pairs: Iterable[tuple[int, int]]) -> set[tuple[int, int]]:
    """The pairs of artists a catalog has as two profiles: each has a profile of it, none the other's. Catalogs do
    split one artist at times — a sign for a person to weigh, not a proof."""

    pairs = list(pairs)
    ids = {i for p in pairs for i in p}
    if not ids:
        return set()
    rows = (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(ArtistRef.artist_id.in_(ids)))).all()
    empty = await known_empty(s, (ref for _, ref in rows))  # an empty page is nobody's: no profile of theirs
    refs: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for artist_id, ref in rows:
        if ref not in empty:
            refs[artist_id][ref.partition(":")[0]].add(ref)
    return {(a, b) for a, b in pairs
            if any(refs[a][src] and refs[b][src] and not (refs[a][src] & refs[b][src]) for src in refs[a])}
