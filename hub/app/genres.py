"""Enrich known tracks in small batches without delaying playback or opening a list."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert

from app import tag_taxonomy, tags
from app.catalog import release_matches
from app.catalog.identity import matched_track
from app.catalog.models import CatalogAlbum, CatalogNotFound
from app.catalog.spotify import ID
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.mixes.sources import (
    lastfm_artist_tags,
    lastfm_configured,
    lastfm_track_tags,
    listenbrainz_artist_tags_batch,
    musicbrainz_artist_tags,
)
from app.models.artists import Artist, TrackArtist
from app.models.base import utcnow
from app.models.library import Album, Track, TrackLink
from app.services import svc

log = logging.getLogger(__name__)
BATCH_SIZE = 32
REFRESH = timedelta(days=30)
RETRY = timedelta(days=1)
# Last.fm's freeform tags include moods, artist names, years and personal notes.
GENRE_WORDS = set("""
    pop|dance|electronic|electronica|electro|edm|rock|alternative|alternative rock|indie|indie rock|indie pop|
    hip hop|hip-hop|rap|trap|r&b|soul|funk|disco|jazz|blues|metal|heavy metal|punk|folk|country|classical|
    ambient|house|techno|trance|drum and bass|dubstep|breakbeat|hardcore|trip hop|downtempo|experimental|
    synthpop|synth-pop|new wave|post-punk|shoegaze|grunge|k-pop|j-pop|j-rock|vocaloid|city pop|chiptune|
    reggae|ska|latin|bossa nova|samba|reggaeton|afrobeats|phonk|hardstyle|hyperpop|lo-fi|lofi|noise|gothic rock
""".replace("\n", "").strip().split("|"))
GENRE_WORDS = {word.strip() for word in GENRE_WORDS}


def _spotify_key(track: Track, linked: str | None) -> str | None:
    ref = track.ref or ""
    candidates = [ref[3:] if ref.startswith("sp:") else "", linked, (track.catalog or {}).get("spotify_id")]
    return next((key for key in candidates if key and ID.fullmatch(key)), None)


def _album_ref(track: Track, deezer_id: str | None) -> str | None:
    return (track.catalog or {}).get("album_ref") or (f"dz:{deezer_id}" if deezer_id else None)


def _release_genres(albums: list[CatalogAlbum]) -> dict[str, list[str]]:
    return {tags.RELEASE_GENRE_SOURCES[a.source]: tags.genre_names([a.genre] if a.genre else [])
            for a in albums if a.source in tags.RELEASE_GENRE_SOURCES}


async def enrich_batch() -> int:
    now = utcnow()
    due = or_(Track.genres_checked_at.is_(None), Track.genres_checked_at <= now - REFRESH)
    link = and_(TrackLink.track_id == Track.id, TrackLink.service == "spotify")
    async with session_scope() as s:
        rows = (await s.execute(
            select(Track, TrackLink.external_id, Album.deezer_album_id)
            .outerjoin(TrackLink, link).outerjoin(Album, Album.id == Track.album_id)
            .where(due, Track.artist != "", Track.title != "")
            .order_by(Track.genres_checked_at.asc().nulls_first(),
                      or_(TrackLink.external_id.is_not(None), Track.ref.like("sp:%")).desc(), Track.id.desc())
            .limit(BATCH_SIZE)
        )).all()
        refs = {ref for track, _, dz in rows if (ref := _album_ref(track, dz))}
        groups = await release_matches.groups_for(s, refs)
        row_ids = [track.id for track, _, _ in rows]
        artist_cache: dict[int, tuple[datetime | None, dict[str, list[str]] | None]] = {}
        if row_ids:
            for tid, checked_at, a_gs in (await s.execute(
                select(TrackArtist.track_id, Artist.genres_checked_at, Artist.genre_sources)
                .join(Artist, Artist.id == TrackArtist.artist_id)
                .where(TrackArtist.track_id.in_(row_ids), TrackArtist.position == 0)
            )).all():
                artist_cache[tid] = (checked_at, a_gs if isinstance(a_gs, dict) else None)
    if not rows:
        return 0

    gate = asyncio.Semaphore(3)
    failures: set[int] = set()

    async def spotify_key(track: Track, linked: str | None) -> str | None:
        if (key := _spotify_key(track, linked)) or svc.spotify is None:
            return key
        if not track.isrc and not (track.album and track.duration_s):
            return None
        try:
            async with gate, asyncio.timeout(10):
                result = await svc.spotify.search(f"{track.artist} {track.title}", kinds=("track",), limit=12)
            match = matched_track(track, result.tracks)
            return match.id if match else None
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError):
            failures.add(track.id)
            return None

    async def release_genres(ref: str) -> dict[str, list[str]] | None:
        if group := groups.get(ref):
            return _release_genres(group)
        if ref.partition(":")[0] not in tags.RELEASE_GENRE_SOURCES:
            return {}

        try:
            async with gate, asyncio.timeout(10):
                return _release_genres([await svc.album(ref)])
        except CatalogNotFound:
            return {}
        except EXTERNAL_ERRORS:
            return None

    async def listener_tags(track: Track) -> list[str] | None:
        if not await lastfm_configured():
            return None
        try:
            async with gate, asyncio.timeout(10):
                return await lastfm_track_tags(track.artist, track.title)
        except EXTERNAL_ERRORS:
            failures.add(track.id)
            return None

    async def artist_tags(name: str) -> list[str] | None:
        if not await lastfm_configured():
            return None
        try:
            async with gate, asyncio.timeout(10):
                return await lastfm_artist_tags(name, limit=8)
        except EXTERNAL_ERRORS:
            return None

    refs = sorted(refs)
    keys, release_rows, listener_rows = await asyncio.gather(
        asyncio.gather(*(spotify_key(track, linked) for track, linked, _ in rows)),
        asyncio.gather(*(release_genres(ref) for ref in refs)),
        asyncio.gather(*(listener_tags(track) for track, _, _ in rows)),
    )
    need_artist_names = sorted({
        track.artist
        for (track, _, _), listener in zip(rows, listener_rows, strict=True)
        if track.artist and (
            listener is None or sum(1 for name in listener if tag_taxonomy.is_known_tag(name)) < 2
        )
    })
    artist_tag_map: dict[str, list[str]] = {}
    if need_artist_names:
        fetched = await asyncio.gather(*(artist_tags(name) for name in need_artist_names))
        for name, values in zip(need_artist_names, fetched, strict=True):
            if values is not None:
                artist_tag_map[name] = values

    mb_artist_map: dict[str, list[str]] = {}
    cached_mb_by_track: dict[int, list[str]] = {}
    need_mb_names: dict[str, list[int]] = {}
    sample_titles: dict[str, str] = {}
    for (track, _, _), listener in zip(rows, listener_rows, strict=True):
        if not track.artist:
            continue
        lfm_known = sum(1 for name in (listener or ()) if tag_taxonomy.is_known_tag(name))
        lfm_artist_known = sum(
            1 for name in (artist_tag_map.get(track.artist) or ()) if tag_taxonomy.is_known_tag(name)
        )
        if lfm_known >= 2 or lfm_artist_known > 0:
            continue
        cached_entry = artist_cache.get(track.id)
        if cached_entry is not None:
            checked_at, a_gs = cached_entry
            cached_mb_tags = list((a_gs or {}).get("musicbrainz") or ())
            if checked_at is not None and (
                (bool(cached_mb_tags) and checked_at > now - REFRESH)
                or checked_at > now - RETRY
            ):
                cached_mb_by_track[track.id] = cached_mb_tags
                continue
        need_mb_names.setdefault(track.artist, []).append(track.id)
        if track.title and track.artist not in sample_titles:
            sample_titles[track.artist] = track.title
    if need_mb_names:
        # Prefer ListenBrainz's mirrored MusicBrainz tags (batch, tokenless, no 1 req/s limit).
        lb_failed = False
        if sample_titles:
            try:
                async with asyncio.timeout(25):
                    lb_tags = await listenbrainz_artist_tags_batch(sample_titles, limit=14)
                for name, vals in lb_tags.items():
                    if vals:
                        mb_artist_map[name] = vals
            except EXTERNAL_ERRORS:
                lb_failed = True
        remaining = {n: tids for n, tids in need_mb_names.items() if n not in mb_artist_map}
        if remaining and svc.musicbrainz is not None:
            # Run sequentially so multiple artists do not time out waiting behind MusicBrainz's 1 req/s limiter.
            for name, track_ids in remaining.items():
                try:
                    async with asyncio.timeout(20):
                        mb_artist_map[name] = await musicbrainz_artist_tags(name, limit=14)
                except EXTERNAL_ERRORS:
                    failures.update(track_ids)
        elif lb_failed and remaining:
            for track_ids in remaining.values():
                failures.update(track_ids)

    releases = dict(zip(refs, release_rows, strict=True))
    spotify: dict[str, list[str]] = {}
    if svc.spotify is not None and any(keys):
        try:
            spotify = await svc.spotify.track_genres([key for key in keys if key])
        except (*EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
            log.info("Spotify guest genres unavailable: %s", type(error).__name__)

    changed = []
    async with session_scope() as s:
        ids = [track.id for track, _, _ in rows]
        current = {track.id: track for track in await s.scalars(select(Track).where(Track.id.in_(ids)))}
        artist_by_track: dict[int, Artist] = {}
        if ids:
            for tid, artist_row in (await s.execute(
                select(TrackArtist.track_id, Artist)
                .join(Artist, Artist.id == TrackArtist.artist_id)
                .where(TrackArtist.track_id.in_(ids), TrackArtist.position == 0)
            )).all():
                artist_by_track[tid] = artist_row
        for (snapshot, linked, dz), key, listener in zip(rows, keys, listener_rows, strict=True):
            track = current.get(snapshot.id)
            if track is None or (track.artist, track.title, track.album_id, track.ref, track.catalog) != (
                snapshot.artist, snapshot.title, snapshot.album_id, snapshot.ref, snapshot.catalog
            ):
                continue
            source_values = dict(track.genre_sources or {})
            release = releases.get(_album_ref(snapshot, dz), {})
            updates = dict(release or {})
            if key in spotify:
                updates["spotify"] = tags.genre_names(spotify[key])
            artist_lfm = artist_tag_map.get(snapshot.artist)
            if artist_lfm is not None and (artist_row := artist_by_track.get(track.id)) is not None:
                clean_artist = tags.genre_names([name for name in artist_lfm if tag_taxonomy.is_known_tag(name)])
                a_sources = dict(artist_row.genre_sources or {})
                if clean_artist:
                    a_sources["lastfm"] = clean_artist
                elif "lastfm" not in a_sources:
                    a_sources.pop("lastfm", None)
                artist_row.genre_sources = a_sources or None
                if clean_artist or snapshot.artist not in need_mb_names or snapshot.artist in mb_artist_map:
                    artist_row.genres_checked_at = now
            artist_mb = mb_artist_map.get(snapshot.artist)
            if artist_mb is not None:
                clean_mb = tags.genre_names(
                    [name for name in artist_mb if tag_taxonomy.is_trusted_mb_tag(name, is_genre=False, count=2)]
                )
                if (artist_row := artist_by_track.get(track.id)) is not None:
                    a_sources = dict(artist_row.genre_sources or {})
                    if clean_mb:
                        a_sources["musicbrainz"] = clean_mb
                    artist_row.genre_sources = a_sources or None
                    artist_row.genres_checked_at = now
                if clean_mb:
                    updates["musicbrainz"] = clean_mb
            elif cached_mb := cached_mb_by_track.get(track.id):
                clean_cached_mb = tags.genre_names(
                    [name for name in cached_mb if tag_taxonomy.is_trusted_mb_tag(name, is_genre=False, count=2)]
                )
                if clean_cached_mb:
                    updates["musicbrainz"] = clean_cached_mb
            merged_listener: list[str] | None = None
            if listener is not None:
                merged_listener = list(listener)
            if artist_lfm and sum(1 for name in (listener or ()) if tag_taxonomy.is_known_tag(name)) < 2:
                merged_listener = [*(merged_listener or ()), *artist_lfm]
            if merged_listener is not None:
                known = tags.genre_evidence({**source_values, **updates})
                updates["lastfm"] = tags.genre_names(
                    [name for name in merged_listener if tag_taxonomy.is_known_tag(name) or name.casefold() in known]
                )
            source_values = {source: names for source, names in {**source_values, **updates}.items() if names}
            if source_values != (track.genre_sources or {}):
                track.genre_sources = source_values
                changed.append(track.id)
            retry = track.id in failures or (key is not None and key not in spotify and svc.spotify is not None) or release is None
            track.genres_checked_at = now - REFRESH + RETRY if retry else now
            if key and not linked and not _spotify_key(snapshot, None):
                await s.execute(insert(TrackLink).values(track_id=track.id, service="spotify", external_id=key)
                                .on_conflict_do_nothing())
        if changed:
            await s.flush()
            await tags.sync(s, changed)
    if changed:
        bus.broadcast("genres", {})
    return len(rows)


async def loop() -> None:
    await asyncio.sleep(10)
    while True:
        delay = 60
        try:
            if await enrich_batch():
                delay = 10
        except Exception:
            log.exception("genre enrichment failed")
        await asyncio.sleep(delay)
