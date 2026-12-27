"""Tests for two-layer micro-genre taxonomy, MB/LB quality gate, and MuQ-MuLan audio k-NN propagator."""

from __future__ import annotations

import heapq
import math
import random
from collections import defaultdict
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db, genres, microgenre_knn, tag_taxonomy, tags
from app.mixes import embedder, sources
from app.models.artists import Artist, TrackArtist
from app.models.base import utcnow
from app.models.library import LibraryEvent, Track, TrackFile
from app.models.tags import Tag, TrackTag


def test_microgenre_taxonomy_membership_and_dual_mappings() -> None:
    expected_new = {
        "Мейдкор", "Пост-рок", "Брейккор", "Витч-хаус", "Евробит", "Дрим-поп",
        "Дарксинт", "Вейпорвейв", "Совьетвейв", "Дарквейв", "Металкор", "IDM",
        "Нейрофанк", "Джангл", "Ликвид-фанк", "Гэридж", "Хэппи-хардкор", "J-Core",
        "Диджикор", "Сигилкор", "Архивкор", "Хардвейв", "Дрифт-фонк", "Мемфис-рэп",
        "Рейдж-рэп", "Мат-рок", "Мидвест-эмо", "Блэкгейз", "Кьют-рок", "EBM", "Нью-рейв",
    }
    assert expected_new <= set(tag_taxonomy.CANONICAL_GENRES)
    assert tag_taxonomy.MICRO_GENRES <= set(tag_taxonomy.CANONICAL_GENRES)
    assert len(tag_taxonomy.MICRO_GENRES) == 20
    assert "embedder_knn" in tags.TRUSTED_GENRE_SOURCES

    cases: list[tuple[str, tuple[tag_taxonomy.TagTarget, ...]]] = [
        ("maidcore", (("genre", "Мейдкор"), ("genre", "Пост-рок"), ("genre", "Пост-панк"))),
        ("Мейдкор", (("genre", "Мейдкор"), ("genre", "Пост-рок"), ("genre", "Пост-панк"))),
        ("post-rock", (("genre", "Пост-рок"),)),
        ("post-metal", (("genre", "Пост-рок"), ("genre", "Метал"))),
        ("breakcore", (("genre", "Брейккор"), ("genre", "Брейкбит"))),
        ("witch house", (("genre", "Витч-хаус"), ("genre", "Электроника"), ("mood", "Мрачное"))),
        ("eurobeat", (("genre", "Евробит"), ("genre", "Электроника"), ("mood", "Энергичное"))),
        ("dream pop", (("genre", "Дрим-поп"), ("genre", "Инди"), ("mood", "Романтичное"))),
        ("darksynth", (("genre", "Дарксинт"), ("genre", "Синтвейв"))),
        ("vaporwave", (("genre", "Вейпорвейв"), ("genre", "Синтвейв"))),
        ("sovietwave", (("genre", "Совьетвейв"), ("genre", "Синтвейв"))),
        ("darkwave", (("genre", "Дарквейв"), ("genre", "Пост-панк"), ("genre", "Синтпоп"))),
        ("metalcore", (("genre", "Металкор"), ("genre", "Метал"), ("genre", "Хардкор"))),
        ("idm", (("genre", "IDM"), ("genre", "Электроника"))),
        ("neurofunk", (("genre", "Нейрофанк"), ("genre", "Драм-н-бэйс"))),
        ("footwork", (("genre", "Джангл"), ("genre", "Драм-н-бэйс"))),
        ("liquid funk", (("genre", "Ликвид-фанк"), ("genre", "Драм-н-бэйс"))),
        ("uk garage", (("genre", "Гэридж"), ("genre", "Хаус"))),
        ("future garage", (("genre", "Гэридж"), ("genre", "Дабстеп"), ("genre", "Электроника"))),
        ("happy hardcore", (("genre", "Хэппи-хардкор"), ("genre", "Хардстайл"))),
        ("j-core", (("genre", "J-Core"), ("genre", "Электроника"), ("context", "Азиатская"))),
        ("digicore", (("genre", "Диджикор"), ("genre", "Гиперпоп"))),
        ("sigilkore", (("genre", "Сигилкор"), ("genre", "Гиперпоп"), ("genre", "Трэп"))),
        ("archivecore", (("genre", "Архивкор"), ("genre", "Диджикор"), ("genre", "Гиперпоп"))),
        ("hardwave", (("genre", "Хардвейв"), ("genre", "Электроника"), ("genre", "Транс"))),
        ("drift phonk", (("genre", "Дрифт-фонк"), ("genre", "Фонк"))),
        ("memphis rap", (("genre", "Мемфис-рэп"), ("genre", "Хип-хоп"), ("genre", "Фонк"))),
        ("horrorcore", (("genre", "Мемфис-рэп"), ("genre", "Гангста-рэп"))),
        ("rage rap", (("genre", "Рейдж-рэп"), ("genre", "Трэп"), ("genre", "Хип-хоп"))),
        ("math rock", (("genre", "Мат-рок"), ("genre", "Рок"), ("genre", "Инди"))),
        ("midwest emo", (("genre", "Мидвест-эмо"), ("genre", "Эмо"), ("mood", "Грустное"))),
        ("blackgaze", (("genre", "Блэкгейз"), ("genre", "Шугейз"), ("genre", "Метал"))),
        ("cute rock", (("genre", "Кьют-рок"), ("genre", "Поп"), ("genre", "Рок"))),
        ("ebm", (("genre", "EBM"), ("genre", "Индастриал"), ("genre", "Электроника"))),
        ("electroclash", (("genre", "Нью-рейв"), ("genre", "Электроника"), ("mood", "Танцевальное"))),
    ]
    for raw, expected in cases:
        res = tag_taxonomy.resolve(raw)
        assert res.targets == expected and res.unknowns == (), raw

    # Release-only "Рок" is suppressed when a narrow subgenre like Мейдкор or Дрим-поп is present.
    targets, _ = tags.resolve_track_targets({"yandex": ["rusrock"], "musicbrainz": ["maidcore"]})
    assert ("genre", "Мейдкор") in targets
    assert ("genre", "Пост-рок") in targets
    assert ("genre", "Рок") not in targets


def test_mb_quality_gate_and_listenbrainz_parser() -> None:
    assert tag_taxonomy.is_trusted_mb_tag("maidcore", is_genre=False, count=1) is True
    assert tag_taxonomy.is_trusted_mb_tag("cute rock", is_genre=False, count=1) is True
    assert tag_taxonomy.is_trusted_mb_tag("ost", is_genre=False, count=1) is True
    assert tag_taxonomy.is_trusted_mb_tag("post-rock", is_genre=True, count=0) is True
    assert tag_taxonomy.is_trusted_mb_tag("brandnewgenre", is_genre=True, count=0) is True
    assert tag_taxonomy.is_trusted_mb_tag("brandnewgenre", is_genre=False, count=2) is True

    # Rejects junk, decades, nationalities/roles/trolls, and 1-vote unknown tags.
    assert tag_taxonomy.is_trusted_mb_tag("russian gothic", is_genre=False, count=1) is False
    assert tag_taxonomy.is_trusted_mb_tag("maidcore", is_genre=False, count=0) is False
    assert tag_taxonomy.is_trusted_mb_tag("1990s", is_genre=False, count=50) is False
    assert tag_taxonomy.is_trusted_mb_tag("2000s", is_genre=True, count=50) is False
    assert tag_taxonomy.is_trusted_mb_tag("russian", is_genre=True, count=99) is False
    assert tag_taxonomy.is_trusted_mb_tag("female vocalists", is_genre=False, count=20) is False
    assert tag_taxonomy.is_trusted_mb_tag("govno", is_genre=True, count=99) is False
    assert tag_taxonomy.is_trusted_mb_tag("seen live", is_genre=False, count=20) is False

    parsed = sources._parse_lb_artist_tags(
        {
            "tag": {
                "artist": [
                    {"tag": "russian", "count": 50},
                    {"tag": "2010s", "count": 30},
                    {"tag": "govno", "count": 10, "genre_mbid": "x"},
                    {"tag": "russian gothic", "count": 1},
                    {"tag": "maidcore", "count": 1},
                    {"tag": "post-rock", "count": 3, "genre_mbid": "g-1"},
                ]
            }
        },
        limit=14,
    )
    assert parsed == ["post-rock", "maidcore"]


def test_infer_knn_microgenres_rules_a_and_b() -> None:
    def vec(angle_rad: float, scale: float = 1.0) -> list[float]:
        return [scale * math.cos(angle_rad), scale * math.sin(angle_rad), 0.0]

    # Rule A: same primary artist with >=2 confirmed tracks and cos >= 0.80 (~<=0.64 rad)
    vectors = {
        1: vec(0.0, 2.0),  # unnormalized, confirmed Мейдкор, artist 10
        2: vec(0.05, 3.0),  # confirmed Мейдкор, artist 10
        3: vec(0.10),  # candidate, artist 10 -> cos ~ 0.995 >= 0.80 -> Rule A fires
        4: vec(1.20),  # candidate, artist 10 -> cos(1.15) ~ 0.40 < 0.80 -> Rule A must NOT fire
        # Rule B cluster near angle 2.0 rad: 3 confirmed Брейккор tracks with cos >= 0.88 (<=0.49 rad)
        10: vec(2.00),
        11: vec(2.02),
        12: vec(2.04),
        13: vec(2.01),  # candidate, artist 20 -> top-5 has 10,11,12 (3/5 >= 0.88) -> Rule B fires
        # Crowd-out test near angle 3.1 rad: 3 unconfirmed tracks closer than 3 confirmed Дрим-поп/Витч-хаус tracks
        20: vec(3.10),
        21: vec(3.105),
        22: vec(3.11),
        23: vec(3.15),  # confirmed Витч-хаус
        24: vec(3.16),  # confirmed Витч-хаус
        25: vec(3.17),  # confirmed Витч-хаус
        26: vec(3.102),  # candidate -> top-5 contains 20,21,22 (unconfirmed) + only 2 confirmed (23,24) -> NO!
    }
    confirmed = {
        1: {"Мейдкор"},
        2: {"Мейдкор"},
        10: {"Брейккор"},
        11: {"Брейккор"},
        12: {"Брейккор"},
        23: {"Витч-хаус"},
        24: {"Витч-хаус"},
        25: {"Витч-хаус"},
    }
    primary = {1: 10, 2: 10, 3: 10, 4: 10, 10: 99, 11: 98, 12: 97, 13: 20}
    got = microgenre_knn.infer_knn_microgenres(vectors, confirmed, primary, [3, 4, 13, 26])
    assert got == {3: ["Мейдкор"], 13: ["Брейккор"]}


def test_infer_knn_microgenres_prefilter_matches_brute_force() -> None:
    rng = random.Random(42)

    def rand_vec(base: list[float], jitter: float) -> list[float]:
        return [b + rng.uniform(-jitter, jitter) for b in base]

    # Build 60 dim-16 vectors around 3 tight clusters + distractors so Rule A, Rule B, and crowd-outs all occur.
    centers = [
        [1.0 if i == 0 else 0.0 for i in range(16)],
        [1.0 if i == 1 else 0.0 for i in range(16)],
        [1.0 if i == 2 else 0.0 for i in range(16)],
    ]
    all_vectors: dict[int, list[float]] = {}
    confirmed_by_track: dict[int, set[str]] = {}
    primary_artist: dict[int, int] = {}

    # 20 confirmed tracks across 4 micro-genres (including one with only 2 confirmed tracks < TOP_K_MIN_VOTES)
    for tid in range(1, 21):
        c_idx = (tid - 1) % 3
        all_vectors[tid] = rand_vec(centers[c_idx], 0.12 if tid <= 15 else 0.35)
        primary_artist[tid] = (tid - 1) % 5 + 1
        if tid <= 6:
            confirmed_by_track[tid] = {"Мейдкор"}
        elif tid <= 12:
            confirmed_by_track[tid] = {"Брейккор", "IDM"}
        elif tid <= 18:
            confirmed_by_track[tid] = {"Витч-хаус"}
        else:
            confirmed_by_track[tid] = {"Дарксинт"}  # only 2 confirmed tracks total

    # 15 unconfirmed distractors + 25 candidates across clusters and noise
    for tid in range(21, 36):
        all_vectors[tid] = rand_vec(centers[tid % 3], 0.08)
        primary_artist[tid] = 100 + tid
    candidate_ids = list(range(36, 61))
    for tid in candidate_ids:
        base = centers[tid % 3] if tid < 52 else [rng.uniform(-1.0, 1.0) for _ in range(16)]
        all_vectors[tid] = rand_vec(base, 0.15 if tid < 48 else 0.45)
        primary_artist[tid] = (tid % 7) + 1

    # Reference brute-force implementation without pre-filter
    def norm(v: list[float]) -> list[float]:
        s = math.sqrt(math.sumprod(v, v))
        return [x / s for x in v]

    normed = {tid: norm(v) for tid, v in all_vectors.items()}
    brute: dict[int, list[str]] = {}
    for cid in candidate_ids:
        vc = normed[cid]
        pred: set[str] = set()
        aid = primary_artist.get(cid)
        if aid is not None:
            for genre in {g for gs in confirmed_by_track.values() for g in gs}:
                refs = [
                    tid for tid, gs in confirmed_by_track.items()
                    if genre in gs and primary_artist.get(tid) == aid and tid != cid
                ]
                if len(refs) >= microgenre_knn.MIN_ARTIST_REFS and max(
                    math.sumprod(vc, normed[r]) for r in refs
                ) >= microgenre_knn.ARTIST_MIN_COS:
                    pred.add(genre)
        top5 = heapq.nlargest(
            microgenre_knn.TOP_K,
            ((math.sumprod(vc, vo), otid) for otid, vo in normed.items() if otid != cid),
        )
        votes: dict[str, int] = defaultdict(int)
        mcos: dict[str, float] = {}
        for cos, otid in top5:
            for g in confirmed_by_track.get(otid, ()):
                votes[g] += 1
                mcos[g] = max(mcos.get(g, -1.0), cos)
        for g, cnt in votes.items():
            if cnt >= microgenre_knn.TOP_K_MIN_VOTES and mcos[g] >= microgenre_knn.TOP_K_MIN_COS:
                pred.add(g)
        if pred:
            brute[cid] = sorted(pred)

    got_fast = microgenre_knn.infer_knn_microgenres(all_vectors, confirmed_by_track, primary_artist, candidate_ids)
    assert got_fast == brute
    assert len(got_fast) > 0


@pytest.mark.asyncio
async def test_genres_empty_mb_cache_expires_after_retry_and_scrubs_legacy_noise(
    hub_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    lb_calls: list[dict[str, str]] = []

    async def lfm_off() -> bool:
        return False

    async def fake_lb(pairs: dict[str, str], *, limit: int = 14) -> dict[str, list[str]]:
        assert limit == 14
        lb_calls.append(dict(pairs))
        return {"Пустой Артист": ["maidcore", "russian"]}

    async def fail_mb(artist: str, limit: int = 14) -> list[str]:
        return []

    monkeypatch.setattr(genres, "lastfm_configured", lfm_off)
    monkeypatch.setattr(genres, "listenbrainz_artist_tags_batch", fake_lb)
    monkeypatch.setattr(genres, "musicbrainz_artist_tags", fail_mb)

    db.init_engine()
    try:
        async with db.session_scope() as s:
            now = utcnow()
            # Artist checked 2 days ago with empty MB tags -> should NOT be treated as 30-day fresh!
            a_empty = Artist(name="Пустой Артист", genres_checked_at=now - timedelta(days=2), genre_sources={})
            # Artist checked 2 days ago WITH MB tags (including legacy "russian" noise) -> fresh, scrubbed on read.
            a_cached = Artist(
                name="Старый Кэш",
                genres_checked_at=now - timedelta(days=2),
                genre_sources={"musicbrainz": ["russian", "witch house", "1990s"]},
            )
            t1 = Track(artist="Пустой Артист", title="Трек 1", fingerprint="p|1")
            t2 = Track(artist="Старый Кэш", title="Трек 2", fingerprint="c|2")
            s.add_all([a_empty, a_cached, t1, t2])
            await s.flush()
            s.add_all([
                TrackArtist(track_id=t1.id, position=0, artist_id=a_empty.id),
                TrackArtist(track_id=t2.id, position=0, artist_id=a_cached.id),
            ])
            t1_id, t2_id = t1.id, t2.id

        assert await genres.enrich_batch() == 2
        assert lb_calls == [{"Пустой Артист": "Трек 1"}]

        async with db.session_scope() as s:
            row1 = await s.get(Track, t1_id)
            row2 = await s.get(Track, t2_id)
            assert row1 is not None and (row1.genre_sources or {}).get("musicbrainz") == ["maidcore"]
            assert row2 is not None and (row2.genre_sources or {}).get("musicbrainz") == ["witch house"]
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_microgenre_knn_propagate_once_db_integration(hub_env, monkeypatch: pytest.MonkeyPatch) -> None:
    vec_maid = [1.0, 0.0, 0.0]
    vec_far = [0.0, 1.0, 0.0]
    vectors_by_key: dict[str, list[float]] = {}

    class FakeEmbedder:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def vectors(self, keys: list[str]) -> dict[str, list[float]]:
            return {k: vectors_by_key[k] for k in keys if k in vectors_by_key}

    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", FakeEmbedder)

    db.init_engine()
    try:
        async with db.session_scope() as s:
            maid_artist = Artist(name="Ozoi the Maid")
            other_artist = Artist(name="Unknown Artist")
            s.add_all([maid_artist, other_artist])
            await s.flush()

            # Start with only 5 confirmed tracks (< 10 minimum -> must return 0).
            for i in range(5):
                t = Track(
                    artist="Yakui the Maid", title=f"Seed {i}", fingerprint=f"yakui|seed{i}",
                    genre_sources={"musicbrainz": ["maidcore"]},
                )
                s.add(t)
                await s.flush()
                nd = f"nd-seed-{i}"
                s.add(TrackFile(track_id=t.id, path=f"seed_{i}.mp3", uid=f"u-s-{i}", main=True, nd_song_id=nd))
                vectors_by_key[f"nd:{nd}"] = vec_maid

            # Candidate track (no spotify/musicbrainz) + track that already has spotify (must stay untouched).
            cand = Track(artist="Ozoi the Maid", title="Unlabeled", fingerprint="ozoi|unlabeled", genre_sources=None)
            has_sp = Track(
                artist="Ozoi the Maid", title="Has Spotify", fingerprint="ozoi|hassp",
                genre_sources={"spotify": ["rock"]},
            )
            s.add_all([cand, has_sp])
            await s.flush()
            s.add_all([
                TrackArtist(track_id=cand.id, position=0, artist_id=maid_artist.id),
                TrackArtist(track_id=has_sp.id, position=0, artist_id=maid_artist.id),
                TrackFile(track_id=cand.id, path="cand.mp3", uid="u-cand", main=True, nd_song_id="nd-cand"),
                TrackFile(track_id=has_sp.id, path="sp.mp3", uid="u-sp", main=True, nd_song_id="nd-sp"),
            ])
            vectors_by_key["nd:nd-cand"] = vec_maid
            vectors_by_key["nd:nd-sp"] = vec_maid
            cand_id, has_sp_id = cand.id, has_sp.id

        assert await microgenre_knn.propagate_once() == 0

        # Add 5 more confirmed tracks (reaching 10 total) plus a feedback-loop-only track (`embedder_knn` only).
        async with db.session_scope() as s:
            for i in range(5, 10):
                t = Track(
                    artist="Yakui the Maid", title=f"Seed {i}", fingerprint=f"yakui|seed{i}",
                    genre_sources={"lastfm": ["maidcore"]},
                )
                s.add(t)
                await s.flush()
                nd = f"nd-seed-{i}"
                s.add(TrackFile(track_id=t.id, path=f"seed_{i}.mp3", uid=f"u-s-{i}", main=True, nd_song_id=nd))
                vectors_by_key[f"nd:{nd}"] = vec_maid

            # Unrelated far track that only had embedder_knn + another close far candidate: must NOT seed!
            loop_tr = Track(
                artist="Unknown Artist", title="Far Seed", fingerprint="unk|far",
                genre_sources={"spotify": ["rock"], "embedder_knn": ["Витч-хаус"]},
            )
            far_cand = Track(
                artist="Unknown Artist 2", title="Far Cand", fingerprint="unk|farcand",
                genre_sources=None,
            )
            s.add_all([loop_tr, far_cand])
            await s.flush()
            s.add_all([
                TrackArtist(track_id=loop_tr.id, position=0, artist_id=other_artist.id),
                TrackFile(track_id=loop_tr.id, path="far.mp3", uid="u-far", main=True, nd_song_id="nd-far"),
                TrackFile(track_id=far_cand.id, path="farc.mp3", uid="u-farc", main=True, nd_song_id="nd-farc"),
            ])
            vectors_by_key["nd:nd-far"] = vec_far
            vectors_by_key["nd:nd-farc"] = vec_far
            far_cand_id = far_cand.id

        updated = await microgenre_knn.propagate_once()
        assert updated == 1
        # Idempotent on immediate re-run.
        assert await microgenre_knn.propagate_once() == 0

        async with db.session_scope() as s:
            cand_row = await s.get(Track, cand_id)
            sp_row = await s.get(Track, has_sp_id)
            far_cand_row = await s.get(Track, far_cand_id)
            assert cand_row is not None and (cand_row.genre_sources or {}).get("embedder_knn") == ["Мейдкор"]
            assert sp_row is not None and "embedder_knn" not in (sp_row.genre_sources or {})
            assert far_cand_row is not None and far_cand_row.genre_sources is None

            assigned = set((await s.execute(
                select(Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id)
                .where(TrackTag.track_id == cand_id, Tag.group == "genre")
            )).scalars())
            assert {"Мейдкор", "Пост-рок", "Пост-панк"} <= assigned

            events = list((await s.execute(
                select(LibraryEvent).where(
                    LibraryEvent.entity_type == "track",
                    LibraryEvent.entity_id == cand_id,
                    LibraryEvent.kind == "audio.knn_microgenre",
                )
            )).scalars())
            assert len(events) == 1
            assert events[0].actor_kind == "ai"
            assert events[0].actor_label == "MuQ-MuLan k-NN"
            assert events[0].diff_json == {"tags_added": ["Мейдкор"]}
    finally:
        await db.dispose()
