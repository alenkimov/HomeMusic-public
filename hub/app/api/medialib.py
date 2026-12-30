"""The Navidrome library as the user's player sees it: artists, albums, «Любимое», covers — the web app shows them
from here (`web/src/pages/Home.tsx`, `MediaLibrary.tsx`). Everything is asked of Navidrome as the user, so their stars and play counts are the ones shown.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.api.schemas.medialib import LikedArtistOut, NdAlbumOut, NdArtistOut, NdArtistPageOut, NdHomeOut, NdLikedOut
from app.auth import current_user, user_navidrome
from app.catalog import registry as releases
from app.db import get_session, session_scope
from app.errors import EXTERNAL_ERRORS
from app.favorites import AliasIndex, parse_time, snapshot, subjects_of
from app.favorites_liked import project_liked
from app.library import artists as artist_names
from app.library import cards, catalog_tracks
from app.library import songs as library_songs
from app.library import tracks as registry
from app.library.artists import key
from app.library.artwork import album_cover_url
from app.library.cards import cover_url, track_with_file, with_artist_links
from app.library.credits import split_artists
from app.library.looks import spotify_photos
from app.library.navidrome import NavidromeClient, SubsonicError
from app.library.owned import filed_with_artist_words, put_right, with_cover_fallbacks, with_files
from app.library.schemas import NdSongOut
from app.models.accounts import User
from app.models.base import naive
from app.models.library import Album, Track
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/nd", tags=["medialib"])

ALBUM_LISTS = ("recent", "frequent", "newest", "starred", "alphabeticalByName", "alphabeticalByArtist", "random")
HOME_ROW = 15
HOME_RADIO = 30


def album_out(a: dict) -> NdAlbumOut:
    return NdAlbumOut(id=a["id"], title=a.get("name") or a.get("title") or "", artist=a.get("artist") or "",
                      artist_id=a.get("artistId"), year=a.get("year") or None, song_count=a.get("songCount") or 0,
                      duration_s=a.get("duration") or 0, cover_url=cover_url(a.get("coverArt")),
                      starred=bool(a.get("starred")))


def artist_out(a: dict) -> NdArtistOut:
    return NdArtistOut(id=a["id"], name=a.get("name") or "", album_count=a.get("albumCount") or 0,
                       cover_url=cover_url(a.get("coverArt")), starred=bool(a.get("starred")))


async def nd_call(user: User, fn, not_found: str = "Не найдено в библиотеке"):
    """Runs `fn(nd)` as the user and turns Navidrome failures into HTTP errors: «not found» (70) → 404,
    «not authorized» (50, e.g. not the playlist's owner) → 403, any other Subsonic error or no answer → 502."""
    nd = user_navidrome(user)
    try:
        return await fn(nd)
    except SubsonicError as e:
        if e.code == 70:  # not found
            raise HTTPException(404, not_found) from e
        if e.code == 50:  # not authorized
            raise HTTPException(403, "Нет прав на это в библиотеке") from e
        raise HTTPException(502, f"Navidrome: {e.message}") from e
    except httpx.HTTPError as e:
        raise HTTPException(502, "Navidrome не отвечает") from e
    finally:
        await nd.aclose()


def _radio(artists: list[dict]) -> list[NdArtistOut]:
    """«Радиостанции»: every artist, the liked ones first, then those with more albums."""
    ranked = sorted(artists, key=lambda a: (not a.get("starred"), -(a.get("albumCount") or 0), (a.get("name") or "").casefold()))
    return [artist_out(a) for a in ranked]


@router.get("/home", response_model=NdHomeOut)
async def home(user: User = Depends(current_user)):
    async def load(nd: NavidromeClient):
        return await asyncio.gather(*(nd.get_album_list2(t, size=HOME_ROW) for t in ("recent", "frequent", "newest", "starred")),
                                    nd.get_artists())

    recent, frequent, newest, starred, artists = await nd_call(user, load)
    return NdHomeOut(recent=[album_out(a) for a in recent], frequent=[album_out(a) for a in frequent],
                     newest=[album_out(a) for a in newest], starred=[album_out(a) for a in starred],
                     radio=_radio(artists)[:HOME_RADIO])


@router.get("/albums", response_model=list[NdAlbumOut])
async def albums(type: str = "alphabeticalByName", offset: int = Query(0, ge=0), size: int = Query(50, ge=1, le=500),
                 user: User = Depends(current_user)):
    if type not in ALBUM_LISTS:
        raise HTTPException(422, f"type: one of {', '.join(ALBUM_LISTS)}")
    return [album_out(a) for a in await nd_call(user, lambda nd: nd.get_album_list2(type, size=size, offset=offset))]


@router.get("/albums/{album_id}", response_model=NdAlbumOut)
async def album(album_id: str, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    a = await nd_call(user, lambda nd: nd.get_album(album_id))
    if not a.get("id"):
        raise HTTPException(404, "Альбом не найден")
    out = album_out(a)
    out.tracks = await cards.of_songs(s, a.get("song") or [])
    ids = [t.library_track_id for t in out.tracks if t.library_track_id is not None]
    library_albums = await registry.album_ids(s, ids)
    if len(library_albums) == 1 and (local := await s.get(Album, library_albums.pop())):
        out.library_album_id = local.id
        _, ids = await releases.addresses(s, (), [local.id])
        out.release_id = ids.get(local.id)
        if out.release_id is None:
            local_ext = await releases.library_external_refs(s, local.id)
            matched = await releases.find_external_release(s, local.id, local_ext)
            if matched is not None:
                out.release_id = (await releases.remember_library(s, local)).id
                await s.commit()
        out.cover_url = album_cover_url(local) or out.cover_url
        out.title, out.artist = local.title, local.album_artist
    return out


@router.get("/artists", response_model=list[NdArtistOut])
async def artists(user: User = Depends(current_user)):
    out = [artist_out(a) for a in await nd_call(user, lambda nd: nd.get_artists())]

    async with session_scope() as s:
        photos = await spotify_photos(s)
    for artist in out:
        artist.cover_url = artist.cover_url or photos.get(key(artist.name))
    return out


LIB_ARTIST_TRACKS = 50


def _credited(t: Track) -> list[str]:
    return [artist_names.key(name) for name in split_artists(t.artist)]


async def _artist_tracks(s: AsyncSession, name: str) -> list[Track]:
    """The library's tracks the artist is credited on, the newest first."""
    want = artist_names.key(name)
    if not want:
        return []
    if local := await artist_names.holder(s, name):
        by_credit = [t for t in await registry.filed_of_artist(s, local.id) if not t.personal_only]
        if by_credit:
            return by_credit
    rows = await filed_with_artist_words(s, name.strip())
    return [t for t in rows if not t.personal_only and want in _credited(t)]


def _catalog_refs_of(tracks: list[Track], name: str) -> set[str]:
    """Profiles that the tracks credit under this artist's spelling."""
    want = artist_names.key(name)
    return {ref for t in tracks if (_credited(t) or [""])[0] == want
            and (ref := artist_names.refs_of(t.catalog).get(want))}


@router.get("/artists/{artist_id}", response_model=NdArtistPageOut)
async def artist(artist_id: str, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    a = await nd_call(user, lambda nd: nd.get_artist(artist_id))
    if not a.get("id"):
        raise HTTPException(404, "Исполнитель не найден")
    name = a.get("name") or ""
    # newest year first, albums without a year last, ties by title
    albums_ = sorted(a.get("album") or [], key=lambda x: (not x.get("year"), -(x.get("year") or 0),
                                                          (x.get("name") or x.get("title") or "").casefold(), x.get("id") or ""))
    out = NdArtistPageOut(artist=artist_out(a), albums=[album_out(x) for x in albums_])
    local = await artist_names.holder(s, name)
    if local is not None:
        out.hub_artist_id = local.id
        if await artist_names.profiles(s, local.id):
            return out

    theirs = await _artist_tracks(s, name)
    if local is None:
        # Ask the catalog about a few of the artist's own tracks before looking up a name alone.
        first = [t for t in theirs if (_credited(t) or [""])[0] == artist_names.key(name)][:3]
        if await catalog_tracks.fill_catalog(s, first):
            await s.commit()
        refs = _catalog_refs_of(theirs, name)
        out.catalog_ref = next(iter(refs)) if len(refs) == 1 else None
        if not refs:
            out.catalog_ref = await _in_catalog(name)
        if out.catalog_ref and (known := await artist_names.by_ref(s, out.catalog_ref)) is not None:
            out.hub_artist_id = known.id
    if out.catalog_ref is None:  # the page is the library's own: their tracks, as the Hub has them

        shown = theirs[:LIB_ARTIST_TRACKS]
        out.tracks = [track_with_file(t) for t in shown]
        pairs = list(zip(out.tracks, shown, strict=True))
        for o, t in pairs:
            put_right(o, t)
        await with_artist_links(s, pairs)
        await with_cover_fallbacks(s, pairs)
        await with_files(s, out.tracks)
    return out


async def _in_catalog(name: str) -> str | None:
    """An exact spelling with a single matching profile in its catalog."""

    if not name.strip():
        return None
    want = artist_names.key(name)
    for catalog in (svc.spotify, svc.apple):
        if catalog is None:
            continue
        try:
            found = await catalog.search(name, kinds=("artist",), limit=5)
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
            log.info("library artist %r not looked up in the catalog: %r", name, e)
            continue
        matches = {x.ref for x in found.artists if artist_names.key(x.name) == want}
        if matches:
            return next(iter(matches)) if len(matches) == 1 else None
    if svc.yandex is not None:
        try:
            found = await svc.yandex.search(name)
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
            log.info("library artist %r not looked up in the catalog: %r", name, e)
        else:
            matches = {x.ref for x in found.artists if artist_names.key(x.name) == want}
            if matches:
                return next(iter(matches)) if len(matches) == 1 else None
    return None


ALL_SONGS_PAGE = 500
ALL_SONGS_MAX = 50_000


@router.get("/songs", response_model=list[NdSongOut])
async def all_songs(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Every song of the library (a selection by tags looks through all of it)."""

    return await cards.of_songs(s, await nd_call(user, library_songs.load))


class SongIdsIn(Schema):
    ids: list[str] = Field(max_length=2000)


@router.post("/songs/by-ids", response_model=list[NdSongOut])
async def songs_by_ids(body: SongIdsIn, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    """Some songs of the library by their Navidrome ids, in the order asked, as `all_songs` gives them — for a page
    that needs a few (the tops of the statistics, a shared link), not the whole library. An id the library has not
    is left out. The kept index of songs is read anew once when it has not some of them yet (a song just scanned)."""

    ids = list(dict.fromkeys(i for i in body.ids if i))
    try:
        index = await library_songs.index()
        if any(i not in index for i in ids) and time.monotonic() - library_songs.loaded_at() > 5:
            library_songs.forget()
            index = await library_songs.index()
    except EXTERNAL_ERRORS as e:  # Navidrome away
        raise HTTPException(502, "Медиатека не отвечает") from e
    return await cards.of_songs(s, [index[i] for i in ids if i in index])


@router.get("/liked", response_model=NdLikedOut)
async def liked(request: Request, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    """«Любимое»: the tracks are the Hub's playlist of them (`favorites_liked.project_liked`) — the newest like on top,
    one the library has no file of among the rest — given as the database makes them of their kept cards
    (`cards.list_json`). The albums and artists are Navidrome's stars."""
    try:
        body = await nd_call(user, lambda nd: nd.get_starred2(shared=True))
    except HTTPException:  # Navidrome is away: the tracks are the Hub's own, the rest waits
        body = None
    await project_liked(s, user.id, body.get("song") or [] if body is not None else None)
    await s.commit()
    body = body or {}
    pid = (await playlists.liked(s, user.id)).id
    # Resolve album/artist decisions through AliasIndex (same identity graph as /api/starred).
    alb_art_states = [
        st for kind in ("album", "artist")
        for st in (await snapshot(s, user.id, only=kind)).values()
    ]
    starred_names = {
        *((typ, f"nd:{obj['id']}") for typ in ("album", "artist") for obj in body.get(typ, []) if obj.get("id")),
        *((st.target_type, a) for st in alb_art_states for a in st.aliases),
    }
    all_subjects = await subjects_of(s, names=starred_names) if starred_names else []
    alias_index = AliasIndex([st.event for st in alb_art_states], all_subjects)
    for st in alb_art_states:
        alias_index.join(st.target_type, set(st.aliases))
    unliked_roots = {
        alias_index.root((st.target_type, a)) for st in alb_art_states if not st.liked for a in st.aliases
    }
    # a song starred in Navidrome that the Hub has no track of (a file put into the library by hand) is no part
    # of the playlist: it is listed as Navidrome gives it
    have = await playlists.song_ids(s, pid)
    foreign = [x for x in body.get("song") or [] if x.get("id") and x["id"] not in have]
    if foreign:
        superseded = await playlists.trashed_song_ids(s, [x["id"] for x in foreign])
        if superseded:
            foreign = [x for x in foreign if x["id"] not in superseded]
    if foreign:
        track_decisions = {(st.target_type, alias): st for st in (await snapshot(s, user.id, only="track")).values()
                           for alias in st.aliases}
        foreign = [x for x in foreign if not ((st := track_decisions.get(("track", f"nd:{x['id']}"))) and not st.liked)]
    extra = []
    for raw, song in zip(foreign, await cards.of_songs(s, foreign) if foreign else [], strict=True):
        song.added_at = naive(parse_time(raw.get("starred"))) or song.added_at
        extra.append(song.model_dump(mode="json"))
    def visible(typ, obj):
        oid = obj.get("id")
        return not oid or alias_index.root((typ, f"nd:{oid}")) not in unliked_roots

    albums = json.dumps([album_out(a).model_dump(mode="json") for a in sorted(
        body.get("album") or [], key=lambda x: x.get("starred") or "", reverse=True) if visible("album", a)])
    artists = json.dumps([artist_out(a).model_dump(mode="json") for a in body.get("artist") or [] if visible("artist", a)])
    # asked again unchanged (`If-None-Match`): 304, the list not made at all
    tag = await cards.list_tag(s, pid, user.id, json.dumps(extra), albums, artists)
    kept = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if cards.unchanged(request.headers.get("if-none-match"), tag):
        return Response(status_code=304, headers=kept)
    songs = await cards.list_json(s, pid, user.id, extra=extra)
    return Response(f'{{"songs":{songs},"albums":{albums},"artists":{artists}}}',
                    media_type="application/json", headers=kept)


@router.get("/liked/artist/{artist_id}", response_model=LikedArtistOut)
async def liked_artist(artist_id: int, summary: bool = False, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")) -> LikedArtistOut:
    """The user's liked tracks with a saved credit for this Hub artist."""

    artist = await artist_names.by_id(s, artist_id)
    if artist is None:
        raise HTTPException(404, "Исполнитель не найден")
    pid = await playlists.liked_id(s, user.id)
    if pid is None:
        return LikedArtistOut(artist_id=artist.id, artist_name=artist.name, count=0)
    ids = await playlists.track_ids(s, pid, artist_id=artist.id)
    if summary or not ids:
        return LikedArtistOut(artist_id=artist.id, artist_name=artist.name, count=len(ids))
    songs = json.loads(await cards.list_json(s, pid, user.id, track_ids=ids))
    return LikedArtistOut(artist_id=artist.id, artist_name=artist.name, count=len(songs), songs=songs)


@router.get("/cover/{cover_id}", response_class=Response)
async def cover(cover_id: str, size: int | None = Query(None, ge=32, le=1500), v: str | None = None,
                user: User = Depends(current_user)):
    """A Navidrome cover (getCoverArt), so the page needs no Navidrome credentials."""
    nd = user_navidrome(user)
    try:
        url, params = nd.cover_art_url_params(cover_id, size)
        r = await nd.http.get(url, params=params)
    except httpx.HTTPError as e:
        raise HTTPException(502, "Navidrome не отвечает") from e
    finally:
        await nd.aclose()
    kind = r.headers.get("content-type", "")
    if r.status_code != 200 or not kind.startswith("image/"):
        raise HTTPException(404, "Нет обложки")
    cache_control = "private, max-age=31536000, immutable" if v else "private, max-age=86400"
    return Response(r.content, media_type=kind, headers={"Cache-Control": cache_control})
