"""Per-user exclusions («Не учитывать во вкусе») for tracks and playlists."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import events
from app.models.enrichment import TasteExclusion
from app.models.library import Track, TrackCatalogRef, TrackFile, TrackLink
from app.models.playlists import Playlist, PlaylistItem, SavedPlaylist

TargetType = Literal["track", "playlist"]


class TasteExclusionError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ValidationError(TasteExclusionError):
    def __init__(self, detail: str) -> None:
        super().__init__(400, detail)


_change_listeners: list[Callable[[int], None]] = []


def on_change(callback: Callable[[int], None]) -> None:
    """Register a synchronous cache invalidator invoked after exclusions commit."""
    if callback not in _change_listeners:
        _change_listeners.append(callback)


def _notify_changed(user_id: int) -> None:
    for listener in _change_listeners:
        listener(user_id)
    events.bus.publish(user_id, "taste", {"exclusions_changed": True})


def _digest(
    track_ids: frozenset[int],
    refs: frozenset[str],
    nd_song_ids: frozenset[str],
    playlist_ids: frozenset[int],
) -> str:
    if not (track_ids or refs or nd_song_ids or playlist_ids):
        return "0"
    h = hashlib.sha1(usedforsecurity=False)
    h.update(",".join(str(x) for x in sorted(track_ids)).encode())
    h.update(b"|")
    h.update(",".join(sorted(refs)).encode())
    h.update(b"|")
    h.update(",".join(sorted(nd_song_ids)).encode())
    h.update(b"|")
    h.update(",".join(str(x) for x in sorted(playlist_ids)).encode())
    return h.hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class ExcludedTasteSet:
    track_ids: frozenset[int] = frozenset()
    refs: frozenset[str] = frozenset()
    nd_song_ids: frozenset[str] = frozenset()
    playlist_ids: frozenset[int] = frozenset()
    digest: str = "0"

    def __bool__(self) -> bool:
        return bool(self.track_ids or self.refs or self.nd_song_ids or self.playlist_ids)

    def matches(
        self,
        *,
        track_id: int | None = None,
        ref: str | None = None,
        nd_song_id: str | None = None,
    ) -> bool:
        if not (self.track_ids or self.refs or self.nd_song_ids):
            return False
        if track_id is not None and track_id in self.track_ids:
            return True
        if ref and ref in self.refs:
            return True
        if nd_song_id and nd_song_id in self.nd_song_ids:
            return True
        return False

    def matches_alias(self, alias: str) -> bool:
        if not (self.track_ids or self.refs or self.nd_song_ids):
            return False
        if alias.startswith("t:"):
            raw = alias[2:]
            return raw.isdigit() and int(raw) in self.track_ids
        if alias.startswith("ref:"):
            return alias[4:] in self.refs
        if alias.startswith("nd:"):
            return alias[3:] in self.nd_song_ids
        return False

    def matches_aliases(
        self,
        aliases: Iterable[str],
        *,
        ref: str | None = None,
        nd_song_id: str | None = None,
    ) -> bool:
        if self.matches(ref=ref, nd_song_id=nd_song_id):
            return True
        return any(self.matches_alias(a) for a in aliases)


EMPTY_EXCLUDED = ExcludedTasteSet()


@dataclass(frozen=True, slots=True)
class TasteExclusionItem:
    id: int
    target_type: TargetType
    target_key: str
    track_id: int | None
    playlist_id: int | None
    ref: str | None
    nd_song_id: str | None
    title: str | None
    artist: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TasteExclusionsSummary:
    playlist_ids: list[int]
    track_ids: list[int]
    refs: list[str]
    nd_song_ids: list[str]
    items: list[TasteExclusionItem]


def _clean(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped[:limit] if stripped else None


def _build_excluded_set(
    track_ids: set[int],
    refs: set[str],
    nd_song_ids: set[str],
    playlist_ids: set[int],
) -> ExcludedTasteSet:
    if not (track_ids or refs or nd_song_ids or playlist_ids):
        return EMPTY_EXCLUDED
    t_set = frozenset(track_ids)
    r_set = frozenset(refs)
    n_set = frozenset(nd_song_ids)
    p_set = frozenset(playlist_ids)
    return ExcludedTasteSet(
        track_ids=t_set,
        refs=r_set,
        nd_song_ids=n_set,
        playlist_ids=p_set,
        digest=_digest(t_set, r_set, n_set, p_set),
    )


async def _expand_tracks(
    s: AsyncSession,
    track_ids: set[int],
    refs: set[str],
    nd_song_ids: set[str],
    playlist_ids: set[int],
) -> ExcludedTasteSet:
    if playlist_ids:
        pl_tids = await s.scalars(
            select(PlaylistItem.track_id).where(PlaylistItem.playlist_id.in_(playlist_ids))
        )
        track_ids.update(pl_tids.all())
    if refs:
        by_ref = await s.scalars(select(Track.id).where(Track.ref.in_(refs)))
        track_ids.update(by_ref.all())
        by_cat = await s.scalars(select(TrackCatalogRef.track_id).where(TrackCatalogRef.ref.in_(refs)))
        track_ids.update(by_cat.all())
    if nd_song_ids:
        by_nd = await s.scalars(select(TrackFile.track_id).where(TrackFile.nd_song_id.in_(nd_song_ids)))
        track_ids.update(by_nd.all())
    if track_ids:
        tr_refs = await s.scalars(select(Track.ref).where(Track.id.in_(track_ids), Track.ref.is_not(None)))
        refs.update(r for r in tr_refs.all() if r)
        cat_refs = await s.scalars(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id.in_(track_ids)))
        refs.update(r for r in cat_refs.all() if r)
        file_nds = await s.scalars(
            select(TrackFile.nd_song_id).where(TrackFile.track_id.in_(track_ids), TrackFile.nd_song_id.is_not(None))
        )
        nd_song_ids.update(n for n in file_nds.all() if n)
    return _build_excluded_set(track_ids, refs, nd_song_ids, playlist_ids)


async def load_excluded_set(s: AsyncSession, user_id: int) -> ExcludedTasteSet:
    """Load one user's excluded tracks/aliases with a single fast query when none are set."""
    rows = (await s.execute(
        select(
            TasteExclusion.track_id,
            TasteExclusion.playlist_id,
            TasteExclusion.ref,
            TasteExclusion.nd_song_id,
        ).where(TasteExclusion.user_id == user_id)
    )).all()
    if not rows:
        return EMPTY_EXCLUDED
    track_ids: set[int] = set()
    playlist_ids: set[int] = set()
    refs: set[str] = set()
    nd_song_ids: set[str] = set()
    for tid, pid, ref, nd in rows:
        if tid is not None:
            track_ids.add(tid)
        if pid is not None:
            playlist_ids.add(pid)
        if ref:
            refs.add(ref)
        if nd:
            nd_song_ids.add(nd)
    return await _expand_tracks(s, track_ids, refs, nd_song_ids, playlist_ids)


async def load_all_excluded_sets(
    s: AsyncSession,
    *,
    user_ids: Iterable[int] | None = None,
) -> dict[int, ExcludedTasteSet]:
    """Batch-load excluded sets across all users (or a scoped subset) for community taste calculations."""
    q = select(
        TasteExclusion.user_id,
        TasteExclusion.track_id,
        TasteExclusion.playlist_id,
        TasteExclusion.ref,
        TasteExclusion.nd_song_id,
    )
    if user_ids is not None:
        scoped_ids = list(user_ids)
        if not scoped_ids:
            return {}
        q = q.where(TasteExclusion.user_id.in_(scoped_ids))
    rows = (await s.execute(q)).all()
    if not rows:
        return {}
    per_user_t: dict[int, set[int]] = defaultdict(set)
    per_user_p: dict[int, set[int]] = defaultdict(set)
    per_user_r: dict[int, set[str]] = defaultdict(set)
    per_user_n: dict[int, set[str]] = defaultdict(set)
    all_pids: set[int] = set()
    all_refs: set[str] = set()
    all_nds: set[str] = set()
    users: set[int] = set()
    for uid, tid, pid, ref, nd in rows:
        users.add(uid)
        if tid is not None:
            per_user_t[uid].add(tid)
        if pid is not None:
            per_user_p[uid].add(pid)
            all_pids.add(pid)
        if ref:
            per_user_r[uid].add(ref)
            all_refs.add(ref)
        if nd:
            per_user_n[uid].add(nd)
            all_nds.add(nd)

    pl_tracks: dict[int, set[int]] = defaultdict(set)
    if all_pids:
        for pid, tid in (await s.execute(
            select(PlaylistItem.playlist_id, PlaylistItem.track_id).where(PlaylistItem.playlist_id.in_(all_pids))
        )).all():
            pl_tracks[pid].add(tid)

    ref_to_tids: dict[str, set[int]] = defaultdict(set)
    if all_refs:
        for ref, tid in (await s.execute(select(Track.ref, Track.id).where(Track.ref.in_(all_refs)))).all():
            if ref:
                ref_to_tids[ref].add(tid)
        for ref, tid in (await s.execute(
            select(TrackCatalogRef.ref, TrackCatalogRef.track_id).where(TrackCatalogRef.ref.in_(all_refs))
        )).all():
            ref_to_tids[ref].add(tid)

    nd_to_tids: dict[str, set[int]] = defaultdict(set)
    if all_nds:
        for nd, tid in (await s.execute(
            select(TrackFile.nd_song_id, TrackFile.track_id).where(TrackFile.nd_song_id.in_(all_nds))
        )).all():
            if nd:
                nd_to_tids[nd].add(tid)

    all_tids: set[int] = set()
    for uid in users:
        tids = per_user_t[uid]
        for pid in per_user_p[uid]:
            tids.update(pl_tracks.get(pid, ()))
        for ref in per_user_r[uid]:
            tids.update(ref_to_tids.get(ref, ()))
        for nd in per_user_n[uid]:
            tids.update(nd_to_tids.get(nd, ()))
        all_tids.update(tids)

    tid_refs: dict[int, set[str]] = defaultdict(set)
    tid_nds: dict[int, set[str]] = defaultdict(set)
    if all_tids:
        for tid, ref in (await s.execute(
            select(Track.id, Track.ref).where(Track.id.in_(all_tids), Track.ref.is_not(None))
        )).all():
            if ref:
                tid_refs[tid].add(ref)
        for tid, ref in (await s.execute(
            select(TrackCatalogRef.track_id, TrackCatalogRef.ref).where(TrackCatalogRef.track_id.in_(all_tids))
        )).all():
            tid_refs[tid].add(ref)
        for tid, nd in (await s.execute(
            select(TrackFile.track_id, TrackFile.nd_song_id).where(
                TrackFile.track_id.in_(all_tids), TrackFile.nd_song_id.is_not(None)
            )
        )).all():
            if nd:
                tid_nds[tid].add(nd)

    out: dict[int, ExcludedTasteSet] = {}
    for uid in users:
        tids = per_user_t[uid]
        refs = set(per_user_r[uid])
        nds = set(per_user_n[uid])
        for tid in tids:
            refs.update(tid_refs.get(tid, ()))
            nds.update(tid_nds.get(tid, ()))
        out[uid] = _build_excluded_set(tids, refs, nds, per_user_p[uid])
    return out


async def resolve_excluded_history_keys(
    s: AsyncSession,
    excl: ExcludedTasteSet,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(spotify_ids, listen_history_keys)` corresponding to `excl` for SQL filtering."""
    if not excl:
        return frozenset(), frozenset()
    spotify_ids: set[str] = {r[3:] for r in excl.refs if r.startswith("sp:") and len(r) > 3}
    keys: set[str] = {f"sp:{sp}" for sp in spotify_ids}
    if excl.track_ids:
        fps = await s.scalars(select(Track.fingerprint).where(Track.id.in_(excl.track_ids)))
        for fp in fps.all():
            if fp:
                keys.add(f"t:{fp}")
        sp_links = await s.scalars(
            select(TrackLink.external_id).where(
                TrackLink.service == "spotify",
                TrackLink.track_id.in_(excl.track_ids),
            )
        )
        for sp_id in sp_links.all():
            if sp_id:
                spotify_ids.add(sp_id)
                keys.add(f"sp:{sp_id}")
    return frozenset(spotify_ids), frozenset(keys)


async def list_exclusions(s: AsyncSession, user_id: int) -> TasteExclusionsSummary:
    """Return both effective excluded identifier sets and direct exclusion rows for UI rendering."""
    rows = list((await s.scalars(
        select(TasteExclusion)
        .where(TasteExclusion.user_id == user_id)
        .order_by(TasteExclusion.created_at.desc(), TasteExclusion.id.desc())
    )).all())
    if not rows:
        return TasteExclusionsSummary(playlist_ids=[], track_ids=[], refs=[], nd_song_ids=[], items=[])

    pl_ids = {r.playlist_id for r in rows if r.playlist_id is not None}
    tr_ids = {r.track_id for r in rows if r.track_id is not None}
    pl_names: dict[int, str] = {}
    if pl_ids:
        pl_names = dict((await s.execute(select(Playlist.id, Playlist.name).where(Playlist.id.in_(pl_ids)))).all())
    tr_meta: dict[int, tuple[str, str]] = {}
    if tr_ids:
        tr_meta = {
            tid: (title, artist)
            for tid, title, artist in (await s.execute(
                select(Track.id, Track.title, Track.artist).where(Track.id.in_(tr_ids))
            )).all()
        }

    direct_t: set[int] = set(tr_ids)
    direct_p: set[int] = set(pl_ids)
    direct_r: set[str] = {r.ref for r in rows if r.ref}
    direct_n: set[str] = {r.nd_song_id for r in rows if r.nd_song_id}
    eff = await _expand_tracks(s, direct_t, direct_r, direct_n, direct_p)

    items: list[TasteExclusionItem] = []
    for r in rows:
        target_type: TargetType = "playlist" if r.target_type == "playlist" else "track"
        title = r.title
        artist = r.artist
        if target_type == "playlist" and r.playlist_id is not None:
            title = pl_names.get(r.playlist_id, title)
            artist = None
        elif r.track_id is not None and (meta := tr_meta.get(r.track_id)) is not None:
            title = title or meta[0]
            artist = artist or meta[1]
        items.append(TasteExclusionItem(
            id=r.id,
            target_type=target_type,
            target_key=r.target_key,
            track_id=r.track_id,
            playlist_id=r.playlist_id,
            ref=r.ref,
            nd_song_id=r.nd_song_id,
            title=title,
            artist=artist,
            created_at=r.created_at,
        ))
    return TasteExclusionsSummary(
        playlist_ids=sorted(eff.playlist_ids),
        track_ids=sorted(eff.track_ids),
        refs=sorted(eff.refs),
        nd_song_ids=sorted(eff.nd_song_ids),
        items=items,
    )


async def _resolve_track(
    s: AsyncSession,
    *,
    track_id: int | None,
    ref: str | None,
    nd_song_id: str | None,
) -> Track | None:
    if track_id is not None:
        tr = await s.get(Track, track_id)
        if tr is not None:
            return tr
    if nd_song_id:
        tid = await s.scalar(
            select(TrackFile.track_id)
            .where(TrackFile.nd_song_id == nd_song_id)
            .order_by(TrackFile.main.desc(), TrackFile.id.desc())
            .limit(1)
        )
        if tid is not None:
            return await s.get(Track, tid)
    if ref:
        tid = await s.scalar(select(Track.id).where(Track.ref == ref).limit(1))
        if tid is None:
            tid = await s.scalar(select(TrackCatalogRef.track_id).where(TrackCatalogRef.ref == ref).limit(1))
        if tid is not None:
            return await s.get(Track, tid)
    return None


async def set_track_excluded(
    s: AsyncSession,
    user_id: int,
    *,
    excluded: bool,
    track_id: int | None = None,
    ref: str | None = None,
    nd_song_id: str | None = None,
    title: str | None = None,
    artist: str | None = None,
) -> TasteExclusionsSummary:
    """Exclude or restore a single track for `user_id`, normalizing alias keys via `Track` when present."""
    clean_ref = _clean(ref, 128)
    clean_nd = _clean(nd_song_id, 64)
    clean_title = _clean(title, 512)
    clean_artist = _clean(artist, 512)
    if track_id is None and clean_ref is None and clean_nd is None:
        raise ValidationError("Не указан трек для исключения из вкуса")

    track = await _resolve_track(s, track_id=track_id, ref=clean_ref, nd_song_id=clean_nd)
    if track is not None and track.personal_only and track.created_by != user_id:
        raise TasteExclusionError(404, "Трек не найден")
    if excluded:
        if track is None and track_id is not None and clean_ref is None and clean_nd is None:
            raise TasteExclusionError(404, "Трек не найден")
        if track is not None:
            target_key = f"track:{track.id}"
            resolved_tid: int | None = track.id
            stored_ref = clean_ref or track.ref
            main_nd = await s.scalar(
                select(TrackFile.nd_song_id)
                .where(TrackFile.track_id == track.id, TrackFile.main.is_(True))
                .limit(1)
            )
            stored_nd = clean_nd or main_nd
            stored_title = clean_title or track.title
            stored_artist = clean_artist or track.artist
        elif clean_nd is not None:
            target_key = f"nd:{clean_nd}"
            resolved_tid, stored_ref, stored_nd = None, clean_ref, clean_nd
            stored_title, stored_artist = clean_title, clean_artist
        else:
            target_key = f"ref:{clean_ref}"
            resolved_tid, stored_ref, stored_nd = None, clean_ref, None
            stored_title, stored_artist = clean_title, clean_artist

        await s.execute(
            pg_insert(TasteExclusion)
            .values(
                user_id=user_id,
                target_type="track",
                target_key=target_key[:160],
                track_id=resolved_tid,
                playlist_id=None,
                ref=stored_ref,
                nd_song_id=stored_nd,
                title=stored_title,
                artist=stored_artist,
            )
            .on_conflict_do_nothing(constraint="uq_taste_exclusions_user_target")
        )
    else:
        match_tids: set[int] = set()
        match_refs: set[str] = set()
        match_nds: set[str] = set()
        if track_id is not None:
            match_tids.add(track_id)
        if clean_ref:
            match_refs.add(clean_ref)
        if clean_nd:
            match_nds.add(clean_nd)
        if track is not None:
            match_tids.add(track.id)
            if track.ref:
                match_refs.add(track.ref)
            cat_refs = await s.scalars(select(TrackCatalogRef.ref).where(TrackCatalogRef.track_id == track.id))
            match_refs.update(r for r in cat_refs.all() if r)
            file_nds = await s.scalars(
                select(TrackFile.nd_song_id).where(TrackFile.track_id == track.id, TrackFile.nd_song_id.is_not(None))
            )
            match_nds.update(n for n in file_nds.all() if n)
        match_keys: set[str] = {
            *(f"track:{tid}" for tid in match_tids),
            *(f"ref:{r}" for r in match_refs),
            *(f"nd:{n}" for n in match_nds),
        }
        conds = []
        if match_tids:
            conds.append(TasteExclusion.track_id.in_(match_tids))
        if match_refs:
            conds.append(TasteExclusion.ref.in_(match_refs))
        if match_nds:
            conds.append(TasteExclusion.nd_song_id.in_(match_nds))
        if match_keys:
            conds.append(TasteExclusion.target_key.in_(match_keys))
        res = await s.execute(
            delete(TasteExclusion).where(
                TasteExclusion.user_id == user_id,
                TasteExclusion.target_type == "track",
                or_(*conds),
            )
        )
        if match_tids:
            pl_name = await s.scalar(
                select(Playlist.name)
                .join(TasteExclusion, TasteExclusion.playlist_id == Playlist.id)
                .join(PlaylistItem, PlaylistItem.playlist_id == Playlist.id)
                .where(
                    TasteExclusion.user_id == user_id,
                    TasteExclusion.target_type == "playlist",
                    PlaylistItem.track_id.in_(match_tids),
                )
                .limit(1)
            )
            if pl_name is not None:
                await s.commit()
                if getattr(res, "rowcount", 0):
                    _notify_changed(user_id)
                raise ValidationError(
                    f"Трек исключён вместе с плейлистом «{pl_name}» — включите учёт во вкусе в меню этого плейлиста"
                )

    await s.commit()
    _notify_changed(user_id)
    return await list_exclusions(s, user_id)


async def set_playlist_excluded(
    s: AsyncSession,
    user_id: int,
    *,
    playlist_id: int,
    excluded: bool,
) -> TasteExclusionsSummary:
    """Exclude or restore an entire playlist (and all its member tracks) for `user_id`."""
    target_key = f"playlist:{playlist_id}"
    if not excluded:
        await s.execute(
            delete(TasteExclusion).where(
                TasteExclusion.user_id == user_id,
                TasteExclusion.target_type == "playlist",
                or_(TasteExclusion.playlist_id == playlist_id, TasteExclusion.target_key == target_key),
            )
        )
        await s.commit()
        _notify_changed(user_id)
        return await list_exclusions(s, user_id)

    playlist = await s.get(Playlist, playlist_id)
    if playlist is None:
        raise TasteExclusionError(404, "Плейлист не найден")
    if playlist.user_id != user_id and not playlist.is_public:
        saved = await s.scalar(
            select(SavedPlaylist.playlist_id).where(
                SavedPlaylist.user_id == user_id, SavedPlaylist.playlist_id == playlist_id
            )
        )
        if saved is None:
            raise TasteExclusionError(404, "Плейлист не найден")
    if playlist.kind == "liked":
        raise ValidationError("Нельзя исключить весь список «Любимое» — отключите отдельные треки или плейлист")
    if playlist.kind == "mix":
        raise ValidationError("Нельзя исключить «Микс дня» целиком — отключите отдельные треки")

    await s.execute(
        pg_insert(TasteExclusion)
        .values(
            user_id=user_id,
            target_type="playlist",
            target_key=target_key,
            track_id=None,
            playlist_id=playlist.id,
            ref=None,
            nd_song_id=None,
            title=playlist.name[:512] if playlist.name else None,
            artist=None,
        )
        .on_conflict_do_nothing(constraint="uq_taste_exclusions_user_target")
    )
    await s.commit()
    _notify_changed(user_id)
    return await list_exclusions(s, user_id)
