"""SQL aggregation queries for `app.stats` (`auto`, `track`, `overview`).

Moves the 330k+ `listen_history` rows and `play_events` playback grouping into PostgreSQL `GROUP BY`
so worker loops (`for_you`, `listenbrainz`) and API requests never load the full raw listening log into RAM.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import ColumnElement, any_, case, extract, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.listening_summary import listened_threshold_ms
from app.models.library import Track, TrackFile, TrackLink
from app.models.plays import ListenHistory, PlayEvent
from app.taste_exclusions import ExcludedTasteSet, resolve_excluded_history_keys

LISTEN_KINDS = ("start", "progress", "interrupted", "error", "skip", "finish")
COUNTED_MS = 30_000
TOUCHED_MS = 2_000


@dataclass(slots=True)
class EventListen:
    ts: datetime
    ms: int
    counted: bool
    track_id: int | None
    nd_song_id: str | None
    ref: str | None
    title: str
    artist: str
    album: str | None


def meta_duration_expr():
    meta_dur_text = PlayEvent.track_metadata["duration_s"].as_string()
    return case(
        (meta_dur_text.op("~")(r"^[0-9]+(\.[0-9]+)?$"), PlayEvent.track_metadata["duration_s"].as_float()),
        else_=None,
    )


def first_non_null(col):
    return func.array_agg(
        aggregate_order_by(col, PlayEvent.ts, PlayEvent.id),
        type_=ARRAY(col.type),
    ).filter(col.is_not(None))[1]


async def _history_exclude_conds(s: AsyncSession, excluded: ExcludedTasteSet | None) -> list[ColumnElement[bool]]:
    if not excluded:
        return []
    excl_sp, excl_keys = await resolve_excluded_history_keys(s, excluded)
    conds: list[ColumnElement[bool]] = []
    if excl_sp:
        conds.append(or_(ListenHistory.spotify_id.is_(None), ListenHistory.spotify_id.not_in(excl_sp)))
    if excl_keys:
        conds.append(ListenHistory.key.not_in(excl_keys))
    return conds


def _is_excluded_event(
    excluded: ExcludedTasteSet | None,
    *,
    raw_tid: int | None,
    resolved_tid: int | None,
    ref: str | None,
    nd_song_id: str | None,
) -> bool:
    if not excluded:
        return False
    return excluded.matches(track_id=raw_tid, ref=ref, nd_song_id=nd_song_id) or (
        resolved_tid is not None and excluded.matches(track_id=resolved_tid)
    )


async def play_event_listens(
    s: AsyncSession,
    user_id: int,
    now: datetime,
    *,
    since: datetime | None = None,
    track_durations: dict[int, int | None] | None = None,
    by_song: dict[str, int] | None = None,
    by_ref: dict[str, int] | None = None,
    excluded: ExcludedTasteSet | None = None,
) -> list[EventListen]:
    """Grouped Hub playbacks and Navidrome scrobbles as compact `EventListen` rows."""
    meta_dur = meta_duration_expr()
    title_col = PlayEvent.track_metadata["title"].as_string()
    artist_col = PlayEvent.track_metadata["artist_credit"].as_string()
    album_col = PlayEvent.track_metadata["album"].as_string()

    pb_q = (
        select(
            func.min(PlayEvent.ts),
            func.max(PlayEvent.listened_ms),
            func.coalesce(func.max(PlayEvent.duration_s).filter(PlayEvent.duration_s > 0), func.max(meta_dur)),
            first_non_null(PlayEvent.track_id),
            first_non_null(PlayEvent.nd_song_id),
            first_non_null(PlayEvent.ref),
            first_non_null(title_col),
            first_non_null(artist_col),
            first_non_null(album_col),
        )
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind.in_(LISTEN_KINDS),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.playback_id.is_not(None),
            PlayEvent.device_id.is_not(None),
        )
        .group_by(PlayEvent.device_id, PlayEvent.playback_id)
        .having(func.max(PlayEvent.listened_ms) >= TOUCHED_MS)
    )
    if since is not None:
        pb_q = pb_q.having(func.min(PlayEvent.ts) >= since)

    durations = track_durations or {}
    songs = by_song or {}
    refs = by_ref or {}
    out: list[EventListen] = []
    for ts, max_ms, dur, tid, nd, ref, title, artist, album in (await s.execute(pb_q)).all():
        if max_ms is None:
            continue
        resolved_tid = tid if tid in durations else (songs.get(nd) if nd else None)
        if resolved_tid is None and ref:
            resolved_tid = refs.get(ref)
        if _is_excluded_event(excluded, raw_tid=tid, resolved_tid=resolved_tid, ref=ref, nd_song_id=nd):
            continue
        ms_i = int(max_ms)
        out.append(EventListen(
            ts=ts,
            ms=ms_i,
            counted=ms_i >= listened_threshold_ms(dur),
            track_id=tid,
            nd_song_id=nd,
            ref=ref,
            title=str(title or ""),
            artist=str(artist or ""),
            album=str(album) if album else None,
        ))

    sc_q = (
        select(
            PlayEvent.ts,
            PlayEvent.track_id,
            PlayEvent.nd_song_id,
            PlayEvent.ref,
            PlayEvent.duration_s,
            title_col,
            artist_col,
            album_col,
        )
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind == "finish",
            PlayEvent.client == "navidrome",
            PlayEvent.superseded_scrobble.is_(False),
            or_(PlayEvent.playback_id.is_(None), PlayEvent.device_id.is_(None)),
        )
    )
    if since is not None:
        sc_q = sc_q.where(PlayEvent.ts >= since)

    for ts, tid, nd, ref, dur_s, title, artist, album in (await s.execute(sc_q)).all():
        resolved_tid = tid if tid in durations else (songs.get(nd) if nd else None)
        if resolved_tid is None and ref:
            resolved_tid = refs.get(ref)
        if _is_excluded_event(excluded, raw_tid=tid, resolved_tid=resolved_tid, ref=ref, nd_song_id=nd):
            continue
        seconds = dur_s or (durations.get(resolved_tid) if resolved_tid is not None else None) or 0
        out.append(EventListen(
            ts=ts,
            ms=int(seconds * 1000),
            counted=True,
            track_id=tid,
            nd_song_id=nd,
            ref=ref,
            title=str(title or ""),
            artist=str(artist or ""),
            album=str(album) if album else None,
        ))
    out.sort(key=lambda e: e.ts)
    return out


async def auto_song_counts(
    s: AsyncSession,
    user_id: int,
    now: datetime,
    *,
    since: datetime | None,
    excluded: ExcludedTasteSet | None = None,
    history_counts: Sequence[tuple[str | None, str, int]] | None = None,
) -> tuple[dict[str, int], dict[str, datetime]]:
    """SQL-aggregated counted plays and latest timestamp per `nd_song_id` for `stats.auto()` and `stats.counts()`."""
    track_nd: dict[int, str | None] = {}
    by_song: dict[str, int] = {}
    by_ref: dict[str, int] = {}
    by_fp: dict[str, int] = {}
    for tid, nd, ref, fp in (await s.execute(
        select(Track.id, TrackFile.nd_song_id, Track.ref, Track.fingerprint)
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
        .order_by(Track.id)
    )).all():
        track_nd[tid] = nd
        if nd:
            by_song[nd] = tid
        if ref:
            by_ref[ref] = tid
        if fp and nd:
            by_fp.setdefault(fp, tid)
    by_spotify: dict[str, int] = dict((await s.execute(
        select(TrackLink.external_id, TrackLink.track_id).where(TrackLink.service == "spotify")
    )).all())

    def resolve_nd(track_id: int | None, nd: str | None, ref: str | None) -> str | None:
        tid = track_id if track_id in track_nd else None
        if tid is None and nd:
            tid = by_song.get(nd)
        if tid is None and ref:
            tid = by_ref.get(ref)
        return track_nd.get(tid) if tid is not None else None

    counts: dict[str, int] = {}
    last: dict[str, datetime] = {}

    def bump(nd: str | None, n: int, ts: datetime) -> None:
        if not nd or n <= 0:
            return
        counts[nd] = counts.get(nd, 0) + n
        prev = last.get(nd)
        if prev is None or ts > prev:
            last[nd] = ts

    def bump_spotify(
        spotify_id: str | None,
        key: str,
        n: int,
        ts: datetime,
    ) -> None:
        tid: int | None = None
        if spotify_id:
            tid = by_spotify.get(spotify_id)
            if tid is None:
                tid = by_ref.get(f"sp:{spotify_id}")
        if tid is None and key.startswith("sp:"):
            tid = by_ref.get(key)
        if tid is None and key.startswith("t:"):
            tid = by_fp.get(key[2:])
        resolved = track_nd.get(tid) if tid is not None else None
        sp_ref = f"sp:{spotify_id}" if spotify_id else (key if key.startswith("sp:") else None)
        if excluded and excluded.matches(track_id=tid, ref=sp_ref, nd_song_id=resolved):
            return
        bump(resolved, n, ts)

    meta_dur = meta_duration_expr()
    pb_q = (
        select(
            func.min(PlayEvent.ts),
            first_non_null(PlayEvent.track_id),
            first_non_null(PlayEvent.nd_song_id),
            first_non_null(PlayEvent.ref),
            func.max(PlayEvent.listened_ms),
            func.coalesce(func.max(PlayEvent.duration_s).filter(PlayEvent.duration_s > 0), func.max(meta_dur)),
        )
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind.in_(LISTEN_KINDS),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.playback_id.is_not(None),
            PlayEvent.device_id.is_not(None),
        )
        .group_by(PlayEvent.device_id, PlayEvent.playback_id)
        .having(func.max(PlayEvent.listened_ms) >= TOUCHED_MS)
    )
    if since is not None:
        pb_q = pb_q.having(func.min(PlayEvent.ts) >= since)
    for ts, track_id, nd, ref, max_ms, duration in (await s.execute(pb_q)).all():
        if max_ms is not None and max_ms >= listened_threshold_ms(duration):
            resolved_nd = resolve_nd(track_id, nd, ref)
            if _is_excluded_event(excluded, raw_tid=track_id, resolved_tid=None, ref=ref, nd_song_id=resolved_nd or nd):
                continue
            bump(resolved_nd, 1, ts)

    sc_q = (
        select(
            PlayEvent.track_id,
            PlayEvent.nd_song_id,
            PlayEvent.ref,
            func.count(PlayEvent.id),
            func.max(PlayEvent.ts),
        )
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind == "finish",
            PlayEvent.client == "navidrome",
            PlayEvent.superseded_scrobble.is_(False),
            or_(PlayEvent.playback_id.is_(None), PlayEvent.device_id.is_(None)),
        )
        .group_by(PlayEvent.track_id, PlayEvent.nd_song_id, PlayEvent.ref)
    )
    if since is not None:
        sc_q = sc_q.where(PlayEvent.ts >= since)
    for track_id, nd, ref, n, max_ts in (await s.execute(sc_q)).all():
        resolved_nd = resolve_nd(track_id, nd, ref)
        if _is_excluded_event(excluded, raw_tid=track_id, resolved_tid=None, ref=ref, nd_song_id=resolved_nd or nd):
            continue
        bump(resolved_nd, int(n), max_ts)

    if history_counts is not None:
        for spotify_id, key, n in history_counts:
            bump_spotify(spotify_id, key, n, now)
    else:
        lh_q = (
            select(
                ListenHistory.spotify_id,
                ListenHistory.key,
                func.count(ListenHistory.id),
                func.max(ListenHistory.ts),
            )
            .where(
                ListenHistory.user_id == user_id,
                ListenHistory.ts <= now,
                ListenHistory.ms >= COUNTED_MS,
            )
            .group_by(ListenHistory.spotify_id, ListenHistory.key)
        )
        if since is not None:
            lh_q = lh_q.where(ListenHistory.ts >= since)
        for spotify_id, key, n, max_ts in (await s.execute(lh_q)).all():
            bump_spotify(spotify_id, key, int(n), max_ts)

    return counts, last


async def track_listens(
    s: AsyncSession,
    user_id: int,
    nd_song_id: str,
    now: datetime,
    *,
    excluded: ExcludedTasteSet | None = None,
) -> list[tuple[datetime, int, bool]]:
    """All `(ts, ms, counted)` listens for one library song (`nd_song_id`), queried directly in SQL."""
    row = (await s.execute(
        select(Track.id, Track.ref, Track.fingerprint, Track.duration_s)
        .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
        .where(TrackFile.nd_song_id == nd_song_id)
        .order_by(Track.id.desc())
        .limit(1)
    )).one_or_none()
    if row is None:
        return []
    tid, track_ref, track_fp, track_dur = int(row[0]), row[1], row[2], row[3]
    if excluded and excluded.matches(track_id=tid, ref=track_ref, nd_song_id=nd_song_id):
        return []

    # Match `library()` resolution precedence: `by_ref[ref]` keeps the max `Track.id`,
    # `by_fingerprint` keeps the min `Track.id` that has a main `nd_song_id`.
    ref_matches = False
    if track_ref:
        owner = await s.scalar(select(Track.id).where(Track.ref == track_ref).order_by(Track.id.desc()).limit(1))
        ref_matches = owner == tid
    fp_matches = False
    if track_fp:
        fp_owner = await s.scalar(
            select(Track.id)
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
            .where(Track.fingerprint == track_fp, TrackFile.nd_song_id.is_not(None))
            .order_by(Track.id)
            .limit(1)
        )
        fp_matches = fp_owner == tid

    sp_ids = list(await s.scalars(
        select(TrackLink.external_id).where(TrackLink.service == "spotify", TrackLink.track_id == tid)
    ))
    valid_sp: list[str] = []
    if sp_ids:
        # Check whether another TrackLink overwrote any of these spotify external_ids.
        owners = dict((await s.execute(
            select(TrackLink.external_id, TrackLink.track_id)
            .where(TrackLink.service == "spotify", TrackLink.external_id == any_(literal(sp_ids)))
        )).all())
        valid_sp = [sp for sp in sp_ids if owners.get(sp) == tid]

    pe_match = [PlayEvent.track_id == tid, PlayEvent.nd_song_id == nd_song_id]
    if ref_matches and track_ref:
        pe_match.append(PlayEvent.ref == track_ref)
    pe_filter = or_(*pe_match)

    # First find matching (device_id, playback_id) keys so multi-event playbacks aggregate cleanly.
    meta_dur = meta_duration_expr()
    pb_keys = (await s.execute(
        select(PlayEvent.device_id, PlayEvent.playback_id)
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind.in_(LISTEN_KINDS),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.playback_id.is_not(None),
            PlayEvent.device_id.is_not(None),
            pe_filter,
        )
        .distinct()
    )).all()

    out: list[tuple[datetime, int, bool]] = []
    if pb_keys:
        pb_ids = list({pb for _, pb in pb_keys})
        dev_ids = list({dev for dev, _ in pb_keys})
        key_set = set(pb_keys)
        pb_rows = (await s.execute(
            select(
                PlayEvent.device_id,
                PlayEvent.playback_id,
                func.min(PlayEvent.ts),
                func.max(PlayEvent.listened_ms),
                func.coalesce(func.max(PlayEvent.duration_s).filter(PlayEvent.duration_s > 0), func.max(meta_dur)),
                first_non_null(PlayEvent.track_id),
                first_non_null(PlayEvent.nd_song_id),
                first_non_null(PlayEvent.ref),
            )
            .where(
                PlayEvent.user_id == user_id,
                PlayEvent.ts <= now,
                PlayEvent.kind.in_(LISTEN_KINDS),
                PlayEvent.superseded_scrobble.is_(False),
                PlayEvent.device_id == any_(literal(dev_ids)),
                PlayEvent.playback_id == any_(literal(pb_ids)),
            )
            .group_by(PlayEvent.device_id, PlayEvent.playback_id)
            .having(func.max(PlayEvent.listened_ms) >= TOUCHED_MS)
        )).all()
        other_tids = {r[5] for r in pb_rows if r[5] is not None and r[5] != tid}
        existing_others = set(await s.scalars(select(Track.id).where(Track.id == any_(literal(list(other_tids)))))) if other_tids else set()
        other_nds = {r[6] for r in pb_rows if r[6] is not None and r[6] != nd_song_id}
        existing_other_nds = set(await s.scalars(
            select(TrackFile.nd_song_id).where(TrackFile.main.is_(True), TrackFile.nd_song_id == any_(literal(list(other_nds))))
        )) if other_nds else set()
        for dev, pb, ts, max_ms, dur, ptid, pnd, pref in pb_rows:
            if (dev, pb) not in key_set or max_ms is None:
                continue
            if ptid is not None and ptid in existing_others:
                continue
            if ptid != tid and pnd is not None and pnd in existing_other_nds:
                continue
            matches_tid = ptid == tid or pnd == nd_song_id or (ref_matches and pref == track_ref)
            if matches_tid:
                ms_i = int(max_ms)
                out.append((ts, ms_i, ms_i >= listened_threshold_ms(dur)))

    sc_rows = (await s.execute(
        select(PlayEvent.ts, PlayEvent.track_id, PlayEvent.nd_song_id, PlayEvent.ref, PlayEvent.duration_s)
        .where(
            PlayEvent.user_id == user_id,
            PlayEvent.ts <= now,
            PlayEvent.kind == "finish",
            PlayEvent.client == "navidrome",
            PlayEvent.superseded_scrobble.is_(False),
            or_(PlayEvent.playback_id.is_(None), PlayEvent.device_id.is_(None)),
            pe_filter,
        )
    )).all()
    other_sc_tids = {r[1] for r in sc_rows if r[1] is not None and r[1] != tid}
    existing_sc_others = set(await s.scalars(select(Track.id).where(Track.id == any_(literal(list(other_sc_tids)))))) if other_sc_tids else set()
    other_sc_nds = {r[2] for r in sc_rows if r[2] is not None and r[2] != nd_song_id}
    existing_sc_other_nds = set(await s.scalars(
        select(TrackFile.nd_song_id).where(TrackFile.main.is_(True), TrackFile.nd_song_id == any_(literal(list(other_sc_nds))))
    )) if other_sc_nds else set()
    for ts, stid, snd, sref, dur_s in sc_rows:
        if stid is not None and stid in existing_sc_others:
            continue
        if stid != tid and snd is not None and snd in existing_sc_other_nds:
            continue
        if stid == tid or snd == nd_song_id or (ref_matches and sref == track_ref):
            seconds = dur_s or (track_dur if (stid == tid or snd == nd_song_id) else None) or 0
            out.append((ts, int(seconds * 1000), True))

    lh_conds = []
    if valid_sp:
        lh_conds.append(ListenHistory.spotify_id == any_(literal(valid_sp)))
    if fp_matches and track_fp:
        lh_conds.append(ListenHistory.key == f"t:{track_fp}")
    if lh_conds:
        lh_rows = (await s.execute(
            select(ListenHistory.ts, ListenHistory.ms, ListenHistory.spotify_id, ListenHistory.key)
            .where(
                ListenHistory.user_id == user_id,
                ListenHistory.ts <= now,
                ListenHistory.ms >= TOUCHED_MS,
                or_(*lh_conds),
            )
        )).all()
        valid_sp_set = set(valid_sp)
        foreign_sps = {sp for _, _, sp, _ in lh_rows if sp and sp not in valid_sp_set}
        claimed_by_other = set(await s.scalars(
            select(TrackLink.external_id)
            .where(TrackLink.service == "spotify", TrackLink.external_id == any_(literal(list(foreign_sps))))
        )) if foreign_sps else set()
        for ts, ms, sp, key in lh_rows:
            if sp and sp in valid_sp_set:
                out.append((ts, int(ms), int(ms) >= COUNTED_MS))
            elif sp and sp in claimed_by_other:
                continue
            elif fp_matches and track_fp and key == f"t:{track_fp}":
                out.append((ts, int(ms), int(ms) >= COUNTED_MS))

    out.sort(key=lambda item: item[0])
    return out


async def history_overview_aggregates(
    s: AsyncSession,
    user_id: int,
    now: datetime,
    *,
    since: datetime | None,
    prev_since: datetime | None,
    heat_from: date,
    zone_name: str,
    trend_weeks: int,
    excluded: ExcludedTasteSet | None = None,
) -> tuple[
    datetime | None,
    int,
    set[date],
    list[tuple[date, int, int]],
    list[tuple[int, int, int, int]],
    list[tuple[str | None, str, int, int]],
    list[tuple[str | None, str, str, str, str | None, datetime, int, int, int]],
    list[tuple[str | None, str, int, int]],
]:
    """Run all `ListenHistory` aggregations for `stats.overview()` directly in PostgreSQL."""
    hist_excl = await _history_exclude_conds(s, excluded)
    first_ts, imported = (await s.execute(
        select(
            func.min(ListenHistory.ts).filter(ListenHistory.ts <= now, ListenHistory.ms >= TOUCHED_MS),
            func.count(ListenHistory.id),
        ).where(ListenHistory.user_id == user_id, *hist_excl)
    )).one()
    imported_n = int(imported or 0)
    if imported_n == 0:
        return None, 0, set(), [], [], [], [], []

    local_ts = func.timezone(zone_name, func.timezone("UTC", ListenHistory.ts))
    local_day = func.date(local_ts)
    counted_case = case((ListenHistory.ms >= COUNTED_MS, 1), else_=0)

    streak_days = set(await s.scalars(
        select(local_day)
        .where(ListenHistory.user_id == user_id, ListenHistory.ts <= now, ListenHistory.ms >= COUNTED_MS, *hist_excl)
        .distinct()
    ))

    heat_utc_since = datetime(heat_from.year, heat_from.month, heat_from.day) - timedelta(hours=15)
    heat_rows = [
        (d, int(ms_sum or 0), int(cnt_sum or 0))
        for d, ms_sum, cnt_sum in (await s.execute(
            select(local_day, func.sum(ListenHistory.ms), func.sum(counted_case))
            .where(
                ListenHistory.user_id == user_id,
                ListenHistory.ts <= now,
                ListenHistory.ts >= heat_utc_since,
                ListenHistory.ms >= TOUCHED_MS,
                *hist_excl,
            )
            .group_by(local_day)
            .having(local_day >= heat_from)
        )).all()
    ]

    hr_expr = extract("hour", local_ts)
    wd_expr = extract("isodow", local_ts) - 1
    hw_q = (
        select(
            hr_expr,
            wd_expr,
            func.sum(ListenHistory.ms),
            func.sum(counted_case),
        )
        .where(ListenHistory.user_id == user_id, ListenHistory.ts <= now, ListenHistory.ms >= TOUCHED_MS, *hist_excl)
        .group_by(hr_expr, wd_expr)
    )
    if since is not None:
        hw_q = hw_q.where(ListenHistory.ts >= since)
    hw_rows = [(int(hr), int(wd), int(ms_sum or 0), int(cnt_sum or 0)) for hr, wd, ms_sum, cnt_sum in (await s.execute(hw_q)).all()]

    week_since = now - timedelta(days=trend_weeks * 7)
    age_week = func.floor(extract("epoch", now - ListenHistory.ts) / 604800.0)
    week_idx = (trend_weeks - 1) - age_week
    week_rows = [
        (sp, key, int(w), int(cnt))
        for sp, key, w, cnt in (await s.execute(
            select(ListenHistory.spotify_id, ListenHistory.key, week_idx, func.count(ListenHistory.id))
            .where(
                ListenHistory.user_id == user_id,
                ListenHistory.ts <= now,
                ListenHistory.ts > week_since,
                ListenHistory.ms >= COUNTED_MS,
                *hist_excl,
            )
            .group_by(ListenHistory.spotify_id, ListenHistory.key, week_idx)
        )).all()
        if 0 <= int(w) < trend_weeks
    ]

    top_q = (
        select(
            ListenHistory.spotify_id,
            ListenHistory.key,
            ListenHistory.title,
            ListenHistory.artist,
            ListenHistory.album,
            func.min(ListenHistory.ts),
            func.count(ListenHistory.id),
            func.sum(ListenHistory.ms),
            func.sum(counted_case),
        )
        .where(ListenHistory.user_id == user_id, ListenHistory.ts <= now, ListenHistory.ms >= TOUCHED_MS, *hist_excl)
        .group_by(
            ListenHistory.spotify_id,
            ListenHistory.key,
            ListenHistory.title,
            ListenHistory.artist,
            ListenHistory.album,
        )
        .order_by(func.min(ListenHistory.ts))
    )
    if since is not None:
        top_q = top_q.where(ListenHistory.ts >= since)
    top_rows = [
        (sp, key, title, artist, album, min_ts, int(att), int(ms_sum or 0), int(cnt_sum or 0))
        for sp, key, title, artist, album, min_ts, att, ms_sum, cnt_sum in (await s.execute(top_q)).all()
    ]

    before_rows: list[tuple[str | None, str, int, int]] = []
    if since is not None and prev_since is not None:
        before_rows = [
            (sp, key, int(ms_sum or 0), int(cnt_sum or 0))
            for sp, key, ms_sum, cnt_sum in (await s.execute(
                select(
                    ListenHistory.spotify_id,
                    ListenHistory.key,
                    func.sum(ListenHistory.ms),
                    func.sum(counted_case),
                )
                .where(
                    ListenHistory.user_id == user_id,
                    ListenHistory.ts >= prev_since,
                    ListenHistory.ts < since,
                    ListenHistory.ms >= TOUCHED_MS,
                    *hist_excl,
                )
                .group_by(ListenHistory.spotify_id, ListenHistory.key)
            )).all()
        ]

    return first_ts, imported_n, streak_days, heat_rows, hw_rows, week_rows, top_rows, before_rows
