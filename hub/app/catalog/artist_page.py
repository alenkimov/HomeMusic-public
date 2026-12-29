"""An artist's page put together of what the catalogs say: the artist's records tied across the catalogs, the
releases, the most listened tracks; what of it is the listener's is put on when it is shown (`present_artist`)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import (
    banners,
    discographies,
    external_profiles,
    lookup,
    namesakes,
    popular,
    profiles,
    registry,
    release_editions,
    release_matches,
    release_records,
)
from app.catalog.asking import SourceProgress, SourceState, SourceTimer, availability, ref_parts, tracked
from app.catalog.models import (
    CATALOG_SERVICES,
    CATALOGS,
    ArtistPage,
    CatalogAlbum,
    CatalogArtist,
    CatalogNotFound,
    CatalogTrack,
    numeric_id,
)
from app.catalog.schemas import ArtistPageOut, ArtistSourceOut
from app.catalog.yandex import split_suffix
from app.errors import EXTERNAL_ERRORS, http_error
from app.jobs.queue import notify
from app.library import artists, looks, versions
from app.library.artists import fold
from app.library.owned import annotate_albums, annotate_tracks
from app.models.artists import AlbumArtist, Artist, ArtistRef, TrackArtist
from app.models.library import Track, TrackFile
from app.services import svc

log = logging.getLogger(__name__)

_artist_registration = asyncio.Lock()


COVER_CATALOGS = set(CATALOGS)


async def get_artist_page(ref: str) -> ArtistPage:
    src, id_ = ref_parts(ref)
    try:
        return await svc.artist_page(f"{src}:{id_}")
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as e:
        raise http_error(e, src, "Исполнитель не найден") from e


async def _tie_yandex(s: AsyncSession, who: Any, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """The artist Yandex knows by the same name, with music in common, is the same artist: their record there is
    tied to them — once; from then on the record itself says who it is, and their page is drawn of it too. A
    namesake has the name and none of the music: nobody is tied."""

    if svc.yandex is None or page.artist.source == "ym" or any(r.startswith("ym:") for r in await artists.profiles(s, who.id)):
        return
    try:
        found = await tracked(progress, "ym", svc.yandex.find_artist(who.name))
        if found is None or await artists.by_ref(s, found.ref) is not None:
            return
        theirs = await tracked(progress, "ym", svc.yandex.get_artist(found.id))
    except (CatalogNotFound, *EXTERNAL_ERRORS) as e:  # Yandex is away: the page is the other catalogs' for now
        log.info("artist %s: Yandex not asked: %r", page.artist.ref, e)
        return
    def names(p: ArtistPage) -> set[str]:  # without what is written after a name («… (prod. by …)»)
        return {artists.fold(split_suffix(x.title)[0]) for x in [*p.albums, *p.top_tracks]}

    if names(page) & names(theirs):
        await profiles.tie_profile(s, who.id, found.ref)


def _same_artist(a: ArtistPage, b: ArtistPage) -> bool:
    def titles(rows: list) -> set[str]:
        return {fold(x.title) for x in rows} - {""}

    tracks = titles(a.top_tracks) & titles(b.top_tracks)
    releases = titles(a.albums) & titles(b.albums)
    return len(tracks) >= 2 or len(releases) >= 2 or bool(tracks and releases and len(tracks | releases) >= 2)


async def spotify_profile(page: ArtistPage, progress: SourceProgress | None = None) -> ArtistPage | None:
    if svc.spotify is None:
        return None
    try:
        async with asyncio.timeout(8):
            matches = await tracked(progress, "sp", svc.spotify.search(page.artist.name, kinds=("artist",), limit=5),
                                     lambda result: availability(result.artists))
            candidates = [a for a in matches.artists if fold(a.name) == fold(page.artist.name)][:3]
            found = await asyncio.gather(*(tracked(progress, "sp", svc.spotify.artist_page(a.id)) for a in candidates),
                                         return_exceptions=True)
    except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
        log.info("Spotify artist match for %s unavailable: %r", page.artist.ref, error)
        return None
    matched = [p for p in found if isinstance(p, ArtistPage) and _same_artist(page, p)]
    return matched[0] if len(matched) == 1 else None


async def _profile_holder(s: AsyncSession, page: ArtistPage, progress: SourceProgress | None = None) -> tuple[Any, bool]:
    who = await artists.holder(s, page.artist.name)
    if who is None:
        return None, True
    refs = await artists.profiles(s, who.id)
    for ref in refs:
        if ref.startswith(f"{page.artist.source}:"):
            continue
        try:
            other = await tracked(progress, ref.partition(":")[0], asyncio.wait_for(svc.artist_page(ref), 5))
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError):
            row = await s.get(ArtistRef, ref)
            try:
                other = ArtistPage.model_validate(row.page_json) if row and row.page_json else None
            except ValidationError:
                other = None
        if other and _same_artist(page, other):
            return who, False
    return None, not refs


async def _tie_deezer(s: AsyncSession, who: Any, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """Find the Deezer profile when a Spotify page has room for fallback tracks."""

    if svc.deezer is None or any(r.startswith("dz:") for r in await artists.profiles(s, who.id)):
        return
    try:
        async with asyncio.timeout(8):
            found = await tracked(progress, "dz", svc.deezer.search(page.artist.name, kinds=("artist",), limit=5),
                                   lambda result: availability(result.artists))
            known = await artists.spellings(s, who.id) | {artists.key(page.artist.name)}
            candidates = [a for a in found.artists if artists.key(a.name) in known  # any name of theirs here
                          and await artists.by_ref(s, a.ref) is None]
            pages = await asyncio.gather(*(tracked(progress, "dz", get_artist_page(a.ref)) for a in candidates),
                                         return_exceptions=True)
            matches = [other for other in pages if isinstance(other, ArtistPage) and _same_artist(page, other)]
            if len(matches) == 1:
                await profiles.tie_profile(s, who.id, matches[0].artist.ref)
    except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS) as e:
        log.info("Artist %s: Deezer search failed: %r", page.artist.ref, e)


async def _tie_musicbrainz(s: AsyncSession, who: Artist, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """Link the artist's MusicBrainz profile accurately via `url-rels` (streaming ID match) or >= 2 overlapping releases."""
    if svc.musicbrainz is None:
        return
    existing = await artists.profiles(s, who.id)
    if any(r.startswith("mb:") for r in existing):
        return
    known_titles = [a.title for a in page.albums]
    try:
        async with asyncio.timeout(12):
            found = await tracked(
                progress,
                "mb",
                svc.musicbrainz.find_artist(who.name, known_refs=existing, known_titles=known_titles),
            )
            if found is not None and await artists.by_ref(s, found.ref) is None:
                await profiles.tie_profile(s, who.id, found.ref)
    except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS, TimeoutError) as e:
        log.info("Artist %s: MusicBrainz tie skipped: %r", page.artist.ref, e)


async def _tie_apple(s: AsyncSession, who: Artist, page: ArtistPage, progress: SourceProgress | None = None) -> None:
    """Find the Apple Music profile matching this artist by name and overlapping releases/tracks."""

    if svc.apple is None or any(r.startswith("am:") for r in await artists.profiles(s, who.id)):
        return
    try:
        async with asyncio.timeout(8):
            found = await tracked(progress, "am", svc.apple.search(page.artist.name, kinds=("artist",), limit=5),
                                  lambda result: availability(result.artists))
            known = await artists.spellings(s, who.id) | {artists.key(page.artist.name)}
            candidates = [a for a in found.artists if artists.key(a.name) in known
                          and await artists.by_ref(s, a.ref) is None][:3]
            pages = await asyncio.gather(*(tracked(progress, "am", get_artist_page(a.ref)) for a in candidates),
                                         return_exceptions=True)
            matches = [other for other in pages if isinstance(other, ArtistPage) and _same_artist(page, other)]
            if len(matches) == 1:
                await profiles.tie_profile(s, who.id, matches[0].artist.ref)
    except (HTTPException, CatalogNotFound, *EXTERNAL_ERRORS) as e:
        log.info("Artist %s: Apple Music search failed: %r", page.artist.ref, e)


async def whole_artist(s: AsyncSession, ref: str, *, include_sources: bool = True,
                       progress: SourceProgress | None = None, tie: bool = True,
                       observed: set[str] | None = None,
                       ) -> tuple[CatalogArtist, list[str], list[ArtistSourceOut], list[ArtistPage]]:
    """The artist a record of the catalog is of, as one page: a catalog may keep several records of one artist (old
    releases under one spelling, new under another), and the Hub knows which are theirs (app/library/artists.py).
    Returns the artist, record references, service links and the individual catalog pages.

    `tie`: the artist's records in the catalogs that have none of theirs yet are looked for (by the name, checked by
    the music) and tied to them. Without it the page is of the records known: an artist's first page does not wait
    for that search — the warming (`app.artist_pages`) does it right after."""

    ident = numeric_id(ref)
    who = await artists.by_id(s, ident) if ident is not None else await artists.by_ref(s, ref)
    live: dict[str, ArtistPage] = {}

    def page_state(page: ArtistPage) -> SourceState:
        return "ready" if include_sources else availability(page.albums)

    if who is None:
        if ident is not None:
            raise HTTPException(404, "Исполнитель не найден")
        source, _ = ref_parts(ref)
        page = await tracked(progress, source, get_artist_page(ref), page_state)
        live[ref] = page
        match, allow_name_match = await _profile_holder(s, page, progress)
        async with _artist_registration:
            if match is not None:
                await profiles.tie_profile(s, match.id, ref)
            who = await artists.who(s, page.artist.name, ref, "catalog", allow_name_match=allow_name_match)
            await s.commit()
        if who is None:
            raise HTTPException(404, "Исполнитель не найден")

    async def other(r: str) -> ArtistPage | None:
        try:
            return await tracked(progress, r.partition(":")[0], get_artist_page(r), page_state)
        except HTTPException as e:
            log.info("artist %s: the record %s is not read: %s", who.id, r, e.detail)
            return None

    async def read_profiles() -> None:
        all_refs = await artists.profiles(s, who.id)
        has_clean = any(r.startswith(("sp:", "am:", "ym:", "mb:")) for r in all_refs)
        refs = [r for r in all_refs if r not in live and r not in attempted
                and not (has_clean and r.startswith("dz:"))
                and (lookup.source_available(r) or (r.startswith("hm:") and svc.hitmoz_catalog is not None))]
        attempted.update(refs)
        live.update((p.artist.ref, p) for p in await asyncio.gather(*(other(r) for r in refs)) if p is not None)

    attempted: set[str] = set()
    await read_profiles()
    order = {"sp": 4, "am": 3, "ym": 2, "mb": 1, "dz": 0}

    def priority(p: ArtistPage) -> tuple[int, int]:
        return order.get(p.artist.source, 1), p.artist.nb_fans or 0

    page = max(live.values(), key=priority, default=None)
    if page is not None and tie:
        await _tie_yandex(s, who, page, progress)
        if page.artist.source != "am":
            await _tie_apple(s, who, page, progress)
        await s.commit()
        if not any(r.startswith("sp:") for r in await artists.profiles(s, who.id)):
            if spotify := await spotify_profile(page, progress):
                await profiles.tie_profile(s, who.id, spotify.artist.ref)
                await s.commit()
        if page.artist.source != "mb":
            await _tie_musicbrainz(s, who, page, progress)
            await s.commit()
    if tie:
        await read_profiles()
    if observed is not None:
        observed.update(live)
    rows = list(await s.scalars(select(ArtistRef).where(ArtistRef.artist_id == who.id)
                                .order_by(ArtistRef.tied_at, ArtistRef.ref)))
    has_clean_saved = any(r.ref.startswith(("sp:", "am:", "ym:", "mb:")) for r in rows)
    saved = []
    for row in rows:
        if current := live.get(row.ref):
            data = current.model_dump(mode="json")
            if row.page_json != data:
                row.page_json = data
        elif row.page_json and not (has_clean_saved and row.ref.startswith("dz:")):
            try:
                saved.append(ArtistPage.model_validate(row.page_json))
            except ValidationError:
                log.warning("Invalid artist snapshot: %s", row.ref)
    await s.commit()
    live_pages = [p for p in live.values() if not (has_clean_saved and p.artist.source == "dz")]
    pages = [*sorted(live_pages, key=priority, reverse=True), *sorted(saved, key=priority, reverse=True)]
    records = list(dict.fromkeys([*(p.artist.ref for p in pages), *(r.ref for r in rows)]))
    if not pages:
        return CatalogArtist(ref=f"artist:{who.id}", source="nd", id=str(who.id), name=who.name,
                             hub_artist_id=who.id), records, [], []
    main = pages[0]
    spotify_pages = [p for p in pages if p.artist.source == "sp"]
    fans = [p.artist.nb_fans for p in pages if p.artist.nb_fans and p.artist.source == main.artist.source]
    artist = main.artist.model_copy(update={"name": who.name, "hub_artist_id": who.id,
                                             "nb_fans": sum(fans) if fans else main.artist.nb_fans})
    if spotify_pages:
        photo = spotify_pages[0].artist
        artist.picture_url = artist.picture_url or photo.picture_url
        artist.picture_small_url = artist.picture_small_url or photo.picture_small_url
        artist.banner_url = photo.banner_url
    sources = [await _source(p) for p in pages] if include_sources else []
    return artist, records, sources, pages


async def artist_albums(
    s: AsyncSession, albums: list[CatalogAlbum], progress: SourceProgress | None = None, *, discover: bool = True,
) -> dict[str, list[CatalogAlbum]]:
    by_ref: dict[str, CatalogAlbum] = {}
    for a in albums:
        by_ref.setdefault(a.ref, a)
    rows = list(by_ref.values())
    confirmed = (await release_matches.discover(s, rows, lambda a: tracked(progress, a.source, release_records.get_album(a.ref)))
                 if discover else await release_matches.groups_for(s, by_ref))
    release_roots, _ = await registry.addresses(s, by_ref)
    groups: dict[str, list[CatalogAlbum]] = {}
    by_root: dict[int, str] = {}
    singles: list[CatalogAlbum] = []
    for a in rows:
        if group := confirmed.get(a.ref):
            head = release_matches.combined(group)
            key = head.ref
            if key not in groups:
                groups[key] = [head, *(other for other in group if other.ref != head.ref)]
                for item in group:
                    if (rid := release_roots.get(item.ref)) is not None:
                        by_root.setdefault(rid, key)
        else:
            singles.append(a)
    # First attach singletons that already share an active CatalogRelease root with a confirmed group.
    unmatched: list[CatalogAlbum] = []
    for a in singles:
        rid = release_roots.get(a.ref)
        if rid is not None and rid in by_root:
            grp = groups[by_root[rid]]
            if not any(x.ref == a.ref for x in grp):
                grp.append(a)
        else:
            unmatched.append(a)
    # Group remaining singletons via O(N) canonical title buckets + shared CatalogRelease root.
    if unmatched:
        bucket_groups: dict[str, list[list[CatalogAlbum]]] = {}
        for grp in groups.values():
            tk = release_records.release_title_key(grp[0].title)
            if tk:
                bucket_groups.setdefault(tk, []).append(grp)
        for a in unmatched:
            rid = release_roots.get(a.ref)
            if rid is not None and rid in by_root:
                grp = groups[by_root[rid]]
                if not any(x.ref == a.ref for x in grp):
                    grp.append(a)
                continue
            tk = release_records.release_title_key(a.title)
            cands = bucket_groups.get(tk, []) if tk else []
            matches = [
                grp for grp in cands
                if all(release_records.same_release(a, b, linked_profiles=True) for b in grp)
            ]
            if len(matches) == 1:
                matches[0].append(a)
            else:
                groups[a.ref] = [a]
                if rid is not None:
                    by_root.setdefault(rid, a.ref)
                if tk:
                    bucket_groups.setdefault(tk, []).append(groups[a.ref])
    return groups


async def library_artist_albums(s: AsyncSession, artist_id: int, *, with_tracks: bool = False) -> list[CatalogAlbum]:
    ids = list(await s.scalars(select(AlbumArtist.album_id).where(AlbumArtist.artist_id == artist_id)))
    return [album for aid in ids if (album := await registry.library_album(s, aid, with_tracks=with_tracks)) is not None]


ARTIST_URLS = {"dz": "https://www.deezer.com/artist/{}", "ym": "https://music.yandex.ru/artist/{}",
               "sp": "https://open.spotify.com/artist/{}", "am": "https://music.apple.com/us/artist/{}",
               "mb": "https://musicbrainz.org/artist/{}"}


def artist_profile_url(ref: str) -> str | None:
    source, _, ident = ref.partition(":")
    template = ARTIST_URLS.get(source)
    return template.format(quote(ident, safe="")) if template and ident else None


async def _source(p: ArtistPage) -> ArtistSourceOut:
    """A record of a catalog as that catalog shows the artist: their name and picture there, how many follow them —
    and, where the catalog says it (Yandex), how many listened in the last month."""
    a = p.artist
    heard = None
    if a.source == "ym" and svc.yandex is not None:
        try:
            heard = await svc.yandex.listeners(a.id)
        except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
            log.info("artist %s: listeners not read: %r", a.ref, e)
    return ArtistSourceOut(service=CATALOG_SERVICES[a.source] if a.source in ARTIST_URLS else "catalog", ref=a.ref, name=a.name,
                           picture_url=a.picture_small_url or a.picture_url, followers=a.nb_fans, listeners=heard,
                           monthly_listeners=a.monthly_listeners,
                           releases=len(p.albums), url=artist_profile_url(a.ref))


class RankedTrack(BaseModel):
    track: CatalogTrack
    source: str


class ArtistAssembly(BaseModel):
    """An artist's page as the catalogs give it, the same for everyone: what is kept (`app.artist_pages`). What is
    of a listener (♥, the library's copies) and what the Hub's own choices are (the photo, the wide picture, the
    library's own releases) is put on it when it is shown (`present_artist`)."""

    who_id: int
    # who the artist is called here and the records tied to them, when it was put together: a page of another name
    # or of other records is not theirs any more (`still_theirs`), nor one of other releases left out as a namesake's
    name: str
    profile_refs: list[str]
    excluded: int
    artist: CatalogArtist
    records: list[str]
    sources: list[ArtistSourceOut]
    albums: list[CatalogAlbum]  # one of each release, without its tracks
    found_in: dict[str, list[str]]  # of a release: the catalogs that have it
    ranked: list[RankedTrack]
    has_pages: bool
    banner: str | None  # the wide picture found (the Hub's own choice is put over it when shown)


def _excluded(records: list[str]) -> int:
    return sum(len(namesakes.of(r)) for r in records)


async def still_theirs(s: AsyncSession, who: Any, page: ArtistAssembly) -> bool:
    return (page.name == who.name and page.profile_refs == sorted(await artists.profiles(s, who.id))
            and page.excluded == _excluded(page.records))


async def assemble_artist(s: AsyncSession, ref: str, *, progress: SourceProgress | None = None,
                          tie: bool = True, timer: SourceTimer | None = None) -> ArtistAssembly:
    """What the catalogs say of the artist, put together: their records, releases (one of each), the most listened
    tracks, the wide picture. How long each step and each catalog took goes to the log."""

    t0 = time.monotonic()
    steps: list[str] = []

    def step(name: str, since: float) -> float:
        now = time.monotonic()
        steps.append(f"{name} {now - since:.1f} s")
        return now

    timer = timer or SourceTimer(progress)
    observed: set[str] = set()
    profile, records, sources, pages = await whole_artist(s, ref, progress=timer, tie=tie, observed=observed)
    # what each record has of its own, as its page says — for nothing: an empty one is untied (`catalog.profiles`)
    for page in pages:
        if page.artist.source in ("sp", "am", "dz", "ym"):
            await profiles.record(s, page.artist.ref, profiles.own(page.artist.ref, page.albums))
    await s.commit()  # who the record is of is known from now on
    t = step("records", t0)
    # Persist freshly fetched discographies BEFORE discovery so save_pairs -> registry.remember always merges into real roots.
    fresh_pages = [page for page in pages if page.artist.ref in observed and page.albums]
    if fresh_pages:
        await discographies.save(s, (a for page in fresh_pages for a in page.albums), {
            page.artist.ref: {a.ref for a in page.albums} for page in fresh_pages
        }, set(), summary=True)
        await s.commit()
        notify()
    groups = await artist_albums(s, [a for page in pages for a in page.albums], timer)
    t = step("releases", t)
    assert profile.hub_artist_id is not None
    who = await artists.by_id(s, profile.hub_artist_id)
    assert who is not None
    heads = [group[0].model_copy(update={"tracks": None}) for group in groups.values()]
    said, _ = looks.banner(who.id, await looks.of(s, who.id))

    title_hints = [t.title for p in pages for t in p.top_tracks] + [a.title for a in heads]

    async def found_banner() -> str | None:
        if said:
            return None
        return profile.banner_url or (await banners.url_of(profile, title_hints) if pages else None)

    async def no_links() -> list[ArtistSourceOut]:
        return []

    ranked = popular.ranked(pages)
    banner, extra_links = await asyncio.gather(
        found_banner(),
        external_profiles.links_for(profile, title_hints) if pages else no_links(),
    )
    have_services = {src.service for src in sources}
    all_sources = [*sources, *(link for link in extra_links if link.service not in have_services)]
    step("picture", t)
    log.info("artist %s (%s)%s: %.1f s — %s; %s", who.id, who.name, "" if tie else " without the search of records",
             time.monotonic() - t0, ", ".join(steps), timer.said())
    return ArtistAssembly(
        who_id=who.id, name=who.name, profile_refs=sorted(await artists.profiles(s, who.id)),
        excluded=_excluded(records), artist=profile, records=records, sources=all_sources, albums=heads,
        found_in={key: release_records.album_sources(group) for key, group in groups.items()},
        ranked=[RankedTrack(track=t, source=src) for t, src in ranked], has_pages=bool(pages), banner=banner)


async def present_artist(s: AsyncSession, who: Any, page: ArtistAssembly, user_id: int) -> ArtistPageOut:
    """`page` as this listener sees it: ♥ and the library's copies, the library's own releases, the photo and the
    wide picture the listeners chose. Only the database is asked."""

    profile = page.artist
    _, _, saved = await discographies.stored(s, who, with_tracks=False)
    groups = await artist_albums(s, [*saved, *page.albums], discover=False) if saved else {}
    cards = [group[0].model_copy(update={"tracks": None}) for group in groups.values()] if groups else page.albums
    albums = await annotate_albums(s, cards, user_id)
    for album in albums:
        album.found_in = list(dict.fromkeys([*page.found_in.get(album.ref, []), *release_records.album_sources(groups.get(album.ref, []))]))
    represented = {a.library_album_id for a in albums}
    local = [a for a in await library_artist_albums(s, who.id) if int(a.id) not in represented]
    albums.extend(await annotate_albums(s, local, user_id))
    albums = await release_editions.collapse_editions(s, albums, user_id)
    albums.sort(key=lambda a: (a.release_date.year if a.release_date else a.year or 0,
                               a.release_date.month if a.release_date else 0,
                               a.release_date.day if a.release_date else 0), reverse=True)
    look = await looks.of(s, who.id)
    chosen = await looks.photo(s, who, look, chosen_only=True)
    if chosen:
        profile = profile.model_copy(update={"picture_url": chosen[0], "picture_small_url": chosen[1]})
    said, own_banner = looks.banner(who.id, look)
    banner = own_banner if said else page.banner
    ranked = [(r.track, r.source) for r in page.ranked]
    if not page.has_pages:
        local_tracks = list(await s.scalars(select(Track).join(TrackArtist).join(
            TrackFile, TrackFile.track_id == Track.id,
        ).where(
            TrackArtist.artist_id == who.id, TrackFile.main.is_(True),
        ).order_by(Track.id.desc()).limit(popular.WANT)))
        ranked = [(registry.library_track(t), "library") for t in local_tracks]
    # a song is among the most listened once: of its versions the preferred one
    tracks = await annotate_tracks(s, [t for t, _ in ranked], user_id)
    top = await versions.once(s, [(t, source) for t, (_, source) in zip(tracks, ranked, strict=True)],
                              lambda row: row[0].library_track_id, replace=lambda first, preferred: (preferred[0], first[1]))
    album_art = {a.ref: a for a in albums if a.cover_url or a.cover_small_url}
    for track, _ in top:
        if track.cover_url or track.cover_small_url:
            continue
        if album := album_art.get(track.album_ref):
            track.cover_url, track.cover_small_url = album.cover_url, album.cover_small_url
        elif track.source in COVER_CATALOGS:
            track.cover_url = track.cover_small_url = f"/api/catalog/track/{quote(track.ref, safe='')}/cover"
    return ArtistPageOut(
        artist=profile,
        top_tracks=[t for t, _ in top], top_track_sources=[source for _, source in top],
        banner_url=banner,
        albums=[a for a in albums if a.record_type == "album"],
        singles=[a for a in albums if a.record_type in ("single", "ep")],
        compilations=[a for a in albums if a.record_type == "compile"],
        excluded=page.excluded, profiles=page.records,
        sources=page.sources,  # where the artist is known: the catalog's records of them
    )
