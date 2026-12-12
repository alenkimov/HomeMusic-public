"""♥ of songs, albums and artists, as the player and the PWA ask for them (`/api/star`, `/api/starred`)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists, plays
from app.api.schemas.library import StarIn, StarredOut
from app.auth import current_user, user_navidrome
from app.db import get_session
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.favorites import ND_FIELDS, AliasIndex, clear_pending, command, imported_targets, snapshot, subjects_of
from app.favorites_liked import project_liked
from app.library import albums
from app.library.cards import cover_url
from app.models.accounts import User
from app.play_events import FavoriteTarget
from app.schema import Schema

router = APIRouter(tags=["library"])


log = logging.getLogger(__name__)


@router.get("/api/starred", response_model=StarredOut)
async def starred(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    # what the buttons of tracks go by is the Hub's own list; Navidrome is asked only about albums and artists
    nd = user_navidrome(user)
    try:
        body = await nd.get_starred2(shared=True)
    except EXTERNAL_ERRORS as e:
        log.info("starred: Navidrome did not say what is starred: %r", e)
        body = None
    finally:
        await nd.aclose()
    await project_liked(s, user.id, body.get("song") or [] if body is not None else None)
    await s.commit()
    body = body or {}
    liked = await playlists.item_refs_and_songs(s, (await playlists.liked(s, user.id)).id)
    states = await snapshot(s, user.id)
    subjects = [dict(target_type=x.target_type, key=x.key, ref=x.ref, nd_id=x.nd_id,
                     liked=x.liked, liked_since=x.since, target_data=x.data,
                     event_id=x.event.event_id, aliases=x.aliases, provenance="own") for x in states.values()]
    provenance = await imported_targets(s, user.id)
    looked_up = {*provenance, *((typ, f"nd:{obj['id']}") for typ in ("album", "artist") for obj in body.get(typ, [])
                                if obj.get("id")), *((x.target_type, a) for x in states.values() for a in x.aliases)}
    index = AliasIndex([x.event for x in states.values()], await subjects_of(s, names=looked_up))  # albums and artists
    for state in states.values():
        index.join(state.target_type, set(state.aliases))
    imported = {index.root(k) for k in provenance}
    for typ, field in (("album", "album"), ("artist", "artist")):
        for obj in body.get(field, []):
            if not obj.get("id"):
                continue
            target = FavoriteTarget(target_type=typ, **{ND_FIELDS[typ]: obj["id"]})
            key = index.key(target)
            if key in imported and key not in states:
                subjects.append(dict(target_type=typ, key=key[1], nd_id=obj["id"], liked=True,
                                     aliases=[f"nd:{obj['id']}"], provenance="import"))
    # Include covers for existing Navidrome stars without loading the complete track collection.
    known = {item["nd_id"]: item for item in subjects if item["target_type"] == "album" and item.get("nd_id")}
    for album in body.get("album", []):
        if not (aid := album.get("id")):
            continue
        if aid not in known:
            known[aid] = dict(target_type="album", key=f"nd:{aid}", nd_id=aid, liked=True,
                              aliases=[f"nd:{aid}"], provenance="import")
            subjects.append(known[aid])
        if not known[aid].get("target_data"):
            known[aid]["target_data"] = {"title": album.get("name") or album.get("title"),
                                          "artist": album.get("artist"), "cover_url": cover_url(album.get("coverArt"))}
    refs = {ref for ref, nd_id in liked if ref and not nd_id}  # liked tracks the library has no song of yet
    unliked = {a for x in states.values() if x.target_type == "track" and not x.liked for a in x.aliases}
    foreign = [x["id"] for x in body.get("song", []) if x.get("id") and f"nd:{x['id']}" not in unliked]
    return StarredOut(song_ids=list(dict.fromkeys([*(nd_id for _, nd_id in liked if nd_id), *foreign])),
                      album_ids=[x["id"] for x in body.get("album", []) if x.get("id")],
                      artist_ids=[x["id"] for x in body.get("artist", []) if x.get("id")],
                      refs=sorted(refs), subjects=subjects)


class StarOut(Schema):
    ok: bool = True
    event_ids: list[str]  # the ♥ events it made, one a target, in the order of the targets


@router.post("/api/star")
async def star(body: StarIn, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> StarOut:
    targets = list(body.targets)
    targets += [FavoriteTarget(nd_song_id=x) for x in body.song_ids]
    targets += [FavoriteTarget(target_type="album", nd_album_id=x) for x in body.album_ids]
    targets += [FavoriteTarget(target_type="artist", nd_artist_id=x) for x in body.artist_ids]
    if body.refs and not body.unstar:
        raise HTTPException(400, "Чтобы отметить трек каталога, поставьте его в загрузку с ♥")
    targets += [FavoriteTarget(ref=x) for x in body.refs]
    nd = user_navidrome(user)
    try:
        duplicate_unlike = False
        if body.unstar and body.event_id and len(targets) == 1:
            duplicate_unlike = await plays.event_known(s, user.id, body.event_id)
        if body.catalog_album_ref:
            song_id = await albums.song_of_catalog_album(s, body.catalog_album_ref)
            if song_id is None:
                raise HTTPException(409, "Этого альбома ещё нет в библиотеке — сначала скачайте его")
            song = await nd.get_song(song_id)
            if not song.get("albumId"):
                raise HTTPException(409, "Альбом ещё не появился в Navidrome")
            targets.append(FavoriteTarget(target_type="album", ref=body.catalog_album_ref,
                                          nd_album_id=song["albumId"], target_data={"artist": song.get("artist")}))
        events = await command(s, user, targets, liked=not body.unstar, operation=body.event_id,
                               ts=body.ts, client=body.client, context=body.context, nd=nd)
        # Telemetry may have stored the same decision before the command. Pending downloads
        # still need cancellation, but an older unlike must not cancel a newer like.
        if body.unstar and body.event_id:
            states = await snapshot(s, user.id)
            for target in targets:
                if target.target_type != "track" or not target.ref:
                    continue
                state = next((x for x in states.values() if x.target_type == "track" and x.ref == target.ref), None)
                if state and not state.liked:
                    await clear_pending(s, user.id, target.ref)
                    if duplicate_unlike and state.nd_id:
                        await nd.unstar(song_ids=[state.nd_id])
    except (HTTPException, *EXTERNAL_ERRORS, SQLAlchemyError):
        # Preserve successful chunks of a bulk request even if a later chunk fails.
        await s.commit()
        raise
    finally:
        await nd.aclose()

    await project_liked(s, user.id)
    await s.commit()
    bus.publish(user.id, "library", {"kind": "unstarred" if body.unstar else "starred"})
    return StarOut(event_ids=[e.event_id for e in events])
