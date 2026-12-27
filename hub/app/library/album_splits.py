"""One album in pieces: albums of one name and one main artist among the files a listener looks after, offered for
joining («Объединение альбомов»), unless someone called them separate releases."""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.db import session_scope
from app.library import access, artists, editor
from app.library.credits import main_artist, split_artists
from app.library.importer import has_cover
from app.library.schemas import SplitAlbumsOut, SplitCreditOut, SplitPartOut, SplitSourceOut
from app.matching import versions
from app.matching.normalize import has_cyrillic, isrc_conflicts, normalize_title, same_version, version_kind
from app.matching.search_keys import album_split_key
from app.models.accounts import User
from app.models.base import utcnow
from app.models.imports import Import, ImportItem
from app.models.library import Album, AlbumSplitDismissal, Track, TrackFile
from app.models.tidy import TidyProposal

_VARIOUS_KEYS = frozenset({"various artists", "various", "va", "сборник", "разные исполнители"})


def key_of(ids) -> str:
    return ",".join(str(i) for i in sorted(set(ids)))


def _split_keys(user: User):
    return (
        select(Album.split_key)
        .where(access.albums_of(user), Album.split_key.is_not(None))
        .group_by(Album.split_key)
        .having(func.count(Album.id) >= 2)
    )


def _exclude_short_vs_lp(albums: list[Album]) -> list[Album]:
    """Exclude standalone singles/EPs from colliding with full studio LPs in `album_split`."""
    if len(albums) < 2:
        return albums
    has_lp = any(a.release_type == "album" for a in albums)
    has_short = any(a.release_type in ("single", "ep") for a in albums)
    if has_lp and has_short:
        filtered = [a for a in albums if a.release_type not in ("single", "ep")]
        return filtered if len(filtered) >= 2 else []
    return albums


async def split_groups(s: AsyncSession, user: User) -> list[list[Album]]:
    """The albums in pieces among the files `user` looks after: groups of one name and one main artist."""

    rows = (await s.execute(
        select(Album).where(access.albums_of(user), Album.split_key.in_(_split_keys(user)))
    )).scalars().all()
    groups: dict[str, list[Album]] = {}
    for a in rows:
        if a.split_key:
            groups.setdefault(a.split_key, []).append(a)
    out: list[list[Album]] = []
    for albums in groups.values():
        kept = _exclude_short_vs_lp(albums)
        if len(kept) >= 2:
            out.append(kept)
    return out


async def waiting(s: AsyncSession, user: User) -> int:
    """How many of those groups wait for an answer (none called separate releases)."""

    split = await split_groups(s, user)
    keys = [key_of(a.id for a in albums) for albums in split]
    if not keys:
        return 0
    dismissed = set((await s.execute(select(AlbumSplitDismissal.key).where(AlbumSplitDismissal.key.in_(keys)))).scalars().all())
    return sum(k not in dismissed for k in keys)


async def parts(s: AsyncSession, user: User) -> list[SplitAlbumsOut]:
    """The groups of albums in pieces among the files `user` looks after, each with the album to join the rest into
    (the one with the most tracks first), its parts' tracks in order, their credits and where they came from; a
    group someone called separate releases is `dismissed`."""

    split = await split_groups(s, user)
    ids = [a.id for albums in split for a in albums]
    tracks: dict[int, list[int]] = {}
    if ids:
        for album_id, track_id in (await s.execute(
                select(Track.album_id, Track.id).where(Track.album_id.in_(ids))
                .order_by(Track.album_id, Track.disc_no.nulls_last(), Track.track_no.nulls_last(), Track.id))).all():
            tracks.setdefault(album_id, []).append(track_id)
    dismissed = set((await s.execute(select(AlbumSplitDismissal.key))).scalars().all())
    # each credit of a part with its page, as on the album's own page
    credits = {a.id: split_artists(a.album_artist) or [a.album_artist] for albums in split for a in albums}
    names = await artists.reader(s, (n for ns in credits.values() for n in ns))

    # where each part came from: a transfer of which service, the sources its files were downloaded from, an upload
    came: dict[int, list[SplitSourceOut]] = {}
    if ids:
        for album_id, service, n in (await s.execute(
                select(Track.album_id, Import.source, func.count(func.distinct(Track.id)))
                .join(ImportItem, ImportItem.track_id == Track.id).join(Import, Import.id == ImportItem.import_id)
                .where(Track.album_id.in_(ids)).group_by(Track.album_id, Import.source)
                .order_by(func.count(func.distinct(Track.id)).desc()))).all():
            came.setdefault(album_id, []).append(SplitSourceOut(kind="import", service=service, count=n))
        for album_id, service, n in (await s.execute(
                select(Track.album_id, TrackFile.source, func.count(func.distinct(Track.id)))
                .join(TrackFile, TrackFile.track_id == Track.id)
                .where(Track.album_id.in_(ids)).group_by(Track.album_id, TrackFile.source)
                .order_by(func.count(func.distinct(Track.id)).desc()))).all():
            if service is not None:  # the files whose source is not known say nothing of where the part came from
                came.setdefault(album_id, []).append(SplitSourceOut(kind="file", service=service, count=n))

    def linked(album_id: int) -> list[SplitCreditOut]:
        return [SplitCreditOut(name=n, id=hit[0] if (hit := names.artist(n)) else None) for n in credits[album_id]]

    out = []
    for albums in split:
        albums.sort(key=lambda a: (-len(tracks.get(a.id, [])), a.id))
        key = key_of(a.id for a in albums)
        out.append(SplitAlbumsOut(
            title=albums[0].title, target_id=albums[0].id, key=key, dismissed=key in dismissed,
            albums=[SplitPartOut(id=a.id, title=a.title, album_artist=a.album_artist, year=a.year,
                                 track_count=len(tracks.get(a.id, [])), track_ids=tracks.get(a.id, []),
                                 has_cover=has_cover(a), artists=linked(a.id), sources=came.get(a.id, []))
                    for a in albums]))
    return sorted(out, key=lambda g: g.title.casefold())


async def dismiss(s: AsyncSession, user: User, album_ids: list[int]) -> None:
    """«Это разные альбомы»: this group is not offered for joining again (until it gains or loses an album)."""
    key = key_of(album_ids)
    if (await s.execute(select(AlbumSplitDismissal.id).where(AlbumSplitDismissal.key == key))).first() is None:
        s.add(AlbumSplitDismissal(key=key, album_ids=sorted(set(album_ids)), user_id=user.id))


async def restore(s: AsyncSession, album_ids: list[int]) -> None:
    """The group called separate releases is offered for joining again."""
    await s.execute(delete(AlbumSplitDismissal).where(AlbumSplitDismissal.key == key_of(album_ids)))


def _canonical_target_rank(album: Album, tracks: list[Track], prefer_cyrillic: bool) -> tuple[object, ...]:
    primary = main_artist(album.album_artist) or album.album_artist
    clean_primary = primary.strip().casefold() == (album.album_artist or "").strip().casefold()
    valid_year = bool(album.year and 1950 <= album.year <= 2100)
    return (
        not clean_primary,
        versions.expanded(album.title),
        not bool(album.upc),
        not has_cover(album),
        has_cyrillic(album.title) != prefer_cyrillic,
        not valid_year,
        -len(tracks),
        album.id,
    )


def _compatible_overlap_tracks(left: Track, right: Track) -> bool:
    if isrc_conflicts(left.isrc, right.isrc):
        return False
    na, nb = normalize_title(left.title), normalize_title(right.title)
    if not na.text or (na.text != nb.text and (not na.latin or na.latin != nb.latin)):
        return False
    va = na.version if version_kind(na.version) is not None else (left.version or na.version)
    vb = nb.version if version_kind(nb.version) is not None else (right.version or nb.version)
    if not same_version(va, vb):
        vka, vkb = version_kind(va), version_kind(vb)
        if not ({vka, vkb} == {None, "remaster"} and (va is None or vka == "remaster") and (vb is None or vkb == "remaster")):
            return False
    if left.duration_s and right.duration_s and abs(left.duration_s - right.duration_s) > 4:
        return False
    return True


def _group_safe_to_auto_merge(albums: list[Album], by_album: dict[int, list[Track]]) -> bool:
    if len(albums) < 2:
        return False
    all_tracks = [t for a in albums for t in by_album.get(a.id, ())]
    personal_flags = {bool(t.personal_only) for t in all_tracks}
    if len(personal_flags) > 1:
        return False
    if True in personal_flags:
        owners = {t.created_by for t in all_tracks} | {a.created_by for a in albums if a.created_by is not None}
        if None in owners or len(owners) != 1:
            return False
    if any((a.album_artist or "").strip().casefold() in _VARIOUS_KEYS for a in albums):
        return False
    slots: dict[tuple[int, int], list[Track]] = {}
    for alb in albums:
        seen_in_album: set[tuple[int, int]] = set()
        for tr in by_album.get(alb.id, ()):
            if tr.track_no is None or tr.track_no <= 0:
                continue
            slot = (tr.disc_no or 1, tr.track_no)
            if slot in seen_in_album:
                return False
            seen_in_album.add(slot)
            slots.setdefault(slot, []).append(tr)
    for occupants in slots.values():
        if len(occupants) < 2:
            continue
        first = occupants[0]
        if not all(_compatible_overlap_tracks(first, other) for other in occupants[1:]):
            return False
    years = [a.year for a in albums if a.year and 1950 <= a.year <= 2100]
    if len(years) >= 2 and (max(years) - min(years)) > 3:
        non_empty_upcs = {a.upc.strip() for a in albums if a.upc and a.upc.strip()}
        has_reissue_mark = any(
            versions.expanded(a.title) or version_kind(normalize_title(a.title).version) == "remaster"
            for a in albums
        )
        if len(non_empty_upcs) > 1 and not has_reissue_mark:
            return False
        if len(slots) < 2 and len(all_tracks) < 3 and not has_reissue_mark:
            return False
    return True


async def reconcile_and_auto_merge(*, allow_auto_merge: bool, run_id: int | None = None) -> tuple[int, int]:
    """Recompute stale `Album.split_key` values on colliding albums and auto-merge complementary non-conflicting
    split album groups when `allow_auto_merge` (`album_attachments == 'auto'`) is enabled.

    Returns `(rekeyed_albums, merged_proposals)`.
    """
    rekeyed = 0
    candidate_groups: list[tuple[int, list[int]]] = []
    async with session_scope() as s:
        dup_keys_q = (
            select(Album.split_key)
            .where(Album.split_key.is_not(None))
            .group_by(Album.split_key)
            .having(func.count(Album.id) >= 2)
        )
        colliding = list(await s.scalars(select(Album).where(Album.split_key.in_(dup_keys_q))))
        for alb in colliding:
            fresh = album_split_key(alb.title, alb.album_artist)
            if alb.split_key != fresh:
                alb.split_key = fresh
                rekeyed += 1
        if rekeyed:
            await s.flush()
        if allow_auto_merge:
            dismissed = set(await s.scalars(select(AlbumSplitDismissal.key)))
            still_colliding = list(await s.scalars(select(Album).where(Album.split_key.in_(dup_keys_q))))
            grouped: dict[str, list[Album]] = {}
            for alb in still_colliding:
                if alb.split_key:
                    grouped.setdefault(alb.split_key, []).append(alb)
            alb_ids = [a.id for grp in grouped.values() for a in grp]
            by_album: dict[int, list[Track]] = {}
            for start in range(0, len(alb_ids), 500):
                for tr in await s.scalars(
                    select(Track)
                    .where(Track.album_id.in_(alb_ids[start : start + 500]))
                    .order_by(Track.disc_no.nulls_last(), Track.track_no.nulls_last(), Track.id)
                ):
                    if tr.album_id is not None:
                        by_album.setdefault(tr.album_id, []).append(tr)
            for grp in grouped.values():
                kept = _exclude_short_vs_lp(grp)
                if len(kept) < 2 or key_of(a.id for a in kept) in dismissed:
                    continue
                if not _group_safe_to_auto_merge(kept, by_album):
                    continue
                all_tr = [t for a in kept for t in by_album.get(a.id, ())]
                prefer_cyr = sum(1 for t in all_tr if has_cyrillic(t.title)) * 2 >= max(1, len(all_tr))
                ordered = sorted(kept, key=lambda a: _canonical_target_rank(a, by_album.get(a.id, []), prefer_cyr))
                candidate_groups.append((ordered[0].id, [a.id for a in ordered[1:]]))

    merged_count = 0
    reason = "Автообъединение частей одного альбома без пересечения номеров треков"
    for target_id, source_ids in candidate_groups:
        async with session_scope() as s:
            target = await s.get(Album, target_id)
            if target is None:
                continue
            sources = [
                src for sid in source_ids
                if (src := await s.get(Album, sid)) is not None and src.id != target.id
            ]
            if not sources:
                continue
            now = utcnow()
            with audit.as_actor("rule", label="Правило · Наведение порядка", reason=reason):
                for src in sources:
                    src_title, src_artist = src.title, src.album_artist
                    src_tracks = int(await s.scalar(select(func.count(Track.id)).where(Track.album_id == src.id)) or 0)
                    tgt_tracks = int(await s.scalar(select(func.count(Track.id)).where(Track.album_id == target.id)) or 0)
                    record = await editor.join_albums(s, src, target)
                    eds = record["editions"]
                    src_rel_id, tgt_rel_id = int(eds["source"]), int(eds["target"])
                    was_payload = {"split_album_id": record["album"]["id"], "into": tgt_rel_id}
                    to_payload = {"into": tgt_rel_id}
                    pkey = hashlib.sha1(
                        json.dumps(["album_edition", "release", src_rel_id, was_payload, to_payload],
                                   sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest()
                    show_payload = {
                        "source_edition": {"id": src_rel_id, "title": src_title, "artist": src_artist, "source": "nd", "tracks": src_tracks},
                        "target_edition": {"id": tgt_rel_id, "title": target.title, "artist": target.album_artist, "source": "nd", "tracks": tgt_tracks + src_tracks},
                        "attachment": False,
                    }
                    undo_payload = {"library": record, "album_id": target.id, "release_id": tgt_rel_id}
                    await s.execute(insert(TidyProposal).values(
                        key=pkey, kind="album_edition", section="albums", subject_type="release",
                        subject_id=src_rel_id, was_json=was_payload, to_json=to_payload, show_json=show_payload,
                        by="rule", sure=True, why=reason, state="accepted", auto=True, run_id=run_id,
                        undo_json=undo_payload, created_at=now, decided_at=now, decided_by=None,
                    ).on_conflict_do_nothing(index_elements=[TidyProposal.key]))
                    merged_count += 1
    return rekeyed, merged_count
