"""Cover-pixel comparison helpers for matching release copies across catalogs."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Awaitable, Callable

from PIL import Image, ImageOps

from app.catalog.cache import cache_get, cache_set
from app.catalog.models import CatalogAlbum
from app.covers import allowed, fetch_cover, kept_path

log = logging.getLogger(__name__)

COVER_TTL_S = 180 * 86400  # a catalog's picture at one address does not change


def pixels(data: bytes) -> bytes:
    """A picture as little as it is compared (`same_picture`): 16×16, its colours."""
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("cover dimensions")
        square = ImageOps.fit(image.convert("RGB"), (16, 16), Image.Resampling.LANCZOS)
        return square.tobytes()


def same_picture(left: bytes | None, right: bytes | None) -> bool:
    """Two covers (`pixels`) that are one picture — however each catalog sized and compressed it."""
    return bool(left and right and len(left) == len(right)
                and sum(abs(x - y) for x, y in zip(left, right, strict=True)) <= 6 * len(left))


async def cover_of(album: CatalogAlbum) -> bytes | None:
    """The release's cover as covers are compared (`pixels`), kept by its address: a pair of releases is compared at
    every look at an artist's page, the picture is fetched once."""
    url = album.cover_small_url or album.cover_url or ""
    if not allowed(url):
        return None
    key = f"cover-pixels:{url}"
    if (kept := await cache_get(key)) is not None:
        return bytes.fromhex(kept)
    data = await fetch_cover(url, max_bytes=2_000_000)
    if not data:  # not had now (the network, the catalog): asked again next time
        return None
    small = await asyncio.to_thread(pixels, data)
    await cache_set(key, small.hex(), COVER_TTL_S)
    return small


async def kept_cover(album: CatalogAlbum) -> bytes | None:
    for url in dict.fromkeys((album.cover_small_url, album.cover_url)):
        if not url or not allowed(url):
            continue
        if cached := await cache_get(f"cover-pixels:{url}"):
            return bytes.fromhex(cached)
        try:
            path = kept_path(url)
            return await asyncio.to_thread(lambda path=path: pixels(path.read_bytes()))
        except (OSError, ValueError) as e:
            log.debug("release_matches: unreadable kept cover %s: %r", url, e)
            continue
    return None


async def same_cover_picture(
    a: CatalogAlbum, b: CatalogAlbum, cover: Callable[[CatalogAlbum], Awaitable[bytes | None]],
) -> bool | None:
    if (a.cover_small_url and a.cover_small_url == b.cover_small_url) or (a.cover_url and a.cover_url == b.cover_url):
        return True
    left_cover, right_cover = await asyncio.gather(cover(a), cover(b))
    if left_cover and right_cover:
        return same_picture(left_cover, right_cover)
    return None
