"""The wide picture over an artist's page.

The catalog has an artist's square photo and nothing else; Last.fm gives no pictures at all. YouTube Music has a
wide one over every artist's page — the Hub talks to it already for the radios of the mixes (mixes/sources.py), so
no key is needed. It is found by the artist's name, and a name is not an artist: the picture is taken only from a
page of exactly that name that has something of the artist's on it — a song or a release the catalog knows them by
(`theirs`; an artist the catalog knows nothing of is taken by the name alone). What is found — or that nothing was — is kept
(`artist_banners`): the picture itself, on the Hub, so it opens at once, without the network, and whatever Google
answers the listener's address with. Nothing found is looked for again after `RETRY_DAYS`.

YouTube Music is asked the way its own site asks: it may change that, and then there are no pictures — the page
shows the round photo as before.
"""

from __future__ import annotations

import asyncio
import io
import logging
import secrets
from datetime import timedelta

from PIL import Image
from sqlalchemy import select

from app.catalog.external_profiles import (
    ARTISTS_PARAMS,
    TRIED,
    YTM_BROWSE_URL,
    artists_found,
    find_ytm_channel,
    page_of,
    remember_ytm,
    theirs,
)
from app.catalog.models import CatalogArtist
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.models.artists import ArtistBanner
from app.models.base import utcnow
from app.net import make_client

log = logging.getLogger(__name__)

__all__ = [
    "ARTISTS_PARAMS",
    "RETRY_DAYS",
    "TRIED",
    "WIDTH",
    "YTM_BROWSE_URL",
    "artists_found",
    "find",
    "image_of",
    "page_of",
    "theirs",
    "url_of",
]

RETRY_DAYS = 7
WIDTH = 1920  # the widest it is kept: a page is no wider

_tasks: dict[str, asyncio.Task] = {}


def _wide(pics: list[dict]) -> dict | None:
    """The widest picture not wider than a page needs — and wide it must be: a square one is the photo again."""
    wide = [p for p in pics if p.get("height") and p["width"] / p["height"] >= 1.8]
    fit = [p for p in wide if p["width"] <= WIDTH]
    return max(fit, key=lambda p: p["width"]) if fit else (min(wide, key=lambda p: p["width"]) if wide else None)


def _jpeg(data: bytes) -> bytes:
    im = Image.open(io.BytesIO(data)).convert("RGB")
    if im.width > WIDTH:
        im = im.resize((WIDTH, round(im.height * WIDTH / im.width)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=86, optimize=True)
    return out.getvalue()


async def _find_with_channel(artist: CatalogArtist, titles: list[str]) -> tuple[bytes | None, tuple[str, str] | None]:
    async with make_client(timeout=20) as c:
        hit = await find_ytm_channel(artist, titles, client=c, raise_on_empty=True, pick_pic=_wide)
        if hit is None:
            return None, None
        bid, name, pic = hit
        if pic is None:
            return None, (bid, name)
        img = await c.get(pic["url"])
        img.raise_for_status()
        return await asyncio.to_thread(_jpeg, img.content), (bid, name)


async def find(artist: CatalogArtist, titles: list[str]) -> bytes | None:
    """The artist's wide picture from YouTube Music, as a JPEG; None: no page that is surely theirs has one.
    `titles`: what the catalog knows the artist by — their popular tracks, their releases."""
    image, _ = await _find_with_channel(artist, titles)
    return image


async def _look(artist: CatalogArtist, titles: list[str]) -> None:
    try:
        image, channel = await _find_with_channel(artist, titles)
    except (*EXTERNAL_ERRORS, ValueError) as e:  # YouTube Music did not answer: asked again the next time the page opens
        log.info("banner of %s (%r): %r", artist.ref, artist.name, e)
        return
    if channel is not None:
        await remember_ytm(artist.ref, channel[0], channel[1])
    async with session_scope() as s:
        row = await s.get(ArtistBanner, artist.ref)
        if row is None:
            row = ArtistBanner(artist_ref=artist.ref)
            s.add(row)
        row.image, row.key, row.checked_at = image, secrets.token_hex(4) if image else None, utcnow()
    log.info("banner of %s (%r): %s", artist.ref, artist.name, "kept" if image else "none")


async def url_of(artist: CatalogArtist, titles: list[str], wait_s: float = 3.0) -> str | None:
    """The address of the artist's wide picture; None: there is none (yet). The first asking looks for it — the
    page waits `wait_s` for that, no longer; what comes later is there the next time."""
    async with session_scope() as s:
        row = (await s.execute(select(ArtistBanner.key, ArtistBanner.checked_at)
                               .where(ArtistBanner.artist_ref == artist.ref))).first()
    if row is not None and (row.key or utcnow() - row.checked_at < timedelta(days=RETRY_DAYS)):
        return f"/api/catalog/artist/{artist.ref}/banner?v={row.key}" if row.key else None
    task = _tasks.get(artist.ref)
    if task is None or task.done():
        task = _tasks[artist.ref] = asyncio.create_task(_look(artist, titles), name=f"banner:{artist.ref}")
        task.add_done_callback(lambda _t, ref=artist.ref: _tasks.pop(ref, None))
    try:
        await asyncio.wait_for(asyncio.shield(task), wait_s)
    except TimeoutError:
        return None
    async with session_scope() as s:
        key = (await s.execute(select(ArtistBanner.key).where(ArtistBanner.artist_ref == artist.ref))).scalar_one_or_none()
    return f"/api/catalog/artist/{artist.ref}/banner?v={key}" if key else None


async def image_of(ref: str) -> bytes | None:
    async with session_scope() as s:
        return (await s.execute(select(ArtistBanner.image).where(ArtistBanner.artist_ref == ref))).scalar_one_or_none()
