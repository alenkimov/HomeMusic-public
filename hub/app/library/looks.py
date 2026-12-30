"""How an artist looks: the round photo and the wide picture over their page, as the listeners chose them.

By itself an artist is shown with the photo of the catalog's record their page is of, and with the wide picture
the Hub finds for that record (app/catalog/banners.py). Both are guesses: a catalog keeps a photo with every record
of the artist, and the wide picture is found by a name — another spelling gives another picture, and a namesake's
page may answer. So either can be chosen (`ArtistLook`, one row an artist, for everyone on the server):

* the photo — of one of the catalog's records of the artist, the cover of an album of theirs here, or a picture
  of one's own;
* the wide picture — the one found by one of the artist's spellings, none at all (the page opens with the round
  photo), or a picture of one's own.

A picture chosen is kept on the Hub (the bytes), so the page opens without the network; a photo of a catalog's
record is the catalog's own address. Nothing chosen: as it was by itself.
"""

from __future__ import annotations

import asyncio
import io
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from typing import Any, Literal
from urllib.parse import quote

from PIL import Image, ImageOps
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, covers
from app.catalog import banners
from app.catalog.banners import WIDTH
from app.catalog.models import CatalogArtist, CatalogNotFound, split_ref
from app.errors import EXTERNAL_ERRORS
from app.library import artists
from app.models.artists import AlbumArtist, Artist, ArtistLook, ArtistName, ArtistRef, TrackArtist
from app.models.base import utcnow
from app.models.catalog import CatalogCache
from app.models.library import Album, Track
from app.services import svc

log = logging.getLogger(__name__)

PHOTO_PX = 640  # a round photo is small wherever it is shown
FOUND_FOR_S = 3600  # a wide picture found for a spelling is kept in memory this long, for the window that offers it
FOUND_MAX = 64
PHOTO_SOURCE_RANK: dict[str, int] = {"sp": 0, "am": 1, "ym": 2, "dz": 3}

_found: OrderedDict[tuple[int, str], tuple[float, bytes | None]] = OrderedDict()


def rank_photo_refs(refs: Iterable[str]) -> list[str]:
    return sorted(refs, key=lambda r: PHOTO_SOURCE_RANK.get(r.partition(":")[0], 4))


def _usable_photo(url: str | None) -> str | None:
    return url if url and not covers.is_placeholder_url(url) else None


def _photo_pair(a: CatalogArtist | None) -> tuple[str, str] | None:
    if a is None:
        return None
    large = _usable_photo(a.picture_url)
    small = _usable_photo(a.picture_small_url)
    if large and small:
        return large, small
    if one := large or small:
        return one, one
    return None


async def _kept_artist_cards(s: AsyncSession, artist_id: int) -> dict[str, CatalogArtist]:
    rows = (
        await s.execute(
            select(ArtistRef.ref, ArtistRef.page_json["artist"])
            .where(ArtistRef.artist_id == artist_id)
            .order_by(ArtistRef.tied_at, ArtistRef.ref)
        )
    ).all()
    cards: dict[str, CatalogArtist] = {}
    for ref, artist_json in rows:
        if (c := kept_card(artist_json)) is not None:
            cards[ref] = c
    return cards


async def of(s: AsyncSession, artist_id: int) -> ArtistLook | None:
    return await s.get(ArtistLook, artist_id)


async def image(s: AsyncSession, artist_id: int, which: Literal["photo", "banner"]) -> bytes | None:
    """The picture chosen for the artist, read alone (the images are not loaded with their row)."""
    column = ArtistLook.photo_image if which == "photo" else ArtistLook.banner_image
    return (await s.execute(select(column).where(ArtistLook.artist_id == artist_id))).scalar_one_or_none()


async def profile_card(ref: str | None) -> CatalogArtist | None:
    """The catalog's own card of a record (kept by the catalog's client); None: the catalog is away, or knows it no more."""

    if not ref:
        return None
    try:
        src, id_ = split_ref(ref)
        if src == "dz":
            return None
        if src == "sp" and svc.spotify is not None:
            return (await svc.spotify.artist_page(id_)).artist
        if src in ("ym", "am"):
            return (await svc.artist_page(ref)).artist
        return None
    except (CatalogNotFound, *EXTERNAL_ERRORS, ValueError) as e:
        log.debug("profile_card %s unavailable: %r", ref, e)
        return None


async def spotify_photos(s: AsyncSession) -> dict[str, str]:
    """Cover fallbacks for library lists from profiles already linked and read."""

    rows = await s.execute(
        select(ArtistName.key, CatalogCache.payload_json)
        .join(ArtistRef, ArtistRef.artist_id == ArtistName.artist_id)
        .join(CatalogCache, CatalogCache.key == "sp:artist:" + func.substr(ArtistRef.ref, 4))
        .where(ArtistRef.ref.like("sp:%"))
        .order_by(ArtistRef.tied_at)
    )
    photos = {}
    for name, value in rows:
        a = (value.get("v") or {}).get("artist") or {}
        if url := a.get("picture_small_url") or a.get("picture_url"):
            photos.setdefault(name, url)
    return photos


async def _album_cover(s: AsyncSession, artist_id: int) -> str | None:
    album_id = (await s.execute(
        select(Album.id).join(AlbumArtist, AlbumArtist.album_id == Album.id)
        .where(AlbumArtist.artist_id == artist_id, Album.cover_path.is_not(None)).order_by(Album.id.desc()).limit(1))).scalar_one_or_none()
    return f"/api/library/albums/{album_id}/cover" if album_id else None


async def photo(s: AsyncSession, artist: Artist, look: ArtistLook | None = None, *, chosen_only: bool = False,
                cached_profiles: Mapping[str, CatalogArtist] | None = None) -> tuple[str, str] | None:
    """The artist's photo — (large, small) addresses — as chosen; where nothing was chosen (and not `chosen_only`):
    the photo of the first record a catalog keeps of them, else the cover of an album of theirs here.
    Passing cached profiles limits photo selection to local data, for artist pickers."""
    return await _photo(s, artist, look or await of(s, artist.id), chosen_only=chosen_only,
                        cached_profiles=cached_profiles)


async def _photo(s: AsyncSession, artist: Artist, look: ArtistLook | None, *, chosen_only: bool,
                 cached_profiles: Mapping[str, CatalogArtist] | None) -> tuple[str, str] | None:
    local_cards: dict[str, CatalogArtist] | None = None

    async def card(ref: str) -> CatalogArtist | None:
        nonlocal local_cards
        if cached_profiles is not None:
            return cached_profiles.get(ref)
        if local_cards is None:
            local_cards = await _kept_artist_cards(s, artist.id)
        if (c := local_cards.get(ref)) is not None and _photo_pair(c) is not None:
            return c
        return await profile_card(ref)

    choice = look.photo_choice if look else None
    if choice == "own" and look is not None and look.photo_key:
        url = f"/api/artists/{artist.id}/photo?v={look.photo_key}"
        return url, url
    if choice == "album":
        url = await _album_cover(s, artist.id)
        if url:
            return url, url
    if choice and choice.startswith("profile:"):
        if pair := _photo_pair(await card(choice.partition(":")[2])):
            return pair
    if chosen_only:
        return None
    refs = await artists.profiles(s, artist.id) if cached_profiles is None else cached_profiles
    for ref in rank_photo_refs(refs):
        if pair := _photo_pair(await card(ref)):
            return pair
    url = await _album_cover(s, artist.id)
    return (url, url) if url else None


def kept_card(raw: object) -> CatalogArtist | None:
    """The catalog's card of an artist as a record of theirs keeps it (`ArtistRef.page_json["artist"]`); None: none
    kept, or kept in a shape the card no longer has."""
    if not raw:
        return None
    try:
        return CatalogArtist.model_validate(raw)
    except ValidationError:
        return None


async def kept_photos(s: AsyncSession, artist_ids: Iterable[int | None]) -> dict[int, str]:
    """The small photos of these artists, of what the Hub keeps — no catalog is asked: for lists of many, asked
    often. An artist with none is left out."""
    ids = {i for i in artist_ids if i}
    if not ids:
        return {}
    people = list(await s.scalars(select(Artist).where(Artist.id.in_(ids))))
    chosen = {look.artist_id: look for look in await s.scalars(select(ArtistLook).where(ArtistLook.artist_id.in_(ids)))}
    cards: dict[int, dict[str, CatalogArtist]] = {i: {} for i in ids}
    ref_rows = (
        await s.execute(
            select(ArtistRef.artist_id, ArtistRef.ref, ArtistRef.page_json["artist"])
            .where(ArtistRef.artist_id.in_(ids))
            .order_by(ArtistRef.tied_at, ArtistRef.ref)
        )
    ).all()
    for artist_id, ref, artist_json in ref_rows:
        if (c := kept_card(artist_json)) is not None:
            cards[artist_id][ref] = c
    out = {}
    for a in people:
        if found := await _photo(s, a, chosen.get(a.id), chosen_only=False, cached_profiles=cards[a.id]):
            out[a.id] = found[1]
    return out


def banner(artist_id: int, look: ArtistLook | None) -> tuple[bool, str | None]:
    """(a choice was made, the address of the wide picture chosen — None: none is to be shown)."""
    if look is None or not look.banner_choice:
        return False, None
    if look.banner_choice == "none" or not look.banner_key:
        return True, None
    return True, f"/api/artists/{artist_id}/banner?v={look.banner_key}"


async def _titles(s: AsyncSession, artist: Artist) -> list[str]:
    """What the artist is known by — the songs and releases of every record a catalog keeps of them, and the tracks
    of theirs here: a page that carries any of it is theirs, not a namesake's."""

    out: list[str] = list((await s.execute(
        select(Track.title).join(TrackArtist, TrackArtist.track_id == Track.id).where(TrackArtist.artist_id == artist.id).limit(200))).scalars())
    for ref in await artists.profiles(s, artist.id):
        try:
            src, _ = split_ref(ref)
            if src != "sp":
                continue
            page = await svc.artist_page(ref)
            out += [t.title for t in page.top_tracks] + [a.title for a in page.albums]
        except (CatalogNotFound, *EXTERNAL_ERRORS, ValueError) as e:  # a record the catalog does not give just now says nothing
            log.debug("artist titles %s unavailable: %r", ref, e)
            continue
    return out


async def spellings(s: AsyncSession, artist: Artist) -> list[str]:
    spelt = (await s.execute(select(ArtistName.name).where(ArtistName.artist_id == artist.id).order_by(ArtistName.id))).scalars().all()
    out: list[str] = []
    for n in (artist.name, *spelt):
        if artists.key(n) not in {artists.key(x) for x in out}:
            out.append(n)
    return out


async def found_banner(s: AsyncSession, artist: Artist, name: str) -> bytes | None:
    """The wide picture found for the artist asked by this spelling of theirs (None: none). Kept in memory a while."""

    if artists.key(name) not in {artists.key(n) for n in await spellings(s, artist)}:
        return None
    k = (artist.id, artists.key(name))
    now = time.monotonic()
    hit = _found.get(k)
    if hit and now - hit[0] < FOUND_FOR_S:
        _found.move_to_end(k)
        return hit[1]
    asked = CatalogArtist(ref=f"hub:{artist.id}", source="dz", id=str(artist.id), name=name)
    image = await banners.find(asked, await _titles(s, artist))
    for old_k in [ok for ok, (ts, _) in _found.items() if now - ts >= FOUND_FOR_S]:
        _found.pop(old_k, None)
    _found[k] = (now, image)
    _found.move_to_end(k)
    while len(_found) > FOUND_MAX:
        _found.popitem(last=False)
    return image


async def options(s: AsyncSession, artist: Artist) -> dict[str, Any]:
    """What the window offers: every photo and every wide picture the artist may be shown with, and which is chosen."""
    look = await of(s, artist.id)
    refs = await artists.profiles(s, artist.id)
    local_cards = await _kept_artist_cards(s, artist.id)
    source_notes = {"dz": "Deezer", "sp": "Spotify", "ym": "Яндекс Музыка", "am": "Apple Music"}
    photos: list[dict[str, Any]] = []
    for i, ref in enumerate(rank_photo_refs(refs)):
        a = local_cards.get(ref)
        if a is None or _photo_pair(a) is None:
            a = await profile_card(ref)
        if a is not None and (pair := _photo_pair(a)):
            photos.append({
                "choice": f"profile:{ref}",
                "label": f"профиль {i + 1}",
                "note": source_notes.get(a.source, "каталог"),
                "url": pair[1],
            })
    album = await _album_cover(s, artist.id)
    if album:
        photos.append({"choice": "album", "label": "обложка альбома", "note": "из библиотеки", "url": album})
    if look is not None and look.photo_key:
        photos.append({"choice": "own", "label": "своё", "note": "загружено", "url": f"/api/artists/{artist.id}/photo?v={look.photo_key}"})
    banners_ = [{"choice": f"name:{n}", "label": n, "note": "найдена по этому имени", "url": f"/api/artists/{artist.id}/banner-found?name={quote(n)}"}
                for n in await spellings(s, artist)]
    for ref in refs:
        if ref.startswith("sp:"):
            a = local_cards[ref] if ref in local_cards else await profile_card(ref)
            if a and a.banner_url:
                banners_.insert(0, {"choice": f"profile:{ref}", "label": "Spotify", "note": "", "url": a.banner_url})
    if look is not None and look.banner_choice == "own" and look.banner_key:
        banners_.append({"choice": "own", "label": "своя", "note": "загружена", "url": f"/api/artists/{artist.id}/banner?v={look.banner_key}"})
    return {"id": artist.id, "name": artist.name,
            "photo": look.photo_choice if look else None, "banner": look.banner_choice if look else None,
            "photos": photos, "banners": banners_}


def _jpeg(data: bytes, max_px: int) -> bytes:
    try:
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError("Это не картинка") from e
    if max(im.size) > max_px:
        im.thumbnail((max_px, max_px))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=88, optimize=True)
    return out.getvalue()


async def _row(s: AsyncSession, artist: Artist) -> ArtistLook:
    look = await of(s, artist.id)
    if look is None:
        look = ArtistLook(artist_id=artist.id)
        s.add(look)
    return look


async def choose_photo(s: AsyncSession, user_id: int | None, artist: Artist, choice: str | None, image: bytes | None = None) -> None:
    """The artist's photo: `profile:<ref>` (a record of theirs), `album`, `own` (with the picture), or None — as by itself."""
    look = await _row(s, artist)
    was = look.photo_choice
    if choice == "own":
        if image is not None:
            look.photo_image, look.photo_key = await asyncio.to_thread(_jpeg, image, PHOTO_PX), secrets.token_hex(4)
        elif not look.photo_key:
            raise ValueError("Сначала загрузите картинку")
    elif choice and choice.startswith("profile:"):
        if choice.partition(":")[2] not in await artists.profiles(s, artist.id):
            raise ValueError("У исполнителя нет такого профиля в каталоге")
    elif choice not in (None, "album"):
        raise ValueError("Неизвестный вариант")
    look.photo_choice, look.at, look.by = choice, utcnow(), user_id
    audit.record_edit(s, "artist", artist.id, {"photo": [was, choice]}, user_id=user_id)
    await s.flush()


async def choose_banner(s: AsyncSession, user_id: int | None, artist: Artist, choice: str | None, image: bytes | None = None) -> None:
    """The wide picture over the artist's page: `name:<spelling>` (the one found by it), `none`, `own` (with the
    picture), or None — the one the Hub finds by itself."""

    spotify_banner = None
    if choice and choice.startswith("profile:"):
        ref = choice.partition(":")[2]
        a = await profile_card(ref) if ref.startswith("sp:") and ref in await artists.profiles(s, artist.id) else None
        if a is None or not a.banner_url or not (spotify_banner := await covers.fetch_cover(a.banner_url, max_bytes=8_000_000)):
            raise ValueError("Обложка Spotify недоступна")
    look = await _row(s, artist)
    was = look.banner_choice
    if choice == "own":
        if image is not None:
            look.banner_image, look.banner_key = await asyncio.to_thread(_jpeg, image, WIDTH), secrets.token_hex(4)
        elif look.banner_choice != "own" or not look.banner_key:
            raise ValueError("Сначала загрузите картинку")
    elif spotify_banner is not None:
        look.banner_image = await asyncio.to_thread(_jpeg, spotify_banner, WIDTH)
        look.banner_key = secrets.token_hex(4)
    elif choice and choice.startswith("name:"):
        found = await found_banner(s, artist, choice.partition(":")[2])
        if found is None:
            raise ValueError("По этому имени обложка не нашлась")
        look.banner_image, look.banner_key = found, secrets.token_hex(4)
    elif choice in (None, "none"):
        look.banner_image, look.banner_key = None, None
    else:
        raise ValueError("Неизвестный вариант")
    look.banner_choice, look.at, look.by = choice, utcnow(), user_id
    audit.record_edit(s, "artist", artist.id, {"banner": [was, choice]}, user_id=user_id)
    await s.flush()
