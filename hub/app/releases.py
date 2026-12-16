"""«Релизы»: what the artists a user follows have put out lately.

Following an artist is «Подписаться» on the artist's page (a typed favorite, app/favorites.py) — a liked track does
not make its artist followed. Twice a day the Hub reads each followed artist's releases in the catalog and keeps the
ones of the last `WINDOW_DAYS` it has not kept yet (`artist_releases`), each with its tracks; the feed shows them
newest first, the ones the user has not seen marked, and the artists themselves with what they released last. An
artist that is no longer followed leaves the feed, its rows stay.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import timings
from app.catalog import artist_page, lookup, profiles, registry, release_matches
from app.catalog.models import CatalogAlbum, CatalogNotFound, CatalogTrack, split_ref
from app.catalog.schemas import TrackOut
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.favorites import snapshot
from app.library import artists
from app.library import artists as artist_names
from app.library.owned import annotate_tracks
from app.made import Made
from app.mixes import build
from app.models.accounts import User
from app.models.artists import ArtistRef
from app.models.base import utcnow
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.plays import PlayEvent
from app.models.releases import ArtistRelease, ArtistReleaseCheck
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)

WINDOW_DAYS = 90  # a release older than this is not news
CHECK_EVERY = timedelta(hours=12)
LOOP_S = 3600
FEED_LIMIT = 300
TYPES = ("album", "ep", "single", "compilation")
TRACKS_PARALLEL = 4  # releases whose tracks are asked of the catalog at once
FILL_AT_ONCE = 24  # releases kept without tracks that one opening of the feed waits for; the loop does the rest

_lock = asyncio.Lock()  # one refresh at a time: the feed's own lookup and the loop do not add a release twice


async def albums_of(ref: str, name: str) -> list[CatalogAlbum]:
    src, id_ = split_ref(ref)
    if src == "dz" and svc.deezer is not None:
        return await svc.deezer.artist_albums_now(id_, name)
    return (await svc.artist_page(ref)).albums


async def picture_of(ref: str) -> str | None:
    """The artist's photo in the catalog (a small one: it is shown as a circle in a list)."""
    src, id_ = split_ref(ref)
    a = await svc.deezer.get_artist(id_) if src == "dz" and svc.deezer is not None else (await svc.artist_page(ref)).artist
    return a.picture_small_url or a.picture_url


async def tracks_of(album_ref: str) -> list[CatalogTrack]:
    return (await svc.album(album_ref, credited=True)).tracks or []


async def _tracks(refs: list[str]) -> dict[str, list[dict[str, Any]]]:
    """The tracks of these releases as they are kept; a release the catalog did not answer for is not in it."""
    gate = asyncio.Semaphore(TRACKS_PARALLEL)
    out: dict[str, list[dict[str, Any]]] = {}

    async def one(ref: str) -> None:
        async with gate:
            try:
                out[ref] = [t.model_dump(mode="json") for t in await tracks_of(ref)]
            except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
                log.info("releases: no tracks of %s: %r", ref, e)

    await asyncio.gather(*(one(r) for r in refs))
    return out


@dataclass
class Follow:
    """An artist the user follows: `ref` in the catalog; `like_ref`/`nd_id` — what the follow itself is kept by
    (an artist followed in the library has no catalog ref of their own), to unfollow by."""

    ref: str
    name: str
    like_ref: str | None
    nd_id: str | None
    since: datetime | None


# the follows of each user, by what they are made of (`_follows_version`): made of the likes of artists and the
# catalogs' records of them, asked by every opening of «Подписки» and its counter
_follows: Made[list[Follow]] = Made(keep_s=600)


async def _follows_version(s: AsyncSession, user_id: int) -> str:
    likes = (await s.execute(select(func.count(), func.max(PlayEvent.id)).where(
        PlayEvent.user_id == user_id, PlayEvent.target_type == "artist",
        PlayEvent.kind.in_(("like", "unlike"))))).one()
    records = (await s.execute(select(func.count(), func.max(ArtistRef.tied_at)))).one()
    return f"{likes[0]}:{likes[1]}/{records[0]}:{records[1]}"


async def follows(s: AsyncSession, user_id: int) -> list[Follow]:
    """The artists the user follows, the latest followed first (kept made while what they are made of is the same)."""
    async def make() -> list[Follow]:
        return await _make_follows(s, user_id)

    return await _follows.get(user_id, await _follows_version(s, user_id), make)


async def _make_follows(s: AsyncSession, user_id: int) -> list[Follow]:
    """The artists the user follows, the latest followed first. One followed in the library (no catalog ref) is
    looked up in the catalog by its name."""
    out: dict[str, Follow] = {}
    for st in (await snapshot(s, user_id, only="artist")).values():
        if st.target_type != "artist" or not st.liked:
            continue
        name = str((st.data or {}).get("name") or "")
        ref = st.ref if st.ref and st.ref.startswith(("dz:", "sp:", "ym:")) else None
        if ref is None:
            holder = await artists.by_ref(s, st.ref) if st.ref else None
            if holder is not None:
                refs = await artists.profiles(s, holder.id)
                ref = next(iter(lookup.preferred_refs(refs)), None) or next(iter(refs), None)
        if ref is None and name:
            try:
                ref = await build.artist_by_name(name)
            except (CatalogNotFound, *EXTERNAL_ERRORS) as e:  # the catalog is away: this artist waits for the next look
                log.info("releases: artist %r not found in the catalog: %r", name, e)
        if ref:
            out.setdefault(ref, Follow(ref=ref, name=name, like_ref=st.ref, nd_id=st.nd_id, since=st.since))
    return sorted(out.values(), key=lambda f: f.since.replace(tzinfo=None) if f.since else datetime.min,
                  reverse=True)


async def _records(s: AsyncSession, whom: list[Follow]) -> dict[str, Follow]:
    """Every record the catalog keeps of the followed artists -> the follow it belongs to (one artist may have
    several, and a new release may come out under any — app/library/artists.py). Read at once for all of them."""

    out: dict[str, Follow] = {}
    for f in whom:
        out.setdefault(f.ref, f)
    holders = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id)
                                    .where(ArtistRef.ref.in_([f.ref for f in whom])))).all()) if whom else {}
    refs_of: dict[int, list[str]] = defaultdict(list)
    if holders:
        for artist_id, ref in (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(
                ArtistRef.artist_id.in_(set(holders.values()))).order_by(ArtistRef.tied_at, ArtistRef.ref))).all():
            refs_of[artist_id].append(ref)
    for f in whom:
        for ref in refs_of.get(holders.get(f.ref, -1), []):
            out.setdefault(ref, f)
    return out


async def followed(s: AsyncSession, user_id: int) -> dict[str, str]:
    """catalog ref -> name of the artists the user follows: every record the catalog keeps of each of them."""
    return {ref: f.name for ref, f in (await _records(s, await follows(s, user_id))).items()}


_CATALOG_SOURCES = frozenset({"sp", "am", "dz", "ym"})


def _known_album(row: ArtistRelease, saved_json: object) -> CatalogAlbum | None:
    """Reconstruct a CatalogAlbum for a previously recorded ArtistRelease so cross-run matching can compare against it."""
    album: CatalogAlbum | None = None
    if saved_json is not None:
        try:
            album = CatalogAlbum.model_validate(saved_json)
        except ValidationError as err:
            log.debug("releases: ignoring invalid saved album json for %s: %r", row.album_ref, err)
            album = None
    if album is None:
        src, id_ = split_ref(row.album_ref)
        if src not in _CATALOG_SOURCES or not id_:
            return None
        try:
            album = CatalogAlbum.model_validate({
                "ref": row.album_ref, "source": src, "id": id_, "title": row.title, "artist": row.artist,
                "artist_ref": row.artist_ref, "record_type": row.record_type, "release_date": row.release_date,
                "cover_url": row.cover_url, "nb_tracks": row.nb_tracks,
            })
        except ValidationError as err:
            log.debug("releases: ignoring invalid release row %s: %r", row.album_ref, err)
            return None
    if not album.tracks and row.tracks_json:
        try:
            tracks = [CatalogTrack.model_validate(t) for t in row.tracks_json]
            if tracks:
                album = album.model_copy(update={"tracks": tracks, "nb_tracks": album.nb_tracks or len(tracks)})
        except ValidationError as err:
            log.debug("releases: ignoring invalid saved tracks json for %s: %r", row.album_ref, err)
    return album


async def _artist_buckets(s: AsyncSession, artist_refs: set[str]) -> dict[str, str]:
    """Map every artist profile ref to a shared bucket key (`artist:<id>` when linked, else the ref itself)."""
    if not artist_refs:
        return {}
    rows = (await s.execute(select(ArtistRef.ref, ArtistRef.artist_id).where(ArtistRef.ref.in_(artist_refs)))).all()
    mapped = {ref: f"artist:{artist_id}" for ref, artist_id in rows}
    return {ref: mapped.get(ref, ref) for ref in artist_refs}


async def _discover_against_known(
    s: AsyncSession,
    pending: dict[str, tuple[str, CatalogAlbum]],
    known_releases: list[ArtistRelease],
    known_addrs: dict[str, int],
) -> dict[str, list[CatalogAlbum]]:
    """Run release_matches.discover per artist bucket comparing new candidates against each other AND known releases."""
    if not pending:
        return {}
    all_artist_refs = {artist_ref for artist_ref, _ in pending.values()} | {r.artist_ref for r in known_releases}
    buckets = await _artist_buckets(s, all_artist_refs)
    pending_by_bucket: dict[str, list[CatalogAlbum]] = defaultdict(list)
    for artist_ref, album in pending.values():
        pending_by_bucket[buckets.get(artist_ref, artist_ref)].append(album)

    relevant_known = [r for r in known_releases if buckets.get(r.artist_ref, r.artist_ref) in pending_by_bucket]
    known_ref_set = {r.album_ref for r in relevant_known}
    ref_jsons: dict[str, object] = {}
    if known_ref_set:
        for ref, blob in (await s.execute(
            select(CatalogReleaseRef.ref, CatalogReleaseRef.album_json).where(
                CatalogReleaseRef.ref.in_(known_ref_set), CatalogReleaseRef.album_json.is_not(None),
            )
        )).all():
            if blob is not None:
                ref_jsons[ref] = blob
    missing_ids = {known_addrs[r.album_ref] for r in relevant_known if r.album_ref not in ref_jsons and r.album_ref in known_addrs}
    rel_jsons: dict[int, object] = {}
    if missing_ids:
        for rid, blob in (await s.execute(
            select(CatalogRelease.id, CatalogRelease.album_json).where(
                CatalogRelease.id.in_(missing_ids), CatalogRelease.album_json.is_not(None),
            )
        )).all():
            if blob is not None:
                rel_jsons[rid] = blob

    known_by_bucket: dict[str, list[CatalogAlbum]] = defaultdict(list)
    for row in relevant_known:
        blob = ref_jsons.get(row.album_ref) or rel_jsons.get(known_addrs.get(row.album_ref, -1))
        if (album := _known_album(row, blob)) is not None:
            known_by_bucket[buckets.get(row.artist_ref, row.artist_ref)].append(album)

    groups: dict[str, list[CatalogAlbum]] = {}
    for bucket, new_albums in pending_by_bucket.items():
        combined_albums = [*new_albums, *known_by_bucket.get(bucket, ())]
        if len(combined_albums) < 2:
            continue
        found_groups = await release_matches.discover(
            s, combined_albums, lambda a: svc.album(a.ref), affected={a.ref for a in new_albums},
        )
        groups.update(found_groups)
    return groups


async def refresh(user_id: int, *, only_new: bool = False) -> int:
    """Look up the releases of the followed artists that are due (`only_new`: only the ones never looked up — an
    artist followed a minute ago). Returns how many releases were added."""
    async with _lock:
        async with session_scope() as s:
            artists = await followed(s, user_id)

            unlinked = {}
            for ref in artists:
                if not ref.startswith("sp:") and (who := await artist_names.by_ref(s, ref)) is not None:
                    if not any(r.startswith("sp:") for r in await artist_names.profiles(s, who.id)):
                        unlinked[ref] = who.id
            checks = {c.artist_ref: c.checked_at for c in (await s.execute(
                select(ArtistReleaseCheck).where(ArtistReleaseCheck.user_id == user_id))).scalars()}
            known_releases = list((await s.execute(select(ArtistRelease).where(
                ArtistRelease.user_id == user_id, ArtistRelease.release_date >= date.today() - timedelta(days=WINDOW_DAYS)))).scalars())
        now = utcnow()
        due = [ref for ref in artists
               if ref not in checks or (not only_new and now - checks[ref] >= CHECK_EVERY)]
        found: dict[str, list[CatalogAlbum]] = {}
        pictures: dict[str, str | None] = {}
        to_tie: dict[str, int] = {}
        found_profiles: set[int] = set()
        for ref in due:  # the network, with no transaction open
            if not lookup.source_available(ref):
                continue
            try:
                found[ref] = await albums_of(ref, artists[ref])
            except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
                log.info("releases: %s not read: %r", ref, e)
                continue
            try:
                pictures[ref] = await picture_of(ref)
            except (CatalogNotFound, *EXTERNAL_ERRORS) as e:  # the photo it had stays
                log.info("releases: no photo of %s: %r", ref, e)
            if ref in unlinked and unlinked[ref] not in found_profiles and svc.spotify is not None:
                try:
                    page = await svc.artist_page(ref)
                    if profile := await artist_page.spotify_profile(page):
                        found_profiles.add(unlinked[ref])
                        sp = profile.artist.ref
                        to_tie[sp] = unlinked[ref]
                        artists[sp] = artists[ref]
                        found[sp] = profile.albums
                        pictures[sp] = profile.artist.picture_small_url or profile.artist.picture_url
                except (CatalogNotFound, *EXTERNAL_ERRORS) as error:
                    log.info("releases: Spotify profile for %s unavailable: %r", ref, error)
        if not found:
            return 0
        today = date.today()
        since = today - timedelta(days=WINDOW_DAYS)
        candidates: dict[str, tuple[str, CatalogAlbum]] = {}
        for ref, albums in found.items():
            for a in albums:
                if a.release_date is not None and since <= a.release_date <= today:
                    candidates.setdefault(a.ref, (ref, a))

        async with session_scope() as s:
            for ref, artist_id in to_tie.items():
                await profiles.tie_profile(s, artist_id, ref)
        async with session_scope() as s:
            known_addrs, _ = await registry.addresses(s, [r.album_ref for r in known_releases])
            cand_addrs, _ = await registry.addresses(s, list(candidates))
            known_refs = {r.album_ref for r in known_releases}
            known_ids = set(known_addrs.values())
            pending = {
                album_ref: pair for album_ref, pair in candidates.items()
                if album_ref not in known_refs and cand_addrs.get(album_ref) not in known_ids
            }
            groups = await _discover_against_known(s, pending, known_releases, known_addrs)
            post_refs = set(pending) | {a.ref for g in groups.values() for a in g}
            post_addrs, _ = await registry.addresses(s, post_refs) if post_refs else ({}, {})
        fresh: list[tuple[str, CatalogAlbum]] = []
        for album_ref in lookup.preferred_refs(pending):
            ref, album = pending[album_ref]
            related = {a.ref for a in groups.get(album_ref, [album])}
            rel_ids = {cid for r in related if (cid := post_addrs.get(r)) is not None}
            if not (known_refs & related) and not (known_ids & rel_ids):
                fresh.append((ref, album))
                known_refs.update(related)
                known_ids.update(rel_ids)
        tracks = await _tracks([a.ref for _, a in fresh])
        added = len(fresh)
        async with session_scope() as s:
            for _, a in fresh:
                related = groups.get(a.ref, [a])
                record = release_matches.combined(related) if len(related) > 1 else a
                if a.ref in tracks and record.ref == a.ref:
                    record = record.model_copy(update={"tracks": [CatalogTrack.model_validate(t) for t in tracks[a.ref]]})
                await registry.remember(s, record, [r.ref for r in related])
        async with session_scope() as s:
            for ref, a in fresh:
                s.add(ArtistRelease(
                    user_id=user_id, artist_ref=ref, artist=a.artist or artists[ref], album_ref=a.ref,
                    title=a.title, record_type=a.record_type, release_date=a.release_date,
                    cover_url=a.cover_small_url or a.cover_url, nb_tracks=a.nb_tracks, found_at=now,
                    tracks_json=tracks.get(a.ref)))
            for ref, albums in found.items():
                out = [a for a in albums if a.release_date is not None and a.release_date <= today]
                last = max(out, key=lambda a: a.release_date, default=None)
                seen = {"checked_at": now, "last_release_date": last.release_date if last else None,
                        "last_release_title": last.title if last else None}
                if pictures.get(ref):
                    seen["picture_url"] = pictures[ref]
                if ref in checks:
                    await s.execute(update(ArtistReleaseCheck).where(
                        ArtistReleaseCheck.user_id == user_id, ArtistReleaseCheck.artist_ref == ref).values(**seen))
                else:
                    s.add(ArtistReleaseCheck(user_id=user_id, artist_ref=ref, **seen))
        if added:
            bus.publish(user_id, "library", {"kind": "releases", "added": added})
        return added


async def unseen(s: AsyncSession, user_id: int, artists: dict[str, str] | None = None) -> int:
    artists = await followed(s, user_id) if artists is None else artists
    if not artists:
        return 0
    rows = (await s.execute(select(ArtistRelease.album_ref, ArtistRelease.seen_at).where(
        ArtistRelease.user_id == user_id, ArtistRelease.artist_ref.in_(artists)))).all()
    if not rows:
        return 0
    ids, _ = await registry.addresses(s, [ref for ref, _ in rows])
    seen_keys = {ids.get(ref, ref) for ref, seen_at in rows if seen_at is not None}
    unseen_keys = {ids.get(ref, ref) for ref, seen_at in rows if seen_at is None}
    return len(unseen_keys - seen_keys)


async def fill_tracks(user_id: int, limit: int = FILL_AT_ONCE, *, repair_credits: bool = False) -> int:
    """Fill missing track lists and, in the background, revisit Deezer releases with incomplete credits."""
    async with _lock:
        previous: dict[str, list[dict[str, Any]]] = {}
        async with session_scope() as s:
            q = select(ArtistRelease.album_ref, ArtistRelease.tracks_json).where(
                ArtistRelease.user_id == user_id, ArtistRelease.release_date >= date.today() - timedelta(days=WINDOW_DAYS),
            ).order_by(ArtistRelease.release_date.desc(), ArtistRelease.id.desc())
            if repair_credits and svc.deezer is not None:
                rows = await s.execute(q)
                selected = [(ref, tracks) for ref, tracks in rows if tracks is None or (
                    ref.startswith("dz:") and any(not t.get("credits_complete") for t in tracks))][:limit]
                refs = [ref for ref, _ in selected]
                previous = {ref: tracks for ref, tracks in selected if tracks is not None}
            else:
                refs = list((await s.scalars(q.with_only_columns(ArtistRelease.album_ref)
                             .where(ArtistRelease.tracks_json.is_(None)).limit(limit))).all())
        if not refs:
            return 0
        tracks = await _tracks(refs)  # the network, with no transaction open
        changed = 0
        async with session_scope() as s:
            for ref, rows in tracks.items():
                if old := previous.get(ref):
                    credited = {track["ref"]: track for track in old if track.get("credits_complete")}
                    rows = [track if track.get("credits_complete") else credited.get(track["ref"], track) for track in rows]
                    if not rows or rows == old:
                        continue
                await s.execute(update(ArtistRelease).where(
                    ArtistRelease.user_id == user_id, ArtistRelease.album_ref == ref).values(tracks_json=rows))
                changed += 1
        return changed


class FollowOut(Schema):
    """A followed artist of «Подписки»."""

    ref: str  # the artist in the catalog
    name: str
    like_ref: str | None  # what the follow itself is kept by: to unfollow by
    nd_id: str | None
    picture_url: str | None
    last_release_date: date | None  # the latest thing they released, however long ago
    last_release_title: str | None
    new: int  # how many of their releases the user has not seen


class FeedReleaseOut(Schema):
    """A release of a followed artist."""

    album_ref: str
    title: str
    artist: str
    artist_ref: str
    record_type: str
    release_date: date
    cover_url: str | None
    nb_tracks: int | None
    new: bool
    unseen_ids: list[int]  # unseen provider rows grouped under this catalog release
    tracks: list[TrackOut] | None  # its tracks; none: the catalog has not been asked for them yet


class ReleasesOut(Schema):
    artists: int  # how many artists are followed
    unseen: int
    following: list[FollowOut]  # the ones with something new first, then by their latest release
    items: list[FeedReleaseOut]


async def feed(s: AsyncSession, user_id: int) -> ReleasesOut:
    """«Подписки»: the followed artists (the ones with something new first, then by their latest release), and what
    they released in the window, newest first, each release with its tracks as the user has them."""

    with timings.phase("follows"):
        whom = await follows(s, user_id)
        artists = await _records(s, whom)  # every record of theirs: a release is the artist's under whichever it came out
    with timings.phase("releases"):
        rows = list((await s.execute(
            select(ArtistRelease).where(ArtistRelease.user_id == user_id, ArtistRelease.artist_ref.in_(artists))
            .order_by(ArtistRelease.release_date.desc(), ArtistRelease.id.desc()).limit(FEED_LIMIT))).scalars()) if artists else []
        addresses, _ = await registry.addresses(s, (r.album_ref for r in rows))
    by_release: dict[int | str, ArtistRelease] = {}
    unseen_ids: dict[int | str, list[int]] = defaultdict(list)
    seen_keys: set[int | str] = set()
    for row in rows:
        key = addresses.get(row.album_ref, row.album_ref)
        prev = by_release.get(key)
        if prev is None or (prev.tracks_json is None and row.tracks_json is not None):
            by_release[key] = row
        if row.seen_at is None:
            unseen_ids[key].append(row.id)
        else:
            seen_keys.add(key)
    for key in seen_keys:
        unseen_ids.pop(key, None)
    rows = list(by_release.values())
    looked = {c.artist_ref: c for c in (await s.execute(
        select(ArtistReleaseCheck).where(ArtistReleaseCheck.user_id == user_id))).scalars()} if artists else {}
    # what was last seen of an artist: of their records, the one with the latest release (the follow's own first)
    checks: dict[str, ArtistReleaseCheck] = {}
    for ref, f in sorted(artists.items(), key=lambda x: x[0] != x[1].ref):
        c = looked.get(ref)
        if c is not None and (f.ref not in checks or (c.last_release_date or date.min) > (checks[f.ref].last_release_date or date.min)):
            checks[f.ref] = c
    kept = [[CatalogTrack.model_validate(t) for t in (r.tracks_json or [])] for r in rows]
    with timings.phase("tracks"):
        told = iter(await annotate_tracks(s, [t for ts in kept for t in ts], user_id))
    fresh: dict[str, int] = {}
    for key, r in by_release.items():
        if unseen_ids[key]:
            fresh[artists[r.artist_ref].ref] = fresh.get(artists[r.artist_ref].ref, 0) + 1

    def last(f: Follow) -> date | None:
        c = checks.get(f.ref)
        return c.last_release_date if c else None

    whom.sort(key=lambda f: (fresh.get(f.ref, 0) > 0, last(f) or date.min), reverse=True)
    return ReleasesOut(
        artists=len(whom),
        unseen=sum(fresh.values()),
        following=[FollowOut(
            ref=f.ref, name=f.name, like_ref=f.like_ref, nd_id=f.nd_id,
            picture_url=checks[f.ref].picture_url if f.ref in checks else None,
            last_release_date=last(f), last_release_title=checks[f.ref].last_release_title if f.ref in checks else None,
            new=fresh.get(f.ref, 0),
        ) for f in whom],
        items=[FeedReleaseOut(
            album_ref=str(key), title=r.title, artist=r.artist,
            artist_ref=artists[r.artist_ref].ref,
            record_type=r.record_type, release_date=r.release_date, cover_url=r.cover_url,
            nb_tracks=r.nb_tracks, new=bool(unseen_ids[key]), unseen_ids=unseen_ids[key],
            tracks=[next(told) for _ in ts] if r.tracks_json is not None else None,
        ) for (key, r), ts in zip(by_release.items(), kept, strict=True)],
    )


async def mark_seen(s: AsyncSession, user_id: int, now: datetime | None = None, *, ids: list[int] | None = None) -> None:
    stmt = update(ArtistRelease).where(ArtistRelease.user_id == user_id, ArtistRelease.seen_at.is_(None))
    if ids is not None:  # Older clients still acknowledge the whole feed with an empty POST.
        stmt = stmt.where(ArtistRelease.id.in_(ids))
    await s.execute(stmt.values(seen_at=now or utcnow()))


async def loop() -> None:
    await asyncio.sleep(300)
    while True:
        try:
            async with session_scope() as s:
                users = list((await s.execute(select(User.id).order_by(User.id))).scalars())
            for user_id in users:
                added = await refresh(user_id)
                if added:
                    log.info("releases: %s new for user %s", added, user_id)
                if await fill_tracks(user_id, repair_credits=True):
                    bus.publish(user_id, "library", {"kind": "releases"})
        except Exception:
            log.exception("releases check failed")
        await asyncio.sleep(LOOP_S)
