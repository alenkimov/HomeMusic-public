"""Unified search domain: library + catalog search, personal library search, provider files, and cover search."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from mutagen import MutagenError
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists, releases
from app.catalog import lookup, merged_records, profiles, release_matches, release_records
from app.catalog.asking import EmitProgress
from app.catalog.cache import cache_get, cache_set_many
from app.catalog.deezer import DeezerError
from app.catalog.identity import same_recording
from app.catalog.models import CATALOG_SERVICES, CatalogAlbum, CatalogArtist, CatalogTrack, SearchResults, Source
from app.catalog.release_editions import collapse_editions
from app.catalog.schemas import AlbumOut
from app.catalog.spotify import ID as SPOTIFY_ID
from app.catalog.track_records import remember_track
from app.config import get_settings
from app.covers import fetch_cover
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, ServiceError
from app.library import album_names, artist_cards, covers_kept, song_search, tagger, versions
from app.library import artists as artist_names
from app.library.artwork import cover_info
from app.library.cards import tracks_out
from app.library.files import main_of, mains
from app.library.layout import library_abs
from app.library.owned import annotate_albums, annotate_tracks
from app.library.tracks import track_out, tracks_by_refs
from app.listen import state
from app.matching.normalize import Norm, has_cyrillic, isrc_conflicts, normalize_artist, normalize_title
from app.matching.score import artist_sim, title_sim
from app.matching.score import score as score_candidate
from app.matching.search_keys import fuzzy_word_edits, swap_keyboard_layout
from app.matching.select import rank_candidates
from app.models.accounts import User
from app.models.library import Album, Track
from app.providers.base import Candidate, ProviderError, TrackQuery
from app.releases import followed
from app.search_schemas import (
    CatalogPlaylistOut,
    CoverOptionOut,
    CoverSearchOut,
    ProviderSearchOut,
    SearchArtistOut,
    SearchMineOut,
    SearchOut,
    SearchTrackOut,
    SearchTracksOut,
)
from app.services import svc

log = logging.getLogger(__name__)

ROW_LIMIT = 12  # artists and albums: one horizontal row each
TRACK_PAGE = 25  # tracks: the first page, then more as the list is scrolled (GET /api/search/tracks)
OWN_FIRST = 5  # of the library's own songs that match, at the head of the tracks
MINE_LIMIT = 100
COVER_SEARCH_TTL_S = 3600
COVER_MAX_BYTES = 20 * 1024 * 1024
_COVER_PREFIX = "cover-search:"

SearchScope = Literal["catalog", "sources", "reuploads"]
_SERVICE_ERRORS = (*EXTERNAL_ERRORS, ServiceError, DeezerError, ProviderError, LookupError, ValueError, RuntimeError)
PROVIDER_MIN_TITLE_RATIO = 0.55
PROVIDER_FALLBACK_TITLE_RATIO = 0.65
PROVIDER_FALLBACK_ARTIST_RATIO = 0.50


class SearchError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(slots=True)
class CoverImage:
    data: bytes
    mime: str
    width: int
    height: int
    format: str


def _source_of(raw: str) -> Source:
    if raw == "dz":
        return "dz"
    if raw == "ym":
        return "ym"
    if raw == "sp":
        return "sp"
    if raw == "am":
        return "am"
    if raw == "hm":
        return "hm"
    if raw == "mb":
        return "mb"
    if raw == "file":
        return "file"
    return "nd"


async def search_library(s: AsyncSession, q: str, limit: int = 20) -> list[Track]:
    """The library's own songs that match: tracks that have a file (one the Hub only knows of — in a playlist,
    liked, not downloaded — is found in the catalog, like any track not owned). By a track's other names and its
    artists' other spellings too, Cyrillic and Latin read as one (`app.library.song_search.found`)."""
    return [t for t, _ in await song_search.found(s, q, limit)]


async def _library_results(q: str, user: User, *, include_personal: bool = True) -> SearchOut:
    async with session_scope() as s:
        owned = await song_search.found(s, q, viewer_id=user.id if include_personal else None)
        files = await mains(s, [t.id for t, _ in owned])
        owned = await versions.once(s, owned, lambda x: x[0].id)
        many = await versions.counts(s, [t.id for t, _ in owned])
        library = [track_out(t, files.get(t.id)).model_copy(update={"found_by": by, "versions": many.get(t.id, 0)}) for t, by in owned]
        mine = await tracks_out(s, user, [t for t, _ in owned[:OWN_FIRST]]) if owned else []
    return SearchOut(library=library, tracks=[SearchTrackOut(**t.model_dump(), found_in=["library"]) for t in mine])


def _search_groups[T: (CatalogArtist, CatalogAlbum, CatalogTrack)](
    rows: list[T], same: Callable[[T, T], bool], *, aliases: bool = False,
) -> list[list[T]]:
    """Keep the first record as the card and attribute only unambiguous matches."""
    groups: list[list[T]] = []
    unique: dict[str, T] = {}
    for row in rows:
        unique.setdefault(row.ref, row)
    for row in unique.values():
        matches = [group for group in groups if all(same(row, other) for other in group)]
        if len(matches) == 1 and (aliases or all(
            other.source != row.source and sum(
                candidate.source == row.source and same(candidate, other) for candidate in unique.values()
            ) == 1
            for other in matches[0]
        )):
            matches[0].append(row)
        else:
            groups.append([row])
    return groups


def _services(rows: list[CatalogArtist] | list[CatalogAlbum] | list[CatalogTrack]) -> list[str]:
    return list(dict.fromkeys(CATALOG_SERVICES[row.source] for row in rows if row.source in CATALOG_SERVICES))


async def _search_track_rows(s: AsyncSession, groups: list[list[CatalogTrack]], user_id: int) -> list[SearchTrackOut]:
    records = [merged_records.combined_track(group) for group in groups]
    for group, record in zip(groups, records, strict=True):
        if len(group) > 1 and record.artists != group[0].artists:
            await remember_track(record, s)
    annotated = await annotate_tracks(s, records, user_id)
    return [SearchTrackOut(**t.model_dump(), found_in=_services(group)) for t, group in zip(annotated, groups, strict=True)]


def _with_confirmed[T: (CatalogAlbum, CatalogTrack)](
    rows: list[T], confirmed: dict[str, list[T]], same: Callable[[T, T], bool],
) -> list[list[T]]:
    positions = {row.ref: pos for pos, row in reversed(list(enumerate(rows)))}
    groups = _search_groups([row for row in rows if row.ref not in confirmed], same)
    seen: set[str] = set()
    for row in rows:
        if (group := confirmed.get(row.ref)) and group[0].ref not in seen:
            groups.append(group)
            seen.add(group[0].ref)
    return sorted(groups, key=lambda group: min(positions.get(row.ref, len(rows)) for row in group))


async def _ranked(s: AsyncSession, cards: list[SearchArtistOut], query: str, user_id: int) -> list[SearchArtistOut]:
    """The artists found, in the order they are looked for: the very name asked first; then the ones of the library
    or followed; found in more catalogs; with more followers; else as the catalogs gave them."""
    asked = artist_names.key(query)
    mine = set(await followed(s, user_id))
    order = {id(c): i for i, c in enumerate(cards)}
    return sorted(cards, key=lambda c: (
        artist_names.key(c.name) != asked,
        not (c.hub_artist_id or c.ref in mine),
        -len(c.found_in),
        -(c.nb_fans or 0),
        order[id(c)],
    ))


def _with_library(library: list[SearchTrackOut], tracks: list[SearchTrackOut]) -> list[SearchTrackOut]:
    def keys(t: SearchTrackOut) -> list[str]:
        return [key for key in (t.ref, f"nd:{t.nd_song_id}" if t.nd_song_id else "", f"lib:{t.library_track_id}" if t.library_track_id else "") if key]

    out = list(library)
    local = {key: i for i, t in enumerate(library) for key in keys(t)}
    for t in tracks:
        pos = next((local[k] for k in keys(t) if k in local), None)
        if pos is None:
            out.append(t)
        else:
            out[pos] = out[pos].model_copy(update={"found_in": list(dict.fromkeys([*out[pos].found_in, *t.found_in]))})
    return out


async def catalog_matches(
    s: AsyncSession, catalogs: list[SearchResults], user_id: int, query: str, *, complete: bool,
) -> tuple[list[SearchArtistOut], list[AlbumOut], list[SearchTrackOut]]:
    cached = await release_matches.search(s, query) if complete else SearchResults()
    track_rows = [*(t for c in catalogs for t in c.tracks), *cached.tracks]
    album_rows = [*(a for c in catalogs for a in c.albums), *cached.albums]
    if complete:
        await release_matches.discover(s, album_rows, lambda a: release_records.get_album(a.ref))
    confirmed = await release_matches.groups_for(s, [
        *(a.ref for a in album_rows), *(t.album_ref for t in track_rows if t.album_ref),
    ])
    spotify_plays = {t.ref: t.spotify_plays for t in track_rows if t.spotify_plays is not None}
    confirmed_tracks: dict[str, list[CatalogTrack]] = {}
    for group in {g[0].ref: g for g in confirmed.values()}.values():
        for paired in release_matches.track_groups(group):
            current = [t.model_copy(update={"spotify_plays": spotify_plays[t.ref]})
                       if t.ref in spotify_plays else t for t in paired]
            confirmed_tracks.update((t.ref, current) for t in paired)

    library_refs = await tracks_by_refs(s, (t.ref for t in track_rows))

    def same(a: CatalogTrack, b: CatalogTrack) -> bool:
        own = library_refs.get(a.ref)
        if own is not None and own is library_refs.get(b.ref):
            return not isrc_conflicts(a.isrc, b.isrc)
        return same_recording(a, b)

    tracks = _with_confirmed(track_rows, confirmed_tracks, same)
    album_refs = {frozenset((a.album_ref, b.album_ref)) for group in tracks for a in group for b in group
                  if a.album_ref and b.album_ref and a.album_ref != b.album_ref}

    def same_album(a: CatalogAlbum, b: CatalogAlbum) -> bool:
        a_title, b_title = normalize_title(a.title), normalize_title(b.title)
        if a_title.text != b_title.text or a_title.version != b_title.version:
            return False
        if not release_matches.compatible(a, b):
            return False
        return release_records.same_release(a.model_copy(update={"title": a_title.text}), b.model_copy(update={"title": b_title.text})) or (
            frozenset((a.ref, b.ref)) in album_refs
            and artist_names.key(a.artist) == artist_names.key(b.artist)
        )

    albums = _with_confirmed(album_rows, confirmed, same_album)
    artists = [a for c in catalogs for a in c.artists]
    tied = (await artist_names.reader(s, [], [a.ref for a in artists])).tied

    # A common release or recording can identify two compatible profiles that have not been linked yet.
    def credits(row: CatalogAlbum | CatalogTrack) -> list[tuple[str, str]]:
        return [(artist_names.key(name), ref) for name, ref in zip(
            [row.artist, *row.artists], [row.artist_ref, *row.artist_refs], strict=False,
        ) if name and ref]

    peers = {frozenset((left, right)) for group in [*albums, *tracks]
             for i, a in enumerate(group) for b in group[i + 1:]
             for name, left in credits(a) for other_name, right in credits(b) if name == other_name}

    def same_artist(a: CatalogArtist, b: CatalogArtist) -> bool:
        if a.ref in tied and b.ref in tied:
            return tied[a.ref][0] == tied[b.ref][0]
        return frozenset((a.ref, b.ref)) in peers

    groups = _search_groups(artists, same_artist, aliases=True)
    # a profile hidden by hand, or one of a single catalog with no music of its own, goes apart
    raw = [a.ref for group in groups for a in group]
    at = await artist_names.addresses(s, raw)  # a card is hidden at the address it is shown by
    by_hand = await profiles.hidden(s, [*raw, *at.values()])
    # the ones called as asked are looked at first: an empty page is a namesake of the one looked for
    asked = artist_names.key(query)
    single = sorted((group[0] for group in groups if len(group) == 1), key=lambda a: artist_names.key(a.name) != asked)
    empty = await profiles.empty(s, [a.ref for a in single], look=complete)
    cards, apart = [], []
    for group in groups:
        head = group[0]
        picture = next((a for a in group if a.picture_url or a.picture_small_url), head)
        why = "hidden" if any(a.ref in by_hand or at.get(a.ref) in by_hand for a in group) else "empty" if len(group) == 1 and head.ref in empty else None
        card = SearchArtistOut(**head.model_dump(), found_in=_services(group)).model_copy(update={
            "picture_url": picture.picture_url, "picture_small_url": picture.picture_small_url, "hidden": why,
        })
        (apart if why else cards).append(card)
    released = await annotate_albums(s, [
        release_matches.combined(group).model_copy(update={"tracks": None})
        if group[0].ref in confirmed else group[0] for group in albums
    ], user_id)
    for album, group in zip(released, albums, strict=True):
        album.found_in = _services(group)
    return (
        [*await _ranked(s, await artist_cards.shown(s, cards, exact=True), query, user_id),
         *await artist_cards.shown(s, apart, exact=True)],
        await collapse_editions(s, released, user_id),
        await _search_track_rows(s, tracks, user_id),
    )


async def catalog_search(
    q: str,
    user: User,
    s: AsyncSession,
    emit: EmitProgress | None = None,
    *,
    include_personal: bool = True,
) -> SearchOut:
    if not q:
        return SearchOut()
    deezer_next = None
    library = SearchOut()
    found: dict[str, SearchResults] = {}
    errors: list[str] = []

    async def deezer_search() -> tuple[SearchResults, int | None]:
        assert svc.deezer is not None
        async with asyncio.TaskGroup() as group:
            details = group.create_task(svc.deezer.search(q, kinds=("artist", "album"), limit=ROW_LIMIT))
            page = group.create_task(svc.deezer.search_track_page(q, 0, TRACK_PAGE))
        result = details.result()
        tracks, next_offset = page.result()
        return result.model_copy(update={"tracks": tracks}), next_offset

    async def hitmoz_search() -> SearchResults:
        assert svc.hitmoz_catalog is not None
        return SearchResults(artists=await svc.hitmoz_catalog.search_artists(q))

    async def snapshot(*, complete: bool) -> SearchOut:
        spotify = found.get("spotify")
        spotify_next = TRACK_PAGE if spotify and len(spotify.tracks) >= TRACK_PAGE else None
        out = SearchOut(library=library.library, tracks=library.tracks, errors=errors,
                        tracks_next=(deezer_next or spotify_next) if complete else None)
        catalogs = [found[name] for name in ("spotify", "applemusic", "yandex", "musicbrainz", "deezer", "hitmoz") if name in found]
        if catalogs or complete:
            out.artists, out.albums, tracks = await catalog_matches(s, catalogs, user.id, q, complete=complete)
            out.tracks = _with_library(library.tracks, await versions.once(s, tracks))
            out.playlists = [p for catalog in catalogs for p in catalog.playlists]
        return out

    async def ask(name: str, call: Callable[[], Awaitable]) -> SearchOut | SearchResults | tuple[SearchResults, int | None] | None:
        try:
            result = await call()
        except _SERVICE_ERRORS as exc:
            if name == "library":
                raise
            log.info("%s search failed: %r", name, exc)
            if name in ("deezer", "hitmoz"):
                errors.append(f"Каталог {'Deezer' if name == 'deezer' else 'hitmoz'} недоступен")
            if emit:
                emit("source", {"service": name, "state": "error"})
            return None
        if emit:
            payload = result[0] if name == "deezer" else result
            emit("source", {"service": name, "state": "ready" if any((
                getattr(payload, "library", None), payload.artists, payload.albums, payload.tracks, payload.playlists
            )) else "empty"})
        return result

    calls: dict[str, Callable[[], Awaitable]] = {
        "library": (
            (lambda: _library_results(q, user))
            if include_personal
            else (lambda: _library_results(q, user, include_personal=False))
        )
    }
    if svc.yandex is not None:
        yandex = svc.yandex
        calls["yandex"] = lambda: yandex.search(q)
    if svc.spotify is not None:
        spotify = svc.spotify
        calls["spotify"] = lambda: spotify.search(q, limit=TRACK_PAGE)
    if svc.apple is not None:
        apple = svc.apple
        calls["applemusic"] = lambda: apple.search(q, limit=ROW_LIMIT)
    # Deezer is demoted from primary catalog search (keeps preview/radio/related, avoids namesake album clutter).
    if len(calls) == 1 and svc.deezer is not None:
        calls["deezer"] = deezer_search
    allow_hitmoz = svc.hitmoz_catalog is not None and has_cyrillic(q)
    if allow_hitmoz and "deezer" not in calls:
        calls["hitmoz"] = hitmoz_search
    if emit:
        emit("sources", [{"service": name, "state": "searching"} for name in calls])

    async with asyncio.TaskGroup() as group:
        pending = {name: group.create_task(ask(name, call)) for name, call in calls.items()}
        while pending:
            done, _ = await asyncio.wait(pending.values(), return_when=asyncio.FIRST_COMPLETED)
            changed = False
            for name, task in list(pending.items()):
                if task not in done:
                    continue
                pending.pop(name)
                result = task.result()
                if name == "library":
                    assert isinstance(result, SearchOut)
                    library = result
                    changed |= bool(library.library)
                elif name == "deezer":
                    if isinstance(result, tuple):
                        found[name], deezer_next = result
                        changed = True
                    if allow_hitmoz and (not isinstance(result, tuple) or not (result[0].artists or result[0].tracks)):
                        if emit:
                            emit("source", {"service": "hitmoz", "state": "searching"})
                        pending["hitmoz"] = group.create_task(ask("hitmoz", hitmoz_search))
                elif isinstance(result, SearchResults):
                    found[name] = result
                    changed = True
            if emit and pending and changed:
                out = await snapshot(complete=False)
                if out.library or out.artists or out.albums or out.tracks or out.playlists:
                    emit("partial", out)

    # MusicBrainz fallback: if streaming catalogs found no albums (e.g. deleted/censored releases), query MB.
    if svc.musicbrainz is not None:
        mb = svc.musicbrainz
        streaming_albums = [a for name in ("spotify", "applemusic", "yandex") if name in found for a in found[name].albums]
        if _needs_musicbrainz_fallback(q, streaming_albums):
            if emit:
                emit("source", {"service": "musicbrainz", "state": "searching"})
            mb_res = await ask("musicbrainz", lambda: mb.search(q, kinds=("album", "artist"), limit=ROW_LIMIT))
            if isinstance(mb_res, SearchResults):
                found["musicbrainz"] = mb_res

    return await snapshot(complete=True)


def _needs_musicbrainz_fallback(q: str, streaming_albums: Sequence[CatalogAlbum]) -> bool:
    """Query MusicBrainz when streaming catalogs returned no album strongly matching the query."""
    if not streaming_albums:
        return True
    q_norm = normalize_title(q)
    if not q_norm.text:
        return True
    return not any(title_sim(q_norm, normalize_title(a.title)) >= 0.85 for a in streaming_albums)


async def spotify_playlist(s: AsyncSession, id_: str, user_id: int) -> CatalogPlaylistOut:
    if not SPOTIFY_ID.fullmatch(id_):
        raise SearchError(400, "Неверная ссылка на плейлист Spotify")
    if svc.spotify is None:
        raise SearchError(503, "Каталог Spotify недоступен")
    try:
        playlist, tracks, skipped = await svc.spotify.playlist(id_)
    except _SERVICE_ERRORS as error:
        log.info("Spotify playlist %s unavailable: %r", id_, error)
        raise SearchError(502, "Не удалось открыть публичный плейлист Spotify") from error
    catalog_tracks = [track for track in tracks if isinstance(track, CatalogTrack)]
    return CatalogPlaylistOut(playlist=playlist, tracks=await annotate_tracks(s, catalog_tracks, user_id),
                              local_tracks=len(tracks) - len(catalog_tracks), skipped=skipped)


async def search_mine(s: AsyncSession, user: User, q: str) -> SearchMineOut:
    """The search of «Библиотека»: what the listener keeps and nothing else — the artists they follow, by their
    names in every spelling, and the tracks of their playlists and of «Любимое», with a file or without one."""
    words = artist_names.fold(q).split()
    if not words:
        return SearchMineOut()
    liked, listed = await playlists.kept(s, user.id)
    kept = list(liked | listed)
    tracks = await tracks_out(s, user, [t for t, _ in await song_search.found(s, q, MINE_LIMIT, among=kept)])
    all_follows = await releases.follows(s, user.id)
    swapped_words = artist_names.fold(swapped).split() if (swapped := swap_keyboard_layout(q)) else []

    def _follow_rank(name: str) -> int | None:
        folded = artist_names.fold(name)
        tokens = folded.split()
        if all(w in folded for w in words):
            return 0 if folded.startswith(words[0]) else 1
        edits = [fuzzy_word_edits(w, tokens) for w in words]
        if all(e is not None for e in edits):
            return 10 + sum(e for e in edits if e is not None)
        if swapped_words and all(w in folded for w in swapped_words):
            return 50
        return None

    ranked_follows = sorted(
        ((rank, f) for f in all_follows if (rank := _follow_rank(f.name)) is not None),
        key=lambda pair: pair[0],
    )
    follows = [f for _, f in ranked_follows[:20]]

    async def shown(ref: str, name: str) -> CatalogArtist:
        src, _, id_ = ref.partition(":")
        try:  # their picture, where the catalog is there to say it
            return (await svc.artist_page(ref)).artist if src != "dz" or svc.deezer is None else await svc.deezer.get_artist(id_)
        except _SERVICE_ERRORS as e:
            log.info("search of the library: artist %s not read: %r", ref, e)
            return CatalogArtist(ref=ref, source=_source_of(src), id=id_, name=name)

    artists = await artist_cards.shown(s, list(await asyncio.gather(*(shown(f.ref, f.name) for f in follows))))
    return SearchMineOut(artists=artists, tracks=tracks)


async def search_tracks_page(s: AsyncSession, q: str, offset: int, limit: int, user_id: int) -> SearchTracksOut:
    try:
        tracks, nxt = await lookup.track_page(q.strip(), offset, limit)
    except lookup.CatalogUnavailable as error:
        raise SearchError(502, str(error)) from error
    groups = _search_groups(tracks, same_recording)
    return SearchTracksOut(tracks=await _search_track_rows(s, groups, user_id), next_offset=nxt)


def provider_names(group: Literal["sources", "reuploads"] | None) -> list[str]:
    reuploads = {p.name for p in svc.reupload_providers()}
    return [n for n in svc.providers if group is None or (n in reuploads) == (group == "reuploads")]


async def file_search(q: str, names: list[str], emit: EmitProgress | None = None) -> ProviderSearchOut:
    out = await provider_results(q, names, emit=emit)
    await state.remember_files(out.candidates)
    return out


def _title_match(qt: Norm, cand_title: str) -> float:
    """Title similarity against `cand_title` and, for `Artist - Title` uploads, its title half."""
    best = title_sim(qt, normalize_title(cand_title))
    for sep in (" - ", " — ", " – "):
        if sep in cand_title:
            _, _, tail = cand_title.partition(sep)
            if tail.strip():
                best = max(best, title_sim(qt, normalize_title(tail)))
    return best


def _artist_mentioned(qa: Norm, cand: Candidate) -> bool:
    if artist_sim(qa, normalize_artist(cand.artist)) >= PROVIDER_FALLBACK_ARTIST_RATIO:
        return True
    orig = cand.extra.get("original_title") if isinstance(cand.extra, dict) else None
    for text in (cand.title, orig if isinstance(orig, str) else ""):
        if not text:
            continue
        norm = normalize_artist(text)
        if (len(qa.text) >= 2 and qa.text in norm.text) or (len(qa.latin) >= 2 and qa.latin in norm.latin):
            return True
    return False


def _filter_provider_candidates(tq: TrackQuery, raw: list[Candidate]) -> list[Candidate]:
    """Keep only candidates matching the requested track when `tq.title` is given."""
    if not raw or not tq.title:
        return raw
    cfg = get_settings().cfg.matching
    qt = normalize_title(tq.title)
    ranked = [c for c in rank_candidates(tq, raw, cfg) if _title_match(qt, c.title) >= PROVIDER_MIN_TITLE_RATIO]
    if ranked:
        return ranked
    # Fallback when artist spelling differs across platforms (or channel name != artist):
    # require both strong title match and artist evidence, never dump unrelated songs.
    qa = normalize_artist(tq.artist)
    fallback: list[tuple[float, int, Candidate]] = []
    for idx, c in enumerate(raw):
        t_sim = _title_match(qt, c.title)
        if t_sim < PROVIDER_FALLBACK_TITLE_RATIO or not _artist_mentioned(qa, c):
            continue
        bd = score_candidate(tq.artist, tq.title, c.artist, c.title)
        fallback.append((max(bd.total, t_sim * 0.5), -idx, c.model_copy(update={"score": bd.total}, deep=True)))
    fallback.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [c for _, _, c in fallback]


async def provider_results(
    q: str, names: list[str], *, limit: int = 15, timeout_s: float | None = None, emit: EmitProgress | None = None,
) -> ProviderSearchOut:
    artist, _, title = q.partition(" - ")
    tq = TrackQuery(artist=artist.strip() if title else q.strip(), title=title.strip() if title else "")
    out = ProviderSearchOut()

    async def one(name: str) -> list[Candidate]:
        p = svc.providers.get(name)
        if p is None:
            return []
        try:
            async with asyncio.timeout(timeout_s):
                raw = await p.search(tq, limit=limit)
        except _SERVICE_ERRORS as e:
            out.errors.append(f"{name}: {e}")
            if emit:
                emit("source", {"service": name, "state": "error"})
            return []
        kept = _filter_provider_candidates(tq, raw) if title else raw
        if emit:
            emit("source", {"service": name, "state": "ready" if kept else "empty"})
        return kept

    if emit is None:
        batches = await asyncio.gather(*(one(n) for n in names))
        combined = [(idx, c) for idx, lst in enumerate(batches) for c in lst]
        if title:
            combined.sort(key=lambda pair: (-int(pair[1].score / 0.05 + 1e-9), pair[0]))
        out.candidates = [c for _, c in combined]
        return out

    emit("sources", [{"service": name, "state": "searching"} for name in names])
    arrived: list[Candidate] = []
    async with asyncio.TaskGroup() as group:
        ordered = [group.create_task(one(name)) for name in names]
        pending = set(ordered)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            added: list[Candidate] = []
            for task in ordered:
                if task in done:
                    added.extend(task.result())
            if added:
                arrived.extend(added)
                if pending:
                    await state.remember_files(added)
                    emit("partial", ProviderSearchOut(candidates=list(arrived), errors=list(out.errors)))
    out.candidates = arrived
    return out


async def search_covers(q: str, *, album: bool = False) -> CoverSearchOut:
    """Artwork from the library, catalogs and the same provider search as the file picker."""
    q = q.strip()
    if not q:
        return CoverSearchOut(covers=[])
    query = q.replace(" - ", " ")
    async with session_scope() as s:
        tracks = await search_library(s, query, limit=6)
        track_files = await mains(s, [t.id for t in tracks]) if tracks else {}
        albums = await album_names.with_cover(s, query, limit=6) if album else []

    async def catalog_results():
        requests = []
        if svc.spotify is not None:
            requests.append(svc.spotify.search(query, kinds=("album", "track") if album else ("track",), limit=8))
        if svc.apple is not None:
            requests.append(svc.apple.search(query, kinds=("album", "track") if album else ("track",), limit=8))
        if svc.yandex is not None:
            requests.append(svc.yandex.search(query))
        if not requests and svc.deezer is not None:
            requests.append(svc.deezer.search(query, kinds=("album", "track") if album else ("track",), limit=8))
        return await asyncio.gather(*(asyncio.wait_for(request, 10) for request in requests), return_exceptions=True)

    sources, catalogs = await asyncio.gather(
        provider_results(q, list(svc.providers), limit=6, timeout_s=12), catalog_results())
    covers: dict[str, CoverOptionOut] = {}
    locations: dict[str, dict] = {}

    def add(title: str, artist: str, source: str, *, url: str | None = None,
            track_id: int | None = None, album_id: int | None = None) -> None:
        if url:
            try:
                parsed = urlsplit(url)
            except ValueError:
                return
            if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or len(url) > 2048:
                return
            identity = url
            location = {"url": url}
        elif track_id is not None:
            identity = f"track:{track_id}"
            location = {"track_id": track_id}
        elif album_id is not None:
            identity = f"album:{album_id}"
            location = {"album_id": album_id}
        else:
            return
        key = hashlib.sha256(identity.encode()).hexdigest()
        covers.setdefault(key, CoverOptionOut(key=key, title=title, artist=artist, source=source, track_id=track_id))
        locations[_COVER_PREFIX + key] = location

    for a in albums:
        add(a.title, a.album_artist, "homemusic", album_id=a.id)
    for t in tracks:
        if t.cover_key or t.id in track_files:
            add(t.title, t.artist, "homemusic", track_id=t.id)
    for cat in catalogs:
        if isinstance(cat, BaseException):
            continue
        for row in ([*cat.albums[:5], *cat.tracks[:6]] if album else cat.tracks[:8]):
            add(row.title, row.artist, {"dz": "deezer", "ym": "yandex", "sp": "spotify", "am": "applemusic"}[row.source],
                url=row.cover_url or row.cover_small_url)
    per_source: dict[str, int] = {}
    for candidate in sources.candidates:
        count = per_source.get(candidate.provider, 0)
        if candidate.cover_url and count < 3:
            add(candidate.title, candidate.artist, candidate.provider, url=candidate.cover_url)
            per_source[candidate.provider] = count + 1
    await cache_set_many(locations, COVER_SEARCH_TTL_S)
    return CoverSearchOut(covers=list(covers.values()),
                          incomplete=bool(sources.errors) or any(isinstance(cat, BaseException) for cat in catalogs))


async def _library_cover(location: dict) -> bytes | None:
    async with session_scope() as s:
        t = await s.get(Track, location["track_id"]) if "track_id" in location else None
        if t and t.cover_key and (image := await covers_kept.track_cover(s, t.id)):
            return image
        album_id = t.album_id if t else location.get("album_id")
        a = await s.get(Album, album_id) if album_id is not None else None
        album_path = a.cover_path if a else None
        main_file = await main_of(s, t.id) if t else None
        track_path = main_file.path if main_file else None
    if album_path and (path := library_abs(album_path)).is_file():
        return await asyncio.to_thread(path.read_bytes)
    if track_path and (path := library_abs(track_path)).is_file():
        return await asyncio.to_thread(tagger.read_cover, path)
    return None


async def load_cover_image(key: str) -> CoverImage:
    if len(key) != 64 or (location := await cache_get(_COVER_PREFIX + key)) is None:
        raise SearchError(404, "Обложка больше недоступна. Повторите поиск.")
    try:
        url = location.get("url")
        image = await asyncio.wait_for(fetch_cover(url, max_bytes=COVER_MAX_BYTES), 20) if url else await _library_cover(location)
    except (MutagenError, TimeoutError, OSError, ValueError):
        raise SearchError(502, "Не удалось получить обложку") from None
    if not image:
        raise SearchError(404, "Обложка недоступна")
    if len(image) > COVER_MAX_BYTES:
        raise SearchError(413, "Картинка слишком большая")
    info = await asyncio.to_thread(cover_info, image)
    if not info or not info.get("w") or not info.get("h"):
        raise SearchError(415, "Не удалось прочитать картинку")
    mime = Image.MIME.get(info["format"], "application/octet-stream")
    return CoverImage(data=image, mime=mime, width=info["w"], height=info["h"], format=info["format"] or "")
