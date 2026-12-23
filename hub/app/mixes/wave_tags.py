"""Tag affinity, Genre x Mood compatibility, Last.fm audience overlap, and soft era scoring for Wave v2."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import tag_taxonomy, tags
from app.matching.search_keys import fold_text
from app.mixes import sources
from app.mixes.taste import artist_key
from app.models.artists import Artist, ArtistName
from app.models.tags import Tag, TagMark, TrackTag

if TYPE_CHECKING:
    from app.mixes.candidates import Cand

log = logging.getLogger(__name__)

SCORING_TAG_GROUPS = ("genre", "mood")
MACRO_ANTI_GENRES = frozenset({"Поп", "Эстрада", "Шансон"})
UMBRELLA_SKIP_GENRES = frozenset({"Рок", "Хип-хоп", "Поп"})
COARSER_GENS = frozenset({"deezer_radio", "similar_artists", "yandex_wave"})

MOOD_CONFLICTS: tuple[frozenset[str], ...] = (
    frozenset({"Танцевальное", "Грустное"}),
    frozenset({"Танцевальное", "Мрачное"}),
    frozenset({"Светлое", "Грустное"}),
    frozenset({"Светлое", "Мрачное"}),
    frozenset({"Спокойное", "Агрессивное"}),
    frozenset({"Спокойное", "Энергичное"}),
)

TAG_PROFILE_WEIGHT = 0.20
TAG_SESSION_POS_WEIGHT = 0.25
SKIP_TAG_PENALTY = 0.35
PAIR_MATCH_BONUS = 0.25
PAIR_CONFLICT_PENALTY = 0.35
ANTI_MACRO_PENALTY = 0.45
NO_MATCH_PENALTY = 0.35
MATCH_BONUS = 0.25

ERA_MODERN_YEAR = 2018
ERA_OLD_YEAR = 2012
ERA_MIN_RANK = 200_000
ERA_MAX_PENALTY = 0.40

FILTER_YES_BONUS = 0.65
FILTER_NO_PENALTY = 1.5
FILTER_MISS_PENALTY = 0.35
TAG_FILTER_MAX = 20


def validate_tag_filter(raw: Mapping[str, str] | None) -> dict[str, TagMark]:
    """Validate canonical `genre:<name>` / `mood:<name>` keys mapped to `yes`/`no` (`TagMark`)."""
    if not raw:
        return {}
    if len(raw) > TAG_FILTER_MAX:
        raise ValueError(f"Максимум {TAG_FILTER_MAX} фильтров тегов")
    out: dict[str, TagMark] = {}
    for key, mark in raw.items():
        if mark == "yes":
            typed_mark: TagMark = "yes"
        elif mark == "no":
            typed_mark = "no"
        else:
            raise ValueError(f"Недопустимое значение фильтра: {mark}")
        group, sep, name = key.partition(":")
        if sep != ":" or group not in SCORING_TAG_GROUPS:
            raise ValueError(f"Допустимы только теги genre: и mood: ({key})")
        canon = tag_taxonomy.canonical_name(group, name)
        if canon is None:
            raise ValueError(f"Неизвестный канонический тег: {key}")
        out[encode_tag(*canon)] = typed_mark
    return out


def filter_adjustment(cand_tags: Sequence[str] | Iterable[str], tag_filter: dict[str, str] | None) -> float:
    """Apply explicit user `TagMark` (`yes` / `no`) chips from the Wave header."""
    if not tag_filter:
        return 0.0
    tag_set = set(cand_tags)
    genres, moods = split_tags(tag_set)
    delta = 0.0
    for key, mark in tag_filter.items():
        if mark == "no" and key in tag_set:
            delta -= FILTER_NO_PENALTY
    for group, present in (("genre", genres), ("mood", moods)):
        wanted = {k.split(":", 1)[1] for k, m in tag_filter.items() if m == "yes" and k.startswith(f"{group}:")}
        if not wanted or not present:
            continue
        if present & wanted:
            delta += FILTER_YES_BONUS
        else:
            delta -= FILTER_MISS_PENALTY
    return delta


def encode_tag(group: str, name: str) -> str:
    return f"{group}:{name}"


def split_tags(items: Iterable[str]) -> tuple[set[str], set[str]]:
    genres: set[str] = set()
    moods: set[str] = set()
    for raw in items:
        if raw.startswith("genre:"):
            genres.add(raw[6:])
        elif raw.startswith("mood:"):
            moods.add(raw[5:])
    return genres, moods


def skip_tags(items: Iterable[str]) -> set[str]:
    """Tags penalized on an early skip/dislike: drops umbrella genres when a narrower subgenre is present."""
    genres, moods = split_tags(items)
    narrow = genres - UMBRELLA_SKIP_GENRES
    keep_genres = narrow if narrow else genres
    return {*(encode_tag("genre", g) for g in keep_genres), *(encode_tag("mood", m) for m in moods)}


def pairs_of(items: Iterable[str]) -> set[str]:
    genres, moods = split_tags(items)
    return {f"{g}|{m}" for g in genres for m in moods}


def moods_conflict(a: str, b: str) -> bool:
    return a != b and frozenset({a, b}) in MOOD_CONFLICTS


def tag_adjustment(
    cand_tags: Sequence[str] | Iterable[str],
    *,
    familiar: bool,
    profile_tag_weights: dict[str, float] | None = None,
    profile_pair_weights: dict[str, float] | None = None,
    anti_macro_genres: set[str] | frozenset[str] = frozenset(),
    session_pos_tags: dict[str, float] | None = None,
    session_neg_tags: dict[str, float] | None = None,
    session_pos_pairs: dict[str, float] | None = None,
    session_neg_pairs: dict[str, float] | None = None,
    session_pos_moods_by_genre: dict[str, list[str]] | None = None,
) -> float:
    """Compute bounded v2 tag, Genre x Mood, early-skip anti-tag, and pure macro-genre adjustments."""
    tag_list = list(dict.fromkeys(cand_tags))
    if not tag_list:
        return 0.0
    genres, moods = split_tags(tag_list)
    pairs = {f"{g}|{m}" for g in genres for m in moods}
    delta = 0.0

    if profile_tag_weights:
        vals = [profile_tag_weights[t] for t in tag_list if t in profile_tag_weights]
        if vals:
            delta += TAG_PROFILE_WEIGHT * (sum(vals) / len(vals))
    if profile_pair_weights and pairs:
        pvals = [profile_pair_weights[p] for p in pairs if p in profile_pair_weights]
        if pvals:
            delta += 0.15 * (sum(pvals) / len(pvals))

    if session_pos_tags:
        p_hits = [session_pos_tags[t] for t in tag_list if session_pos_tags.get(t, 0.0) > 0]
        if p_hits:
            delta += TAG_SESSION_POS_WEIGHT * min(1.0, sum(p_hits) / len(p_hits))

    if session_neg_tags:
        # Penalize narrow tags from early skips / dislikes even with no audio vectors.
        n_keys = skip_tags(tag_list)
        neg_hits = sum(session_neg_tags.get(t, 0.0) for t in n_keys if session_neg_tags.get(t, 0.0) > 0)
        if neg_hits > 0:
            delta -= SKIP_TAG_PENALTY * min(2.0, neg_hits)

    if session_pos_pairs and pairs:
        if any(session_pos_pairs.get(p, 0.0) > 0 for p in pairs):
            delta += PAIR_MATCH_BONUS
    if session_neg_pairs and pairs:
        neg_pair = max((session_neg_pairs.get(p, 0.0) for p in pairs), default=0.0)
        if neg_pair > 0:
            delta -= PAIR_CONFLICT_PENALTY * min(1.5, neg_pair)

    if moods and genres:
        # Genre x Mood mismatch: first prefer per-genre active moods; otherwise compare against session positive moods.
        conflicted = False
        if session_pos_moods_by_genre:
            for g in genres:
                active = set(session_pos_moods_by_genre.get(g) or ())
                if active and not (active & moods) and any(moods_conflict(m, am) for m in moods for am in active):
                    conflicted = True
                    break
        if not conflicted and session_pos_tags:
            _, session_moods = split_tags(k for k, w in session_pos_tags.items() if w > 0)
            if session_moods and not (session_moods & moods) and any(
                moods_conflict(m, sm) for m in moods for sm in session_moods
            ):
                conflicted = True
        if conflicted:
            delta -= PAIR_CONFLICT_PENALTY

    if not familiar and genres and anti_macro_genres and genres <= anti_macro_genres:
        delta -= ANTI_MACRO_PENALTY

    return delta


def audience_adjustment(gens: dict[str, int], artist_match: float | None) -> float:
    """Reward or penalize candidates coming solely from coarse radios using Last.fm listener overlap `match`."""
    if artist_match is None or not gens:
        return 0.0
    if set(gens) <= COARSER_GENS:
        if artist_match <= 0.0:
            return -NO_MATCH_PENALTY
        return MATCH_BONUS * min(1.0, artist_match)
    return 0.0


def era_penalty(
    release_date: date | int | None,
    target_year: float | None,
    rank: int | None,
    *,
    seed_year: int | None = None,
) -> float:
    """Soft penalty for old mainstream radio hits when the listener/session vibe is modern and date is known."""
    if release_date is None:
        return 0.0
    ref_year = float(seed_year) if seed_year is not None else target_year
    if ref_year is None or ref_year < ERA_MODERN_YEAR:
        return 0.0
    year = release_date if isinstance(release_date, int) else release_date.year
    if year <= ERA_OLD_YEAR and rank is not None and rank >= ERA_MIN_RANK:
        pop = min(1.0, math.log10(rank + 1) / 6.0)
        return min(ERA_MAX_PENALTY, 0.25 + 0.15 * pop)
    return 0.0


async def load_candidate_tags(s: AsyncSession, cands: Sequence[Cand]) -> dict[str, tuple[str, ...]]:
    """Resolve canonical `(genre:..., mood:...)` tags for candidates from `track_tags` and cached `artists`."""
    out: dict[str, tuple[str, ...]] = {}
    if not cands:
        return out
    lib_ids = sorted({c.library_track_id for c in cands if c.library_track_id is not None})
    by_lib: dict[int, set[str]] = {}
    for i in range(0, len(lib_ids), 400):
        part = lib_ids[i:i + 400]
        for tid, group, name in (await s.execute(
            select(TrackTag.track_id, Tag.group, Tag.name)
            .join(Tag, Tag.id == TrackTag.tag_id)
            .where(TrackTag.track_id.in_(part), Tag.group.in_(SCORING_TAG_GROUPS), Tag.user_id.is_(None))
        )).all():
            by_lib.setdefault(tid, set()).add(encode_tag(group, name))

    missing_artists: set[str] = set()
    for c in cands:
        if c.library_track_id is not None and (found := by_lib.get(c.library_track_id)):
            out[c.track.ref] = tuple(sorted(found))
        elif c.track.artist:
            missing_artists.add(fold_text(c.track.artist))

    if not missing_artists:
        return out

    db_aliases = await tags.load_aliases(s)
    artist_sources: dict[str, dict[str, list[str]]] = {}
    folded_list = sorted(missing_artists)
    for i in range(0, len(folded_list), 400):
        part = folded_list[i:i + 400]
        for folded, gs in (await s.execute(
            select(Artist.folded, Artist.genre_sources)
            .where(Artist.folded.in_(part), Artist.genre_sources.is_not(None))
        )).all():
            if isinstance(gs, dict):
                artist_sources.setdefault(folded, gs)
        still = [f for f in part if f not in artist_sources]
        if still:
            for folded, gs in (await s.execute(
                select(ArtistName.folded, Artist.genre_sources)
                .join(Artist, Artist.id == ArtistName.artist_id)
                .where(ArtistName.folded.in_(still), Artist.genre_sources.is_not(None))
            )).all():
                if isinstance(gs, dict):
                    artist_sources.setdefault(folded, gs)

    for c in cands:
        if c.track.ref in out or not c.track.artist:
            continue
        gs = artist_sources.get(fold_text(c.track.artist))
        if not gs:
            continue
        targets, _ = tags.resolve_track_targets(gs, db_aliases)
        encoded = sorted(encode_tag(g, n) for g, n in targets if g in SCORING_TAG_GROUPS)
        if encoded:
            out[c.track.ref] = tuple(encoded)
    return out


async def load_artist_match(
    seed_artists: Sequence[str], *, limit: int = 30, seed_titles: dict[str, str] | None = None
) -> dict[str, float] | None:
    """Build `{artist_key: max_match}` from Last.fm `artist.getSimilar` or free ListenBrainz Labs fallback.

    Returns `None` when no source yields matches (so obscure artists are not falsely penalized).
    """
    unique = list(dict.fromkeys(a.strip() for a in seed_artists if a and a.strip()))[:4]
    if not unique:
        return None
    lfm_on = await sources.lastfm_configured()

    async def _fetch_one(name: str) -> list[tuple[str, float]] | None:
        near: list[tuple[str, float]] | None = None
        if lfm_on:
            try:
                near = await sources.lastfm_near_artists(name, limit=limit)
            except sources.SourceDown as e:
                log.debug("wave_tags: lastfm_near_artists(%s) failed: %r", name, e)
        if near is None:
            sample_title = (seed_titles or {}).get(name)
            try:
                near = (
                    await sources.listenbrainz_near_artists(name, limit=limit, title=sample_title)
                    if sample_title
                    else await sources.listenbrainz_near_artists(name, limit=limit)
                )
            except sources.SourceDown as e:
                log.debug("wave_tags: listenbrainz_near_artists(%s) failed: %r", name, e)
                return None
        return near

    results = await asyncio.gather(*(_fetch_one(name) for name in unique))
    out: dict[str, float] = {}
    ok = 0
    for name, near in zip(unique, results, strict=True):
        if not near:
            continue
        ok += 1
        sk = artist_key(name)
        if sk:
            out[sk] = 1.0
        for other, match in near:
            k = artist_key(other)
            if k and match > out.get(k, 0.0):
                out[k] = float(match)
    return out if ok else None


__all__ = [
    "ANTI_MACRO_PENALTY",
    "COARSER_GENS",
    "ERA_MAX_PENALTY",
    "ERA_MIN_RANK",
    "ERA_MODERN_YEAR",
    "ERA_OLD_YEAR",
    "FILTER_MISS_PENALTY",
    "FILTER_NO_PENALTY",
    "FILTER_YES_BONUS",
    "MACRO_ANTI_GENRES",
    "MATCH_BONUS",
    "MOOD_CONFLICTS",
    "NO_MATCH_PENALTY",
    "PAIR_CONFLICT_PENALTY",
    "PAIR_MATCH_BONUS",
    "SKIP_TAG_PENALTY",
    "TAG_PROFILE_WEIGHT",
    "TAG_SESSION_POS_WEIGHT",
    "audience_adjustment",
    "encode_tag",
    "era_penalty",
    "filter_adjustment",
    "load_artist_match",
    "load_candidate_tags",
    "moods_conflict",
    "pairs_of",
    "skip_tags",
    "split_tags",
    "tag_adjustment",
    "validate_tag_filter",
]
