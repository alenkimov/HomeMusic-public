"""The registry of tracks (ARCHITECTURE.md): the songs the Hub knows and the files that play them.

A catalog track becomes a track here the moment it matters to someone — it is put into a playlist, tagged,
downloaded, listened to. `catalog_tracks.of_catalog` is that moment: it gives the track of a catalog track, making it if the Hub
has not met the song yet. The track has no file then; a download adds one later (`library.importer`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import recording_evidence
from app.catalog.models import CATALOGS, numeric_id
from app.db import session_scope
from app.library import artists
from app.library.schemas import LibTrackOut
from app.lyrics import archive
from app.matching.normalize import fingerprint
from app.models.artists import TrackArtist
from app.models.downloads import DownloadItem
from app.models.imports import ImportItem
from app.models.library import (
    Song,
    SongTrack,
    Track,
    TrackApart,
    TrackCatalogRef,
    TrackFile,
    TrackIsrc,
    TrackLink,
    TrackName,
)
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from app.models.tags import TrackTag
from app.playlists_mirror import enqueue_mirror
from app.providers.base import TrackQuery


async def names_of(s: AsyncSession, track_id: int) -> tuple[str | None, str | None] | None:
    """What a track is called outside the Hub: (its catalog ref, the Navidrome song of its newest file). None: no
    such track."""
    row = (await s.execute(select(Track.ref, Track.nd_song_id).where(Track.id == track_id))).first()
    return (row[0], row[1]) if row is not None else None


async def id_of(s: AsyncSession, ref: str | None, nd_song_id: str | None) -> int | None:
    """The track that has this Navidrome song among its files, else the one of this catalog ref."""

    if nd_song_id:
        found = (await s.execute(select(TrackFile.track_id).where(TrackFile.nd_song_id == nd_song_id)
                                 .order_by(TrackFile.id.desc()).limit(1))).scalar_one_or_none()
        if found is not None:
            return found
    track = await by_ref(s, ref) if ref else None
    return track.id if track is not None else None


async def unnamed_match(s: AsyncSession, *, artist: str, title: str, duration_s: int | None, isrc: str | None,
                   exclude_id: int | None = None) -> Track | None:
    """A track the Hub has under no catalog name that is this very song: the same ISRC, or the same names and
    length."""
    unnamed = select(Track).where(Track.ref.is_(None)).order_by(Track.id.desc())
    if exclude_id is not None:
        unnamed = unnamed.where(Track.id != exclude_id)
    wanted = TrackQuery(artist=artist, title=title, duration_s=duration_s, isrc=isrc)
    if isrc:
        for track in await s.scalars(unnamed.where(Track.isrc == isrc.upper())):
            if recording_evidence(wanted, track).same_recording:
                return track
    for t in (await s.execute(unnamed.where(Track.fingerprint == fingerprint(artist, title)))).scalars():
        if not recording_evidence(wanted, t).conflicts:
            return t
    return None


async def by_name(s: AsyncSession, *, artist: str, title: str, album: str | None = None, duration_s: int | None = None,
                  isrc: str | None = None, user_id: int | None = None, exclude_id: int | None = None,
                  credited: list[str] | None = None) -> Track:
    """The track of a song known by its name alone — a row of a transfer the catalog has no record of: the one the
    Hub has under no catalog name that is this song, else a new one. With no file and no record of the catalog there
    is nothing of it to play, yet it is a track like any other: it has its places in playlists, its ♥ and its tags.
    It plays once it is given a file (`ImportSpec.track_id`), and takes the catalog's name once it is matched with
    the catalog (`of_catalog`)."""

    track = await unnamed_match(s, artist=artist, title=title, duration_s=duration_s, isrc=isrc, exclude_id=exclude_id)
    if track is not None:
        return track
    track = Track(artist=artist, title=title, album=album, duration_s=duration_s, isrc=isrc.upper() if isrc else None,
                  fingerprint=fingerprint(artist, title), created_by=user_id)
    s.add(track)
    await s.flush()
    await s.refresh(track)
    await artists.credit_track(s, track, credited=credited)
    return track


def track_out(t: Track, f: TrackFile | None) -> LibTrackOut:
    """A track of the library with what its file is (`f`: the file that plays it)."""
    return LibTrackOut(
        id=t.id, nd_song_id=t.nd_song_id, album_id=t.album_id, artist=t.artist, title=t.title, album=t.album,
        album_artist=t.album_artist, track_no=t.track_no, disc_no=t.disc_no, year=t.year, duration_s=t.duration_s,
        bitrate_kbps=f.bitrate_kbps if f else None, codec=f.codec if f else None, explicit=t.explicit,
        source=f.source if f else None, locked=bool(f and f.locked), warnings=(f.warnings if f else None) or [],
        path=f.path if f else "",
    )


async def by_songs(s: AsyncSession, nd_song_ids: list[str]) -> dict[str, Track]:
    """The tracks Navidrome knows by these songs (the first, of a song two tracks share)."""
    rows: dict[str, Track] = {}
    if nd_song_ids:
        for nd, t in (await s.execute(
            select(TrackFile.nd_song_id, Track)
            .join(Track, Track.id == TrackFile.track_id)
            .where(TrackFile.main, TrackFile.nd_song_id.in_(nd_song_ids))
        )).all():
            if nd:
                rows.setdefault(nd, t)
    return rows


async def has_file(s: AsyncSession, track_id: int) -> bool:
    return (await s.execute(select(TrackFile.id).where(TrackFile.track_id == track_id).limit(1))).first() is not None


def dz_ref(deezer_id: str | int | None) -> str | None:
    return f"dz:{deezer_id}" if deezer_id else None


def dz_id(ref: str | None) -> str | None:
    """The Deezer id of a catalog ref, if it is Deezer's."""
    return ref[3:] if ref and ref.startswith("dz:") else None


async def by_ref(s: AsyncSession, ref: str | None) -> Track | None:
    """Resolve a Hub track address or its known catalog reference."""
    if not ref:
        return None

    if ref.startswith("lib:") and (ident := numeric_id(ref[4:])) is not None:
        return await s.get(Track, ident)
    return (await tracks_by_refs(s, [ref])).get(ref)


async def by_ids(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, Track]:
    """Batch-load `Track` rows keyed by ID without N+1 `s.get` calls."""
    ids = list(dict.fromkeys(track_ids))
    out: dict[int, Track] = {}
    for k in range(0, len(ids), 500):
        for t in (await s.execute(select(Track).where(Track.id.in_(ids[k:k + 500])))).scalars():
            out[t.id] = t
    return out


async def tracks_by_refs(s: AsyncSession, refs: Iterable[str]) -> dict[str, Track]:
    refs = set(refs)
    if not refs:
        return {}
    linked = await s.execute(select(TrackCatalogRef.ref, Track).join(Track).where(TrackCatalogRef.ref.in_(refs)))
    out = {ref: track for ref, track in linked}
    missing = refs - out.keys()
    if missing:
        out.update((t.ref, t) for t in await s.scalars(select(Track).where(Track.ref.in_(missing))))
    return out


async def bind_refs(s: AsyncSession, track: Track, refs: Iterable[str | None]) -> None:
    external = {ref for ref in refs if ref and ref.partition(":")[0] in CATALOGS}
    if not external:
        return
    existing = await tracks_by_refs(s, external)
    rows = [{"ref": ref, "track_id": track.id} for ref in external
            if ref not in existing or existing[ref].id == track.id]
    if rows:
        await s.execute(insert(TrackCatalogRef).on_conflict_do_nothing(), rows)


async def catalog_bound(s: AsyncSession, track: Track) -> bool:
    snapshot = track.catalog or {}
    primary = {ref.partition(":")[0] for ref in (track.ref, snapshot.get("ref")) if isinstance(ref, str)}
    return bool(primary.intersection(CATALOGS) or snapshot.get("source") in CATALOGS
                or await s.scalar(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == track.id).limit(1)))


async def merge_into(s: AsyncSession, gone: Track, keep: Track) -> dict[str, Any]:
    """`gone` is `keep`: one song under two of the Hub's tracks (a copy by the sound, a track without a file of a
    record whose song the library has). Everything of `gone` that is the listener's goes to `keep`, and what moved is
    written down (the record returned) to be taken back (`unmerge`):

    - its places in playlists: where `keep` is not, `gone`'s place is `keep`'s now; where both are, one place stays —
      the earlier one of the two (the listener's order), and `gone`'s goes with it (a playlist holds a track once);
    - its own tags (not the ones made by rule);
    - its listens, its transfers' and downloads' rows;
    - its catalog records — written down here; they are `keep`'s once `gone` is no more (`bind_merged`).

    The caller then deletes `gone` (or puts it in the trash) and calls `bind_merged`."""
    record: dict[str, Any] = {"moved": [], "shifted": [], "tags": [], "events": [], "imports": [], "downloads": [],
                              "ref": gone.ref, "refs": [], "playlists": []}
    mine = {i.playlist_id: i for i in (await s.execute(select(PlaylistItem).where(PlaylistItem.track_id == keep.id))).scalars()}
    for item in (await s.execute(select(PlaylistItem).where(PlaylistItem.track_id == gone.id))).scalars():
        record["playlists"].append(item.playlist_id)
        there = mine.get(item.playlist_id)
        if there is None:
            item.track_id = keep.id
            mine[item.playlist_id] = item
            record["moved"].append(item.id)
        elif item.position < there.position:  # the copy stood earlier: the one that stays takes its place
            record["shifted"].append([there.id, there.position])
            there.position = item.position
    await s.flush()
    have = set((await s.execute(select(TrackTag.tag_id).where(TrackTag.track_id == keep.id))).scalars())
    for tag_id, auto in (await s.execute(select(TrackTag.tag_id, TrackTag.auto).where(TrackTag.track_id == gone.id))).all():
        if tag_id not in have and not auto:
            s.add(TrackTag(track_id=keep.id, tag_id=tag_id, auto=False))
            record["tags"].append(tag_id)
    for key, model in (("events", PlayEvent), ("imports", ImportItem), ("downloads", DownloadItem)):
        ids = list((await s.execute(update(model).where(model.track_id == gone.id).values(track_id=keep.id)
                                    .returning(model.id))).scalars())
        record[key] = ids
    # Transfer TrackIsrc (non-conflicting), TrackName (non-conflicting), TrackLink (non-conflicting).
    transferred_codes: list[str] = []
    for row in list(await s.scalars(select(TrackIsrc).where(TrackIsrc.track_id == gone.id))):
        row.track_id = keep.id
        transferred_codes.append(row.isrc)
    record["codes"] = transferred_codes
    record["code_added"] = None
    own_isrc = (gone.isrc or "").upper()
    if own_isrc and own_isrc != (keep.isrc or "").upper():
        if not keep.isrc:
            keep.isrc = gone.isrc
            record["isrc_filled"] = gone.isrc
        elif await s.get(TrackIsrc, own_isrc) is None:
            s.add(TrackIsrc(isrc=own_isrc, track_id=keep.id, censored=False))
            record["code_added"] = own_isrc
    keep_name_keys = set(await s.scalars(select(TrackName.key).where(TrackName.track_id == keep.id)))
    for tn in list(await s.scalars(select(TrackName).where(TrackName.track_id == gone.id))):
        if tn.key not in keep_name_keys:
            tn.track_id = keep.id
            keep_name_keys.add(tn.key)
    keep_link_svcs = set(await s.scalars(select(TrackLink.service).where(TrackLink.track_id == keep.id)))
    for tl in list(await s.scalars(select(TrackLink).where(TrackLink.track_id == gone.id))):
        if tl.service not in keep_link_svcs:
            tl.track_id = keep.id
            keep_link_svcs.add(tl.service)
    # Transfer SongTrack membership cleanly while preserving Song invariants (no singleton Song, valid preferred_track_id, respect TrackApart).
    gone_st = await s.get(SongTrack, gone.id)
    if gone_st is not None:
        keep_st = await s.get(SongTrack, keep.id)
        gone_song_id = gone_st.song_id
        peers = list(await s.scalars(select(SongTrack.track_id).where(
            SongTrack.song_id == gone_song_id, SongTrack.track_id != gone.id,
        )))
        apart_peers = set()
        if peers:
            for lo, hi in (await s.execute(select(TrackApart.low_id, TrackApart.high_id).where(
                (TrackApart.low_id == keep.id) | (TrackApart.high_id == keep.id)
            ))).all():
                apart_peers.add(hi if lo == keep.id else lo)
        if keep_st is None and peers and not (set(peers) & apart_peers):
            # Move `gone`'s slot to `keep` in the same Song.
            gone_st.track_id = keep.id
            song_row = await s.get(Song, gone_song_id)
            if song_row is not None and song_row.preferred_track_id == gone.id:
                song_row.preferred_track_id = keep.id
        else:
            # Either `keep` already has a Song or `keep` is apart from `gone`'s peers: detach `gone` cleanly.
            await s.delete(gone_st)
            await s.flush()
            if keep_st is not None and gone_song_id != keep_st.song_id and peers and not (set(peers) & apart_peers):
                await s.execute(update(SongTrack).where(SongTrack.song_id == gone_song_id).values(song_id=keep_st.song_id))
                await s.execute(delete(Song).where(Song.id == gone_song_id))
            else:
                remaining = list(await s.scalars(
                    select(SongTrack.track_id).where(SongTrack.song_id == gone_song_id).order_by(SongTrack.joined_at, SongTrack.track_id)
                ))
                if len(remaining) < 2:
                    await s.execute(delete(SongTrack).where(SongTrack.song_id == gone_song_id))
                    await s.execute(delete(Song).where(Song.id == gone_song_id))
                else:
                    song_row = await s.get(Song, gone_song_id)
                    if song_row is not None and song_row.preferred_track_id == gone.id:
                        song_row.preferred_track_id = keep.id if keep.id in remaining else remaining[0]
    record["refs"] = sorted({r for r in (gone.ref, *(await s.execute(
        select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == gone.id))).scalars()) if r})
    record["playlists"] = sorted(set(record["playlists"]))
    await archive.restore(s, keep.id, await archive.snapshot(s, gone.id))
    await s.flush()
    return record


async def bind_merged(s: AsyncSession, keep: Track, record: dict[str, Any]) -> None:
    """After `merge_into`, once the track that went is no more: its catalog records name `keep` — a like, a
    transfer's row, a page of the catalog finds the library's track, not a new one without a file."""
    before = set((await s.execute(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == keep.id))).scalars())
    await bind_refs(s, keep, record.get("refs") or [])
    after = set((await s.execute(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == keep.id))).scalars())
    record["bound"] = sorted(after - before)


async def unmerge(s: AsyncSession, back: Track, keep: Track, record: dict[str, Any]) -> set[int]:
    """`merge_into` taken back: `back` (the track that went, brought back) has its own again — its places in the
    playlists (`keep`'s moved back to theirs), tags, listens, rows and catalog records. Returns the playlists."""
    for item in (await s.execute(select(PlaylistItem).where(PlaylistItem.id.in_(record.get("moved") or []),
                                                            PlaylistItem.track_id == keep.id))).scalars():
        item.track_id = back.id
    for item_id, position in record.get("shifted") or []:
        if (item := await s.get(PlaylistItem, item_id)) is not None and item.track_id == keep.id:
            item.position = position
    if record.get("tags"):
        await s.execute(delete(TrackTag).where(TrackTag.track_id == keep.id, TrackTag.tag_id.in_(record["tags"]),
                                               TrackTag.auto.is_(False)))
    for key, model in (("events", PlayEvent), ("imports", ImportItem), ("downloads", DownloadItem)):
        if record.get(key):
            await s.execute(update(model).where(model.id.in_(record[key]), model.track_id == keep.id)
                            .values(track_id=back.id))
    if record.get("codes"):
        await s.execute(update(TrackIsrc).where(TrackIsrc.isrc.in_(record["codes"]), TrackIsrc.track_id == keep.id)
                        .values(track_id=back.id))
    if record.get("code_added"):
        await s.execute(delete(TrackIsrc).where(TrackIsrc.isrc == record["code_added"], TrackIsrc.track_id == keep.id))
    if record.get("isrc_filled") and keep.isrc == record["isrc_filled"]:
        keep.isrc = None
    if record.get("bound"):
        await s.execute(delete(TrackCatalogRef).where(TrackCatalogRef.track_id == keep.id,
                                                      TrackCatalogRef.ref.in_(record["bound"])))
    await s.flush()
    if record.get("ref") and not back.ref and (await by_ref(s, record["ref"])) is None:
        back.ref = record["ref"]
    await bind_refs(s, back, [r for r in record.get("refs") or [] if r != back.ref])
    await s.flush()
    return set(record.get("playlists") or [])


async def fold(s: AsyncSession, stub: Track, into: Track) -> set[int]:
    """A track without a file (made of a catalog's record: a like, a transfer's row) found to be a track the library
    has (its download found the song there already): it becomes that track (`merge_into`) and is gone. Returns the
    playlists that changed. A track with a file is not folded."""
    if stub.id == into.id or await has_file(s, stub.id):
        return set()

    catalog = stub.catalog
    record = await merge_into(s, stub, into)
    await s.delete(stub)
    await s.flush()
    await bind_merged(s, into, record)
    if catalog:
        await artists.complete_track_credits(s, into, catalog=catalog)
    return set(record["playlists"])


async def fold_known() -> int:
    """The tracks without a file whose song a download or a transfer's row found in the library under another track
    (before `fold` was done there): folded into it. Quick — by the rows that say so — and safe to run again: at the
    worker's start."""
    async with session_scope() as s:
        pairs = (await s.execute(text("""
            SELECT DISTINCT ON (stub.id) stub.id, x.track_id FROM tracks stub
            JOIN (SELECT ref, track_id FROM import_items WHERE ref IS NOT NULL AND track_id IS NOT NULL
                  UNION SELECT query_json->'meta'->>'track_ref', track_id FROM download_items
                        WHERE status = 'done' AND track_id IS NOT NULL AND query_json->'meta'->>'track_ref' IS NOT NULL) x
              ON x.ref = stub.ref AND x.track_id <> stub.id
            WHERE NOT EXISTS (SELECT 1 FROM track_files f WHERE f.track_id = stub.id)
              AND EXISTS (SELECT 1 FROM track_files f WHERE f.track_id = x.track_id)
            ORDER BY stub.id, x.track_id"""))).all()
        n, changed = 0, set()
        for stub_id, into_id in pairs:
            stub, into = await s.get(Track, stub_id), await s.get(Track, into_id)
            if stub is None or into is None:
                continue
            changed |= await fold(s, stub, into)
            n += 1
        if changed:
            for p in (await s.execute(select(Playlist).where(Playlist.id.in_(changed), Playlist.kind == "user"))).scalars():
                await enqueue_mirror(s, p.id)
        await s.commit()
    return n


async def ids_by_songs(s: AsyncSession, nd_song_ids: set[str]) -> dict[str, int]:
    """The track of each of these Navidrome songs, by its file."""
    if not nd_song_ids:
        return {}
    return dict((await s.execute(select(TrackFile.nd_song_id, TrackFile.track_id)
                                 .where(TrackFile.nd_song_id.in_(nd_song_ids)))).all())


async def ids_by_refs(s: AsyncSession, refs: set[str]) -> dict[str, int]:
    """The track of each of these catalog refs (`TrackCatalogRef` union `Track.ref`)."""
    if not refs:
        return {}
    out = dict((await s.execute(
        select(TrackCatalogRef.ref, TrackCatalogRef.track_id).where(TrackCatalogRef.ref.in_(refs))
    )).all())
    missing = refs - out.keys()
    if missing:
        out.update((await s.execute(select(Track.ref, Track.id).where(Track.ref.in_(missing)))).all())
    return out


async def filed_of_artist(s: AsyncSession, artist_id: int) -> list[Track]:
    """Tracks with a main file credited to `artist_id` via `TrackArtist`, newest first."""
    return list(await s.scalars(
        select(Track)
        .join(TrackArtist, TrackArtist.track_id == Track.id)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .where(TrackArtist.artist_id == artist_id)
        .order_by(Track.id.desc())
    ))


async def album_ids(s: AsyncSession, track_ids: list[int]) -> set[int]:
    """The albums of these tracks (asked 500 at a time: a long album's list is long)."""
    out: set[int] = set()
    for i in range(0, len(track_ids), 500):
        out.update((await s.execute(select(Track.album_id).where(
            Track.id.in_(track_ids[i:i + 500]), Track.album_id.is_not(None)).distinct())).scalars())
    return out
