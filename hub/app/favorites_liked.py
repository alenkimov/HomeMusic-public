"""«Любимое»: the playlist of a listener's ♥ tracks, laid out of the journal of decisions (`app.favorites`)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.catalog.models import CATALOGS, CatalogTrack
from app.favorites import parse_time, record, snapshot
from app.imports import row_tracks
from app.library import catalog_tracks
from app.library import tracks as registry
from app.models.base import naive, utcnow
from app.models.catalog import CatalogCache
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Track, TrackFile
from app.models.playlists import PlaylistItem
from app.models.plays import FavoriteSubject, PlayEvent
from app.play_events import FavoriteTarget


async def _liked_track(s: AsyncSession, user_id: int, ref: str | None, nd_id: str | None,
                       data: dict[str, Any] | None) -> int | None:
    """The track a like names: by the Navidrome song of its file, else by its catalog ref — made of what the like
    itself says of the song if the Hub has not met it (a like of a catalog track is a track with no file yet)."""

    if nd_id:
        track_id = (await s.execute(select(TrackFile.track_id).where(TrackFile.nd_song_id == nd_id).limit(1))
                    ).scalar_one_or_none()
        if track_id is not None:
            return track_id
    src, _, ident = (ref or "").partition(":")
    if src not in CATALOGS or not ident:
        return None
    track = await registry.by_ref(s, ref)
    if track is not None:
        return track.id
    data = data or {}
    if not data.get("title"):  # an old like kept only the ref: what the Hub has cached of the catalog names it

        keys = [f"listen:{ref}", f"mix:track:{ref}", *([f"dz:track:{ident}"] if src == "dz" else [])]
        for row in (await s.execute(select(CatalogCache).where(CatalogCache.key.in_(keys)))).scalars():
            data = {**((row.payload_json or {}).get("v") or {}), **data}
    duration = data.get("duration_s") or data.get("duration")
    # a like that says nothing of the song (an old one) is still a like: the track is named by its ref until the
    # catalog is asked
    return (await catalog_tracks.of_catalog(s, CatalogTrack(
        ref=ref, source=src, id=ident, title=str(data.get("title") or ref), artist=str(data.get("artist") or ""),
        album_title=data.get("album_title"), duration_s=int(duration) if isinstance(duration, (int, float)) else None,
        artist_ref=data.get("artist_ref"), album_ref=data.get("album_ref"), cover_url=data.get("cover_url"),
        cover_small_url=data.get("cover_small_url") or data.get("cover_url")), user_id=user_id)).id


async def project_liked(s: AsyncSession, user_id: int, starred: list[dict] | None = None, *,
                        preserve_import_id: int | None = None) -> bool:
    """Make «Любимое» — the user's playlist of `kind` "liked" (app/playlists.py) — say what the journal says.

    The journal of likes and unlikes stays what decides (the taste profile reads it, and it is what is reconciled
    with Navidrome's stars); the playlist is the list it comes to: the tracks the user likes now, the newest like
    on top, each with the day it was liked. A track an import brought as liked is in it too, and so is a song
    starred in Navidrome (`starred`: its starred songs as it gives them, when it was asked) — unless the user has
    since said otherwise. A liked track the library has no file of is a track like any other: it has its place,
    its date and its tags — one the catalog does not know too (`tracks.by_name`). Navidrome not asked (`starred` None): what the playlist has and nobody unliked stays.
    Returns whether the playlist changed."""
    p = await playlists.liked(s, user_id)
    inputs = await _liked_inputs(s, user_id, starred)
    if preserve_import_id is None and p.projected_from == inputs:
        return False  # made from these very inputs already
    p.projected_from = inputs

    want: dict[int, datetime] = {}
    bootstrapped: set[int] = set()
    decided: set[str] = set()  # what the user has decided about themself: an import or a star does not overrule it
    states = list((await snapshot(s, user_id, only="track")).values())
    for st in states:
        decided.update(st.aliases)
        if not st.liked:
            continue
        # the journal names the track itself where an event knew it; else it is found, or made, by what it was called
        track_id = next((int(a[2:]) for a in st.aliases if a.startswith("t:")), None)
        if track_id is None:
            track_id = await _liked_track(s, user_id, st.ref, st.nd_id, st.data)
        if track_id is not None and track_id not in want:
            want[track_id] = st.since or st.event.ts
            if st.event.client == "navidrome" and st.event.context == "favorite:bootstrap":
                bootstrapped.add(track_id)
    # the imports' liked rows: what is needed of them, not the whole of each (its service record) — a row whose track
    # is known is that track; only one that is not is gone through as a row (`track_of`, which may name it)
    rows = (await s.execute(
        select(ImportItem.id, ImportItem.track_id, ImportItem.ref, ImportItem.import_id,
               ImportItem.raw_json["liked_at"].as_string(), Import.created_at)
        .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
        .join(Import, Import.id == ImportItem.import_id)
        .where(Import.user_id == user_id, ImportCollection.kind == "likes", ImportCollection.selected.is_(True),
               ImportItem.status.not_in(("skipped", "pending")))
        .order_by(ImportItem.import_id, ImportItem.position))).all()
    known = sorted({r[1] for r in rows if r[1]})
    songs_of: dict[int, str | None] = {}
    for k in range(0, len(known), 500):
        songs_of.update((await s.execute(select(Track.id, Track.nd_song_id).where(Track.id.in_(known[k:k + 500])))).all())
    unnamed = [r[0] for r in rows if r[1] not in songs_of]
    whole = {it.id: it for k in range(0, len(unnamed), 500)
             for it in (await s.execute(select(ImportItem).where(ImportItem.id.in_(unnamed[k:k + 500])))).scalars()}
    for position, (item_id, item_track, item_ref, import_id, liked_at, imported_at) in enumerate(rows):
        if item_ref and f"ref:{item_ref}" in decided and item_track not in bootstrapped:
            continue
        if item_track in songs_of:
            track_id, song = item_track, songs_of[item_track]
        else:
            track = await row_tracks.track_of(s, whole[item_id], user_id)
            if track is None:
                continue
            whole[item_id].track_id = track.id
            track_id, song = track.id, track.nd_song_id
        if track_id not in bootstrapped and (track_id in want or f"t:{track_id}" in decided
                                             or (song and f"nd:{song}" in decided)):
            continue
        # The transfer can know when a song was liked before Navidrome first mirrored its star.
        # Use that date for a bootstrap observation; an actual like or unlike still takes precedence.
        at = naive(parse_time(liked_at)) or imported_at - timedelta(seconds=position)
        want[track_id] = min(want[track_id], at) if track_id in bootstrapped else at
        if import_id == preserve_import_id:
            await record(s, user_id, FavoriteTarget(track_id=track_id), True, ts=min(at, utcnow()), normalize=False,
                         context="import", operation=f"import:{import_id}:liked:{track_id}",
                         mirror_pending=not song)
    # the playlist as it is: its rows, not their tracks
    have = list((await s.execute(select(PlaylistItem).where(PlaylistItem.playlist_id == p.id)
                                 .order_by(PlaylistItem.position, PlaylistItem.id))).scalars())
    for item in have:
        if item.track_id in bootstrapped:
            # Discovery of a mirrored star does not change an established date in «Любимое».
            want[item.track_id] = item.added_at
    if starred is not None:
        songs = {str(x["id"]): parse_time(x.get("starred")) for x in starred if x.get("id")}
        ids = list(songs)
        for k in range(0, len(ids), 500):
            for song, track_id in (await s.execute(select(TrackFile.nd_song_id, TrackFile.track_id).where(
                    TrackFile.nd_song_id.in_(ids[k:k + 500])))).all():
                if f"nd:{song}" not in decided:
                    want.setdefault(track_id, songs[song] or utcnow())
    else:
        unliked = {a for st in states if not st.liked for a in st.aliases}
        names = {t: (r, n) for t, r, n in (await s.execute(select(Track.id, Track.ref, Track.nd_song_id)
                                                           .where(Track.id.in_({i.track_id for i in have})))).all()}
        for item in have:
            ref, song = names.get(item.track_id, (None, None))
            if not {f"ref:{ref}" if ref else "", f"nd:{song}" if song else ""} & unliked:
                want.setdefault(item.track_id, item.added_at)
    order = sorted(want, key=lambda t: (want[t], t), reverse=True)

    if [i.track_id for i in have] == order and all(i.added_at == want[i.track_id] for i in have):
        return False
    kept: dict[int, PlaylistItem] = {}
    for item in have:
        if item.track_id in want and item.track_id not in kept:
            kept[item.track_id] = item
        else:
            await s.delete(item)
    for position, track_id in enumerate(order):
        item = kept.get(track_id)
        if item is None:
            s.add(PlaylistItem(playlist_id=p.id, track_id=track_id, position=position, added_at=want[track_id]))
        else:
            item.position, item.added_at = position, want[track_id]
    p.updated_at = utcnow()
    await s.flush()
    return True


async def _liked_inputs(s: AsyncSession, user_id: int, starred: list[dict] | None) -> str:
    """What «Любимое» is made of (`project_liked`), told in a few aggregate queries: the journal of likes as it
    stands now, the liked rows of the imports (they change in place as a transfer matches and fetches them), the
    library's tracks and files (a liked name comes to be a track, a file to have its Navidrome song), the verified
    names and Navidrome's stars as given. The same answer: the same list — reading «Любимое» does not make it anew,
    which took a second and a half of a 4000 tracks' list on every read."""
    from sqlalchemy import Text, func, literal_column
    from sqlalchemy.dialects.postgresql import aggregate_order_by


    now = utcnow()
    likes = (await s.execute(select(func.max(PlayEvent.id), func.count()).where(
        PlayEvent.user_id == user_id, PlayEvent.kind.in_(("like", "unlike")), PlayEvent.ts <= now))).one()
    row = func.concat_ws(":", ImportItem.id, ImportItem.track_id, ImportItem.status, ImportItem.ref, ImportItem.match)
    imported = (await s.execute(
        select(func.md5(func.string_agg(row, aggregate_order_by(literal_column("','"), ImportItem.id))))
        .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
        .join(Import, Import.id == ImportItem.import_id)
        .where(Import.user_id == user_id, ImportCollection.kind == "likes", ImportCollection.selected.is_(True)))).scalar()
    tracks = (await s.execute(select(func.max(Track.id), func.count()))).one()
    # Include each binding's identity so relinks invalidate the projection even when counts stay the same.
    binding = func.row(TrackFile.id, TrackFile.track_id, TrackFile.nd_song_id, TrackFile.main).cast(Text)
    files = (await s.execute(select(func.bit_xor(func.hashtextextended(binding, 0))))).scalar_one()
    subjects = (await s.execute(select(func.max(FavoriteSubject.id), func.count()))).one()
    stars = None if starred is None else sorted((str(x.get("id")), str(x.get("starred"))) for x in starred if x.get("id"))
    said = repr((tuple(likes), imported, tuple(tracks), files, tuple(subjects), stars))
    return hashlib.sha256(said.encode()).hexdigest()
