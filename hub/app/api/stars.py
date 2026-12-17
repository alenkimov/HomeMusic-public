"""♥ of songs, albums and artists, as the player and the PWA ask for them (`/api/star`, `/api/starred`)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists, plays, quotas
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
    liked_pid = (await playlists.liked(s, user.id)).id
    liked = await playlists.item_refs_and_songs(s, liked_pid)
    states = await snapshot(s, user.id)
    subjects = [dict(target_type=x.target_type, key=x.key, ref=x.ref, nd_id=x.nd_id,
                     liked=x.liked, liked_since=x.since, target_data=x.data,
                     event_id=x.event.event_id, aliases=x.aliases, provenance="own") for x in states.values()]
    provenance = await imported_targets(s, user.id)
    looked_up = {*provenance, *((typ, f"nd:{obj['id']}") for typ in ("album", "artist") for obj in body.get(typ, [])
                                if obj.get("id")), *((x.target_type, a) for x in states.values() for a in x.aliases)}
    all_subjects = await subjects_of(s, names=looked_up)
    index = AliasIndex([x.event for x in states.values()], all_subjects)  # albums and artists
    for state in states.values():
        index.join(state.target_type, set(state.aliases))
    root_aliases: dict[tuple[str, str], set[str]] = {}
    for node in list(index.parent):
        root_aliases.setdefault(index.root(node), set()).add(node[1])
    root_ref: dict[tuple[str, str], str] = {}
    root_data: dict[tuple[str, str], dict] = {}
    for subj in all_subjects:
        if not subj.aliases:
            continue
        rkey = index.root((subj.target_type, min(subj.aliases)))
        if subj.ref and (rkey not in root_ref or subj.ref.isdecimal()):
            root_ref[rkey] = subj.ref
        if subj.data:
            root_data[rkey] = {**root_data.get(rkey, {}), **subj.data}
    by_root: dict[tuple[str, str], dict] = {}
    for item in subjects:
        rkey = index.root((item["target_type"], item["aliases"][0] if item["aliases"] else item["key"]))
        item["aliases"] = sorted(set(item["aliases"]) | root_aliases.get(rkey, set()))
        if not item.get("ref") and rkey in root_ref:
            item["ref"] = root_ref[rkey]
        by_root[rkey] = item
    imported = {index.root(k) for k in provenance}
    unliked_roots = {index.root((x.target_type, a)) for x in states.values() if not x.liked for a in x.aliases}
    for typ, field in (("album", "album"), ("artist", "artist")):
        for obj in body.get(field, []):
            if not (oid := obj.get("id")):
                continue
            target = FavoriteTarget(target_type=typ, **{ND_FIELDS[typ]: oid})
            key = index.key(target)
            if key in unliked_roots:
                continue  # User explicitly unliked this album/artist; never resurrect stale Navidrome star.
            if key in by_root:
                existing = by_root[key]
                if typ == "album" and existing.get("liked") and not existing.get("target_data"):
                    existing["target_data"] = {"title": obj.get("name") or obj.get("title"),
                                               "artist": obj.get("artist"), "cover_url": cover_url(obj.get("coverArt"))}
                continue
            if typ == "album" or key in imported:
                item_aliases = sorted(root_aliases.get(key, set()) | {f"nd:{oid}"})
                item_data = dict(root_data.get(key, {}))
                if typ == "album" and not item_data.get("title"):
                    item_data = {**item_data, "title": obj.get("name") or obj.get("title"),
                                 "artist": obj.get("artist"), "cover_url": cover_url(obj.get("coverArt"))}
                item = dict(target_type=typ, key=key[1], ref=root_ref.get(key), nd_id=oid, liked=True,
                            aliases=item_aliases, provenance="import", target_data=item_data or None)
                subjects.append(item)
                by_root[key] = item
    refs = {ref for ref, nd_id in liked if ref and not nd_id}  # liked tracks the library has no song of yet
    unliked = {a for x in states.values() if x.target_type == "track" and not x.liked for a in x.aliases}
    have_nd = await playlists.song_ids(s, liked_pid)
    raw_foreign = [x["id"] for x in body.get("song", []) if x.get("id") and f"nd:{x['id']}" not in unliked]
    unmatched_nd = [sid for sid in raw_foreign if sid not in have_nd]
    superseded = await playlists.trashed_song_ids(s, unmatched_nd)
    foreign = [sid for sid in raw_foreign if sid not in superseded]
    foreign_extra = list(dict.fromkeys(sid for sid in unmatched_nd if sid not in superseded))
    album_ids = [x["id"] for x in body.get("album", []) if x.get("id")
                 and index.root(("album", f"nd:{x['id']}")) not in unliked_roots]
    artist_ids = [x["id"] for x in body.get("artist", []) if x.get("id")
                  and index.root(("artist", f"nd:{x['id']}")) not in unliked_roots]
    return StarredOut(song_ids=list(dict.fromkeys([*(nd_id for _, nd_id in liked if nd_id), *foreign])),
                      album_ids=album_ids,
                      artist_ids=artist_ids,
                      refs=sorted(refs), subjects=subjects,
                      liked_count=len(liked) + len(foreign_extra))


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
    if not body.unstar:
        track_targets = sum(1 for t in targets if t.target_type == "track")
        if track_targets:
            await quotas.check_collection_quota(s, user, adding=track_targets)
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
                state = next(
                    (x for x in states.values()
                     if x.target_type == "track" and (x.ref == target.ref or f"ref:{target.ref}" in x.aliases)),
                    None,
                )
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
