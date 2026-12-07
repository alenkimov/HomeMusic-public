"""Explicit inputs to taste math; local batch loading has no network or write side effects."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select

from app.favorites import AliasIndex, aliases, subjects_of
from app.library import artists
from app.library.owned import quiet
from app.models.downloads import DownloadItem
from app.models.library import Album, Track, TrackFile
from app.models.mixes import MixSettings
from app.models.plays import Dislike, PlayEvent
from app.song_ids import Ids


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


async def load_snapshot(session, user_id: int, *, now: datetime) -> TasteSnapshot:
    """Read local inputs in batches, keeping permanent decisions outside the score window.

    Historical evaluation uses evaluate.read_snapshot instead: mutable current tables are
    suitable for an online read only. No profile cache or ORM mutation is introduced here.
    """
    now = utc(now)
    rows = list((await session.execute(select(PlayEvent).where(
        PlayEvent.user_id == user_id, PlayEvent.superseded_scrobble.is_(False), PlayEvent.ts <= now,
        PlayEvent.kind.not_in(("progress", "interrupted", "error")),
        or_(PlayEvent.ts >= calendar_cutoff(now),
            PlayEvent.kind.in_(("like", "unlike", "dislike", "undislike")))))).scalars())
    downloads = []
    for item, nd in (await session.execute(select(DownloadItem, Track.nd_song_id).join(
            Track, Track.id == DownloadItem.track_id).where(DownloadItem.user_id == user_id,
                DownloadItem.status == "done", DownloadItem.created_at <= now))).all():
        if not quiet(item.query_json):
            downloads.append(SavedDownload((item.query_json.get("meta") or {}).get("track_ref"), nd,
                                           item.created_at))

    marked: list[DislikedTarget] = []
    for x in (await session.execute(select(Dislike).where(Dislike.user_id == user_id, Dislike.created_at <= now))).scalars():
        if not x.artist_ref:
            marked.append(DislikedTarget(x.ref, x.nd_song_id, None, x.artist or "", x.title or "", x.created_at))
            continue
        # a mark on an artist is of the whole artist: every record a catalog keeps of them, every spelling
        refs, names = await artists.whole(session, x.artist_ref, x.artist)
        names = names or [x.artist or ""]
        marked += [DislikedTarget(None, None, r, names[0], "", x.created_at) for r in refs]
        marked += [DislikedTarget(None, None, x.artist_ref, n, "", x.created_at) for n in names[1:]]
    dislikes = tuple(marked)
    # Local verified pairs are metadata, not additional user events.
    ids = Ids(session)
    pairs = {(x.ref, x.nd_song_id) for x in rows if x.target_type == "track"}
    pairs.update((x.ref, x.nd_song_id) for x in (*downloads, *dislikes) if not getattr(x, "artist_ref", None))
    subjects = [Subject(x.target_type, tuple(x.aliases or ()), x.ref, x.nd_id, x.data or {})
                for x in await subjects_of(session, rows, refs=[ref for ref, _ in pairs if ref],
                                           songs=[nd for _, nd in pairs if nd])]
    await ids.prime(pairs)
    for ref, nd in pairs:
        ref, nd = await ids.complete(ref, nd)
        if ref and nd:
            subjects.append(Subject("track", (f"ref:{ref}", f"nd:{nd}"), ref, nd))
    # an event that names its track ties whatever else it called it (a song the track had before, a provider's
    # file) to that track: the profile's own events do not carry the track, so the tie goes in as a subject
    ties = {(x.track_id, a) for x in rows if x.target_type == "track" and x.track_id
            for a in aliases(x) if not a.startswith("t:")}
    subjects.extend(Subject("track", (f"t:{track}", a), None, None) for track, a in sorted(ties))
    index = AliasIndex(rows, subjects)
    wanted = {index.key(e) for e in rows if aliases(e)}
    wanted.update(index.root(("track", alias)) for ref, nd in pairs for alias in
                  ((f"ref:{ref}",) if ref else (f"nd:{nd}",)) if ref or nd)
    subjects = [x for x in subjects if x.aliases and index.root((x.target_type, min(x.aliases))) in wanted]
    refs = {x.ref for x in rows if x.target_type == "track" and x.ref}
    songs = {x.nd_song_id for x in rows if x.target_type == "track" and x.nd_song_id}
    refs.update(ref for ref, nd in pairs if ref)
    songs.update(nd for ref, nd in pairs if nd)
    album_refs = {x.ref for x in rows if x.target_type == "album" and x.ref}
    for x in rows:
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
    metadata = []
    matched_ids: set[int] = set()
    if songs:
        matched_ids.update((await session.scalars(
            select(TrackFile.track_id).where(TrackFile.main, TrackFile.nd_song_id.in_(songs))
        )).all())
    dz_refs = [r for r in refs if r.startswith("dz:")]
    if dz_refs:
        matched_ids.update((await session.scalars(select(Track.id).where(Track.ref.in_(dz_refs)))).all())
    dz_albums = [r[3:] for r in album_refs if r.startswith("dz:")]
    if dz_albums:
        matched_ids.update((await session.scalars(
            select(Track.id).join(Album, Album.id == Track.album_id).where(Album.deezer_album_id.in_(dz_albums))
        )).all())
    if matched_ids:
        query = (
            select(Track.ref, TrackFile.nd_song_id, Track.artist, Track.title, Track.duration_s, Album.deezer_album_id)
            .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
            .outerjoin(Album, Album.id == Track.album_id)
            .where(Track.id.in_(matched_ids))
            .order_by(Track.id.desc())
        )
        for tr_ref, tr_nd, tr_artist, tr_title, tr_dur, dz_alb in (await session.execute(query)).all():
            metadata.append(TrackMetadata(
                tr_ref if tr_ref and tr_ref.startswith("dz:") else None,
                tr_nd, tr_artist, tr_title, tr_dur,
                f"dz:{dz_alb}" if dz_alb else None,
                None,  # Album.uid is a Hub id, not a verified Navidrome album id.
            ))
    settings = await session.get(MixSettings, user_id)
    fields = TasteEvent.__dataclass_fields__
    events = tuple(TasteEvent(**{k: getattr(x, k) for k in fields}) for x in rows)
    return TasteSnapshot(user_id, events, tuple(subjects), tuple(metadata), tuple(downloads), dislikes,
                         tuple(settings.artists_json or ()) if settings else ())
