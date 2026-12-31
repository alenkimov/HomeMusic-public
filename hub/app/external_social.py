"""External Social Bot API (`ext:social`): squad taste passports, recommendations, and track affinity matching.

Kept strictly read-only (`Zero side-effects`, `Track != File`) and free of `aiogram` or `app.api.*` imports.
Cross-user reads require an admin token owner AND `User.show_stats == True` on each target participant.
Private `Track.personal_only` uploads are strictly excluded from all social responses.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import for_you, social, social_share, stats_sql
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, CatalogTrack, split_ref
from app.catalog.track_records import catalog_track, remembered_track
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.external_api import audio_urls, normalize_ref
from app.listening_summary import listened_threshold_ms
from app.matching.normalize import fingerprint
from app.mixes.build import GENERATOR_TITLES
from app.mixes.discover import as_tracks as discovery_tracks
from app.models.accounts import User
from app.models.artists import Artist, TrackArtist
from app.models.base import utcnow
from app.models.integrations import TelegramAccount
from app.models.library import Track, TrackCatalogRef, TrackFile
from app.models.mixes import Mix, MixItem
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import Dislike, PlayEvent
from app.models.tags import Tag, TrackTag
from app.permissions import effective_role
from app.schema import Schema
from app.taste_exclusions import load_all_excluded_sets

log = logging.getLogger(__name__)

RecommendationKind = Literal["auto", "daily", "weekly", "overlap"]
MatchVerdict = Literal["love", "already_favorite", "likely_like", "neutral", "disliked"]

MAX_TELEGRAM_IDS = 50
_CATALOG_LOOKUP_TIMEOUT_S = 2.0
_OVERLAP_CANDIDATE_CAP = 300


class ExtShortTrackOut(Schema):
    ref: str
    artist: str
    title: str
    plays_7d: int


class ExtSquadTasteOut(Schema):
    telegram_id: str
    hm_username: str | None = None
    telegram_name: str | None = None
    linked: bool
    privacy_hidden: bool = False
    top_artists: list[str] = []
    top_genres: list[str] = []
    recent_obsessions: list[ExtShortTrackOut] = []
    disliked_artists: list[str] = []
    disliked_refs: list[str] = []
    summary_ru: str


class ExtSquadTastesOut(Schema):
    items: list[ExtSquadTasteOut] = []


class ExtSocialRecItemOut(Schema):
    ref: str
    artist: str
    title: str
    album_title: str | None = None
    duration_s: int | None = None
    owned: bool = False
    audio_url: str
    resolve_url: str
    thumb_url: str
    for_telegram_ids: list[str] = []
    for_names: list[str] = []
    score: float = 0.0
    generator_title: str
    is_new_discovery: bool


class ExtSocialRecommendationsOut(Schema):
    kind: RecommendationKind
    items: list[ExtSocialRecItemOut] = []


class ExtTrackMatchMemberOut(Schema):
    telegram_id: str
    hm_username: str | None = None
    linked: bool = True
    privacy_hidden: bool = False
    affinity: float
    verdict: MatchVerdict
    reason_ru: str


class ExtTrackMatchOut(Schema):
    ref: str | None = None
    artist: str
    title: str
    matches: list[ExtTrackMatchMemberOut] = []


@dataclass(frozen=True, slots=True)
class _LiteTrack:
    id: int
    ref: str | None
    artist: str
    title: str
    album: str | None
    duration_s: int | None
    genre: str | None
    personal_only: bool
    nd_song_id: str | None


@dataclass(frozen=True, slots=True)
class _ResolvedMember:
    telegram_id: str
    account: TelegramAccount | None
    user: User | None

    @property
    def privacy_hidden(self) -> bool:
        return self.user is not None and not self.user.show_stats

    @property
    def display_name(self) -> str:
        if self.account and self.account.name:
            return self.account.name
        return self.user.nd_username if self.user else self.telegram_id


@dataclass
class _MemberDislikes:
    artist_names: list[str] = field(default_factory=list)
    artist_keys: set[str] = field(default_factory=set)
    artist_refs: set[str] = field(default_factory=set)
    refs: list[str] = field(default_factory=list)
    ref_set: set[str] = field(default_factory=set)
    track_ids: set[int] = field(default_factory=set)
    fingerprints: set[str] = field(default_factory=set)

    def matches_track(
        self,
        *,
        track_id: int | None = None,
        ref: str | None = None,
        artist: str = "",
        title: str = "",
        artist_ref: str | None = None,
    ) -> str | None:
        if (track_id is not None and track_id in self.track_ids) or (ref and ref in self.ref_set):
            return "track"
        if artist and title and (fp := fingerprint(artist, title)) and fp in self.fingerprints:
            return "track"
        if artist_ref and artist_ref in self.artist_refs:
            return "artist"
        if any(part in self.artist_keys for part in _split_artist_keys(artist)):
            return "artist"
        return None


@dataclass
class _MemberProfile:
    user_id: int
    liked_tracks: set[int] = field(default_factory=set)
    liked_refs: set[str] = field(default_factory=set)
    track_weights: dict[int, float] = field(default_factory=dict)
    artist_weights: dict[int, float] = field(default_factory=dict)
    artist_name_weights: dict[str, tuple[str, float]] = field(default_factory=dict)
    vibe_weights: dict[str, float] = field(default_factory=dict)
    genre_weights: dict[str, float] = field(default_factory=dict)
    obsessions: list[ExtShortTrackOut] = field(default_factory=list)
    dislikes: _MemberDislikes = field(default_factory=_MemberDislikes)


@dataclass
class _SquadBundle:
    profiles: dict[int, _MemberProfile]
    artist_names: dict[int, str]
    tracks_by_id: dict[int, _LiteTrack]
    by_ref: dict[str, int]
    personal_tids: set[int]
    personal_refs: set[str]


@dataclass
class _RecAccumulator:
    ref: str
    track_id: int | None
    artist: str
    title: str
    album_title: str | None
    duration_s: int | None
    owned: bool
    familiar: bool
    generator_title: str
    best_score: float
    member_scores: list[tuple[float, str, str]] = field(default_factory=list)


def _is_admin_user(user: User) -> bool:
    return bool(user.is_admin or effective_role(user) == "admin")


def _split_artist_keys(raw: str) -> list[str]:
    clean = raw.strip()
    if not clean:
        return []
    out = [clean.casefold()]
    for part in clean.replace(" feat. ", ",").replace(" ft. ", ",").replace("&", ",").split(","):
        p = part.strip().casefold()
        if p and p not in out:
            out.append(p)
    return out


def parse_telegram_ids(raw: str) -> list[str]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise HTTPException(400, "Укажите хотя бы один telegram_id")
    deduped: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if not p.isdigit() or int(p) <= 0:
            raise HTTPException(400, f"Некорректный telegram_id: {p}")
        norm = str(int(p))
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    if len(deduped) > MAX_TELEGRAM_IDS:
        raise HTTPException(400, f"Можно запросить не более {MAX_TELEGRAM_IDS} участников за один вызов")
    return deduped


async def _resolve_members(s: AsyncSession, viewer: User, raw_telegram_ids: str) -> list[_ResolvedMember]:
    tg_ids = parse_telegram_ids(raw_telegram_ids)
    active_bot_id = get_settings().telegram_bot_token.strip().partition(":")[0].strip()
    q = select(TelegramAccount, User).join(User, User.id == TelegramAccount.user_id)
    rows = (await s.execute(q.where(TelegramAccount.telegram_id.in_(tg_ids)).order_by(TelegramAccount.user_id))).all()
    by_tg: dict[str, tuple[TelegramAccount, User]] = {}
    for acct, user in rows:
        if not acct.telegram_id:
            continue
        if acct.telegram_id not in by_tg or (active_bot_id and acct.bot_id == active_bot_id):
            by_tg[acct.telegram_id] = (acct, user)

    if not _is_admin_user(viewer):
        for tid in tg_ids:
            hit = by_tg.get(tid)
            if hit is None or hit[1].id != viewer.id:
                raise HTTPException(403, "Чтение вкусов других участников доступно только администратору сервера")

    return [
        _ResolvedMember(tid, by_tg[tid][0] if tid in by_tg else None, by_tg[tid][1] if tid in by_tg else None)
        for tid in tg_ids
    ]


def _add_named_artist_weight(prof: _MemberProfile, name: str, weight: float) -> None:
    cleaned = name.strip()
    if not cleaned or weight <= 0:
        return
    key = cleaned.casefold()
    prev = prof.artist_name_weights.get(key)
    prof.artist_name_weights[key] = (cleaned, weight) if prev is None else (prev[0], prev[1] + weight)


async def _load_referenced_tracks(
    s: AsyncSession,
    *,
    track_ids: Iterable[int],
    nd_song_ids: Iterable[str],
    refs: Iterable[str],
) -> tuple[dict[int, _LiteTrack], dict[str, int], dict[str, int], set[int], set[str]]:
    tids = {t for t in track_ids if t > 0}
    nds = {n for n in nd_song_ids if n}
    clean_refs: set[str] = set()
    for r in refs:
        if not r:
            continue
        if r.startswith("lib:") and r[4:].isdigit():
            tids.add(int(r[4:]))
        elif r.startswith("nd:") and r[3:]:
            nds.add(r[3:])
        else:
            clean_refs.add(r)

    if clean_refs:
        cat_tids = (await s.scalars(select(TrackCatalogRef.track_id).where(TrackCatalogRef.ref.in_(list(clean_refs))))).all()
        tids.update(cat_tids)

    conds = []
    if tids:
        conds.append(Track.id.in_(list(tids)))
    if nds:
        conds.append(TrackFile.nd_song_id.in_(list(nds)))
    if clean_refs:
        conds.append(Track.ref.in_(list(clean_refs)))
    if not conds:
        return {}, {}, {}, set(), set()

    q = (
        select(
            Track.id,
            Track.ref,
            Track.artist,
            Track.title,
            Track.album,
            Track.duration_s,
            Track.genre,
            Track.personal_only,
            TrackFile.nd_song_id,
        )
        .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
        .where(or_(*conds))
        .order_by(Track.id)
    )
    tracks_by_id: dict[int, _LiteTrack] = {}
    by_nd: dict[str, int] = {}
    by_ref: dict[str, int] = {}
    personal_tids: set[int] = set()
    personal_refs: set[str] = set()

    for tid, ref, artist, title, album, dur, genre, personal_only, nd in (await s.execute(q)).all():
        if personal_only:
            personal_tids.add(tid)
            personal_refs.add(f"lib:{tid}")
            if ref:
                personal_refs.add(ref)
            if nd:
                personal_refs.add(f"nd:{nd}")
            continue
        lt = _LiteTrack(tid, ref, artist, title, album, dur, genre, False, nd)
        tracks_by_id[tid] = lt
        by_ref[f"lib:{tid}"] = tid
        if ref:
            by_ref[ref] = tid
        if nd:
            by_nd[nd] = tid
    return tracks_by_id, by_nd, by_ref, personal_tids, personal_refs


def _populate_dislikes(
    rows: Sequence[Dislike],
    user_ids: Sequence[int],
    by_nd: dict[str, int],
    by_ref: dict[str, int],
    tracks_by_id: dict[int, _LiteTrack],
    personal_tids: set[int],
    personal_refs: set[str],
) -> dict[int, _MemberDislikes]:
    out: dict[int, _MemberDislikes] = {uid: _MemberDislikes() for uid in user_ids}
    for d in rows:
        bucket = out[d.user_id]
        if bool(d.artist_ref) or (not d.ref and not d.nd_song_id and bool(d.artist)):
            if d.artist_ref:
                bucket.artist_refs.add(d.artist_ref)
            label = (d.artist or d.artist_ref or "").strip()
            if label and label.casefold() not in bucket.artist_keys:
                bucket.artist_keys.add(label.casefold())
                bucket.artist_names.append(label)
            continue

        if (d.ref and d.ref in personal_refs) or (d.nd_song_id and f"nd:{d.nd_song_id}" in personal_refs):
            continue
        resolved_tid = by_nd.get(d.nd_song_id) if d.nd_song_id else None
        if resolved_tid is None and d.ref:
            resolved_tid = by_ref.get(d.ref)
        if resolved_tid is not None and resolved_tid in personal_tids:
            continue

        candidates = [d.ref] if (d.ref and d.ref not in personal_refs) else []
        if resolved_tid is not None:
            bucket.track_ids.add(resolved_tid)
            candidates.append(f"lib:{resolved_tid}")
            if (tr := tracks_by_id.get(resolved_tid)) is not None:
                if tr.ref:
                    candidates.append(tr.ref)
                if tr.artist and tr.title and (fp := fingerprint(tr.artist, tr.title)):
                    bucket.fingerprints.add(fp)
        if d.artist and d.title and (fp := fingerprint(d.artist, d.title)):
            bucket.fingerprints.add(fp)
        for cand in candidates:
            if cand and cand not in bucket.ref_set:
                bucket.ref_set.add(cand)
                bucket.refs.append(cand)
    return out


async def _fetch_raw_play_rows(
    s: AsyncSession,
    user_ids: Sequence[int],
) -> tuple[datetime, list[tuple[int, datetime, int | None, str | None, str | None, str | None, str | None]]]:
    now = utcnow()
    since_year = now - timedelta(days=365)
    meta_dur = stats_sql.meta_duration_expr()
    title_col = PlayEvent.track_metadata["title"].as_string()
    artist_col = PlayEvent.track_metadata["artist_credit"].as_string()

    pb_q = (
        select(
            PlayEvent.user_id,
            func.max(PlayEvent.ts),
            func.max(PlayEvent.listened_ms),
            func.coalesce(func.max(PlayEvent.duration_s).filter(PlayEvent.duration_s > 0), func.max(meta_dur)),
            stats_sql.first_non_null(PlayEvent.track_id),
            stats_sql.first_non_null(PlayEvent.nd_song_id),
            stats_sql.first_non_null(PlayEvent.ref),
            stats_sql.first_non_null(title_col),
            stats_sql.first_non_null(artist_col),
        )
        .where(
            PlayEvent.user_id.in_(user_ids),
            PlayEvent.ts >= since_year - timedelta(days=1),
            PlayEvent.ts <= now + timedelta(minutes=5),
            PlayEvent.kind.in_(stats_sql.LISTEN_KINDS),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.playback_id.is_not(None),
            PlayEvent.device_id.is_not(None),
        )
        .group_by(PlayEvent.user_id, PlayEvent.device_id, PlayEvent.playback_id)
        .having(func.max(PlayEvent.listened_ms) >= stats_sql.TOUCHED_MS, func.min(PlayEvent.ts) >= since_year)
    )
    events: list[tuple[int, datetime, int | None, str | None, str | None, str | None, str | None]] = []
    for uid, max_ts, max_ms, dur, tid, nd, ref, m_title, m_artist in (await s.execute(pb_q)).all():
        if max_ms is not None and max_ts is not None and int(max_ms) >= listened_threshold_ms(dur):
            events.append((uid, max_ts, tid, nd, ref, m_title, m_artist))

    fin_q = select(
        PlayEvent.user_id, PlayEvent.ts, PlayEvent.track_id, PlayEvent.nd_song_id, PlayEvent.ref, title_col, artist_col,
    ).where(
        PlayEvent.user_id.in_(user_ids),
        PlayEvent.ts >= since_year,
        PlayEvent.ts <= now + timedelta(minutes=5),
        PlayEvent.kind == "finish",
        PlayEvent.superseded_scrobble.is_(False),
        or_(PlayEvent.playback_id.is_(None), PlayEvent.device_id.is_(None)),
    )
    for uid, ts, tid, nd, ref, m_title, m_artist in (await s.execute(fin_q)).all():
        events.append((uid, ts, tid, nd, ref, m_title, m_artist))
    return now, events


async def _load_squad_bundle(
    s: AsyncSession,
    user_ids: Sequence[int],
    *,
    extra_tids: Iterable[int] = (),
    extra_refs: Iterable[str] = (),
) -> _SquadBundle:
    if not user_ids:
        return _SquadBundle(profiles={}, artist_names={}, tracks_by_id={}, by_ref={}, personal_tids=set(), personal_refs=set())

    excluded = await load_all_excluded_sets(s, user_ids=user_ids)
    liked_rows = (
        await s.execute(
            select(Playlist.user_id, PlaylistItem.track_id)
            .join(PlaylistItem, PlaylistItem.playlist_id == Playlist.id)
            .where(Playlist.user_id.in_(user_ids), Playlist.kind == "liked")
        )
    ).all()
    dislike_rows = list(
        (
            await s.scalars(
                select(Dislike).where(Dislike.user_id.in_(user_ids)).order_by(Dislike.created_at.desc(), Dislike.id.desc())
            )
        ).all()
    )
    now, play_events = await _fetch_raw_play_rows(s, user_ids)

    ref_tids: set[int] = set(extra_tids) | {tid for _uid, tid in liked_rows}
    ref_nds: set[str] = set()
    ref_strs: set[str] = set(extra_refs)
    for d in dislike_rows:
        if d.nd_song_id:
            ref_nds.add(d.nd_song_id)
        if d.ref:
            ref_strs.add(d.ref)
    for _uid, _ts, tid, nd, ref, _mt, _ma in play_events:
        if tid is not None:
            ref_tids.add(tid)
        if nd:
            ref_nds.add(nd)
        if ref:
            ref_strs.add(ref)

    tracks_by_id, by_nd, by_ref, personal_tids, personal_refs = await _load_referenced_tracks(
        s, track_ids=ref_tids, nd_song_ids=ref_nds, refs=ref_strs,
    )
    dislikes_by_user = _populate_dislikes(
        dislike_rows, user_ids, by_nd, by_ref, tracks_by_id, personal_tids, personal_refs,
    )
    profiles = {uid: _MemberProfile(user_id=uid, dislikes=dislikes_by_user[uid]) for uid in user_ids}

    active_tids: set[int] = set()
    for uid, tid in liked_rows:
        if tid in personal_tids or tid not in tracks_by_id:
            continue
        if (ex := excluded.get(uid)) and ex.matches(track_id=tid):
            continue
        tr = tracks_by_id[tid]
        if profiles[uid].dislikes.matches_track(track_id=tid, ref=tr.ref, artist=tr.artist, title=tr.title):
            continue
        prof = profiles[uid]
        prof.liked_tracks.add(tid)
        prof.liked_refs.add(f"lib:{tid}")
        if tr.ref:
            prof.liked_refs.add(tr.ref)
        prof.track_weights[tid] = prof.track_weights.get(tid, 0.0) + 2.0
        active_tids.add(tid)

    since_7d = now - timedelta(days=7)
    year_counts: dict[tuple[int, int], int] = defaultdict(int)
    recent_map: dict[int, dict[str, tuple[str, str, int, datetime]]] = {uid: {} for uid in user_ids}

    for uid, ts, tid, nd, ref, m_title, m_artist in play_events:
        if (tid is not None and tid in personal_tids) or (ref and ref in personal_refs) or (nd and f"nd:{nd}" in personal_refs):
            continue
        resolved = tid if (tid is not None and tid in tracks_by_id) else (by_nd.get(nd) if nd else None)
        if resolved is None and ref:
            resolved = by_ref.get(ref)
        if resolved is not None and resolved in personal_tids:
            continue
        ex = excluded.get(uid)
        if ex and (ex.matches(track_id=tid, ref=ref, nd_song_id=nd) or (resolved is not None and ex.matches(track_id=resolved))):
            continue
        if resolved is not None:
            year_counts[uid, resolved] += 1
        if ts < since_7d:
            continue
        tr = tracks_by_id.get(resolved) if resolved is not None else None
        eff_ref = f"lib:{tr.id}" if tr is not None else (ref or "")
        eff_artist = (tr.artist if tr is not None else (m_artist or "")).strip()
        eff_title = (tr.title if tr is not None else (m_title or "")).strip()
        if not eff_ref or not eff_title:
            continue
        prev = recent_map[uid].get(eff_ref)
        recent_map[uid][eff_ref] = (
            (eff_artist, eff_title, 1, ts)
            if prev is None
            else (prev[0] or eff_artist, prev[1] or eff_title, prev[2] + 1, max(prev[3], ts))
        )

    for (uid, tid), cnt in year_counts.items():
        tr = tracks_by_id[tid]
        if not profiles[uid].dislikes.matches_track(track_id=tid, ref=tr.ref, artist=tr.artist, title=tr.title):
            profiles[uid].track_weights[tid] = profiles[uid].track_weights.get(tid, 0.0) + min(5.0, 0.5 * cnt)
            active_tids.add(tid)

    artist_names = await _enrich_profiles_with_artists_and_vibes(
        s, profiles=profiles, active_tids=active_tids, tracks_by_id=tracks_by_id, recent_map=recent_map,
    )
    return _SquadBundle(
        profiles=profiles,
        artist_names=artist_names,
        tracks_by_id=tracks_by_id,
        by_ref=by_ref,
        personal_tids=personal_tids,
        personal_refs=personal_refs,
    )


async def _enrich_profiles_with_artists_and_vibes(
    s: AsyncSession,
    *,
    profiles: dict[int, _MemberProfile],
    active_tids: set[int],
    tracks_by_id: dict[int, _LiteTrack],
    recent_map: dict[int, dict[str, tuple[str, str, int, datetime]]],
) -> dict[int, str]:
    artist_names: dict[int, str] = {}
    track_artists: dict[int, list[int]] = defaultdict(list)
    track_vibes: dict[int, list[tuple[str, str]]] = defaultdict(list)
    if active_tids:
        tids_list = list(active_tids)
        ta_q = (
            select(TrackArtist.track_id, Artist.id, Artist.name, TrackArtist.position)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(tids_list), Artist.merged_into_id.is_(None))
            .order_by(TrackArtist.track_id, TrackArtist.position)
        )
        for tid, aid, aname, _pos in (await s.execute(ta_q)).all():
            artist_names[aid] = aname
            track_artists[tid].append(aid)

        tt_q = (
            select(TrackTag.track_id, Tag.group, Tag.name)
            .join(Tag, Tag.id == TrackTag.tag_id)
            .where(TrackTag.track_id.in_(tids_list), Tag.group.in_(("genre", "mood", "context")))
        )
        for tid, grp, tname in (await s.execute(tt_q)).all():
            track_vibes[tid].append((grp, tname))

        for tid in tids_list:
            tr = tracks_by_id[tid]
            if tr.genre and not any(grp == "genre" for grp, _ in track_vibes.get(tid, ())):
                if clean_g := tr.genre.strip():
                    track_vibes[tid].append(("genre", clean_g))

    for uid, prof in profiles.items():
        for tid, w in prof.track_weights.items():
            if aids := track_artists.get(tid):
                share = w / math.sqrt(len(aids))
                for aid in aids:
                    prof.artist_weights[aid] = prof.artist_weights.get(aid, 0.0) + share
                    _add_named_artist_weight(prof, artist_names[aid], share)
            elif (tr := tracks_by_id.get(tid)) and tr.artist:
                _add_named_artist_weight(prof, tr.artist, w)

            existing_vkeys = {f"{g}:{n.casefold()}" for g, n in track_vibes.get(tid, ())}
            for grp, tname in track_vibes.get(tid, ()):
                vkey = f"{grp}:{tname.casefold()}"
                prof.vibe_weights[vkey] = prof.vibe_weights.get(vkey, 0.0) + w
                if grp == "genre":
                    prof.genre_weights[tname] = prof.genre_weights.get(tname, 0.0) + w

            tr = tracks_by_id.get(tid)
            if tr and tr.genre:
                fb_g, fb_m = social_share.map_track_genre_fallback(tr.genre)
                for vk in (*fb_g, *fb_m):
                    if vk not in existing_vkeys:
                        prof.vibe_weights[vk] = prof.vibe_weights.get(vk, 0.0) + w

        ranked_recent = sorted(
            (
                (ref, art, ttl, cnt, ts)
                for ref, (art, ttl, cnt, ts) in recent_map.get(uid, {}).items()
                if cnt >= 2 and not prof.dislikes.matches_track(ref=ref, artist=art, title=ttl)
            ),
            key=lambda item: (-item[3], -item[4].timestamp(), item[2].casefold()),
        )
        prof.obsessions = [
            ExtShortTrackOut(ref=ref, artist=art, title=ttl, plays_7d=cnt)
            for ref, art, ttl, cnt, _ts in ranked_recent[:5]
        ]
    return artist_names


def _build_summary_ru(top_genres: Sequence[str], top_artists: Sequence[str]) -> str:
    g_items = [g.lower() for g in top_genres[:3]]
    genres_part = "" if not g_items else (g_items[0] if len(g_items) == 1 else f"{', '.join(g_items[:-1])} и {g_items[-1]}")
    artists_part = ", ".join(top_artists[:3])
    if genres_part and artists_part:
        return f"Любит {genres_part}; часто крутит {artists_part}"
    if artists_part:
        return f"Часто слушает {artists_part}"
    if genres_part:
        return f"Предпочитает {genres_part}"
    return "Пока мало прослушиваний для портрета вкуса"


async def squad_tastes(s: AsyncSession, viewer: User, raw_telegram_ids: str) -> ExtSquadTastesOut:
    members = await _resolve_members(s, viewer, raw_telegram_ids)
    bundle = await _load_squad_bundle(s, [m.user.id for m in members if m.user is not None and not m.privacy_hidden])

    items: list[ExtSquadTasteOut] = []
    for m in members:
        if m.user is None:
            items.append(ExtSquadTasteOut(telegram_id=m.telegram_id, linked=False, summary_ru="Аккаунт HomeMusic не привязан"))
            continue
        if m.privacy_hidden:
            items.append(ExtSquadTasteOut(
                telegram_id=m.telegram_id, hm_username=m.user.nd_username,
                telegram_name=m.account.name if m.account else None, linked=True, privacy_hidden=True,
                summary_ru="Статистика скрыта настройками приватности",
            ))
            continue
        prof = bundle.profiles.get(m.user.id) or _MemberProfile(user_id=m.user.id)
        top_artists = [
            name
            for name, _w in sorted(
                ((nm, w) for k, (nm, w) in prof.artist_name_weights.items() if k not in prof.dislikes.artist_keys),
                key=lambda kv: (-kv[1], kv[0].casefold()),
            )[:12]
        ]
        top_genres = [
            name for name, _w in sorted(social._fold_genres(prof.genre_weights).values(), key=lambda kv: (-kv[1], kv[0].casefold()))[:8]
        ]
        items.append(ExtSquadTasteOut(
            telegram_id=m.telegram_id, hm_username=m.user.nd_username,
            telegram_name=m.account.name if m.account else None, linked=True, privacy_hidden=False,
            top_artists=top_artists, top_genres=top_genres, recent_obsessions=prof.obsessions,
            disliked_artists=prof.dislikes.artist_names[:30], disliked_refs=prof.dislikes.refs[:50],
            summary_ru=_build_summary_ru(top_genres, top_artists),
        ))
    return ExtSquadTastesOut(items=items)


def _disliked_by_any(
    bundle: _SquadBundle, uids: Sequence[int], *, track_id: int | None, ref: str, artist: str, title: str,
) -> bool:
    return any(
        (prof := bundle.profiles.get(uid)) is not None
        and prof.dislikes.matches_track(track_id=track_id, ref=ref, artist=artist, title=title) is not None
        for uid in uids
    )


async def _preload_active_mix_items(
    s: AsyncSession, uids: Sequence[int], kinds: Sequence[str],
) -> tuple[dict[tuple[int, str], Mix], list[MixItem]]:
    mix_q = select(Mix).where(Mix.user_id.in_(uids), Mix.status == "active", Mix.kind.in_(kinds)).order_by(Mix.id.desc())
    chosen_mixes: dict[tuple[int, str], Mix] = {}
    for mx in (await s.scalars(mix_q)).all():
        chosen_mixes.setdefault((mx.user_id, mx.kind), mx)
    if not chosen_mixes:
        return {}, []
    mix_ids = [mx.id for mx in chosen_mixes.values()]
    it_q = select(MixItem).where(MixItem.mix_id.in_(mix_ids), MixItem.state == "active").order_by(MixItem.position, MixItem.id)
    return chosen_mixes, list((await s.scalars(it_q)).all())


async def _gather_mix_candidates(
    s: AsyncSession,
    visible_members: Sequence[_ResolvedMember],
    bundle: _SquadBundle,
    *,
    chosen_mixes: dict[tuple[int, str], Mix],
    mix_items: Sequence[MixItem],
    kinds: Sequence[str],
    only_unfamiliar: bool,
) -> list[_RecAccumulator]:
    uids = [m.user.id for m in visible_members if m.user is not None]
    member_by_uid = {m.user.id: m for m in visible_members if m.user is not None}
    acc_by_key: dict[str, _RecAccumulator] = {}

    def add_cand(
        uid: int, ref: str, tid: int | None, artist: str, title: str, album_title: str | None,
        duration_s: int | None, owned: bool, familiar: bool, gen_title: str, score: float,
    ) -> None:
        if (only_unfamiliar and familiar) or not ref or not title:
            return
        if (tid is not None and tid in bundle.personal_tids) or ref in bundle.personal_refs:
            return
        if _disliked_by_any(bundle, uids, track_id=tid, ref=ref, artist=artist, title=title):
            return
        dkey = f"tid:{tid}" if tid is not None else (fingerprint(artist, title) or ref)
        mem = member_by_uid[uid]
        cur = acc_by_key.get(dkey)
        if cur is None:
            cur = _RecAccumulator(ref, tid, artist, title, album_title, duration_s, owned, familiar, gen_title, score)
            acc_by_key[dkey] = cur
        elif score > cur.best_score:
            cur.best_score, cur.generator_title = score, gen_title
        if not any(tg == mem.telegram_id for _sc, tg, _nm in cur.member_scores):
            cur.member_scores.append((score, mem.telegram_id, mem.display_name))

    if chosen_mixes and mix_items:
        mix_by_id = {mx.id: mx for mx in chosen_mixes.values()}
        for it in mix_items:
            if (it.track_id is not None and it.track_id in bundle.personal_tids) or (it.ref and it.ref in bundle.personal_refs):
                continue
            if it.nd_song_id and f"nd:{it.nd_song_id}" in bundle.personal_refs:
                continue
            mx = mix_by_id[it.mix_id]
            raw_tr = (it.features_json or {}).get("track")
            ct = CatalogTrack.model_validate(raw_tr) if isinstance(raw_tr, dict) and raw_tr.get("ref") else None
            resolved_tid = it.track_id if (it.track_id is not None and it.track_id in bundle.tracks_by_id) else (
                bundle.by_ref.get(it.ref) if it.ref else None
            )
            tr = bundle.tracks_by_id.get(resolved_tid) if resolved_tid is not None else None
            owned = bool((tr is not None and tr.nd_song_id) or it.nd_song_id)
            eff_ref = f"lib:{tr.id}" if (tr is not None and owned) else (it.ref or (ct.ref if ct else ""))
            gen_title = "Открытия недели" if mx.kind == "weekly" else GENERATOR_TITLES.get(it.generator, "Микс дня")
            add_cand(
                mx.user_id,
                eff_ref,
                tr.id if tr is not None else None,
                (tr.artist if tr else (ct.artist if ct else "")).strip(),
                (tr.title if tr else (ct.title if ct else "")).strip(),
                tr.album if tr else (ct.album_title if ct else None),
                tr.duration_s if (tr and tr.duration_s is not None) else (ct.duration_s if ct else None),
                owned,
                bool(it.familiar),
                gen_title,
                float(it.score or 0.0),
            )

    if "weekly" in kinds:
        for uid in uids:
            if (uid, "weekly") not in chosen_mixes and (issue := await for_you.latest_issue(s, uid)) is not None:
                for pos, ct in enumerate(discovery_tracks(issue)):
                    add_cand(
                        uid, ct.ref, bundle.by_ref.get(ct.ref), ct.artist, ct.title, ct.album_title, ct.duration_s,
                        False, False, "Открытия недели", round(max(0.1, 1.0 - pos * 0.02), 4),
                    )

    return sorted(acc_by_key.values(), key=lambda c: (-len(c.member_scores), -c.best_score, c.title.casefold()))


async def _gather_overlap_candidates(
    s: AsyncSession, visible_members: Sequence[_ResolvedMember], bundle: _SquadBundle,
) -> list[_RecAccumulator]:
    uids = [m.user.id for m in visible_members if m.user is not None]
    if not uids:
        return []

    candidate_tracks: dict[int, _LiteTrack] = {
        tid: tr for tid, tr in bundle.tracks_by_id.items() if tr.nd_song_id and not tr.personal_only
    }
    top_artist_lowers: set[str] = set()
    for uid in uids:
        if prof := bundle.profiles.get(uid):
            ranked_keys = sorted(prof.artist_name_weights.items(), key=lambda kv: -kv[1][1])[:15]
            top_artist_lowers.update(k for k, _v in ranked_keys)

    if top_artist_lowers and len(candidate_tracks) < _OVERLAP_CANDIDATE_CAP:
        extra_q = (
            select(
                Track.id, Track.ref, Track.artist, Track.title, Track.album,
                Track.duration_s, Track.genre, TrackFile.nd_song_id,
            )
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
            .where(Track.personal_only.is_(False), func.lower(Track.artist).in_(list(top_artist_lowers)))
            .order_by(Track.id.desc())
            .limit(_OVERLAP_CANDIDATE_CAP)
        )
        for tid, ref, artist, title, album, dur, genre, nd in (await s.execute(extra_q)).all():
            candidate_tracks.setdefault(tid, _LiteTrack(tid, ref, artist, title, album, dur, genre, False, nd))

    track_scores: dict[int, list[tuple[float, str, str]]] = defaultdict(list)
    heard_counts: dict[int, int] = defaultdict(int)
    for m in visible_members:
        if m.user is None or (prof := bundle.profiles.get(m.user.id)) is None:
            continue
        for tid, tr in candidate_tracks.items():
            direct_w = prof.track_weights.get(tid, 0.0)
            if direct_w > 0:
                heard_counts[tid] += 1
            artist_w = max((prof.artist_name_weights.get(k, ("", 0.0))[1] for k in _split_artist_keys(tr.artist)), default=0.0)
            score = direct_w + (1.5 if tid in prof.liked_tracks else 0.0) + min(2.5, 0.35 * artist_w)
            if score > 0.2:
                track_scores[tid].append((round(score, 3), m.telegram_id, m.display_name))

    min_supporters = 2 if len(uids) >= 2 else 1
    out: list[_RecAccumulator] = []
    for tid, supporters in track_scores.items():
        if len(supporters) < min_supporters:
            continue
        tr = candidate_tracks[tid]
        ref = f"lib:{tid}"
        if _disliked_by_any(bundle, uids, track_id=tid, ref=ref, artist=tr.artist, title=tr.title):
            continue
        sup_sorted = sorted(supporters, key=lambda x: -x[0])
        out.append(_RecAccumulator(
            ref, tid, tr.artist, tr.title, tr.album, tr.duration_s, True,
            heard_counts.get(tid, 0) >= len(uids), "Пересечение вкусов чата",
            round(sum(x[0] for x in sup_sorted), 4), sup_sorted,
        ))
    return sorted(out, key=lambda c: (-len(c.member_scores), -c.best_score, c.title.casefold()))


async def social_recommendations(
    s: AsyncSession, viewer: User, *, raw_telegram_ids: str, kind: RecommendationKind = "auto", limit: int = 5,
) -> ExtSocialRecommendationsOut:
    members = await _resolve_members(s, viewer, raw_telegram_ids)
    visible = [m for m in members if m.user is not None and not m.privacy_hidden]
    if not visible:
        return ExtSocialRecommendationsOut(kind=kind, items=[])

    visible_uids = [m.user.id for m in visible if m.user is not None]
    mix_kinds = ("daily",) if kind == "daily" else (("weekly",) if kind == "weekly" else ("weekly", "daily"))
    chosen_mixes, mix_items = await _preload_active_mix_items(s, visible_uids, mix_kinds)
    mix_tids = [it.track_id for it in mix_items if it.track_id is not None]
    mix_refs = [it.ref for it in mix_items if it.ref] + [f"nd:{it.nd_song_id}" for it in mix_items if it.nd_song_id]
    bundle = await _load_squad_bundle(s, visible_uids, extra_tids=mix_tids, extra_refs=mix_refs)

    if kind in ("daily", "weekly"):
        cands = await _gather_mix_candidates(
            s, visible, bundle, chosen_mixes=chosen_mixes, mix_items=mix_items, kinds=mix_kinds, only_unfamiliar=False,
        )
    elif kind == "overlap":
        cands = await _gather_overlap_candidates(s, visible, bundle)
        if not cands:
            cands = await _gather_mix_candidates(
                s, visible, bundle, chosen_mixes=chosen_mixes, mix_items=mix_items, kinds=mix_kinds, only_unfamiliar=False,
            )
    else:
        cands = await _gather_mix_candidates(
            s, visible, bundle, chosen_mixes=chosen_mixes, mix_items=mix_items, kinds=mix_kinds, only_unfamiliar=True,
        )
        if not cands:
            cands = await _gather_overlap_candidates(s, visible, bundle)

    items: list[ExtSocialRecItemOut] = []
    for c in cands[:limit]:
        ranked = sorted(c.member_scores, key=lambda x: -x[0])
        audio_url, resolve_url, thumb_url = audio_urls(c.ref)
        items.append(ExtSocialRecItemOut(
            ref=c.ref, artist=c.artist, title=c.title, album_title=c.album_title, duration_s=c.duration_s,
            owned=c.owned, audio_url=audio_url, resolve_url=resolve_url, thumb_url=thumb_url,
            for_telegram_ids=[tg for _sc, tg, _nm in ranked], for_names=[nm for _sc, _tg, nm in ranked],
            score=round(c.best_score, 4), generator_title=c.generator_title, is_new_discovery=not c.familiar,
        ))
    return ExtSocialRecommendationsOut(kind=kind, items=items)


async def _resolve_match_subject(
    s: AsyncSession, *, raw_ref: str | None, raw_artist: str | None, raw_title: str | None,
) -> tuple[Track | None, str | None, str, str, str | None]:
    norm_ref = normalize_ref(raw_ref) if (raw_ref and raw_ref.strip()) else None
    artist_in, title_in = (raw_artist or "").strip(), (raw_title or "").strip()
    if not norm_ref and not (artist_in and title_in):
        raise HTTPException(400, "Укажите ref трека или пару artist и title")

    track_id = int(norm_ref[4:]) if (norm_ref and norm_ref.startswith("lib:") and norm_ref[4:].isdigit()) else None
    nd_song_id = norm_ref[3:] if (norm_ref and norm_ref.startswith("nd:") and norm_ref[3:]) else None

    track = await social_share.resolve_share_track(
        s, track_id=track_id, nd_song_id=nd_song_id, ref=norm_ref, artist=artist_in or None, title=title_in or None,
    )
    if track is not None and track.personal_only:
        if not (artist_in and title_in):
            raise HTTPException(404, "Не удалось определить трек по указанному ref")
        track = None
        norm_ref = None
    if track is not None:
        return track, norm_ref or f"lib:{track.id}", track.artist or artist_in, track.title or title_in, None

    artist_ref: str | None = None
    if norm_ref:
        if (hit := await remembered_track(norm_ref)) is not None:
            artist_in, title_in, artist_ref = artist_in or hit.artist, title_in or hit.title, hit.artist_ref
        else:
            try:
                src_prefix, _ = split_ref(norm_ref)
            except ValueError:
                src_prefix = ""
            if src_prefix in STREAMING_CATALOGS and not (artist_in and title_in):
                try:
                    async with asyncio.timeout(_CATALOG_LOOKUP_TIMEOUT_S):
                        fetched = await catalog_track(norm_ref)
                    if fetched is not None:
                        artist_in = artist_in or fetched.artist
                        title_in = title_in or fetched.title
                        artist_ref = fetched.artist_ref
                except (*EXTERNAL_ERRORS, CatalogNotFound, TimeoutError, ValueError, TypeError, KeyError) as exc:
                    log.debug("external match-track: catalog lookup skipped for %s: %r", norm_ref, exc)

    if not title_in and not artist_in:
        raise HTTPException(404, "Не удалось определить трек по указанному ref")
    return None, norm_ref, artist_in, title_in, artist_ref


async def _extract_subject_features(
    s: AsyncSession, track: Track | None, artist: str, bundle: _SquadBundle,
) -> tuple[set[int], set[str], set[str]]:
    track_aids: set[int] = set()
    track_genres: set[str] = set()
    track_moods: set[str] = set()

    if track is not None:
        aids_q = select(Artist.id).join(TrackArtist, TrackArtist.artist_id == Artist.id).where(
            TrackArtist.track_id == track.id, Artist.merged_into_id.is_(None),
        )
        track_aids.update((await s.scalars(aids_q)).all())
        tags_q = select(Tag.group, Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id).where(
            TrackTag.track_id == track.id, Tag.group.in_(("genre", "mood", "context")),
        )
        for grp, tname in (await s.execute(tags_q)).all():
            (track_genres if grp == "genre" else track_moods).add(f"{grp}:{tname.casefold()}")
        if not track_genres and track.genre:
            fb_g, fb_m = social_share.map_track_genre_fallback(track.genre)
            track_genres.update(fb_g)
            track_moods.update(fb_m)

    if not track_aids and artist:
        parts = set(_split_artist_keys(artist))
        track_aids.update(aid for aid, aname in bundle.artist_names.items() if aname.casefold() in parts)
        if not track_aids and parts:
            q = select(Artist.id).where(func.lower(Artist.name).in_(list(parts)), Artist.merged_into_id.is_(None))
            track_aids.update((await s.scalars(q)).all())
    return track_aids, track_genres, track_moods


def _score_member_match(
    prof: _MemberProfile,
    *,
    track: Track | None,
    norm_ref: str | None,
    artist: str,
    title: str,
    artist_ref: str | None,
    track_aids: set[int],
    track_genres: set[str],
    track_moods: set[str],
) -> tuple[float, MatchVerdict, str]:
    tid = track.id if track is not None else None
    dislike_kind = prof.dislikes.matches_track(track_id=tid, ref=norm_ref, artist=artist, title=title, artist_ref=artist_ref)
    if dislike_kind == "track":
        return -1.0, "disliked", "Трек отмечен «Не нравится»"
    if dislike_kind == "artist":
        return -0.9, "disliked", f"Исполнитель {artist or 'трека'} в списке «Не нравится»"

    if (tid is not None and tid in prof.liked_tracks) or (norm_ref and norm_ref in prof.liked_refs):
        return 1.0, "already_favorite", "Трек уже в «Любимом»"

    if tid is not None and (tw := prof.track_weights.get(tid, 0.0)) > 0.0:
        if tw >= 1.5:
            return round(min(0.95, 0.72 + 0.05 * tw), 2), "love", "Часто слушает этот трек"
        return round(min(0.75, 0.55 + 0.1 * tw), 2), "likely_like", "Уже слушал этот трек"

    fit_pct = social_share.score_may_like(
        prof.artist_weights, prof.vibe_weights,
        track_aids=track_aids, track_genres=track_genres, track_moods=track_moods, compat_pct=None,
    )
    matched_artist_name: str | None = None
    matched_artist_w = 0.0
    for akey in _split_artist_keys(artist):
        if (hit := prof.artist_name_weights.get(akey)) and hit[1] > matched_artist_w:
            matched_artist_name, matched_artist_w = hit

    if matched_artist_w > 0.0 and fit_pct < 55:
        max_named = max((w for _n, w in prof.artist_name_weights.values()), default=1.0)
        rel = (matched_artist_w / max_named) ** 0.45 if max_named > 0 else 0.5
        fit_pct = max(fit_pct, min(95, round((0.60 + 0.35 * rel) * 100)))

    shared_genres = [
        g for g, _w in sorted(prof.genre_weights.items(), key=lambda kv: -kv[1]) if f"genre:{g.casefold()}" in track_genres
    ]
    if fit_pct >= 78:
        reason = (
            f"Любит {matched_artist_name}"
            if matched_artist_name
            else (f"Сильное совпадение по жанру ({', '.join(shared_genres[:2])})" if shared_genres else "Отлично ложится в музыкальный профиль")
        )
        return round(min(0.98, fit_pct / 100.0), 2), "love", reason
    if fit_pct >= 48:
        reason = (
            f"Слушает {matched_artist_name}"
            if matched_artist_name
            else (f"Близко по жанрам ({', '.join(shared_genres[:2])})" if shared_genres else "Близко по настроению и стилю")
        )
        return round(fit_pct / 100.0, 2), "likely_like", reason
    return round(max(0.0, fit_pct / 100.0), 2), "neutral", "Вне привычных артистов и жанров"


async def match_track_for_squad(
    s: AsyncSession,
    viewer: User,
    *,
    raw_telegram_ids: str,
    raw_ref: str | None = None,
    raw_artist: str | None = None,
    raw_title: str | None = None,
) -> ExtTrackMatchOut:
    members = await _resolve_members(s, viewer, raw_telegram_ids)
    track, norm_ref, artist, title, artist_ref = await _resolve_match_subject(
        s, raw_ref=raw_ref, raw_artist=raw_artist, raw_title=raw_title,
    )
    extra_tids = [track.id] if track is not None else []
    bundle = await _load_squad_bundle(
        s, [m.user.id for m in members if m.user is not None and not m.privacy_hidden], extra_tids=extra_tids,
    )
    track_aids, track_genres, track_moods = await _extract_subject_features(s, track, artist, bundle)

    matches: list[ExtTrackMatchMemberOut] = []
    for m in members:
        if m.user is None:
            matches.append(ExtTrackMatchMemberOut(
                telegram_id=m.telegram_id, hm_username=None, linked=False,
                affinity=0.0, verdict="neutral", reason_ru="Аккаунт HomeMusic не привязан",
            ))
            continue
        if m.privacy_hidden:
            matches.append(ExtTrackMatchMemberOut(
                telegram_id=m.telegram_id, hm_username=m.user.nd_username, linked=True, privacy_hidden=True,
                affinity=0.0, verdict="neutral", reason_ru="Статистика скрыта настройками приватности",
            ))
            continue
        prof = bundle.profiles.get(m.user.id) or _MemberProfile(user_id=m.user.id)
        affinity, verdict, reason_ru = _score_member_match(
            prof, track=track, norm_ref=norm_ref, artist=artist, title=title,
            artist_ref=artist_ref, track_aids=track_aids, track_genres=track_genres, track_moods=track_moods,
        )
        matches.append(ExtTrackMatchMemberOut(
            telegram_id=m.telegram_id, hm_username=m.user.nd_username, linked=True,
            affinity=affinity, verdict=verdict, reason_ru=reason_ru,
        ))
    return ExtTrackMatchOut(ref=norm_ref, artist=artist, title=title, matches=matches)
