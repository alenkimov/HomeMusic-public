"""Explicit inputs to taste math; local batch loading has no network or write side effects."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import any_, literal, or_, select

from app.catalog.models import CATALOGS
from app.favorites import AliasIndex, aliases, subjects_of
from app.library import artists
from app.library.owned import quiet
from app.models.downloads import DownloadItem
from app.models.library import Album, Track, TrackFile
from app.models.mixes import MixSettings
from app.models.plays import Dislike, PlayEvent
from app.models.tags import Tag, TrackTag
from app.song_ids import Ids
from app.taste_exclusions import load_excluded_set


def utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def calendar_cutoff(now: datetime) -> datetime:
    try:
        return now.replace(year=now.year - 3)
    except ValueError:
        return now.replace(year=now.year - 3, day=28)


@dataclass(frozen=True)
class TasteEvent:
    user_id: int
    event_id: str
    ts: datetime
    kind: str
    ref: str | None = None
    nd_song_id: str | None = None
    target_type: str = "track"
    nd_album_id: str | None = None
    nd_artist_id: str | None = None
    target_data: dict[str, Any] | None = None
    reverts_event_id: str | None = None
    position_s: float | None = None
    duration_s: float | None = None
    context: str | None = None
    client: str = "pwa"
    received_at: datetime | None = None
    id: int = 0
    listened_ms: int | None = None


@dataclass(frozen=True)
class Subject:
    target_type: str
    aliases: tuple[str, ...]
    ref: str | None = None
    nd_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TrackMetadata:
    ref: str | None = None
    nd_song_id: str | None = None
    artist: str = ""
    title: str = ""
    duration_s: int | None = None
    album_ref: str | None = None
    album_nd_id: str | None = None
    tags: tuple[str, ...] = ()
    release_year: int | None = None


@dataclass(frozen=True)
class SavedDownload:
    ref: str | None
    nd_song_id: str | None
    at: datetime


@dataclass(frozen=True)
class DislikedTarget:
    ref: str | None = None
    nd_song_id: str | None = None
    artist_ref: str | None = None
    artist: str = ""
    title: str = ""
    at: datetime | None = None


@dataclass(frozen=True)
class TasteSnapshot:
    user_id: int
    events: tuple[TasteEvent, ...] = ()
    subjects: tuple[Subject, ...] = ()
    metadata: tuple[TrackMetadata, ...] = ()
    downloads: tuple[SavedDownload, ...] = ()
    dislikes: tuple[DislikedTarget, ...] = ()
    picked_artists: tuple[dict[str, Any], ...] = ()
    excluded_user_ids: frozenset[int] = frozenset()
    limitations: tuple[str, ...] = ()


async def _load_events_and_ties(
    session, user_id: int, now: datetime, excl,
) -> tuple[list[TasteEvent], set[tuple[int, str]], dict[int, int]]:
    raw_events = (await session.execute(
        select(
            PlayEvent.user_id,
            PlayEvent.event_id,
            PlayEvent.ts,
            PlayEvent.kind,
            PlayEvent.ref,
            PlayEvent.nd_song_id,
            PlayEvent.target_type,
            PlayEvent.nd_album_id,
            PlayEvent.nd_artist_id,
            PlayEvent.target_data,
            PlayEvent.reverts_event_id,
            PlayEvent.position_s,
            PlayEvent.duration_s,
            PlayEvent.context,
            PlayEvent.client,
            PlayEvent.received_at,
            PlayEvent.id,
            PlayEvent.listened_ms,
            PlayEvent.track_id,
        ).where(
            PlayEvent.user_id == user_id,
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.ts <= now,
            PlayEvent.kind.not_in(("progress", "interrupted", "error")),
            or_(
                PlayEvent.ts >= calendar_cutoff(now),
                PlayEvent.kind.in_(("like", "unlike", "dislike", "undislike")),
            ),
        )
    )).all()
    events: list[TasteEvent] = []
    ties: set[tuple[int, str]] = set()
    event_track_ids: dict[int, int] = {}
    for row in raw_events:
        tid = row[18]
        ev = TasteEvent(*row[:18])
        if (
            excl
            and ev.target_type == "track"
            and ev.kind not in ("dislike", "undislike")
            and excl.matches(track_id=tid, ref=ev.ref, nd_song_id=ev.nd_song_id)
        ):
            continue
        events.append(ev)
        if tid and ev.target_type == "track":
            event_track_ids[ev.id] = tid
            for a in aliases(ev):
                if not a.startswith("t:"):
                    ties.add((tid, a))
    return events, ties, event_track_ids


async def _load_downloads(session, user_id: int, now: datetime, excl) -> list[SavedDownload]:
    downloads: list[SavedDownload] = []
    for query_json, created_at, nd, dl_tid in (await session.execute(
        select(DownloadItem.query_json, DownloadItem.created_at, Track.nd_song_id, DownloadItem.track_id)
        .join(Track, Track.id == DownloadItem.track_id)
        .where(DownloadItem.user_id == user_id, DownloadItem.status == "done", DownloadItem.created_at <= now)
    )).all():
        dl_ref = (query_json.get("meta") or {}).get("track_ref")
        if excl and excl.matches(track_id=dl_tid, ref=dl_ref, nd_song_id=nd):
            continue
        if not quiet(query_json):
            downloads.append(SavedDownload(dl_ref, nd, created_at))
    return downloads


async def _load_dislikes(session, user_id: int, now: datetime) -> tuple[DislikedTarget, ...]:
    marked: list[DislikedTarget] = []
    for d_ref, d_nd, d_artist_ref, d_artist, d_title, d_created_at in (await session.execute(
        select(Dislike.ref, Dislike.nd_song_id, Dislike.artist_ref, Dislike.artist, Dislike.title, Dislike.created_at)
        .where(Dislike.user_id == user_id, Dislike.created_at <= now)
    )).all():
        if not d_artist_ref:
            marked.append(DislikedTarget(d_ref, d_nd, None, d_artist or "", d_title or "", d_created_at))
            continue
        # a mark on an artist is of the whole artist: every record a catalog keeps of them, every spelling
        refs_a, names = await artists.whole(session, d_artist_ref, d_artist)
        names = names or [d_artist or ""]
        marked += [DislikedTarget(None, None, r, names[0], "", d_created_at) for r in refs_a]
        marked += [DislikedTarget(None, None, d_artist_ref, n, "", d_created_at) for n in names[1:]]
    return tuple(marked)


async def _resolve_subjects(
    session,
    events: list[TasteEvent],
    downloads: list[SavedDownload],
    dislikes: tuple[DislikedTarget, ...],
    ties: set[tuple[int, str]],
    event_track_ids: dict[int, int],
    excl,
) -> tuple[list[Subject], set[str], set[str], set[str]]:
    # Local verified pairs are metadata, not additional user events.
    ids = Ids(session)
    pairs = {(x.ref, x.nd_song_id) for x in events if x.target_type == "track"}
    pairs.update((x.ref, x.nd_song_id) for x in (*downloads, *dislikes) if not getattr(x, "artist_ref", None))
    subjects = [
        Subject(x.target_type, tuple(x.aliases or ()), x.ref, x.nd_id, x.data or {})
        for x in await subjects_of(
            session,
            events,
            refs=[ref for ref, _ in pairs if ref],
            songs=[nd for _, nd in pairs if nd],
            track_ids=event_track_ids.values(),
        )
        if not (
            excl
            and x.target_type == "track"
            and excl.matches_aliases(x.aliases or (), ref=x.ref, nd_song_id=x.nd_id)
        )
    ]
    await ids.prime(pairs)
    for ref, nd in pairs:
        ref, nd = await ids.complete(ref, nd)
        if ref and nd and not (excl and excl.matches(ref=ref, nd_song_id=nd)):
            subjects.append(Subject("track", (f"ref:{ref}", f"nd:{nd}"), ref, nd))
    # an event that names its track ties whatever else it called it (a song the track had before, a provider's
    # file) to that track: the profile's own events do not carry the track, so the tie goes in as a subject
    subjects.extend(Subject("track", (f"t:{track}", a), None, None) for track, a in sorted(ties))
    index = AliasIndex(events, subjects)
    wanted = {index.key(e) for e in events if aliases(e)}
    wanted.update(index.root(("track", alias)) for ref, nd in pairs for alias in
                  ((f"ref:{ref}",) if ref else (f"nd:{nd}",)) if ref or nd)
    subjects = [x for x in subjects if x.aliases and index.root((x.target_type, min(x.aliases))) in wanted]
    refs = {x.ref for x in events if x.target_type == "track" and x.ref}
    songs = {x.nd_song_id for x in events if x.target_type == "track" and x.nd_song_id}
    refs.update(ref for ref, nd in pairs if ref)
    songs.update(nd for ref, nd in pairs if nd)
    album_refs = {x.ref for x in events if x.target_type == "album" and x.ref}
    for x in events:
        if x.target_type == "album":
            refs.update((x.target_data or {}).get("track_refs") or ())
    for x in subjects:
        if x.target_type == "track":
            refs.update(a[4:] for a in x.aliases if a.startswith("ref:"))
            songs.update(a[3:] for a in x.aliases if a.startswith("nd:"))
        elif x.target_type == "album":
            if x.ref:
                album_refs.add(x.ref)
            refs.update(x.data.get("track_refs") or ())
    return subjects, refs, songs, album_refs


async def _load_metadata(
    session, refs: set[str], songs: set[str], album_refs: set[str], excl,
) -> list[TrackMetadata]:
    filters = []
    if songs:
        filters.append(TrackFile.nd_song_id == any_(literal(list(songs))))
    cat_refs = [r for r in refs if r.partition(":")[0] in CATALOGS]
    if cat_refs:
        filters.append(Track.ref == any_(literal(cat_refs)))
    dz_albums = [r[3:] for r in album_refs if r.startswith("dz:")]
    if dz_albums:
        filters.append(Album.deezer_album_id == any_(literal(dz_albums)))
    other_albums = [r for r in album_refs if not r.startswith("dz:") and r.partition(":")[0] in CATALOGS]
    if other_albums:
        filters.append(Track.catalog["album_ref"].as_string() == any_(literal(other_albums)))
    if not filters:
        return []
    id_query = select(Track.id)
    if songs:
        id_query = id_query.outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
    if dz_albums:
        id_query = id_query.outerjoin(Album, Album.id == Track.album_id)
    matched_ids = set((await session.scalars(id_query.where(or_(*filters)).distinct())).all())
    if not matched_ids:
        return []
    tags_by_track: dict[int, list[str]] = {}
    id_list = list(matched_ids)
    for i in range(0, len(id_list), 500):
        for tid, group, name in (await session.execute(
            select(TrackTag.track_id, Tag.group, Tag.name)
            .join(Tag, Tag.id == TrackTag.tag_id)
            .where(
                TrackTag.track_id == any_(literal(id_list[i:i + 500])),
                Tag.group.in_(("genre", "mood")),
                Tag.user_id.is_(None),
            )
        )).all():
            tags_by_track.setdefault(tid, []).append(f"{group}:{name}")
    query = (
        select(
            Track.id, Track.ref, TrackFile.nd_song_id, Track.artist, Track.title, Track.duration_s,
            Album.deezer_album_id, Track.catalog["album_ref"].as_string(), Track.year, Album.year,
        )
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
        .outerjoin(Album, Album.id == Track.album_id)
        .where(Track.id == any_(literal(id_list)))
        .order_by(Track.id.desc())
    )
    metadata: list[TrackMetadata] = []
    for tr_id, tr_ref, tr_nd, tr_artist, tr_title, tr_dur, dz_alb, cat_alb, tr_year, alb_year in (
        await session.execute(query)
    ).all():
        if excl and excl.matches(track_id=tr_id, ref=tr_ref, nd_song_id=tr_nd):
            continue
        album_ref = (
            f"dz:{dz_alb}" if dz_alb
            else (cat_alb if isinstance(cat_alb, str) and cat_alb.partition(":")[0] in CATALOGS else None)
        )
        metadata.append(TrackMetadata(
            tr_ref if tr_ref and tr_ref.partition(":")[0] in CATALOGS else None,
            tr_nd, tr_artist, tr_title, tr_dur,
            album_ref,
            None,  # Album.uid is a Hub id, not a verified Navidrome album id.
            tuple(sorted(set(tags_by_track.get(tr_id, ())))),
            tr_year or alb_year,
        ))
    return metadata


async def load_snapshot(session, user_id: int, *, now: datetime) -> TasteSnapshot:
    """Read local inputs in batches via Core tuples (zero ORM weakref GC), keeping permanent decisions outside the
    score window.

    Historical evaluation uses evaluate.read_snapshot instead: mutable current tables are
    suitable for an online read only. No profile cache or ORM mutation is introduced here.
    """
    now = utc(now)
    excl = await load_excluded_set(session, user_id)
    events, ties, event_track_ids = await _load_events_and_ties(session, user_id, now, excl)
    downloads = await _load_downloads(session, user_id, now, excl)
    dislikes = await _load_dislikes(session, user_id, now)
    subjects, refs, songs, album_refs = await _resolve_subjects(
        session, events, downloads, dislikes, ties, event_track_ids, excl,
    )
    metadata = await _load_metadata(session, refs, songs, album_refs, excl)
    picked = await session.scalar(select(MixSettings.artists_json).where(MixSettings.user_id == user_id))
    return TasteSnapshot(user_id, tuple(events), tuple(subjects), tuple(metadata), tuple(downloads), dislikes,
                         tuple(picked or ()))
