"""What a listener's transfers say of the tracks: a probable match to look over (a question of «Наведение порядка»,
`pending`), a song no file was found of (`unfound`)."""

import hashlib
import json
import re

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.catalog.models import CatalogTrack
from app.favorites_liked import project_liked
from app.imports.import_state import PLAYLIST_UPDATE_LOCK, enqueue_once
from app.imports.resolve import Resolution, _remember, is_obvious_match, track_query
from app.imports.row_tracks import user_rows
from app.library import catalog_tracks, tracks
from app.library.credits import split_artists
from app.library.files import main_of
from app.library.owned import ACTIVE_STATUSES
from app.matching.normalize import isrc_conflicts, normalize_artist, normalize_title, same_version, version_kind
from app.matching.score import artist_sim
from app.models.artists import Artist, TrackArtist
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Track, TrackApart
from app.models.tidy import TidyProposal
from app.playlists_mirror import enqueue_mirror
from app.tidy.recheck import request as check_recordings

_REVIEWABLE = ("done", "waiting", "failed")


async def acknowledge(s: AsyncSession, user_id: int, item_id: int, *, track_id: int | None = None) -> list[int]:
    """Remember a decision for this song from the same service across all of the listener's imports. Returns the
    rows marked (none: no such match to look over)."""

    query = user_rows(user_id).where(ImportItem.match == "probable", ImportItem.track_id.is_not(None))
    found = (await s.execute(query.where(ImportItem.id == item_id))).one_or_none()
    if found is None:
        return []
    item, source = found
    if track_id is not None and item.track_id != track_id:
        return []
    same = list((await s.execute(query.with_only_columns(ImportItem.id).where(
        Import.source == source, ImportItem.external_id == item.external_id,
        ImportItem.track_id == item.track_id))).scalars())
    await s.execute(update(ImportItem).where(ImportItem.id.in_(same))
                    .values(raw_json=ImportItem.raw_json.concat(literal({"match_reviewed": True}, JSONB))))
    await check_recordings(s, {item.track_id})
    return same


async def unacknowledge(s: AsyncSession, item_ids: list[int]) -> None:
    """A confirmation taken back («Наведение порядка»: «Откатить»): the matches are to be looked over again."""
    if item_ids:
        await s.execute(update(ImportItem).where(ImportItem.id.in_(item_ids))
                        .values(raw_json=ImportItem.raw_json.op("-")("match_reviewed")))


async def separate(s: AsyncSession, user_id: int, item_id: int, old_id: int) -> int | None:
    """Keep the original import entry and the mistaken library track as separate recordings."""

    query = user_rows(user_id).where(ImportItem.match == "probable", ImportItem.track_id == old_id,
                                 ImportItem.status.in_(_REVIEWABLE),
                                 ImportItem.raw_json["match_reviewed"].as_boolean().is_(None))
    found = (await s.execute(query.where(ImportItem.id == item_id))).one_or_none()
    if found is None:
        return None
    original, source = found
    external_id = original.external_id
    related = query.where(Import.source == source, ImportItem.external_id == external_id)
    ids = set(await s.scalars(related.with_only_columns(ImportItem.import_id)))
    for import_id in sorted(ids):
        await s.execute(select(func.pg_advisory_xact_lock(PLAYLIST_UPDATE_LOCK, import_id)))
    rows = list(await s.scalars(related.with_for_update(of=ImportItem).execution_options(populate_existing=True)))
    if item_id not in {i.id for i in rows}:
        return None
    downloading = await s.scalar(select(DownloadItem.id).where(
        DownloadItem.id.in_([i.download_item_id for i in rows if i.download_item_id]),
        DownloadItem.status.in_(ACTIVE_STATUSES)).limit(1))
    if downloading is not None:
        raise ValueError("Дождитесь текущей загрузки и повторите")

    raw = original.raw_json or {}
    q = track_query(raw)
    record = raw.get("catalog")
    if not record and source == "spotify" and re.fullmatch(r"[A-Za-z0-9]{22}", external_id):
        record = {"source": "sp", "ref": f"sp:{external_id}", "id": external_id, "title": q.title,
                  "artist": raw.get("artist") or q.artist, "artists": raw.get("artists") or [],
                  "album_title": q.album, "duration_s": q.duration_s, "isrc": q.isrc,
                  "cover_url": raw.get("cover_url"), "spotify_id": external_id}
    target = None
    if record:
        cat = CatalogTrack.model_validate(record)
        hit = await tracks.by_ref(s, cat.ref)
        if hit is None or hit.id != old_id:
            target = await catalog_tracks.of_catalog(s, cat, user_id=user_id, exclude_id=old_id)
    if target is None:
        target = await tracks.by_name(s, artist=raw.get("artist") or q.artist, title=q.title, album=q.album,
                                      duration_s=q.duration_s, isrc=q.isrc, user_id=user_id, exclude_id=old_id)

    low, high = sorted((target.id, old_id))
    await s.execute(insert(TrackApart).values(low_id=low, high_id=high).on_conflict_do_nothing())
    await _remember(s, source, "track", external_id, Resolution("exact", f"lib:{target.id}", 1.0))
    has_main = (await main_of(s, target.id)) is not None
    for row in rows:
        row.track_id, row.ref, row.download_item_id = target.id, target.ref, None
        row.match, row.status, row.score = ("owned", "done", 1.0) if has_main else ("not_found", "failed", None)
    await s.flush()
    likes = False
    for cid in sorted({row.collection_id for row in rows}):
        coll = await s.get(ImportCollection, cid)
        if coll is None:
            continue
        likes |= coll.kind == "likes"
        if not coll.playlist_id or old_id not in (coll.given or []):
            continue
        playlist = await playlists.own(s, user_id, coll.playlist_id)
        if playlist is None:
            continue
        await playlists.lock(s, playlist.id)
        positions = {i.track_id: i for i, _ in await playlists.items(s, playlist.id)}
        keep_old = await s.scalar(select(ImportItem.id).where(
            ImportItem.collection_id == cid, ImportItem.track_id == old_id, ImportItem.status != "skipped").limit(1))
        if previous := positions.get(old_id):
            if keep_old is not None:
                await playlists.add(s, playlist, [target.id], at=previous.added_at)
            elif target.id in positions:
                await s.delete(previous)
            else:
                previous.track_id = target.id
            playlist.updated_at = utcnow()
            await enqueue_mirror(s, playlist.id)
        coll.given = list(dict.fromkeys([
            *(i for i in coll.given if i != old_id or keep_old is not None), target.id,
        ]))
    if likes:
        await project_liked(s, user_id)
    for import_id in sorted(ids):
        await enqueue_once(s, "import_playlists", import_id)
    await check_recordings(s, {old_id, target.id})
    return target.id


def pending():
    """The matches a transfer made that the listener has not looked over: probable ones, of a playlist or the likes
    taken over, with a track (whose ones: `Import.user_id`)."""
    return (_items_all().where(ImportItem.match == "probable", ImportItem.status.in_(_REVIEWABLE),
                               ImportItem.track_id.is_not(None),
                               ImportItem.raw_json["match_reviewed"].as_boolean().is_(None)))


def _items_all():
    return (select(ImportItem, Import.source, Import.user_id)
            .join(Import, Import.id == ImportItem.import_id)
            .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
            .where(ImportCollection.selected.is_(True), ImportCollection.kind.in_(("playlist", "likes")),
                   ImportItem.status != "skipped"))


def _effective_track_version(track: Track) -> str | None:
    nt = normalize_title(track.title)
    return nt.version if version_kind(nt.version) is not None else (track.version or nt.version)


async def promote_obvious_matches(s: AsyncSession, user_id: int | None = None, *, run_id: int | None = None) -> int:
    """User-scoped exact promotion for unambiguous `probable` import matches (reversible via `import_revert`).

    Promotes only when normalized title matches, version label is compatible, no ISRC conflict, `artist_sim >= 0.95`,
    `abs(Δduration) <= 3 s`, the library track is unique among `tracks.song_key` peers, and the listener has not
    previously rejected or reverted this match.
    """
    q = pending().order_by(ImportItem.id)
    if user_id is not None:
        q = q.where(Import.user_id == user_id)
    rows = (await s.execute(q)).all()
    if not rows:
        return 0

    track_ids = {int(item.track_id) for item, _, _ in rows if item.track_id is not None}
    track_map: dict[int, Track] = {}
    track_credited: dict[int, list[str]] = {}
    id_list = list(track_ids)
    for start in range(0, len(id_list), 500):
        chunk = id_list[start : start + 500]
        for tr in await s.scalars(select(Track).where(Track.id.in_(chunk))):
            track_map[tr.id] = tr
        for tid, aname in (await s.execute(
            select(TrackArtist.track_id, Artist.name)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(chunk))
            .order_by(TrackArtist.position)
        )).all():
            track_credited.setdefault(int(tid), []).append(str(aname))

    song_keys = {tr.song_key or normalize_title(tr.title).latin for tr in track_map.values()}
    song_keys.discard("")
    peers_by_key: dict[str, list[Track]] = {}
    if song_keys:
        sk_list = list(song_keys)
        for start in range(0, len(sk_list), 500):
            for peer in await s.scalars(select(Track).where(Track.song_key.in_(sk_list[start : start + 500]))):
                peers_by_key.setdefault(peer.song_key, []).append(peer)

    # Load existing `import_match` proposals for these (user_id, track_id) pairs so reverted/rejected ones stay untouched.
    owner_ids = {int(uid) for _, _, uid in rows}
    existing_props = list(await s.scalars(
        select(TidyProposal).where(
            TidyProposal.kind == "import_match",
            TidyProposal.user_id.in_(owner_ids),
            TidyProposal.subject_id.in_(track_ids),
        )
    ))
    by_user_track: dict[tuple[int, int], list[TidyProposal]] = {}
    for prop in existing_props:
        if prop.user_id is not None:
            by_user_track.setdefault((prop.user_id, prop.subject_id), []).append(prop)

    promoted = 0
    seen_pairs: set[tuple[int, int]] = set()
    now = utcnow()
    for item, source, owner_id in rows:
        if item.track_id is None:
            continue
        pair = (int(owner_id), int(item.track_id))
        if pair in seen_pairs:
            continue
        track = track_map.get(int(item.track_id))
        if track is None:
            continue
        props = by_user_track.get(pair, [])
        if any(p.state in ("rejected", "reverted") for p in props):
            continue
        raw = item.raw_json or {}
        incoming = track_query(raw)
        inc_ver = normalize_title(incoming.title).version
        lib_ver = _effective_track_version(track)
        inc_vkind, lib_vkind = version_kind(inc_ver), version_kind(lib_ver)
        hard_version_mismatch = inc_vkind != lib_vkind and (inc_vkind is not None or lib_vkind is not None)
        hard_isrc_dur_mismatch = (
            isrc_conflicts(incoming.isrc, track.isrc)
            and incoming.duration_s is not None
            and track.duration_s is not None
            and abs(incoming.duration_s - track.duration_s) > 15
        )
        if hard_version_mismatch or hard_isrc_dur_mismatch:
            try:
                sep_target = await separate(s, int(owner_id), item.id, track.id)
            except ValueError:
                sep_target = None
            if sep_target is not None:
                seen_pairs.add(pair)
                open_prop = next((p for p in props if p.state == "open"), None)
                if open_prop is not None:
                    open_prop.state = "rejected"
                    open_prop.auto = True
                    open_prop.run_id = run_id
                    open_prop.decided_at = now
                    open_prop.decided_by = None
                    open_prop.show_json = {**(open_prop.show_json or {}), "separated_track_id": sep_target}
                    open_prop.why = "Авторазделение: отличается версия записи или код ISRC и длительность"
                promoted += 1
                continue
        inc_artists = tuple(
            str(nm) for nm in [*(raw.get("artists") or ()), *split_artists(str(raw.get("artist") or ""))] if nm
        )
        if not is_obvious_match(
            incoming,
            title=track.title,
            artist=track.artist,
            version=track.version,
            duration_s=track.duration_s,
            isrc=track.isrc,
            credited=tuple(track_credited.get(track.id, ())),
            incoming_artists=inc_artists,
            max_duration_delta_s=5,
        ):
            continue
        # Ensure unique library candidate among tracks with the same `song_key`.
        sk = track.song_key or normalize_title(track.title).latin
        qa = normalize_artist(incoming.artist)
        ambiguous = False
        for peer in peers_by_key.get(sk, []):
            if peer.id == track.id:
                continue
            if not same_version(inc_ver, _effective_track_version(peer)):
                continue
            if artist_sim(qa, normalize_artist(peer.artist)) < 0.90:
                continue
            if (
                incoming.duration_s is not None
                and peer.duration_s is not None
                and abs(incoming.duration_s - peer.duration_s) > 5
            ):
                continue
            ambiguous = True
            break
        if ambiguous:
            continue

        marked = await acknowledge(s, int(owner_id), item.id, track_id=track.id)
        if not marked:
            continue
        seen_pairs.add(pair)
        undo = {"items": marked, "promoted": True}
        open_prop = next((p for p in props if p.state == "open"), None)
        if open_prop is not None:
            open_prop.state = "accepted"
            open_prop.auto = True
            open_prop.sure = True
            open_prop.run_id = run_id
            open_prop.decided_at = now
            open_prop.decided_by = None
            open_prop.undo_json = undo
            open_prop.why = "Точное совпадение названия, исполнителя и длительности (±5 с)"
        else:
            was = {"item": item.id, "probable": True}
            to = {"item": item.id}
            key = hashlib.sha1(
                json.dumps(["import_match", "track", track.id, was, to], sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            show = {
                "source": source,
                "title": raw.get("title") or "",
                "artist": raw.get("artist") or "",
                "duration_s": raw.get("duration_s"),
                "cover": raw.get("cover_url"),
                "item_id": item.id,
            }
            await s.execute(insert(TidyProposal).values(
                key=key, kind="import_match", section="imports", subject_type="track", subject_id=track.id,
                was_json=was, to_json=to, show_json=show, by="rule", sure=True,
                why="Точное совпадение названия, исполнителя и длительности (±5 с)",
                state="accepted", auto=True, run_id=run_id, undo_json=undo,
                created_at=now, decided_at=now, decided_by=None, user_id=int(owner_id),
            ).on_conflict_do_nothing(index_elements=[TidyProposal.key]))
        promoted += 1
    if promoted:
        await s.flush()
    return promoted
