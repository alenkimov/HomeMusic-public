"""Regression tests for free MusicBrainz artist tags and ListenBrainz Labs similar-artists fallback."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import respx

from app import db, genres, tags
from app.catalog.models import CatalogArtist
from app.catalog.musicbrainz import MusicBrainzClient, MusicBrainzError
from app.config import CatalogCfg
from app.mixes import build, sources, wave_tags
from app.mixes.sources import SourceDown
from app.mixes.taste import Profile, artist_key
from app.models.artists import Artist, TrackArtist
from app.models.library import Track
from app.models.tags import Tag, TrackTag
from app.services import svc

NOW = datetime(2026, 12, 22, 12, 0)


@pytest.mark.asyncio
async def test_musicbrainz_find_artist_mbid_picks_highest_score_exact_match() -> None:
    client = MusicBrainzClient(CatalogCfg())

    async def fake_search(entity: str, query: str, limit: int):
        assert entity == "artist" and limit == 5
        return {
            "artists": [
                {"id": "mb-partial", "name": "Автоспорт Live", "score": 100},
                {"id": "mb-low", "name": "Автоспорт", "score": 65},
                {"id": "mb-best", "name": "автоспорт", "score": 98},
            ]
        }

    async def no_cache(key, ttl, produce):
        return await produce()

    with patch.object(client, "_search", AsyncMock(side_effect=fake_search)), patch(
        "app.catalog.musicbrainz.cached", no_cache
    ):
        assert await client.find_artist_mbid("Автоспорт") == "mb-best"
        assert await client.find_artist_mbid("Неизвестный") is None
    await client.aclose()


@pytest.mark.asyncio
async def test_musicbrainz_artist_tags_prioritizes_genres_and_deduplicates() -> None:
    client = MusicBrainzClient(CatalogCfg())

    async def fake_get(path: str, params: dict):
        assert path == "artist/mb-1" and params == {"inc": "tags+genres"}
        return {
            "genres": [
                {"name": "post-punk", "count": 2},
                {"name": "shoegaze", "count": 5},
                {"name": "bad-neg", "count": -1},
            ],
            "tags": [
                {"name": "Shoegaze", "count": 10},
                {"name": "russian indie", "count": 9},
                {"name": "seen live", "count": 15},
            ],
        }

    async def no_cache(key, ttl, produce):
        return await produce()

    with patch.object(client, "_get", AsyncMock(side_effect=fake_get)), patch(
        "app.catalog.musicbrainz.cached", no_cache
    ):
        got = await client.artist_tags("mb-1", limit=4)
    # "seen live" is junk and intentionally dropped by tag_taxonomy.is_trusted_mb_tag.
    assert got == ["shoegaze", "post-punk", "russian indie"]
    await client.aclose()


@pytest.mark.asyncio
async def test_musicbrainz_artist_tags_source_wrapper_and_error(hub_env, monkeypatch: pytest.MonkeyPatch) -> None:
    db.init_engine()
    try:
        monkeypatch.setattr(svc, "musicbrainz", None)
        assert await sources.musicbrainz_artist_tags("Автоспорт") == []

        fake_mb = SimpleNamespace(
            find_artist_mbid=AsyncMock(return_value="mb-1"),
            artist_tags=AsyncMock(return_value=["shoegaze", "russian indie"]),
        )
        monkeypatch.setattr(svc, "musicbrainz", fake_mb)
        assert await sources.musicbrainz_artist_tags("Автоспорт", limit=5) == ["shoegaze", "russian indie"]
        fake_mb.find_artist_mbid.assert_awaited_once_with("Автоспорт")

        fake_mb_err = SimpleNamespace(
            find_artist_mbid=AsyncMock(side_effect=MusicBrainzError("503 busy")),
            artist_tags=AsyncMock(),
        )
        monkeypatch.setattr(svc, "musicbrainz", fake_mb_err)
        with pytest.raises(SourceDown, match="MusicBrainz"):
            await sources.musicbrainz_artist_tags("Другой")
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_listenbrainz_near_artists_normalizes_caches_and_handles_errors(
    hub_env, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    db.init_engine()
    try:
        monkeypatch.setattr(sources, "LISTENBRAINZ_LABS_RATE", 0)
        fake_mb = SimpleNamespace(find_artist_mbid=AsyncMock(return_value="seed-mbid"))
        monkeypatch.setattr(svc, "musicbrainz", fake_mb)

        route = respx_mock.get(sources.LISTENBRAINZ_LABS_URL).respond(
            json=[
                {"artist_mbid": "seed-mbid", "name": "Автоспорт", "score": 999},
                {"artist_mbid": "mb-a", "name": "Буерак", "score": 80},
                {"artist_mbid": "mb-b", "name": "Дурной Вкус", "score": 40},
                {"artist_mbid": "mb-c", "name": "Нулевой", "score": 0},
            ]
        )

        near = await sources.listenbrainz_near_artists("Автоспорт", limit=10)
        assert near == [("Буерак", 1.0), ("Дурной Вкус", 0.5)]
        params = route.calls.last.request.url.params
        assert params["artist_mbids"] == "seed-mbid"
        assert params["algorithm"] == sources.LISTENBRAINZ_SIMILAR_ALGO
        assert "count" not in params

        # Cached on repeat call.
        assert await sources.listenbrainz_near_artists("Автоспорт", limit=10) == near
        assert route.call_count == 1

        # Unknown MBID returns empty without calling Labs.
        fake_mb.find_artist_mbid = AsyncMock(return_value=None)
        assert await sources.listenbrainz_near_artists("Кто-то", limit=10) == []
        assert route.call_count == 1

        # HTTP error surfaces as SourceDown and is not cached.
        fake_mb.find_artist_mbid = AsyncMock(return_value="err-mbid")
        respx_mock.get(sources.LISTENBRAINZ_LABS_URL).respond(503)
        with pytest.raises(SourceDown, match="ListenBrainz Labs"):
            await sources.listenbrainz_near_artists("Сбойный", limit=10)
    finally:
        await db.dispose()


def test_tags_trust_musicbrainz_and_suppress_release_only_rock() -> None:
    assert "musicbrainz" in tags.TRUSTED_GENRE_SOURCES
    assert "musicbrainz" not in tags.RELEASE_SOURCE_NAMES
    targets, _ = tags.resolve_track_targets({"deezer": ["Rock"], "musicbrainz": ["shoegaze"]})
    assert ("genre", "Шугейз") in targets
    assert ("genre", "Рок") not in targets


@pytest.mark.asyncio
async def test_genres_enrich_falls_back_to_musicbrainz_and_reuses_artist_cache(
    hub_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def lfm_off():
        return False

    async def fake_mb_tags(artist: str, limit: int = 10):
        calls.append(artist)
        return ["russian indie", "shoegaze", "not-a-known-genre-xyz"]

    async def fake_lb_empty(pairs: dict[str, str], *, limit: int = 12):
        return {}

    monkeypatch.setattr(genres, "lastfm_configured", lfm_off)
    monkeypatch.setattr(genres, "listenbrainz_artist_tags_batch", fake_lb_empty)
    monkeypatch.setattr(genres, "musicbrainz_artist_tags", fake_mb_tags)
    monkeypatch.setattr(svc, "musicbrainz", object())

    db.init_engine()
    try:
        async with db.session_scope() as s:
            art = Artist(name="Автоспорт")
            t1 = Track(artist="Автоспорт", title="Первый", fingerprint="autosport|pervyi")
            t2 = Track(artist="Автоспорт", title="Второй", fingerprint="autosport|vtoroi")
            s.add_all([art, t1, t2])
            await s.flush()
            s.add_all([
                TrackArtist(track_id=t1.id, position=0, artist_id=art.id),
                TrackArtist(track_id=t2.id, position=0, artist_id=art.id),
            ])
            art_id, t1_id, t2_id = art.id, t1.id, t2.id

        assert await genres.enrich_batch() == 2
        assert calls == ["Автоспорт"]

        async with db.session_scope() as s:
            art = await s.get(Artist, art_id)
            assert art is not None and art.genres_checked_at is not None
            # Genres preserves vetted multi-vote/curated MB labels so tag_aliases can learn new micro-genres.
            assert (art.genre_sources or {}).get("musicbrainz") == [
                "russian indie", "shoegaze", "not-a-known-genre-xyz"
            ]
            for tid in (t1_id, t2_id):
                tr_row = await s.get(Track, tid)
                assert tr_row is not None and (tr_row.genre_sources or {}).get("musicbrainz") == [
                    "russian indie", "shoegaze", "not-a-known-genre-xyz"
                ]
                assigned = set((await s.execute(
                    select_tag_names(tid)
                )).scalars())
                assert {"Инди", "Шугейз"} <= assigned

            t3 = Track(artist="Автоспорт", title="Третий", fingerprint="autosport|tretii")
            s.add(t3)
            await s.flush()
            s.add(TrackArtist(track_id=t3.id, position=0, artist_id=art_id))
            t3_id = t3.id

        # Second batch reuses fresh Artist cache without calling MusicBrainz again.
        assert await genres.enrich_batch() == 1
        assert calls == ["Автоспорт"]
        async with db.session_scope() as s:
            t3_row = await s.get(Track, t3_id)
            assert t3_row is not None and (t3_row.genre_sources or {}).get("musicbrainz") == [
                "russian indie", "shoegaze", "not-a-known-genre-xyz"
            ]
    finally:
        await db.dispose()


def select_tag_names(track_id: int):
    from sqlalchemy import select

    return (
        select(Tag.name)
        .join(TrackTag, TrackTag.tag_id == Tag.id)
        .where(TrackTag.track_id == track_id, Tag.group == "genre")
    )


@pytest.mark.asyncio
async def test_wave_tags_load_artist_match_falls_back_to_listenbrainz(monkeypatch: pytest.MonkeyPatch) -> None:
    async def lfm_off():
        return False

    async def lb_near(artist: str, limit: int = 30):
        return [("Буерак", 0.8), ("Дурной Вкус", 0.5)] if artist == "Автоспорт" else []

    monkeypatch.setattr(sources, "lastfm_configured", lfm_off)
    monkeypatch.setattr(sources, "listenbrainz_near_artists", lb_near)

    match = await wave_tags.load_artist_match(["Автоспорт"])
    assert match is not None
    assert match[artist_key("Автоспорт")] == 1.0
    assert match[artist_key("Буерак")] == pytest.approx(0.8)

    # Empty ListenBrainz answer must return None so obscure artists are not penalized.
    assert await wave_tags.load_artist_match(["Никто"]) is None

    # Last.fm configured but failing with SourceDown falls back to ListenBrainz too.
    async def lfm_on():
        return True

    async def lfm_down(artist: str, limit: int = 30):
        raise SourceDown("Pro Required (33)")

    monkeypatch.setattr(sources, "lastfm_configured", lfm_on)
    monkeypatch.setattr(sources, "lastfm_near_artists", lfm_down)
    match2 = await wave_tags.load_artist_match(["Автоспорт"])
    assert match2 is not None and match2[artist_key("Буерак")] == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_build_similar_artists_falls_back_to_listenbrainz(monkeypatch: pytest.MonkeyPatch) -> None:
    async def lfm_off():
        return False

    async def no_refs(p, limit, source=None):
        return []

    async def fake_lb(artist: str, limit: int = 30):
        return [("Слабый", 0.05), ("Близкий 1", 0.9), ("Близкий 2", 0.5)]

    picked: list[str] = []

    async def fake_artist_by_name(name: str):
        picked.append(name)
        return f"dz:{len(picked)}"

    async def fake_page(refs: list[str]):
        return SimpleNamespace(artist=CatalogArtist(ref=refs[0], source="dz", id="1", name="X"), top_tracks=[])

    monkeypatch.setattr(sources, "lastfm_configured", lfm_off)
    monkeypatch.setattr(sources, "listenbrainz_near_artists", fake_lb)
    monkeypatch.setattr(build, "_artist_refs", no_refs)
    monkeypatch.setattr(build, "artist_by_name", fake_artist_by_name)
    monkeypatch.setattr(build.lookup, "artist_page", fake_page)

    p = Profile(user_id=1, now=NOW, artist_names={"автоспорт": "Автоспорт"}, artists={"автоспорт": 5.0})
    await build.similar_artists(p)
    assert picked[:2] == ["Близкий 1", "Близкий 2"]


@pytest.mark.asyncio
async def test_musicbrainz_transport_error_triggers_fail_fast_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    calls = 0

    from app.catalog import musicbrainz as mb_mod

    async def no_sleep(_seconds: float) -> None:
        return None

    async def fail_request(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("tls eof")

    monkeypatch.setattr(mb_mod.asyncio, "sleep", no_sleep)
    monkeypatch.setattr("app.catalog.musicbrainz.request_with_backoff", fail_request)
    client = MusicBrainzClient(CatalogCfg())
    try:
        with pytest.raises(MusicBrainzError, match="ConnectError"):
            await client._get("artist", {"query": "kino"})
        with pytest.raises(MusicBrainzError, match="cooldown"):
            await client._get("artist", {"query": "kino"})
        assert calls == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_listenbrainz_acr_and_metadata_artist_tags_batch(
    hub_env, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    db.init_engine()
    try:
        monkeypatch.setattr(sources, "LISTENBRAINZ_LABS_RATE", 0)
        acr = respx_mock.post(sources.LISTENBRAINZ_ACR_URL).respond(
            json=[
                {"index": 0, "artist_mbids": ["mb-kino"]},
                {"index": 1, "artist_mbids": []},
            ]
        )
        meta = respx_mock.get(sources.LISTENBRAINZ_META_ARTIST_URL).respond(
            json=[
                {
                    "artist_mbid": "mb-kino",
                    "name": "Кино",
                    "tag": {
                        "artist": [
                            {"tag": "_private tag 1", "count": 99},
                            {"tag": "russian rock", "count": 9},
                            {"tag": "post-punk", "count": 7, "genre_mbid": "g-1"},
                            {"tag": "Post-Punk", "count": 12},
                            {"tag": "new wave", "count": 3, "genre_mbid": "g-2"},
                        ]
                    },
                }
            ]
        )
        got = await sources.listenbrainz_artist_tags_batch(
            {"Кино": "Группа крови", "Неизвестный": "Трек"}, limit=5
        )
        assert got == {"Кино": ["post-punk", "new wave", "russian rock"]}
        assert acr.call_count == 1 and meta.call_count == 1
        assert "HomeMusic/" in meta.calls.last.request.headers["user-agent"]
        assert meta.calls.last.request.url.params["artist_mbids"] == "mb-kino"
        assert meta.calls.last.request.url.params["inc"] == "tag"

        # With title provided, similar-artists works even when svc.musicbrainz is None.
        monkeypatch.setattr(svc, "musicbrainz", None)
        sim = respx_mock.get(sources.LISTENBRAINZ_LABS_URL).respond(
            json=[
                {"artist_mbid": "mb-kino", "name": "Кино", "score": 1000},
                {"artist_mbid": "mb-ddt", "name": "ДДТ", "score": 500},
            ]
        )
        near = await sources.listenbrainz_near_artists("Кино", limit=5, title="Группа крови")
        assert near == [("ДДТ", 1.0)]
        assert sim.call_count == 1
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_genres_enrich_prefers_listenbrainz_batch_over_musicbrainz(
    hub_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    mb_called = False

    async def lfm_off():
        return False

    async def fake_lb(pairs: dict[str, str], *, limit: int = 12):
        assert pairs == {"Кино": "Группа крови"}
        return {"Кино": ["post-punk", "russian rock"]}

    async def fail_mb(artist: str, limit: int = 10):
        nonlocal mb_called
        mb_called = True
        return []

    monkeypatch.setattr(genres, "lastfm_configured", lfm_off)
    monkeypatch.setattr(genres, "listenbrainz_artist_tags_batch", fake_lb)
    monkeypatch.setattr(genres, "musicbrainz_artist_tags", fail_mb)
    monkeypatch.setattr(svc, "musicbrainz", object())

    db.init_engine()
    try:
        async with db.session_scope() as s:
            art = Artist(name="Кино")
            tr_row = Track(artist="Кино", title="Группа крови", fingerprint="kino|gruppa krovi")
            s.add_all([art, tr_row])
            await s.flush()
            s.add(TrackArtist(track_id=tr_row.id, position=0, artist_id=art.id))
            art_id, tr_id = art.id, tr_row.id

        assert await genres.enrich_batch() == 1
        assert mb_called is False
        async with db.session_scope() as s:
            art = await s.get(Artist, art_id)
            tr_row = await s.get(Track, tr_id)
            assert art is not None and (art.genre_sources or {}).get("musicbrainz") == ["post-punk", "russian rock"]
            assert tr_row is not None and (tr_row.genre_sources or {}).get("musicbrainz") == ["post-punk", "russian rock"]
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_routing_transport_forces_http1_for_musicbrainz(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from app import outbound

    proxy_url = "http://127.0.0.1:11080"
    monkeypatch.setattr(outbound, "proxy_route", lambda service, cid=None: (None, proxy_url, "slot-1"))

    async def fake_handle(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_handle)

    transport = outbound.RoutingTransport(http2=True)
    try:
        async with httpx.AsyncClient(transport=transport) as client:
            mb_resp = await client.get("https://musicbrainz.org/ws/2/artist?query=kino&fmt=json")
            lb_resp = await client.get("https://api.listenbrainz.org/1/metadata/artist/")
            assert mb_resp.status_code == 200 and lb_resp.status_code == 200
            assert (proxy_url, False) in transport._by_proxy
            assert (proxy_url, True) in transport._by_proxy
            assert getattr(transport._by_proxy[(proxy_url, False)]._pool, "_http2", None) is False
            assert getattr(transport._by_proxy[(proxy_url, True)]._pool, "_http2", None) is True
    finally:
        await transport.aclose()
