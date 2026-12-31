"""Tests for Phase 2 server performance optimizations and background schedule policy."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app import background_policy
from app.jobs import scan_schedule
from app.library import cards, probe
from app.net import Priority, _priority


def test_background_policy_windows() -> None:
    pol_24 = background_policy.BackgroundPolicy(mode="gentle_24_7", start_hour=1, end_hour=8)
    assert background_policy.is_active_now(pol_24, datetime(2026, 12, 15, 12, 0, tzinfo=UTC))

    # Window 01:00..08:00 in local timezone (default Europe/Moscow = UTC+3 or UTC in test env)
    pol_night = background_policy.BackgroundPolicy(mode="scheduled", start_hour=1, end_hour=8)
    tz = background_policy._tz()
    assert background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 1, 0, tzinfo=tz))
    assert background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 7, 59, tzinfo=tz))
    assert not background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 8, 0, tzinfo=tz))
    assert not background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 14, 30, tzinfo=tz))

    wait_s = background_policy.seconds_until_window(pol_night, datetime(2026, 12, 15, 23, 0, tzinfo=tz))
    assert 7190 <= wait_s <= 7210

    # Midnight wrap-around window: 23:00..06:00
    pol_wrap = background_policy.BackgroundPolicy(mode="scheduled", start_hour=23, end_hour=6)
    assert background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 23, 30, tzinfo=tz))
    assert background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 5, 59, tzinfo=tz))
    assert not background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 6, 0, tzinfo=tz))
    assert not background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 22, 59, tzinfo=tz))


def test_probe_yielding_caps_ffmpeg_threads_in_background() -> None:
    fg = probe.yielding("ffmpeg", "-i", "a.mp3", "-f", "null", "-")
    assert "-threads" not in fg

    tok = _priority.set(Priority(background=True))
    try:
        bg = probe.yielding("ffmpeg", "-i", "a.mp3", "-f", "null", "-")
        assert "-threads" in bg
        idx = bg.index("-threads")
        assert bg[idx + 1] == "1"
        assert "-filter_threads" in bg
    finally:
        _priority.reset(tok)


def test_cards_compute_stale_ids_pure_helper() -> None:
    song_a = {"id": "s1", "title": "Track A", "artist": "Art"}
    dig_a = cards._digest(song_a)
    rows = [
        (1, dig_a, "s1"),
        (2, "outdated-digest", "s1"),
        (3, None, None),
        (4, "old", None),
    ]
    stale = cards._compute_stale_ids(rows, {"s1": song_a})
    assert set(stale) == {2, 4}


def test_background_scan_delay_coalescing() -> None:
    assert scan_schedule.BACKGROUND_SCAN_DELAY_S >= 180


@pytest.mark.asyncio
async def test_background_policy_db_roundtrip(hub_env) -> None:
    from app import db

    background_policy.reset_cache()
    async with db.session_scope() as s:
        initial = await background_policy.read(s)
        assert initial.mode == "gentle_24_7"

        saved = await background_policy.save(s, mode="scheduled", start_hour=2, end_hour=7)
        assert saved == background_policy.BackgroundPolicy(mode="scheduled", start_hour=2, end_hour=7)

    background_policy.reset_cache()
    async with db.session_scope() as s:
        reloaded = await background_policy.read(s)
        assert reloaded == saved


def test_tray_summary_local_request_guard() -> None:
    from types import SimpleNamespace
    from app.api.system import _is_direct_local_request

    def req(host: str, client: str, headers: dict[str, str] | None = None):
        hdrs = {"host": host, **(headers or {})}
        return SimpleNamespace(headers=hdrs, client=SimpleNamespace(host=client))

    assert _is_direct_local_request(req("127.0.0.1:4381", "127.0.0.1"))
    assert _is_direct_local_request(req("localhost:4381", "172.18.0.1"))
    assert not _is_direct_local_request(req("127.0.0.1:4381", "127.0.0.1", {"x-forwarded-for": "1.2.3.4"}))
    assert not _is_direct_local_request(req("music.example.com", "172.18.0.1"))
    assert not _is_direct_local_request(req("127.0.0.1:4381", "8.8.8.8"))


def test_split_api_entrypoint_excludes_aiogram_and_keeps_ytdlp() -> None:
    """`app.api.main_api` must stay free of `aiogram` and `JOB_MODULES` while keeping `yt_dlp` for streaming."""
    import subprocess
    import sys

    code = (
        "import sys, app.api.main_api; "
        "assert 'aiogram' not in sys.modules, 'aiogram loaded in API'; "
        "assert 'app.telegram' not in sys.modules, 'app.telegram loaded in API'; "
        "assert 'app.telegram_chats' not in sys.modules, 'app.telegram_chats loaded in API'; "
        "assert 'app.jobs.downloads' not in sys.modules, 'JOB_MODULES loaded in API'; "
        "assert 'yt_dlp' in sys.modules, 'yt_dlp missing from API'; "
        "print('OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == "OK"


@pytest.mark.asyncio
async def test_telegram_proxy_forwards_and_handles_worker_unavailable(monkeypatch) -> None:
    import gzip

    import httpx
    import respx

    from app.api.main_api import create_api_app

    monkeypatch.setenv("HUB_WORKER_URL", "http://worker.internal:8080")
    app = create_api_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with respx.mock(assert_all_called=True) as mock:
            mock.get("http://worker.internal:8080/api/telegram").mock(
                return_value=httpx.Response(
                    200,
                    content=gzip.compress(b'{"configured": true, "ready": false}'),
                    headers=[
                        ("content-type", "application/json"),
                        ("content-encoding", "gzip"),
                        ("x-homemusic-hub", "1"),
                        ("set-cookie", "a=1; Path=/"),
                        ("set-cookie", "b=2; Path=/"),
                    ],
                )
            )
            r = await client.get("/api/telegram")
            assert r.status_code == 200 and r.json() == {"configured": True, "ready": False}
            assert r.headers.get_list("x-homemusic-hub") == ["1"]
            assert r.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"]
            assert "content-encoding" not in r.headers

            mock.post("http://worker.internal:8080/api/telegram/send").mock(
                side_effect=httpx.ConnectError("down")
            )
            r_err = await client.post("/api/telegram/send", json={"nd_song_id": "nd1"})
            assert r_err.status_code == 502

            mock.post("http://worker.internal:8080/api/ext/v1/social/send-track").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "sent_via_bot": True,
                        "queued": False,
                        "reason": None,
                        "ref": "lib:7",
                        "artist": "Кино",
                        "title": "Группа крови",
                    },
                )
            )
            r_ext = await client.post(
                "/api/ext/v1/social/send-track",
                headers={"Authorization": "Bearer hm_pat_testtoken"},
                json={"chat_id": -100123456, "ref": "lib:7"},
            )
            assert r_ext.status_code == 200
            assert r_ext.json()["sent_via_bot"] is True
            assert mock.calls[-1].request.headers.get("authorization") == "Bearer hm_pat_testtoken"


def test_lyrics_search_tsv_compiles_literal_yo_for_generic_plan_index_match() -> None:
    """`LYRICS_SEARCH_TSV` must embed `'ё'`/`'е'` as SQL literals so PostgreSQL generic plans use `ix_lyrics_search_text_tsv`."""
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from app.models.lyrics import LYRICS_SEARCH_TSV, Lyrics

    sql = str(select(Lyrics.track_id).where(LYRICS_SEARCH_TSV.is_not(None)).compile(dialect=postgresql.dialect()))
    assert "replace(lower(lyrics.search_text), 'ё', 'е')" in sql


def test_taste_math_get_track_registers_aliases_for_unindexed_downloads() -> None:
    from datetime import timedelta

    from app.mixes.taste_math import calculate_profile
    from app.mixes.taste_snapshot import SavedDownload, TasteSnapshot

    now = datetime(2026, 6, 1, 12, 0, 0)
    snap = TasteSnapshot(
        user_id=1,
        downloads=(
            SavedDownload(ref=None, nd_song_id="nd-99", at=now - timedelta(days=1)),
            SavedDownload(ref="dz:1", nd_song_id="nd-99", at=now - timedelta(hours=1)),
        ),
    )
    prof = calculate_profile(snap, now=now, timezone="UTC")
    assert prof.by_id.get("nd:nd-99") == "nd:nd-99"
    assert prof.by_id.get("dz:1") == "nd:nd-99"


def test_vocal_match_strips_hallucinations_once_per_classify(monkeypatch) -> None:
    from app.lyrics import vocal_math
    from app.tidy import vocal_match

    calls = 0
    real = vocal_math.strip_whisper_hallucinations

    def counting(lines: list[str]) -> list[str]:
        nonlocal calls
        calls += 1
        return real(lines)

    monkeypatch.setattr(vocal_math, "strip_whisper_hallucinations", counting)
    lyrics = [f"real lyric line number {i} with distinct words" for i in range(6)]
    whisper = ["Субтитры сделал DimaTorzok", *lyrics]
    bucket, score = vocal_match.classify_match(lyrics, whisper, vocal_ratio=0.5)
    assert bucket == "same" and score >= 0.9
    assert calls == 1


def test_release_links_album_index_matches_unindexed() -> None:
    from app.catalog import release_links
    from app.catalog.models import CatalogAlbum, CatalogTrack
    from app.library.artists import NOBODY_KNOWN

    album = CatalogAlbum(
        ref="sp:alb1", source="sp", id="alb1", title="Main Album", artist="Artist", record_type="album",
        tracks=[
            CatalogTrack(ref="sp:t1", source="sp", id="t1", title="First Song", artist="Artist",
                         duration_s=200, isrc="USRC17607839"),
            CatalogTrack(ref="sp:t2", source="sp", id="t2", title="Second Song", artist="Artist",
                         duration_s=180),
        ],
    )
    single = CatalogAlbum(
        ref="dz:s1", source="dz", id="s1", title="First Song", artist="Artist", record_type="single", nb_tracks=2,
        tracks=[
            CatalogTrack(ref="dz:x1", source="dz", id="x1", title="First Song", artist="Artist",
                         duration_s=200, isrc="USRC17607839"),
            CatalogTrack(ref="dz:x2", source="dz", id="x2", title="Second Song (Remix)", artist="Artist",
                         duration_s=210),
        ],
    )
    idx = release_links.AlbumIndex(album, NOBODY_KNOWN)
    plain = release_links.matches(album, single, NOBODY_KNOWN)
    indexed = release_links.matches(album, single, NOBODY_KNOWN, index=idx)
    assert plain == indexed and len(indexed) == 2 and indexed[1].label == "remix"
