"""Tests for DB-only batch track enrichment, Spotify stats persistence, and background warmer."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app import background_policy, music_videos, song_facts, track_enrichment
from app.catalog.models import CatalogTrack
from app.db import session_scope
from app.errors import ServiceError
from app.events import bus
from app.matching.normalize import fingerprint
from app.models.accounts import User
from app.models.base import utcnow
from app.models.catalog import CatalogCache
from app.models.enrichment import MusicVideoCache, SongFactsCache
from app.models.library import Track, TrackLink
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from app.services import svc
from tests.support import app_client, filed_track, offline_respx


class _FakeSpotify:
    def __init__(
        self,
        tracks: dict[str, CatalogTrack],
        *,
        search_hits: list[CatalogTrack] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self._tracks = tracks
        self._search_hits = search_hits or []
        self._fail_with = fail_with
        self.track_calls = 0
        self.search_calls = 0

    async def track(self, id_: str) -> CatalogTrack:
        self.track_calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        return self._tracks[id_]

    async def search(self, q: str, *, kinds: tuple[str, ...] = ("track",), limit: int = 12) -> SimpleNamespace:
        del q, kinds, limit
        self.search_calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        return SimpleNamespace(tracks=self._search_hits)


@pytest.fixture
async def enrich_env(hub_env, monkeypatch: pytest.MonkeyPatch):
    del hub_env
    track_enrichment._hot.clear()
    track_enrichment._asked.clear()
    monkeypatch.setattr(song_facts, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock()))

    from app.main import create_app

    app = create_app()

    def nd_handler(request: httpx.Request) -> httpx.Response:
        ok = {"status": "ok", "version": "1.16.1"}
        if request.url.path.endswith("getUser"):
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": True}}})
        return httpx.Response(200, json={"subsonic-response": ok})

    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd_handler)
            async with app_client(app) as client:
                yield {"client": client, "mock": mock}
    track_enrichment._hot.clear()
    track_enrichment._asked.clear()


async def test_batch_uncached_is_db_only_skips_uploads_and_enqueues_hot(enrich_env):
    c = enrich_env["client"]
    async with session_scope() as s:
        admin = (await s.scalars(select(User))).first()
        assert admin is not None
        t_open = filed_track(
            uid=str(uuid.uuid4()),
            path="LP/Numb.mp3",
            nd_song_id="ndNumb",
            artist="Linkin Park",
            title="Numb",
            duration_s=187,
            ref="dz:101",
            fingerprint=fingerprint("Linkin Park", "Numb"),
        )
        t_own_personal = filed_track(
            uid=str(uuid.uuid4()),
            path="User/Demo.mp3",
            nd_song_id="ndDemo",
            artist="Friend",
            title="Voice Memo",
            duration_s=60,
            ref=None,
            personal_only=True,
            created_by=admin.id,
            fingerprint=fingerprint("Friend", "Voice Memo"),
        )
        s.add_all([t_open, t_own_personal])
        await s.flush()
        tid_open, tid_personal = t_open.id, t_own_personal.id

    # No external HTTP mocks exist: any outbound request would raise UnsupportedProtocol.
    r_no_warm = await c.post(
        "/api/enrichment/batch",
        json={
            "warm": False,
            "items": [
                {"key": "open", "track_id": tid_open},
                {"key": "personal", "track_id": tid_personal},
                {"key": "upref", "ref": "upload:abc123", "artist": "Me", "title": "Track"},
                {"key": "up_short", "ref": "up:xyz789", "artist": "Me", "title": "Track 2"},
                {"key": "cat", "ref": "sp:ext123", "artist": "Muse", "title": "Hysteria"},
                {"key": "dup", "artist": "", "title": ""},
                {"key": "dup", "track_id": tid_open},
            ],
        },
    )
    assert r_no_warm.status_code == 200, r_no_warm.text
    items = r_no_warm.json()["items"]
    assert items["open"]["track_id"] == tid_open
    assert items["open"]["facts"] is None
    assert items["open"]["video"] is None
    assert items["open"]["spotify_plays"] is None
    assert items["open"]["spotify_checked"] is False
    assert items["open"]["pending"] is True

    # Duplicate key prefers the entry with a non-empty lookup target.
    assert items["dup"]["track_id"] == tid_open

    assert items["personal"]["track_id"] == tid_personal
    assert items["personal"]["facts"]["found"] is False
    assert items["personal"]["video"]["found"] is False
    assert items["personal"]["spotify_checked"] is True
    assert items["personal"]["pending"] is False

    for k in ("upref", "up_short"):
        assert items[k]["facts"]["found"] is False
        assert items[k]["video"]["found"] is False
        assert items[k]["spotify_checked"] is True
        assert items[k]["pending"] is False

    assert items["cat"]["track_id"] is None
    assert items["cat"]["spotify_id"] == "ext123"
    assert items["cat"]["facts"] is None
    assert items["cat"]["video"] is None
    assert items["cat"]["pending"] is True
    assert list(track_enrichment._hot) == []

    r_warm = await c.post(
        "/api/enrichment/batch",
        json={"warm": True, "items": [{"key": "open", "nd_song_id": "ndNumb"}, {"key": "personal", "track_id": tid_personal}]},
    )
    assert r_warm.status_code == 200, r_warm.text
    assert list(track_enrichment._hot) == [tid_open]


async def test_batch_hides_other_users_personal_upload_and_handles_disabled_spotify(
    enrich_env,
    monkeypatch: pytest.MonkeyPatch,
):
    c = enrich_env["client"]
    now = utcnow()
    async with session_scope() as s:
        other = User(nd_username="other_listener", nd_password_enc="", is_admin=False)
        s.add(other)
        await s.flush()
        t_other_personal = filed_track(
            uid=str(uuid.uuid4()),
            path="Other/Secret.mp3",
            nd_song_id="ndSecret",
            artist="Secret Artist",
            title="Private Demo",
            duration_s=90,
            personal_only=True,
            created_by=other.id,
            fingerprint=fingerprint("Secret Artist", "Private Demo"),
        )
        t_ready = filed_track(
            uid=str(uuid.uuid4()),
            path="NoSp/Ready.mp3",
            nd_song_id="ndReady",
            artist="NoSpotify Band",
            title="Ready Song",
            duration_s=180,
            ref="dz:808",
            fingerprint=fingerprint("NoSpotify Band", "Ready Song"),
        )
        s.add_all([t_other_personal, t_ready])
        await s.flush()
        s.add_all([
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("NoSpotify Band", "Ready Song"),
                track_id=t_ready.id,
                status="empty",
                payload_json={},
                fetched_at=now,
                updated_at=now,
            ),
            MusicVideoCache(
                lookup_key=music_videos._make_lookup_key("NoSpotify Band", "Ready Song"),
                track_id=t_ready.id,
                status="none",
                fetched_at=now,
            ),
        ])
        secret_tid = t_other_personal.id
        ready_tid = t_ready.id

    monkeypatch.setattr(svc, "spotify", None)
    resp = await c.post(
        "/api/enrichment/batch",
        json={
            "warm": True,
            "items": [
                {"key": "by_id", "track_id": secret_tid},
                {"key": "by_nd", "nd_song_id": "ndSecret"},
                {"key": "ready", "track_id": ready_tid},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    for secret_key in ("by_id", "by_nd"):
        assert items[secret_key]["track_id"] is None
        assert items[secret_key]["pending"] is False
        assert items[secret_key]["spotify_checked"] is True
        assert items[secret_key]["facts"]["found"] is False
        assert items[secret_key]["video"]["found"] is False

    assert items["ready"]["track_id"] == ready_tid
    assert items["ready"]["spotify_checked"] is True
    assert items["ready"]["pending"] is False
    assert list(track_enrichment._hot) == []


async def test_batch_returns_fresh_facts_videos_and_spotify_plays(enrich_env):
    c = enrich_env["client"]
    now = utcnow()
    async with session_scope() as s:
        t_found = filed_track(
            uid=str(uuid.uuid4()),
            path="Eminem/Stan.mp3",
            nd_song_id="ndStan",
            artist="Eminem",
            title="Stan",
            duration_s=404,
            ref="sp:stan123",
            catalog={"spotify_id": "stan123", "spotify_plays": 1_234_567},
            fingerprint=fingerprint("Eminem", "Stan"),
        )
        t_empty = filed_track(
            uid=str(uuid.uuid4()),
            path="Obscure/Zero.mp3",
            nd_song_id="ndZero",
            artist="Obscure Band",
            title="Untitled",
            duration_s=150,
            ref="ym:999",
            catalog={"spotify_checked_at": now.isoformat()},
            fingerprint=fingerprint("Obscure Band", "Untitled"),
        )
        t_stale = filed_track(
            uid=str(uuid.uuid4()),
            path="Old/Cache.mp3",
            nd_song_id="ndStale",
            artist="Old Artist",
            title="Old Song",
            duration_s=200,
            ref="dz:555",
            fingerprint=fingerprint("Old Artist", "Old Song"),
        )
        s.add_all([t_found, t_empty, t_stale])
        await s.flush()
        s.add(TrackLink(track_id=t_stale.id, service="spotify", external_id="spStale01"))
        s.add_all([
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Eminem", "Stan"),
                track_id=t_found.id,
                status="found",
                genius_url="https://genius.com/Eminem-stan-lyrics",
                source_lang="en",
                payload_json={"title": "Stan", "artist": "Eminem", "about": "Story about a fan."},
                ru_json={"about": "История о фанате.", "annotations": []},
                fetched_at=now,
                updated_at=now,
            ),
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Obscure Band", "Untitled"),
                track_id=t_empty.id,
                status="empty",
                payload_json={},
                fetched_at=now,
                updated_at=now,
            ),
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Old Artist", "Old Song"),
                track_id=t_stale.id,
                status="empty",
                payload_json={},
                fetched_at=now - timedelta(days=20),
                updated_at=now - timedelta(days=20),
            ),
            MusicVideoCache(
                lookup_key=music_videos._make_lookup_key("Eminem", "Stan"),
                track_id=t_found.id,
                status="found",
                youtube_id="gOMhN-hfMtY",
                title="Eminem - Stan",
                channel="EminemVEVO",
                duration_s=488,
                source="ytm_omv",
                fetched_at=now,
            ),
            MusicVideoCache(
                lookup_key=music_videos._make_lookup_key("Obscure Band", "Untitled"),
                track_id=t_empty.id,
                status="none",
                fetched_at=now,
            ),
            CatalogCache(
                key="sp:track:spStale01",
                payload_json={"v": {"spotify_plays": 42000}},
                ttl_s=3600,
                fetched_at=now,
            ),
        ])
        tid_found, tid_empty, tid_stale = t_found.id, t_empty.id, t_stale.id

    resp = await c.post(
        "/api/enrichment/batch",
        json={
            "warm": False,
            "items": [
                {"key": "found", "ref": f"lib:{tid_found}"},
                {"key": "empty", "ref": "ym:999"},
                {"key": "stale", "ref": "sp:spStale01"},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]

    found = items["found"]
    assert found["track_id"] == tid_found
    assert found["pending"] is False
    assert found["spotify_checked"] is True
    assert found["spotify_id"] == "stan123"
    assert found["spotify_plays"] == 1_234_567
    assert found["facts"]["found"] is True
    assert found["facts"]["about"] == "История о фанате."
    assert found["facts"]["translated"] is True
    assert found["video"]["found"] is True
    assert found["video"]["thumbnail_url"] == "/api/video/thumb/gOMhN-hfMtY"
    assert found["video"]["direct_thumbnail_url"] == "https://img.youtube.com/vi/gOMhN-hfMtY/hqdefault.jpg"
    assert found["video"]["embed_url"] == "https://www.youtube.com/embed/gOMhN-hfMtY?autoplay=1&playsinline=1&rel=0"
    assert found["video"]["app_url"] == "youtube://www.youtube.com/watch?v=gOMhN-hfMtY"

    empty = items["empty"]
    assert empty["track_id"] == tid_empty
    assert empty["facts"]["found"] is False
    assert empty["video"]["found"] is False
    assert empty["spotify_plays"] is None
    assert empty["spotify_checked"] is True
    assert empty["pending"] is False

    stale = items["stale"]
    assert stale["track_id"] == tid_stale
    assert stale["facts"] is None
    assert stale["video"] is None
    assert stale["spotify_plays"] == 42000
    assert stale["spotify_checked"] is True
    assert stale["spotify_id"] == "spStale01"
    assert stale["pending"] is True


async def test_spotify_track_endpoint_persists_stats_and_avoids_churn(enrich_env, monkeypatch: pytest.MonkeyPatch):
    c = enrich_env["client"]
    sp_id = "4cOdK2wGLETKBW3PvgPWqT"
    fake_sp = _FakeSpotify({
        sp_id: CatalogTrack(
            ref=f"sp:{sp_id}",
            source="sp",
            id=sp_id,
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            spotify_plays=987_654_321,
        )
    })
    monkeypatch.setattr(svc, "spotify", fake_sp)

    async with session_scope() as s:
        t = filed_track(
            uid=str(uuid.uuid4()),
            path="Rick/NGGYU.mp3",
            nd_song_id="ndRick",
            artist="Rick Astley",
            title="Never Gonna Give You Up",
            duration_s=213,
            ref=f"sp:{sp_id}",
            fingerprint=fingerprint("Rick Astley", "Never Gonna Give You Up"),
        )
        s.add(t)
        await s.flush()
        tid = t.id

    r1 = await c.get("/api/links/spotify-track", params={"nd_song_id": "ndRick"})
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"spotify_id": sp_id, "spotify_plays": 987_654_321}
    assert fake_sp.track_calls == 1

    async with session_scope() as s:
        saved = await s.get(Track, tid)
        assert saved is not None
        cat = dict(saved.catalog or {})
        assert cat["spotify_id"] == sp_id
        assert cat["spotify_plays"] == 987_654_321
        first_stamp = cat["spotify_checked_at"]
        assert isinstance(first_stamp, str) and first_stamp

    r2 = await c.get("/api/links/spotify-track", params={"nd_song_id": "ndRick"})
    assert r2.status_code == 200
    assert fake_sp.track_calls == 1
    async with session_scope() as s:
        saved = await s.get(Track, tid)
        assert saved is not None
        assert (saved.catalog or {})["spotify_checked_at"] == first_stamp


async def test_transient_spotify_error_does_not_poison_checked_at(enrich_env, monkeypatch: pytest.MonkeyPatch):
    del enrich_env
    sp_id = "transient0000000000001"
    monkeypatch.setattr(svc, "spotify", _FakeSpotify({}, fail_with=ServiceError("spotify", "limited")))

    async with session_scope() as s:
        t = filed_track(
            uid=str(uuid.uuid4()),
            path="Err/Track.mp3",
            nd_song_id="ndErr",
            artist="Retry Band",
            title="Temp Fail",
            duration_s=180,
            ref=f"sp:{sp_id}",
            fingerprint=fingerprint("Retry Band", "Temp Fail"),
        )
        s.add(t)
        await s.flush()
        now = utcnow()
        s.add_all([
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Retry Band", "Temp Fail"),
                track_id=t.id,
                status="empty",
                payload_json={},
                fetched_at=now,
                updated_at=now,
            ),
            MusicVideoCache(
                lookup_key=music_videos._make_lookup_key("Retry Band", "Temp Fail"),
                track_id=t.id,
                status="none",
                fetched_at=now,
            ),
        ])
        tid = t.id

    rate_errors: list[ServiceError] = []
    updated, did_external = await track_enrichment.warm_single_track(tid, errors=rate_errors)
    assert updated is False
    assert did_external is True
    assert len(rate_errors) == 1 and rate_errors[0].kind == "limited"

    async with session_scope() as s:
        saved = await s.get(Track, tid)
        assert saved is not None
        assert (saved.catalog or {}).get("spotify_checked_at") is None


async def test_warm_single_track_populates_caches_backfills_ids_and_handles_missing_spotify(
    enrich_env,
    monkeypatch: pytest.MonkeyPatch,
):
    mock = enrich_env["mock"]
    sp_id = "LYU8IFcDPw000000000001"
    vid = "LYU-8IFcDPw"
    fake_sp = _FakeSpotify(
        {
            sp_id: CatalogTrack(
                ref=f"sp:{sp_id}",
                source="sp",
                id=sp_id,
                title="Faint",
                artist="Linkin Park",
                spotify_plays=555_000_000,
            )
        },
        search_hits=[],
    )
    monkeypatch.setattr(svc, "spotify", fake_sp)

    events: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(bus, "broadcast", lambda event, data: events.append((event, data)))

    mock.get("https://genius.com/api/search/song").respond(
        200,
        json={
            "response": {
                "sections": [
                    {
                        "hits": [
                            {
                                "type": "song",
                                "result": {
                                    "id": 42,
                                    "title": "Faint",
                                    "artist_names": "Linkin Park",
                                    "primary_artist": {"name": "Linkin Park"},
                                    "url": "https://genius.com/Linkin-park-faint-lyrics",
                                },
                            }
                        ]
                    }
                ]
            }
        },
    )
    mock.get("https://genius.com/api/songs/42").respond(
        200,
        json={
            "response": {
                "song": {
                    "id": 42,
                    "title": "Faint",
                    "artist_names": "Linkin Park",
                    "url": "https://genius.com/Linkin-park-faint-lyrics",
                    "language": "ru",
                    "description": {"plain": "Песня с альбома Meteora, записанная в студии."},
                }
            }
        },
    )
    mock.get("https://genius.com/api/referents").respond(200, json={"response": {"referents": []}})
    mock.post(music_videos.YTM_API_URL).respond(
        200,
        json={
            "contents": {
                "tabbedSearchResultsRenderer": {
                    "tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
                        {"musicShelfRenderer": {"contents": [{
                            "musicResponsiveListItemRenderer": {
                                "playlistItemData": {"videoId": vid},
                                "overlay": {"musicItemThumbnailOverlayRenderer": {"content": {
                                    "musicPlayButtonRenderer": {"playNavigationEndpoint": {"watchEndpoint": {
                                        "videoId": vid,
                                        "watchEndpointMusicSupportedConfigs": {
                                            "watchEndpointMusicConfig": {"musicVideoType": "MUSIC_VIDEO_TYPE_OMV"}
                                        },
                                    }}}
                                }}},
                                "flexColumns": [
                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Faint (Official Music Video)"}]}}},
                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [
                                        {"text": "Video"}, {"text": " • "}, {"text": "Linkin Park"},
                                        {"text": " • "}, {"text": "450M views"}, {"text": " • "}, {"text": "2:46"},
                                    ]}}},
                                ],
                            }
                        }]}}
                    ]}}}}]
                }
            }
        },
    )
    mock.get(music_videos.YOUTUBE_OEMBED_URL).respond(
        200,
        json={"title": "Linkin Park - Faint (Official Music Video)", "author_name": "Linkin Park"},
    )
    mock.get(f"https://img.youtube.com/vi/{vid}/hqdefault.jpg").respond(
        200,
        content=b"\xff\xd8\xff\xe0thumb",
        headers={"content-type": "image/jpeg"},
    )

    async with session_scope() as s:
        t_full = filed_track(
            uid=str(uuid.uuid4()),
            path="LP/Faint.mp3",
            nd_song_id="ndFaintWarm",
            artist="Linkin Park",
            title="Faint",
            duration_s=162,
            ref=f"sp:{sp_id}",
            fingerprint=fingerprint("Linkin Park", "Faint"),
        )
        t_nosp = filed_track(
            uid=str(uuid.uuid4()),
            path="Local/NoSp.mp3",
            nd_song_id="ndNoSp",
            artist="Rare Local",
            title="Hidden Track",
            duration_s=180,
            ref="dz:7777",
            fingerprint=fingerprint("Rare Local", "Hidden Track"),
        )
        s.add_all([t_full, t_nosp])
        await s.flush()
        tid_full, tid_nosp = t_full.id, t_nosp.id

    assert await track_enrichment.warm_single_track(tid_full) == (True, True)
    assert ("enrichment", {"track_id": tid_full}) in events
    assert (music_videos.clips_dir() / f"{vid}.jpg").is_file()

    async with session_scope() as s:
        facts = await s.scalar(select(SongFactsCache).where(SongFactsCache.track_id == tid_full))
        video = await s.scalar(select(MusicVideoCache).where(MusicVideoCache.track_id == tid_full))
        saved = await s.get(Track, tid_full)
        assert facts is not None and facts.status == "found"
        assert video is not None and video.status == "found" and video.youtube_id == vid
        assert saved is not None and (saved.catalog or {})["spotify_plays"] == 555_000_000
        assert (saved.catalog or {})["spotify_id"] == sp_id

    # Re-running on an already warmed track is a no-op.
    assert await track_enrichment.warm_single_track(tid_full) == (False, False)

    # Fresh rows matched by lookup_key with track_id=None get backfilled, and missing Spotify match
    # records spotify_checked_at without spamming an empty SSE event.
    now = utcnow()
    events.clear()
    f_key_nosp = song_facts.make_lookup_key("Rare Local", "Hidden Track")
    c_key_nosp = music_videos._make_lookup_key("Rare Local", "Hidden Track")
    async with session_scope() as s:
        s.add_all([
            SongFactsCache(
                lookup_key=f_key_nosp,
                track_id=None,
                status="empty",
                payload_json={},
                fetched_at=now,
                updated_at=now,
            ),
            MusicVideoCache(
                lookup_key=c_key_nosp,
                track_id=None,
                status="none",
                fetched_at=now,
            ),
        ])
    assert await track_enrichment.warm_single_track(tid_nosp) == (False, True)
    assert events == []
    async with session_scope() as s:
        saved_nosp = await s.get(Track, tid_nosp)
        sf_row = await s.get(SongFactsCache, f_key_nosp)
        mv_row = await s.get(MusicVideoCache, c_key_nosp)
        assert sf_row is not None and sf_row.track_id == tid_nosp
        assert mv_row is not None and mv_row.track_id == tid_nosp
        assert saved_nosp is not None
        assert (saved_nosp.catalog or {}).get("spotify_plays") is None
        assert (saved_nosp.catalog or {}).get("spotify_checked_at") is not None
    assert await track_enrichment.warm_single_track(tid_nosp) == (False, False)


async def test_candidates_orders_priority_skips_uploads_and_respects_exclude_ids(
    enrich_env,
    monkeypatch: pytest.MonkeyPatch,
):
    del enrich_env
    monkeypatch.setattr(svc, "spotify", None)
    now = utcnow()
    async with session_scope() as s:
        user = (await s.scalars(select(User))).first()
        assert user is not None
        t_other = filed_track(
            uid=str(uuid.uuid4()), path="A/Other.mp3", nd_song_id="ndOther",
            artist="Artist O", title="Other", duration_s=180, ref="dz:1", fingerprint=fingerprint("Artist O", "Other"),
        )
        t_played = filed_track(
            uid=str(uuid.uuid4()), path="A/Played.mp3", nd_song_id="ndPlayed",
            artist="Artist P", title="Played", duration_s=180, ref="dz:2", fingerprint=fingerprint("Artist P", "Played"),
        )
        t_playlist = filed_track(
            uid=str(uuid.uuid4()), path="A/Pl.mp3", nd_song_id="ndPl",
            artist="Artist L", title="Playlisted", duration_s=180, ref="dz:3", fingerprint=fingerprint("Artist L", "Playlisted"),
        )
        t_liked = filed_track(
            uid=str(uuid.uuid4()), path="A/Liked.mp3", nd_song_id="ndLiked",
            artist="Artist K", title="Liked", duration_s=180, ref="dz:4", fingerprint=fingerprint("Artist K", "Liked"),
        )
        t_upload = filed_track(
            uid=str(uuid.uuid4()), path="A/Upload.mp3", nd_song_id="ndUpload",
            artist="Artist U", title="Personal", duration_s=180, personal_only=True,
            fingerprint=fingerprint("Artist U", "Personal"),
        )
        t_up_ref = filed_track(
            uid=str(uuid.uuid4()), path="A/UpRef.mp3", nd_song_id="ndUpRef",
            artist="Artist R", title="UpRef", duration_s=180, ref="up:local99",
            fingerprint=fingerprint("Artist R", "UpRef"),
        )
        s.add_all([t_other, t_played, t_playlist, t_liked, t_upload, t_up_ref])
        await s.flush()
        p_liked = Playlist(user_id=user.id, kind="liked", name="Любимое")
        p_user = Playlist(user_id=user.id, kind="user", name="Roadtrip")
        s.add_all([p_liked, p_user])
        await s.flush()
        s.add_all([
            PlaylistItem(playlist_id=p_liked.id, track_id=t_liked.id, position=0),
            PlaylistItem(playlist_id=p_user.id, track_id=t_playlist.id, position=0),
            PlayEvent(
                user_id=user.id,
                event_id=uuid.uuid4().hex,
                ts=now,
                kind="finish",
                track_id=t_played.id,
                client="pwa",
            ),
        ])
        expected = [t_liked.id, t_playlist.id, t_played.id, t_other.id]
        upload_id, up_ref_id = t_upload.id, t_up_ref.id

    got = await track_enrichment._candidates()
    assert upload_id not in got
    assert up_ref_id not in got
    assert got[:4] == expected

    filtered = await track_enrichment._candidates(exclude_ids={expected[0], expected[2]})
    assert expected[0] not in filtered
    assert expected[2] not in filtered
    assert filtered[:2] == [expected[1], expected[3]]


async def test_enrichment_warmer_drains_hot_outside_window_and_idle_never_spins(
    monkeypatch: pytest.MonkeyPatch,
):
    local_now = background_policy._local_now()
    closed_policy = background_policy.BackgroundPolicy(
        mode="scheduled",
        start_hour=(local_now.hour + 2) % 24,
        end_hour=(local_now.hour + 4) % 24,
    )
    assert not background_policy.is_active_now(closed_policy)

    warmed: list[int] = []
    candidates_calls = 0
    idle_calls: list[tuple[float, bool, list[int]]] = []
    idle_event = asyncio.Event()
    orig_idle = track_enrichment._idle

    async def fake_warm(tid: int, *, errors: list[ServiceError] | None = None) -> tuple[bool, bool]:
        del errors
        warmed.append(tid)
        return (False, False)

    async def fake_candidates(*, exclude_ids: set[int] | None = None) -> list[int]:
        nonlocal candidates_calls
        del exclude_ids
        candidates_calls += 1
        return []

    async def spy_idle(seconds: float, *, wake_on_hot: bool = True) -> None:
        idle_calls.append((seconds, wake_on_hot, list(track_enrichment._hot)))
        idle_event.set()
        await orig_idle(seconds, wake_on_hot=wake_on_hot)

    monkeypatch.setattr(track_enrichment, "STARTUP_GRACE_S", 0.0)
    monkeypatch.setattr(track_enrichment, "NOOP_GAP_S", 0.0)
    monkeypatch.setattr(track_enrichment, "HOT_IDLE_GAP_S", 0.0)
    monkeypatch.setattr(track_enrichment, "LISTENING_GAP_S", 0.0)
    monkeypatch.setattr(track_enrichment, "warm_single_track", fake_warm)
    monkeypatch.setattr(track_enrichment, "_candidates", fake_candidates)
    monkeypatch.setattr(track_enrichment, "_idle", spy_idle)

    track_enrichment._hot.clear()
    track_enrichment._asked.clear()
    track_enrichment._hot.extend([101, 202])
    background_policy._cached = closed_policy
    background_policy._cached_at = time.monotonic()

    task = asyncio.create_task(track_enrichment.enrichment_warmer_loop())
    try:
        await asyncio.wait_for(idle_event.wait(), timeout=1.0)
        await asyncio.sleep(0.02)
        assert not task.done()
        assert warmed == [101, 202]
        assert list(track_enrichment._hot) == []
        assert candidates_calls == 0
        assert len(idle_calls) == 1
        assert 0.0 < idle_calls[0][0] <= 300.0
        assert idle_calls[0][2] == []

        idle_event.clear()
        track_enrichment._enqueue([303])
        await asyncio.wait_for(idle_event.wait(), timeout=1.0)
        await asyncio.sleep(0.02)
        assert warmed == [101, 202, 303]
        assert list(track_enrichment._hot) == []
        assert candidates_calls == 0
        assert len(idle_calls) == 2
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        track_enrichment._hot.clear()
        track_enrichment._asked.clear()
        background_policy.reset_cache()

    track_enrichment._hot.append(999)
    track_enrichment._asked.set()
    try:
        t0 = time.monotonic()
        await orig_idle(0.08, wake_on_hot=False)
        assert time.monotonic() - t0 >= 0.05

        t1 = time.monotonic()
        await orig_idle(0.0, wake_on_hot=False)
        assert time.monotonic() - t1 >= 0.03

        yielded = False

        async def marker() -> None:
            nonlocal yielded
            yielded = True

        mark_task = asyncio.create_task(marker())
        await orig_idle(60.0, wake_on_hot=True)
        assert yielded is True
        await mark_task
    finally:
        track_enrichment._hot.clear()
        track_enrichment._asked.clear()
