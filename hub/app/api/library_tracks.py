"""Own library: a track — its album, artists, names, versions, its journal of edits, and deleting it (FR-5 editor)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.library import AlternateNameIn, _after_edit, _track, album_out, track_out
from app.api.schemas.common import OkOut
from app.api.schemas.library import (
    ArtistShownOut,
    LibAlbumOut,
    LibTrackOut,
    TrackAlbumChoice,
    TrackAlbumIn,
    TrackAlbumOut,
    TrackArtistsIn,
    TrackArtistsOut,
    TrackEditOut,
    TrackPatchIn,
    TracksDeleteIn,
    TracksDeleteOut,
    TracksMoveIn,
    VersionLabelOut,
    VersionOut,
    VersionsOut,
)
from app.auth import current_user, ensure_perm, require_perm
from app.catalog import registry, release_links
from app.catalog.release_editions import release_spec
from app.db import get_session
from app.events import bus
from app.imports.row_tracks import unfound
from app.library import access, album_assignment, artists, cards, editor, edits, track_names, versions
from app.library.files import main_of, mains
from app.library.importer import get_or_create_album
from app.library.layout import lock_library
from app.library.schemas import NdSongOut
from app.library.tracks import by_ids as tracks_by_ids
from app.lyrics.service import track_for
from app.models.accounts import User
from app.models.catalog import CatalogRelease
from app.models.library import Album, Track
from app.schema import Schema
from app.tidy.recheck import request
from app.tidy.recheck import request as check_recordings

router = APIRouter(tags=["library"])


async def _own_track(s: AsyncSession, user: User, track_id: int) -> Track:
    t = await _track(s, track_id)
    await access.need_own_track(s, user, t.id)
    return t


async def _catalog_artists(s: AsyncSession, t: Track) -> list[int]:
    """Who the catalog says a song of a catalog is by: they stay its artists, first and in the catalog's order —
    one may only be added beside them (a co-author, a guest the catalog left in «[Prod. …]»)."""
    if not edits.from_catalog(t):
        return []
    _, theirs = await artists.credits(s, edits.catalog_artist(t) or t.artist, artists.refs_of(t.catalog))
    return list(dict.fromkeys(a.id for a in theirs))


async def _track_artists_out(s: AsyncSession, t: Track) -> TrackArtistsOut:
    main, feat = await edits.artists_of_track(s, t)
    album = await s.get(Album, t.album_id) if t.album_id else None
    return TrackArtistsOut(track_id=t.id, title=t.title, album_title=album.title if album else None,
                           artists=[ArtistShownOut(id=x.id, name=x.name) for x in main],
                           feat=[ArtistShownOut(id=x.id, name=x.name) for x in feat],
                           fixed=await _catalog_artists(s, t))


@router.get("/api/library/tracks/{track_id}/artists", response_model=TrackArtistsOut)
async def track_artists(track_id: int, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    """«Исполнители» of a track of one's own: who it is by and its guests (feat.)."""
    return await _track_artists_out(s, await _own_track(s, user, track_id))


@router.put("/api/library/tracks/{track_id}/artists", response_model=TrackArtistsOut)
async def set_track_artists(track_id: int, body: TrackArtistsIn, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")):
    t = await _own_track(s, user, track_id)
    if not (t.personal_only and t.created_by == user.id):
        ensure_perm(user, "edit_metadata")
    try:
        main = await edits.picked(s, [x.model_dump() for x in body.artists])
        feat = await edits.picked(s, [x.model_dump() for x in body.feat]) if body.feat else []
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    fixed = await _catalog_artists(s, t)
    if [a.id for a in main[:len(fixed)]] != fixed:
        raise HTTPException(409, "Исполнителей из каталога не убрать и не переставить — к ним можно только добавить")
    await edits.set_track_artists(s, user, t, main, feat)
    await check_recordings(s, {t.id})
    await _after_edit(s, user, t.album_id)
    return await _track_artists_out(s, t)


@router.post("/api/library/tracks/move", response_model=LibAlbumOut)
async def move(body: TracksMoveIn, user: User = Depends(require_perm("edit_metadata")), s: AsyncSession = Depends(get_session, scope="function")):
    tracks = await album_assignment.check_tracks(s, user, body.track_ids)
    target = await access.need_album(s, user, body.album_id)
    await album_assignment.assign(s, user, tracks, target)
    await _after_edit(s, user, target.id)
    return await album_out(s, target, user, with_tracks=True)


async def _track_album(s: AsyncSession, user: User, track: Track) -> TrackAlbumOut:
    return TrackAlbumOut(album_id=track.album_id, title=track.album if track.album_id else None,
                         can_change=await album_assignment.can_assign(s, user, track))


@router.get("/api/library/tracks/{track_id}/album", response_model=TrackAlbumOut)
async def track_album(track_id: int, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    return await _track_album(s, user, await _track(s, track_id))


@router.get("/api/library/tracks/{track_id}/album-suggestions", response_model=list[TrackAlbumChoice])
async def track_album_suggestions(track_id: int, q: str | None = Query(None, max_length=160),
                                  user: User = Depends(current_user),
                                  s: AsyncSession = Depends(get_session, scope="function")):
    track = await access.need_own_track(s, user, track_id)
    if not await album_assignment.can_assign(s, user, track):
        raise HTTPException(409, album_assignment.CATALOG_ALBUM_FIXED)
    return await album_assignment.suggestions(s, user, track, q)


@router.put("/api/library/tracks/{track_id}/album", response_model=TrackAlbumOut)
async def set_track_album(track_id: int, body: TrackAlbumIn, user: User = Depends(require_perm("edit_metadata")),
                          s: AsyncSession = Depends(get_session, scope="function")):
    (track,) = await album_assignment.check_tracks(s, user, [track_id])
    target = None
    if body.release_id:
        if body.album_id:
            raise HTTPException(422, "Выберите один альбом")
        saved = await s.get(CatalogRelease, body.release_id)
        if saved is None:
            raise HTTPException(404, "Альбом не найден")
        saved = await registry.primary(s, saved)
        if saved.album_id:
            target = await access.need_album(s, user, saved.album_id)
        elif saved.album_json:
            target = await get_or_create_album(s, release_spec(release_links.edition_snapshot(saved), user))
        else:
            raise HTTPException(404, "Альбом не найден")
    elif body.album_id:
        target = await access.need_album(s, user, body.album_id)
    before = track.album_id
    await album_assignment.assign(s, user, [track], target)
    result = await _track_album(s, user, track)
    if track.album_id != before:
        await _after_edit(s, user, track.album_id)
    return result


@router.patch("/api/library/tracks/{track_id}", response_model=LibTrackOut)
async def patch_track(track_id: int, body: TrackPatchIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    t = await _track(s, track_id)
    if not (t.personal_only and t.created_by == user.id):
        ensure_perm(user, "edit_metadata")
    before = (t.artist, t.title)
    if body.artist is not None and edits.from_catalog(t) and artists.key(body.artist) not in {
            artists.key(t.artist), artists.key(edits.catalog_artist(t) or "")}:
        raise HTTPException(409, edits.ARTIST_FIXED)
    try:
        await edits.update_track(s, user, t, **body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if (t.artist, t.title) != before:
        await check_recordings(s, {t.id})
    await _after_edit(s, user, t.album_id)
    await s.refresh(t)
    return track_out(t, await main_of(s, t.id))


@router.get("/api/library/track-edit", response_model=TrackEditOut)
async def track_edit(track_id: int | None = None, ref: str | None = None, nd_song_id: str | None = None,
                     user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """A track's names as they are, what the catalog calls it and who changed it last — for the window that changes
    them. A song of the catalog the Hub has not met yet becomes a track here: it can be renamed as any other."""

    t = await s.get(Track, track_id) if track_id else await track_for(s, nd_song_id=nd_song_id, ref=ref, user_id=user.id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    out = await edits.info(s, t)
    await s.commit()
    return out


@router.get("/api/library/tracks/{track_id}/edits")
async def track_edits(track_id: int, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")) -> list[edits.EditOut]:
    """The journal of what was changed of the track, the latest first: any of it can be gone back to."""
    return await edits.history(s, (await _track(s, track_id)).id)


@router.post("/api/library/tracks/delete", response_model=TracksDeleteOut)
async def delete_tracks(body: TracksDeleteIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    """The files of the picked tracks go to the trash together — by the rule of one (library/access.py): a track
    somebody else keeps is left alone, unless an admin asks. A track with no file, or one that is gone, is passed."""
    ids = list(dict.fromkeys(body.track_ids))
    tracks_map = await tracks_by_ids(s, ids)
    files_map = await mains(s, list(tracks_map))
    filed_tracks = {tid: t for tid, t in tracks_map.items() if tid in files_map}
    keeping_map = await access.keeping_many(s, user, filed_tracks)
    out = TracksDeleteOut(deleted=0, kept=0, others=0, mine=0)
    for track_id in ids:
        t = filed_tracks.get(track_id)
        if t is None:
            continue
        may, others, mine = keeping_map[track_id]
        if not may:
            out.kept += 1
            continue
        out.deleted += 1
        out.others += bool(others)
        out.mine += bool(mine)
        if not body.dry:
            await editor.trash_track(s, t, user.id)
    if out.deleted and not body.dry:
        await _after_edit(s, user, None)
    return out


@router.delete("/api/library/tracks/{track_id}")
async def delete_track(track_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    t = await access.need_deletable_track(s, user, track_id)
    album_id = t.album_id
    await editor.trash_track(s, t, user.id)
    await _after_edit(s, user, album_id)
    return OkOut()


@router.post("/api/library/tracks/{track_id}/names", response_model=TrackEditOut)
async def add_track_name(track_id: int, body: AlternateNameIn, user: User = Depends(require_perm("edit_metadata")),
                         s: AsyncSession = Depends(get_session, scope="function")):
    """One more name the track is known by («Марафоны» for «Спорт»): the search finds it by that too."""
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    await track_names.add_title(s, t, body.name)
    out = await edits.info(s, t)
    await s.commit()
    return out


@router.delete("/api/library/tracks/{track_id}/names/{name_id}", response_model=TrackEditOut)
async def drop_track_name(track_id: int, name_id: int, user: User = Depends(require_perm("edit_metadata")),
                          s: AsyncSession = Depends(get_session, scope="function")):
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    await track_names.drop_title(s, t, name_id)
    out = await edits.info(s, t)
    await s.commit()
    return out


class VersionIn(Schema):
    """The track to join as a version: one of the Hub's (`track_id`), or a song of the catalog (`ref`) — which
    becomes a track here, without a file until it is downloaded."""

    track_id: int | None = None
    ref: str | None = Field(default=None, max_length=64)


class VersionPatchIn(Schema):
    """What to say of a version: a word for what it is (`label`; "" takes the word away), or that it is the
    preferred one."""

    label: str | None = Field(default=None, max_length=64)
    preferred: bool | None = None


async def _version_track(s: AsyncSession, track_id: int) -> Track:
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    return t


async def _versions(s: AsyncSession, user: User, t: Track) -> dict:
    out = await versions.card(s, t)
    await s.commit()
    bus.publish(user.id, "library", {"kind": "changed", "album_id": t.album_id})
    return out


@router.get("/api/library/version-labels", response_model=list[VersionLabelOut])
async def version_labels(user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    return await versions.label_index(s)


@router.get("/api/library/versions", response_model=VersionsOut)
async def get_versions(track_id: int | None = None, ref: str | None = None, nd_song_id: str | None = None,
                       user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """The song a track is, with every version of it. The track is named the way a row knows it; a song of the
    catalog the Hub has not met yet becomes a track here."""

    t = await s.get(Track, track_id) if track_id else await track_for(s, nd_song_id=nd_song_id, ref=ref, user_id=user.id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    out = await versions.card(s, t)
    await s.commit()
    return out


@router.get("/api/library/tracks/{track_id}/versions/find", response_model=list[VersionOut])
async def find_versions(track_id: int, q: str = Query(min_length=1), user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    return await versions.candidates(s, await _version_track(s, track_id), q)


@router.post("/api/library/tracks/{track_id}/versions", response_model=VersionsOut)
async def add_version(track_id: int, body: VersionIn, user: User = Depends(require_perm("edit_metadata")),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """Another track is a recording of the same song."""

    t = await _version_track(s, track_id)
    other = await _version_track(s, body.track_id) if body.track_id else (await track_for(s, ref=body.ref, user_id=user.id) if body.ref else None)
    if other is None:
        raise HTTPException(404, "Трек не найден")
    try:
        await lock_library(s)
        await versions.link(s, user.id, t, other)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await request(s, {t.id, other.id})
    return await _versions(s, user, t)


@router.patch("/api/library/tracks/{track_id}/version", response_model=VersionsOut)
async def patch_version(track_id: int, body: VersionPatchIn, user: User = Depends(require_perm("edit_metadata")),
                        s: AsyncSession = Depends(get_session, scope="function")):
    t = await _version_track(s, track_id)
    try:
        if body.label is not None:
            await versions.label(s, user.id, t, body.label)
            await check_recordings(s, {t.id})
        if body.preferred:
            await versions.prefer(s, user.id, t)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _versions(s, user, t)


@router.delete("/api/library/tracks/{track_id}/version", response_model=VersionsOut)
async def drop_version(track_id: int, of: int | None = None, user: User = Depends(require_perm("edit_metadata")),
                       s: AsyncSession = Depends(get_session, scope="function")):
    """The track is not a version of that song after all. `of`: the track whose window it was dropped in — the
    answer is that track's song."""

    t = await _version_track(s, track_id)
    await lock_library(s)
    await check_recordings(s, await versions.unlink(s, user.id, t, keep_separate=True))
    return await _versions(s, user, await _version_track(s, of) if of else t)


class CardsIn(Schema):
    ids: list[int] = Field(max_length=2000)


@router.post("/api/tracks/cards", response_model=list[NdSongOut])  # answered with the kept cards as they are
async def track_cards(body: CardsIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """The cards of these tracks as a list shows them (`app.library.cards`), with what the user's transfers say of
    each — what a page takes in place of the rows it shows when the Hub says their cards changed (event `cards`),
    instead of reading its whole list again. A track the Hub has no more is left out."""
    ids = list(dict.fromkeys(body.ids))
    kept = await cards.read(s, ids)
    failed = await unfound(s, user.id, set(kept))
    out = []
    for i in ids:
        if (card := kept.get(i)) is None:
            continue
        out.append({**card, **({"unavailable": True} if i in failed and not card.get("owned") else {})})
    return Response(json.dumps(out, ensure_ascii=False), media_type="application/json")
