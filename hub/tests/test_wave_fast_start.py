from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.catalog.models import CatalogTrack
from app.db import dispose, init_engine, session_scope
from app.mixes import build, candidates, sources, taste_build, wave, wave_sources
from app.mixes.taste import TasteTrack
from app.models.accounts import User
from app.models.library import Track, TrackFile
from app.models.plays import Dislike, PlayEvent


def _track(n: int) -> CatalogTrack:
    return CatalogTrack(
        ref=f"dz:{n}", source="dz", id=str(n), title=f"Track {n}",
        artist=f"Artist {n}", artists=[f"Artist {n}"], duration_s=180,
    )


async def test_two_stage_by_seeds_interleaves_and_defers_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    s1 = TasteTrack(key="dz:1", ref="dz:1", artist="A", title="One")
    s2 = TasteTrack(key="dz:2", ref="dz:2", artist="B", title="Two")

    async def fake_fetch(t: TasteTrack) -> list[sources.Hit]:
        prefix = "a" if t.artist == "A" else "b"
        return [sources.Hit(artist=f"{prefix}{i}", title=f"Song {i}", source_id=f"{prefix}{i}") for i in range(4)]

    batches: list[list[str]] = []

    async def fake_resolve(_src: str, hits: list[sources.Hit]) -> list[CatalogTrack | None]:
        batches.append([h.source_id or "" for h in hits])
        return [_track(100 + i) for i, _ in enumerate(hits)]

    monkeypatch.setattr(wave_sources, "resolve_hits", fake_resolve)
    tails: list[tuple[str, Callable[[], Awaitable[list[build.GenResult]]]]] = []
    head = await wave_sources.two_stage_by_seeds(
        "ytm_radio", [s1, s2], fake_fetch, "ytm", head_limit=4,
        on_tail=lambda name, fn: tails.append((name, fn)),
    )
    assert len(head) == 4
    assert batches[0] == ["a0", "b0", "a1", "b1"]
    assert len(tails) == 1 and tails[0][0] == "ytm_radio"
    tail_res = await tails[0][1]()
    assert batches[1] == ["a2", "b2", "a3", "b3"]
    assert tail_res[0].name == "ytm_radio" and len(tail_res[0].tracks) == 4


@pytest.fixture
async def wave_db(hub_env, db_url: str):
    init_engine(db_url)
    try:
        yield
    finally:
        await dispose()


async def test_link_library_skips_annotate_for_verified_local_nd_and_falls_back(wave_db, monkeypatch: pytest.MonkeyPatch) -> None:
    async with session_scope() as s:
        t = Track(title="Local", artist="Artist", ref="dz:701", fingerprint="fp-local-701", duration_s=180, path="a/b.mp3")
        s.add(t)
        await s.flush()
        s.add(TrackFile(track_id=t.id, uid="uid-701", path="a/b.mp3", nd_song_id="nd-701", main=True))
        await s.flush()
        tid = t.id

    called: list[str] = []

    async def spy_annotate(_s, tracks, *_a, **_kw):
        called.extend(tr.ref for tr in tracks)
        return [SimpleNamespace(owned=False, nd_song_id=None, library_track_id=None) for _ in tracks]

    monkeypatch.setattr(build, "annotate_tracks", spy_annotate)
    c_local = candidates.Cand(track=_track(701), nd_song_id="nd-701")
    c_stale = candidates.Cand(track=_track(702), nd_song_id="nd-missing")
    pool = {c_local.track.ref: c_local, c_stale.track.ref: c_stale}
    await build.link_library(pool)

    assert c_local.nd_song_id == "nd-701" and c_local.library_track_id == tid
    assert c_stale.nd_song_id is None
    assert called == ["dz:702"]


async def test_build_cached_profile_hits_cache_ignores_progress_and_busts_on_dislike(
    wave_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    taste_build.clear_profile_cache()
    async with session_scope() as s:
        u = User(nd_username="cache_tester", nd_password_enc="enc", role="user")
        s.add(u)
        await s.flush()
        uid = u.id

    calls = 0
    orig = taste_build.build_profile

    async def counting_build(s, user, **kw):
        nonlocal calls
        calls += 1
        return await orig(s, user, **kw)

    monkeypatch.setattr(taste_build, "build_profile", counting_build)
    async with session_scope() as s:
        user = await s.get(User, uid)
        assert user is not None
        p1, _ = await taste_build.build_cached_profile(s, user, model="v1")
        p2, _ = await taste_build.build_cached_profile(s, user, model="v1")
    assert calls == 1 and p1 == p2 and p1 is not p2

    # Progress checkpoints must not invalidate the cached taste profile.
    async with session_scope() as s:
        s.add(PlayEvent(
            user_id=uid, event_id="prog-1", ts=datetime(2026, 12, 22, 10, 0),
            kind="progress", client="pwa", playback_id="pb1", device_id="d1", listened_ms=15000,
        ))
    async with session_scope() as s:
        user = await s.get(User, uid)
        assert user is not None
        p3, _ = await taste_build.build_cached_profile(s, user, model="v1")
    assert calls == 1 and p3 == p1 and p3 is not p1

    # Adding a dislike must immediately bust the cache.
    async with session_scope() as s:
        s.add(Dislike(user_id=uid, ref="dz:999", artist="Bad", title="Song", source="pwa"))
    async with session_scope() as s:
        user = await s.get(User, uid)
        assert user is not None
        p4, _ = await taste_build.build_cached_profile(s, user, model="v1")
    assert calls == 2 and p4 is not p1


async def test_schedule_clear_old_is_throttled(wave_db, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = 0

    async def fake_clear(_s) -> int:
        nonlocal ran
        ran += 1
        return 0

    monkeypatch.setattr(wave, "clear_old", fake_clear)
    monkeypatch.setattr(wave, "_last_clear_at", 0.0)
    monkeypatch.setattr(wave, "_clear_task", None)

    wave._schedule_clear_old()
    wave._schedule_clear_old()
    if wave._clear_task is not None:
        await wave._clear_task
    assert ran == 1


async def test_resolve_hits_global_semaphore_caps_cross_generator_burst(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.mixes import resolve
    from app.mixes.sources import Hit

    active = 0
    peak = 0

    async def fake_resolve_hit(source: str, hit: Hit):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return _track(int(hit.source_id or "1"))

    monkeypatch.setattr(resolve, "resolve_hit", fake_resolve_hit)
    batches = [
        [Hit(artist=f"A{g}_{i}", title=f"T{g}_{i}", source_id=str(g * 100 + i + 1)) for i in range(8)]
        for g in range(6)
    ]
    results = await asyncio.gather(*(resolve.resolve_hits(f"src{idx}", b) for idx, b in enumerate(batches)))
    assert len(results) == 6
    assert all(len(r) == 8 for r in results)
    assert peak <= resolve.GLOBAL_PARALLEL

