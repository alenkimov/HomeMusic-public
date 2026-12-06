"""A listener's ♥ and Navidrome's stars kept as one: the stars read and put right by the journal of decisions
(`app.favorites`), the decisions not delivered yet sent, the subjects Navidrome names filled in."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth
from app.catalog.models import split_ref
from app.db import session_scope
from app.events import bus
from app.favorites import (
    GRACE,
    ND_FIELDS,
    ND_LISTS,
    favorite_events,
    fold_with_aliases,
    imported_targets,
    nd_artist_id,
    parse_time,
    record,
    remember,
    snapshot,
    subjects_of,
    target_of,
)
from app.library import presence
from app.library.navidrome import SubsonicError
from app.models.accounts import User
from app.models.base import utcnow
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Album, Track, TrackFileEvent
from app.models.plays import FavoriteSubject, NavidromeSync, PlayEvent
from app.play_events import FavoriteTarget

log = logging.getLogger(__name__)


async def confirmed_unstars(nd, missing: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
    """Only a successful lookup of the very same object can confirm an unstar."""
    return {target for target, starred in (await _checked_stars(nd, missing)).items() if not starred}


async def _checked_stars(nd, targets: Iterable[tuple[str, str]]) -> dict[tuple[str, str], bool]:
    """Return no state for timed-out, missing, or malformed individual lookups."""

    methods = {"track": nd.get_song, "album": nd.get_album, "artist": nd.get_artist}
    limit = asyncio.Semaphore(8)
    observed: dict[tuple[str, str], bool] = {}

    async def check(typ: str, nd_id: str) -> None:
        async with limit:
            try:
                obj = await methods[typ](nd_id)
            except (httpx.HTTPError, SubsonicError, ValueError, TypeError):
                return
        if isinstance(obj, dict) and obj.get("id") == nd_id:
            star = obj.get("starred")
            if star is None or isinstance(star, str):
                observed[(typ, nd_id)] = bool(star)

    try:
        async with asyncio.timeout(8):
            await asyncio.gather(*(check(typ, nd_id) for typ, nd_id in set(targets)))
    except TimeoutError:
        pass  # pending lookups have supplied no evidence
    return observed


async def reconcile(s: AsyncSession, user: User, body: dict, *, now: datetime | None = None, nd=None) -> int:
    """Read a successful getStarred2 snapshot and confirm missing likes separately."""
    now = now or utcnow()
    if not isinstance(body, dict) or any(k in body and not isinstance(body[k], list) for k in ND_LISTS.values()):
        raise ValueError("incomplete starred2 snapshot")
    if any(not isinstance(obj, dict) or not obj.get("id") for name in ND_LISTS.values() for obj in body.get(name, [])):
        raise ValueError("incomplete starred2 object")
    events = await favorite_events(s, user.id, now)
    provenance = await imported_targets(s, user.id)
    # Old imports did not persist verified ND album/artist ids. Unknown objects of such
    # a type are quarantined until verified enrichment or a real own decision, never guessed.
    starred = {(typ, f"nd:{obj['id']}") for typ in ("album", "artist") for obj in body.get(ND_LISTS[typ], [])}
    subjects = await subjects_of(s, events, songs=[str(x["id"]) for x in body.get("song", [])],
                                 names=provenance | starred)
    # The journal and Navidrome must share the same identity map, including names from older events.
    before, index = fold_with_aliases(events, subjects, now)
    verified_refs = {(x.target_type, f"ref:{x.ref}") for x in subjects if x.ref and x.nd_id}
    legacy_types = {typ for typ, key in provenance if typ != "track" and key.startswith("ref:") and
                    not any(index.root((typ, key)) == index.root(verified) for verified in verified_refs)}
    imported = {index.root(k) for k in provenance}
    have: dict[tuple[str, str], FavoriteTarget] = {}
    dates = {}
    for typ, list_name in ND_LISTS.items():
        for obj in body.get(list_name, []):
            target = FavoriteTarget(target_type=typ, **{ND_FIELDS[typ]: str(obj["id"])},
                                    target_data={k: obj[k] for k in ("name", "artist", "title", "duration") if k in obj})
            key = index.key(target)
            have[key], dates[key] = target, parse_time(obj.get("starred"))
            if typ != "track":  # a track's names are the library's: nothing of it is kept (`remember`)
                await remember(s, target)

    dropped = [(key, st) for key, st in before.items() if st.liked and st.nd_id and key not in have
               and not st.event.mirror_pending and now - st.received_at >= GRACE]
    confirmed: set[tuple[str, str]] = set()
    if dropped and nd is not None:
        file_targets: dict[tuple[str, str], set[str]] = {}
        for subject in subjects:
            if subject.target_type == "track":
                key = index.root(("track", subject.canonical_key))
                file_targets.setdefault(key, set()).update(a[3:] for a in subject.aliases if a.startswith("nd:"))
        moving = {index.root(("track", f"t:{track_id}")) for track_id in (
            await s.scalars(select(TrackFileEvent.track_id).where(TrackFileEvent.star_from.is_not(None)).distinct())
        )}
        candidates = {key: {(st.target_type, nd_id) for nd_id in file_targets.get(key) or {st.nd_id}}
                      for key, st in dropped if key not in moving and (key not in file_targets or file_targets[key])}
        off = await presence.away(s, (nd_id for targets in candidates.values()
                                      for typ, nd_id in targets if typ == "track"))
        candidates = {key: targets for key, targets in candidates.items() if
                      not any(typ == "track" and nd_id in off for typ, nd_id in targets)}
        liked = sum(1 for st in before.values() if st.liked)
        if presence.mass(len(candidates), liked):
            log.warning("favorites of %s: %s of %s likes gone from Navidrome at once: none unliked",
                        user.id, len(candidates), liked)
        elif candidates:
            unstarred = await confirmed_unstars(nd, set().union(*candidates.values()))
            confirmed = {key for key, targets in candidates.items() if targets <= unstarred}
    changed = 0
    for key in sorted(before.keys() | have.keys()):
        state, target = before.get(key), have.get(key)
        if state and state.liked and target is None and not state.event.mirror_pending and key not in confirmed:
            continue
        if state and state.event.mirror_pending:
            # A failed own delivery is retried, never interpreted as an outside unstar.
            if nd is not None and state.nd_id:
                typ, nd_id = state.target_type, state.nd_id
                if not (state.liked and target and getattr(target, ND_FIELDS[typ]) == nd_id):
                    await (nd.star if state.liked else nd.unstar)(**{ND_LISTS[typ] + "_ids": [nd_id]})
                    observed = await _checked_stars(nd, [(typ, nd_id)])
                    if observed.get((typ, nd_id)) is not state.liked:
                        continue
                state.event.mirror_pending = False
            continue
        if state and now - state.received_at < GRACE:
            continue
        if target and state is None and (key in imported or key[0] in legacy_types):
            continue
        if state is None and target:
            at = min(dates.get(key) or now, now)
            await record(s, user.id, target, True, ts=at, normalize=False,
                         operation=f"ndbaseline:{key}", client="navidrome", context="favorite:bootstrap")
            changed += 1
        elif state and bool(target) != state.liked and state.nd_id:
            # A known unstar is not overwritten by the same stale baseline on restart.
            at = dates.get(key) if target else now
            if target and (at is None or at <= state.event.ts):
                continue  # A pre-existing ND star cannot resurrect a known own unlike.
            at = at if at and state.event.ts < at <= now else now
            await record(s, user.id, target or target_of(state), bool(target), ts=at, normalize=False,
                         operation=f"ndsync:{state.event.event_id}:{int(bool(target))}", client="navidrome",
                         context="favorite:reconcile")
            changed += 1
    sync = await s.get(NavidromeSync, user.id)
    if sync is None:
        sync = NavidromeSync(user_id=user.id, last_scrobble_id=0)
        s.add(sync)
    sync.favorites_synced_at = now
    sync.favorites_bootstrapped_at = sync.favorites_bootstrapped_at or now
    return changed


async def deliver_pending(s: AsyncSession) -> None:
    """Tracks liked when the library had no file of them, that have one now: their songs get the ♥ in Navidrome,
    for the apps that talk to it. Called when a library scan has found new files."""
    users = (await s.execute(select(PlayEvent.user_id).where(
        PlayEvent.kind == "like", PlayEvent.mirror_pending.is_(True)).distinct())).scalars().all()
    for user_id in users:
        ready = [st for st in (await snapshot(s, user_id)).values()
                 if st.target_type == "track" and st.liked and st.event.mirror_pending and st.nd_id]
        user = await s.get(User, user_id) if ready else None
        if user is None:
            continue
        nd = auth.user_navidrome(user)
        try:
            ids = list(dict.fromkeys(st.nd_id for st in ready))
            for k in range(0, len(ids), 200):
                await nd.star(song_ids=ids[k:k + 200])
            listed = {str(row["id"]) for row in (await nd.get_starred2()).get("song", []) if row.get("id")}
            omitted = set(ids) - listed
            if omitted:
                checked = await _checked_stars(nd, (("track", nd_id) for nd_id in omitted))
                listed.update(nd_id for (_, nd_id), starred in checked.items() if starred)
        except Exception as e:  # the next scan, or the next look at Navidrome's stars, delivers them
            log.warning("♥ of user %s not delivered to Navidrome: %r", user_id, e)
            continue
        finally:
            await nd.aclose()
        delivered = [st for st in ready if st.nd_id in listed]
        for st in delivered:
            st.event.mirror_pending = False
        if delivered:
            bus.publish(user_id, "library", {"kind": "starred", "song_ids": [st.nd_id for st in delivered]})
    await s.flush()


async def sync_user(user: User) -> int:
    nd = auth.user_navidrome(user)
    try:
        body = await nd.get_starred2()
        async with session_scope() as s:
            await enrich_pending_subjects(s, nd)
            await recover_import_subjects(s, user.id, body, nd)
            return await reconcile(s, user, body, nd=nd)
    finally:
        await nd.aclose()


async def enrich_pending_subjects(s: AsyncSession, nd) -> None:
    """Verified late binding of catalog album/artist decisions when their library objects arrive."""

    rows = list((await s.execute(select(FavoriteSubject).where(FavoriteSubject.nd_id.is_(None),
                    FavoriteSubject.target_type.in_(("album", "artist"))))).scalars())
    for row in rows:
        try:
            nd_id = None
            if row.target_type == "album" and row.ref:
                src, id_ = split_ref(row.ref)
                if src != "dz":
                    continue
                song = (await s.execute(select(Track.nd_song_id).join(Album, Album.id == Track.album_id).where(
                    Album.deezer_album_id == id_, Track.nd_song_id.is_not(None)).limit(1))).scalar_one_or_none()
                if song:
                    nd_id = (await nd.get_song(song)).get("albumId")
            elif name := (row.data or {}).get("name"):
                nd_id = await nd_artist_id(s, nd, name, row.ref)
            if nd_id:
                await remember(s, FavoriteTarget(target_type=row.target_type, ref=row.ref,
                    **{ND_FIELDS[row.target_type]: nd_id}, target_data=row.data))
        except Exception as exc:
            log.info("favorite subject %s/%s deferred: %r", row.target_type, row.ref, exc)


async def recover_import_subjects(s: AsyncSession, user_id: int, body: dict, nd) -> None:
    """Recover legacy import provenance through verified ND responses, never a guessed song-derived id."""

    rows = (await s.execute(select(Import, ImportItem, ImportCollection.kind).join(
        ImportItem, ImportItem.import_id == Import.id).join(ImportCollection,
        ImportCollection.id == ImportItem.collection_id).where(Import.user_id == user_id,
        ImportCollection.selected.is_(True), ImportCollection.kind.in_(("albums", "artists")),
        ImportItem.ref.is_not(None)))).all()
    subjects = list((await s.execute(select(FavoriteSubject))).scalars())
    verified = {(x.target_type, x.ref) for x in subjects if x.ref and x.nd_id}
    for imp, item, kind in rows:
        typ = "album" if kind == "albums" else "artist"
        if (typ, item.ref) in verified:
            continue
        nd_id = None
        try:
            if typ == "album":
                src, catalog_id = split_ref(item.ref)
                if src != "dz":
                    continue
                song = (await s.execute(select(Track.nd_song_id).join(Album, Album.id == Track.album_id).where(
                    Album.deezer_album_id == catalog_id, Track.nd_song_id.is_not(None)).limit(1))).scalar_one_or_none()
                if song:
                    nd_id = (await nd.get_song(song)).get("albumId")
            else:
                name = (item.raw_json or {}).get("name")
                if not name:
                    continue
                nd_id = await nd_artist_id(s, nd, name, item.ref)
            if not nd_id:
                continue
            await remember(s, FavoriteTarget(target_type=typ, ref=item.ref, **{ND_FIELDS[typ]: nd_id},
                                              target_data=item.raw_json))
            verified.add((typ, item.ref))
            # A verified relationship is metadata even when the imported star has already been removed.
            if any(obj.get("id") == nd_id for obj in body.get(ND_LISTS[typ], [])):
                opt = "liked_album_ids" if typ == "album" else "liked_artist_ids"
                opts = imp.options_json or {}
                imp.options_json = {**opts, opt: list(dict.fromkeys([*(opts.get(opt) or []), nd_id]))}
        except Exception as exc:
            log.info("favorite import metadata %s/%s deferred: %r", typ, item.ref, exc)
