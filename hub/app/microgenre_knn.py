"""Conservative audio k-NN micro-genre propagation using MuQ-MuLan track embeddings.

Propagates rare micro-genres (`tag_taxonomy.MICRO_GENRES`) ONLY from tracks with external
editorial/metadata confirmation (`EXTERNAL_SOURCES`) onto untagged library tracks lacking
Spotify and MusicBrainz genre records, requiring same-artist confirmation with an audio
similarity guard or >= 3/5 global top-5 consensus at high cosine similarity.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
import math
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import audit, tag_taxonomy, tags
from app.db import session_scope
from app.events import bus
from app.mixes import embedder
from app.models.artists import TrackArtist
from app.models.library import Track, TrackFile

log = logging.getLogger(__name__)

EXTERNAL_SOURCES = frozenset({
    "spotify", "musicbrainz", "deezer", "applemusic", "yandex", "hitmoz", "lastfm",
})

MIN_CONFIRMED_TRACKS = 10
MIN_ARTIST_REFS = 2
ARTIST_MIN_COS = 0.80
TOP_K = 5
TOP_K_MIN_VOTES = 3
TOP_K_MIN_COS = 0.88
VECTOR_CHUNK = 4000
INITIAL_DELAY_S = 45
POLL_INTERVAL_S = 1800
ERROR_DELAY_S = 300


def _normalize_vec(raw: Sequence[float]) -> list[float] | None:
    if not raw:
        return None
    norm_sq = math.sumprod(raw, raw)
    if not math.isfinite(norm_sq) or norm_sq <= 0.0:
        return None
    if abs(norm_sq - 1.0) <= 1e-6:
        return list(raw)
    inv = 1.0 / math.sqrt(norm_sq)
    return [float(x) * inv for x in raw]


def _extract_confirmed_microgenres(
    genre_sources: dict[str, list[str]] | None,
    db_aliases: dict[str, tuple[tag_taxonomy.TagTarget, ...]] | None = None,
) -> set[str]:
    confirmed: set[str] = set()
    for src, values in (genre_sources or {}).items():
        if src not in EXTERNAL_SOURCES or not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, str):
                continue
            for group, name in tag_taxonomy.resolve(raw, db_aliases).targets:
                if group == "genre" and name in tag_taxonomy.MICRO_GENRES:
                    confirmed.add(name)
    return confirmed


def infer_knn_microgenres(
    all_vectors: dict[int, list[float]],
    confirmed_by_track: dict[int, set[str]],
    primary_artist: dict[int, int],
    candidate_ids: list[int],
) -> dict[int, list[str]]:
    """Infer micro-genres for `candidate_ids` via same-artist audio guard or global top-5 consensus."""
    normed: dict[int, list[float]] = {}
    for tid, vec in all_vectors.items():
        if (nv := _normalize_vec(vec)) is not None:
            normed[tid] = nv

    artist_refs: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    genre_totals: dict[str, int] = defaultdict(int)
    for tid, genres in confirmed_by_track.items():
        if tid in normed and genres:
            for genre in genres:
                genre_totals[genre] += 1
            if (aid := primary_artist.get(tid)) is not None:
                for genre in genres:
                    artist_refs[aid][genre].append(tid)

    confirmed_vecs: list[tuple[int, list[float]]] = [
        (tid, normed[tid])
        for tid, genres in confirmed_by_track.items()
        if tid in normed and any(genre_totals[g] >= TOP_K_MIN_VOTES for g in genres)
    ]

    sumprod = math.sumprod
    nlargest = heapq.nlargest
    all_items = list(normed.items())
    results: dict[int, list[str]] = {}

    for cid in candidate_ids:
        vec_c = normed.get(cid)
        if vec_c is None:
            continue
        predicted: set[str] = set()

        # Rule A: same primary artist with >= 2 confirmed reference tracks and >= 0.80 max cosine.
        if (aid := primary_artist.get(cid)) is not None:
            for genre, ref_ids in artist_refs.get(aid, {}).items():
                if len(ref_ids) >= MIN_ARTIST_REFS and max(
                    (sumprod(vec_c, normed[rid]) for rid in ref_ids if rid != cid), default=-1.0
                ) >= ARTIST_MIN_COS:
                    predicted.add(genre)

        # Rule B: global top-5 neighbors across ALL embedded tracks, >= 3 votes and max cosine >= 0.88.
        if confirmed_vecs and any(
            rtid != cid and sumprod(vec_c, rvec) >= TOP_K_MIN_COS for rtid, rvec in confirmed_vecs
        ):
            top_neighbors = nlargest(
                TOP_K, ((sumprod(vec_c, vec_o), other_tid) for other_tid, vec_o in all_items if other_tid != cid)
            )
            vote_counts: dict[str, int] = defaultdict(int)
            max_cos: dict[str, float] = {}
            for cos, other_tid in top_neighbors:
                for genre in confirmed_by_track.get(other_tid, ()):
                    vote_counts[genre] += 1
                    if cos > max_cos.get(genre, -1.0):
                        max_cos[genre] = cos
            for genre, cnt in vote_counts.items():
                if cnt >= TOP_K_MIN_VOTES and max_cos.get(genre, -1.0) >= TOP_K_MIN_COS:
                    predicted.add(genre)

        if predicted:
            results[cid] = sorted(predicted)

    return results


async def propagate_once() -> int:
    """Run one conservative k-NN micro-genre propagation pass; returns number of updated tracks."""
    if not embedder.configured():
        return 0

    async with session_scope() as s:
        db_aliases = await tags.load_aliases(s)
        rows = (await s.execute(
            select(Track.id, TrackFile.nd_song_id, Track.genre_sources, TrackArtist.artist_id)
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
            .outerjoin(TrackArtist, (TrackArtist.track_id == Track.id) & (TrackArtist.position == 0))
            .where(TrackFile.nd_song_id.is_not(None))
        )).all()

    if not rows:
        return 0

    key_to_tid: dict[str, int] = {}
    confirmed_by_track: dict[int, set[str]] = {}
    primary_artist: dict[int, int] = {}
    candidate_ids: list[int] = []
    for tid, nd_id, genre_sources, artist_id in rows:
        if not isinstance(nd_id, str) or not nd_id:
            continue
        key_to_tid[embedder.song_key(nd_id)] = tid
        if artist_id is not None:
            primary_artist[tid] = artist_id
        gs = genre_sources if isinstance(genre_sources, dict) else {}
        if confirmed := _extract_confirmed_microgenres(gs, db_aliases):
            confirmed_by_track[tid] = confirmed
        elif "spotify" not in gs and "musicbrainz" not in gs:
            candidate_ids.append(tid)

    if len(confirmed_by_track) < MIN_CONFIRMED_TRACKS or not candidate_ids:
        return 0

    keys = list(key_to_tid)
    raw_vectors: dict[str, list[float]] = {}
    async with embedder.EmbedderClient() as client:
        for i in range(0, len(keys), VECTOR_CHUNK):
            raw_vectors.update(await client.vectors(keys[i:i + VECTOR_CHUNK]))

    all_vectors: dict[int, list[float]] = {}
    for key, vec in raw_vectors.items():
        if (tid := key_to_tid.get(key)) is not None and (normed := _normalize_vec(vec)) is not None:
            all_vectors[tid] = normed

    if sum(1 for tid in confirmed_by_track if tid in all_vectors) < MIN_CONFIRMED_TRACKS:
        return 0
    active_candidates = [cid for cid in candidate_ids if cid in all_vectors]
    if not active_candidates:
        return 0

    predictions = await asyncio.to_thread(
        infer_knn_microgenres, all_vectors, confirmed_by_track, primary_artist, active_candidates
    )

    changed: list[int] = []
    async with session_scope() as s:
        current = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(active_candidates)))}
        for tid in active_candidates:
            if (track := current.get(tid)) is None:
                continue
            inferred = predictions.get(tid, [])
            old_sources = dict(track.genre_sources or {})
            new_sources = dict(old_sources)
            if inferred:
                new_sources["embedder_knn"] = inferred
            else:
                new_sources.pop("embedder_knn", None)
            if new_sources != old_sources:
                was = list(old_sources.get("embedder_knn") or [])
                track.genre_sources = new_sources or None
                changed.append(track.id)
                added = [x for x in inferred if x not in was]
                removed = [x for x in was if x not in inferred]
                if added or removed:
                    diff: dict[str, object] = {}
                    if added:
                        diff["tags_added"] = added
                    if removed:
                        diff["tags_removed"] = removed
                    audit.record(
                        s, "track", track.id, category="tags", kind="audio.knn_microgenre", diff=diff,
                        reason="Микрожанр определён по звуковому соседству",
                        actor_kind="ai", actor_label="MuQ-MuLan k-NN",
                    )
        if changed:
            await s.flush()
            await tags.sync(s, changed)

    if changed:
        bus.broadcast("genres", {})
    return len(changed)


async def loop() -> None:
    """Background worker loop propagating rare micro-genres via MuQ-MuLan audio k-NN."""
    await asyncio.sleep(INITIAL_DELAY_S)
    down_logged = False
    while True:
        delay = POLL_INTERVAL_S
        try:
            await propagate_once()
            down_logged = False
        except embedder.EmbedderDown as e:
            if not down_logged:
                log.info("microgenre-knn: embedder unavailable (%s); will retry later", e)
                down_logged = True
            delay = ERROR_DELAY_S
        except (OSError, RuntimeError, ValueError, SQLAlchemyError):
            log.exception("microgenre k-NN propagation failed")
            delay = ERROR_DELAY_S
        await asyncio.sleep(delay)
