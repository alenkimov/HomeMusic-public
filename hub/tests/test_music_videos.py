"""Tests for official YouTube music video discovery, caching, clip preparation, and streaming API."""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from yt_dlp.utils import DownloadError

from app import music_videos, outbound, staging
from app.api import music_videos as music_videos_api
from app.db import session_scope
from app.errors import ExternalError
from app.matching.normalize import fingerprint
from app.models.base import utcnow
from app.models.enrichment import MusicVideoCache, SongFactsCache
from tests.support import app_client, filed_track, offline_respx


def _ytm_row(
    *,
    video_id: str,
    title: str,
    artist: str,
    duration: str,
    video_type: str,
    views: str = "12M views",
    page_type: str = "MUSIC_PAGE_TYPE_ARTIST",
) -> dict[str, object]:
    return {
        "musicResponsiveListItemRenderer": {
            "playlistItemData": {"videoId": video_id},
            "thumbnail": {
                "musicThumbnailRenderer": {
                    "thumbnail": {"thumbnails": [{"url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"}]}
                }
            },
            "overlay": {
                "musicItemThumbnailOverlayRenderer": {
                    "content": {
                        "musicPlayButtonRenderer": {
                            "playNavigationEndpoint": {
                                "watchEndpoint": {
                                    "videoId": video_id,
                                    "watchEndpointMusicSupportedConfigs": {
                                        "watchEndpointMusicConfig": {"musicVideoType": video_type}
                                    },
                                }
                            }
                        }
                    }
                }
            },
            "flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": title}]}}},
                {
                    "musicResponsiveListItemFlexColumnRenderer": {
                        "text": {
                            "runs": [
                                {"text": "Video"},
                                {"text": " • "},
                                {
                                    "text": artist,
                                    "navigationEndpoint": {
                                        "browseEndpoint": {
                                            "browseEndpointContextSupportedConfigs": {
                                                "browseEndpointContextMusicConfig": {"pageType": page_type}
                                            }
                                        }
                                    },
                                },
                                {"text": " • "},
                                {"text": views},
                                {"text": " • "},
                                {"text": duration},
                            ]
                        }
                    }
                },
            ],
        }
    }


def _ytm_payload(rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "contents": {
            "tabbedSearchResultsRenderer": {
                "tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
                    {"musicShelfRenderer": {"contents": rows}}
                ]}}}}]
            }
        }
    }


@pytest.fixture
async def video_env(hub_env):
    from fastapi import FastAPI

    from app import version as hub_version
    from app.api.app_common import mount_http
    from app.api.routers import ROUTERS
    from app.main import lifespan

    app = FastAPI(
        title="HomeMusic Hub",
        version=hub_version.version(),
        lifespan=lifespan,
        docs_url=None,
        openapi_url=None,
        redoc_url=None,
    )
    routers = ROUTERS if music_videos_api.router in ROUTERS else (*ROUTERS, music_videos_api.router)
    mount_http(app, routers, with_spa=True)

    def nd_handler(request: httpx.Request) -> httpx.Response:
        ok = {"status": "ok", "version": "1.16.1"}
        if request.url.path.endswith("getUser"):
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": True}}})
        return httpx.Response(200, json={"subsonic-response": ok})

    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd_handler)
            async with app_client(app) as client:
                async with session_scope() as s:
                    t_faint = filed_track(
                        uid=str(uuid.uuid4()),
                        path="LP/Faint.mp3",
                        nd_song_id="ndFaint",
                        artist="Linkin Park",
                        title="Faint",
                        duration_s=162,
                        ref="sp:faint",
                        fingerprint=fingerprint("Linkin Park", "Faint"),
                    )
                    t_captain = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Miyagi/Captain.mp3",
                        nd_song_id="ndCaptain",
                        artist="Miyagi",
                        title="Captain",
                        duration_s=210,
                        ref="sp:captain",
                        fingerprint=fingerprint("Miyagi", "Captain"),
                    )
                    t_basta = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Basta/Vypusknoy.mp3",
                        nd_song_id="ndBasta",
                        artist="Баста",
                        title="Выпускной (Медлячок)",
                        duration_s=330,
                        ref="ym:basta",
                        fingerprint=fingerprint("Баста", "Выпускной (Медлячок)"),
                    )
                    s.add_all([t_faint, t_captain, t_basta])
                    await s.flush()
                    ids = {
                        "t_faint": t_faint.id,
                        "t_captain": t_captain.id,
                        "t_basta": t_basta.id,
                    }
                yield {"client": client, "mock": mock, **ids}


def test_staging_marks_clips_as_cache():
    assert "clips" in staging.CACHES


@pytest.mark.parametrize(
    ("video_title", "track_title", "rejected"),
    [
        ("Miyagi - Captain (Official Audio)", "Captain", True),
        ("Artist - Song (Audio)", "Song", True),
        ("Artist - Song [Official Lyric Video]", "Song", True),
        ("Artist - Song Lyrics", "Song", True),
        ("Artist - Song текст песни", "Song", True),
        ("Artist - Song караоке", "Song", True),
        ("Artist - Song (Karaoke)", "Song", True),
        ("Artist - Song (Official Visualizer)", "Song", True),
        ("Artist - Song визуалайзер", "Song", True),
        ("Artist - Song (Slowed + Reverb)", "Song", True),
        ("Artist - Song Nightcore", "Song", True),
        ("Artist - Song Sped Up", "Song", True),
        ("Artist - Song 8D", "Song", True),
        ("Artist - Song Reaction", "Song", True),
        ("Artist - Song реакция", "Song", True),
        ("Artist - Song (Cover)", "Song", True),
        ("Artist - Song кавер", "Song", True),
        ("Artist - Song (Instrumental)", "Song", True),
        ("Artist - Song минус", "Song", True),
        ("Artist - Song Guitar Tutorial", "Song", True),
        ("Artist - Song Piano Tutorial", "Song", True),
        ("Artist - Song Making Of", "Song", True),
        ("Artist - Song Behind The Scenes", "Song", True),
        ("Artist - Song Teaser", "Song", True),
        ("Artist - Song Official Trailer", "Song", True),
        ("Taylor Swift - Death By A Thousand Cuts (Live from Paris)", "Death By A Thousand Cuts", True),
        ("Artist - Song (Концерт в Москве)", "Song", True),
        ("Artist - Song (Concert)", "Song", True),
        ("Artist - Song (Tour Video)", "Song", True),
        ("Artist - Song (Live)", "Song (Live)", False),
        ("Artist - Song (Концерт)", "Song (Концерт)", False),
        ("Linkin Park - Faint (Official Music Video)", "Faint", False),
        ("Баста - Выпускной (Медлячок)", "Выпускной (Медлячок)", False),
        ("Artist - Alive", "Alive", False),
    ],
)
def test_is_non_clip_title(video_title: str, track_title: str, rejected: bool):
    assert music_videos.is_non_clip_title(video_title, track_title) is rejected


async def test_omv_discovery_caches_and_force_refreshes(video_env):
    mock = video_env["mock"]
    c = video_env["client"]
    ytm_calls = 0

    def ytm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ytm_calls
        ytm_calls += 1
        return httpx.Response(
            200,
            json=_ytm_payload([
                _ytm_row(
                    video_id="LYU-8IFcDPw",
                    title="Faint (Official Music Video) [4K Upgrade]",
                    artist="Linkin Park",
                    duration="2:46",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                    views="450M views",
                ),
            ]),
        )

    mock.post(music_videos.YTM_API_URL).mock(side_effect=ytm_handler)

    r1 = await c.get("/api/video/info", params={"track_id": video_env["t_faint"]})
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["found"] is True
    assert d1["youtube_id"] == "LYU-8IFcDPw"
    assert d1["youtube_url"] == "https://www.youtube.com/watch?v=LYU-8IFcDPw"
    assert d1["thumbnail_url"] == "/api/video/thumb/LYU-8IFcDPw"
    assert d1["stream_url"] == "/api/video/stream/LYU-8IFcDPw"
    assert d1["ready"] is False
    assert d1["source"] == "ytm_omv"
    assert ytm_calls == 1

    async with session_scope() as s:
        cached = (await s.scalars(select(MusicVideoCache))).one()
        assert cached.status == "found"
        assert cached.youtube_id == "LYU-8IFcDPw"
        assert cached.track_id == video_env["t_faint"]

    # Cache hit via nd_song_id avoids another YTM call.
    r2 = await c.get("/api/video/info", params={"nd_song_id": "ndFaint"})
    assert r2.status_code == 200
    assert r2.json()["youtube_id"] == "LYU-8IFcDPw"
    assert ytm_calls == 1

    # force=True bypasses the 90-day cache.
    r3 = await c.get("/api/video/info", params={"ref": "sp:faint", "force": "true"})
    assert r3.status_code == 200
    assert r3.json()["youtube_id"] == "LYU-8IFcDPw"
    assert ytm_calls == 2


async def test_rejects_official_audio_atv_official_source_and_bad_durations(video_env):
    mock = video_env["mock"]
    c = video_env["client"]
    itunes_calls = 0

    def ytm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_ytm_payload([
                _ytm_row(
                    video_id="aaaaaaaaaaa",
                    title="Captain (Official Audio)",
                    artist="Miyagi",
                    duration="3:30",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                ),
                _ytm_row(
                    video_id="bbbbbbbbbbb",
                    title="Captain",
                    artist="Miyagi",
                    duration="3:30",
                    video_type="MUSIC_VIDEO_TYPE_ATV",
                ),
                _ytm_row(
                    video_id="ccccccccccc",
                    title="Captain",
                    artist="Miyagi",
                    duration="3:30",
                    video_type="MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC",
                ),
                _ytm_row(
                    video_id="ddddddddddd",
                    title="Captain",
                    artist="Miyagi",
                    duration="0:25",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                ),
                _ytm_row(
                    video_id="eeeeeeeeeee",
                    title="Captain",
                    artist="Miyagi",
                    duration="1:02:00",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                ),
            ]),
        )

    def itunes_handler(request: httpx.Request) -> httpx.Response:
        nonlocal itunes_calls
        itunes_calls += 1
        return httpx.Response(200, json={"resultCount": 0, "results": []})

    mock.post(music_videos.YTM_API_URL).mock(side_effect=ytm_handler)
    mock.get(music_videos.ITUNES_SEARCH_URL).mock(side_effect=itunes_handler)

    r1 = await c.get("/api/video/info", params={"track_id": video_env["t_captain"]})
    assert r1.status_code == 200, r1.text
    assert r1.json()["found"] is False
    assert itunes_calls == 1

    async with session_scope() as s:
        cached = (await s.scalars(select(MusicVideoCache))).one()
        assert cached.status == "none"
        assert cached.youtube_id is None

    # Cached "none" stays valid for 14 days without re-querying iTunes.
    r2 = await c.get("/api/video/info", params={"track_id": video_env["t_captain"]})
    assert r2.status_code == 200
    assert r2.json()["found"] is False
    assert itunes_calls == 1

    # Expired "none" entry triggers fresh discovery.
    async with session_scope() as s:
        cached = (await s.scalars(select(MusicVideoCache))).one()
        cached.fetched_at = utcnow() - timedelta(days=15)
    r3 = await c.get("/api/video/info", params={"track_id": video_env["t_captain"]})
    assert r3.status_code == 200
    assert r3.json()["found"] is False
    assert itunes_calls == 2


async def test_stage2_ugc_corroborated_by_itunes(video_env):
    mock = video_env["mock"]
    c = video_env["client"]
    ytm_queries: list[str] = []

    def ytm_handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        ytm_queries.append(body)
        return httpx.Response(
            200,
            json=_ytm_payload([
                _ytm_row(
                    video_id="woCjlrBBJko",
                    title="Баста - Выпускной (Медлячок)",
                    artist="TO Gazgolder",
                    duration="6:12",
                    video_type="MUSIC_VIDEO_TYPE_UGC",
                    views="180M views",
                    page_type="MUSIC_PAGE_TYPE_USER_CHANNEL",
                ),
            ]),
        )

    mock.post(music_videos.YTM_API_URL).mock(side_effect=ytm_handler)
    mock.get(music_videos.ITUNES_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "resultCount": 1,
                "results": [
                    {
                        "wrapperType": "track",
                        "artistName": "Баста",
                        "trackName": "Выпускной (Медлячок)",
                        "trackTimeMillis": 370_000,
                    }
                ],
            },
        )
    )
    mock.get(music_videos.GENIUS_SEARCH_URL).mock(
        return_value=httpx.Response(200, json={"response": {"hits": []}})
    )

    resp = await c.get("/api/video/info", params={"track_id": video_env["t_basta"]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["found"] is True
    assert data["youtube_id"] == "woCjlrBBJko"
    assert data["source"] == "itunes+ytm_ugc"
    assert len(ytm_queries) == 2


async def test_stage2_facts_cache_and_genius_fallback(video_env):
    mock = video_env["mock"]
    c = video_env["client"]

    mock.post(music_videos.YTM_API_URL).mock(return_value=httpx.Response(200, json=_ytm_payload([])))
    mock.get(music_videos.ITUNES_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "resultCount": 1,
                "results": [
                    {
                        "wrapperType": "track",
                        "artistName": "Баста",
                        "trackName": "Выпускной (Медлячок)",
                        "trackTimeMillis": 370_000,
                    }
                ],
            },
        )
    )

    async with session_scope() as s:
        s.add(
            SongFactsCache(
                lookup_key="facts:баста|выпускной",
                track_id=video_env["t_basta"],
                status="found",
                payload_json={"youtube_url": "https://www.youtube.com/watch?v=woCjlrBBJko"},
            )
        )

    r_facts = await c.get("/api/video/info", params={"track_id": video_env["t_basta"], "force": "true"})
    assert r_facts.status_code == 200
    assert r_facts.json()["youtube_id"] == "woCjlrBBJko"
    assert r_facts.json()["source"] == "itunes+facts"

    # Without SongFactsCache row, fall back to Genius song lookup.
    async with session_scope() as s:
        row = await s.get(SongFactsCache, "facts:баста|выпускной")
        assert row is not None
        await s.delete(row)

    mock.get(music_videos.GENIUS_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "response": {
                    "hits": [
                        {
                            "result": {
                                "id": 777,
                                "title": "Выпускной (Медлячок)",
                                "primary_artist": {"name": "Баста"},
                            }
                        }
                    ]
                }
            },
        )
    )
    mock.get(music_videos.GENIUS_SONG_URL.format(song_id=777)).mock(
        return_value=httpx.Response(
            200,
            json={
                "response": {
                    "song": {
                        "media": [{"provider": "youtube", "url": "https://youtu.be/woCjlrBBJko"}],
                    }
                }
            },
        )
    )

    r_genius = await c.get("/api/video/info", params={"track_id": video_env["t_basta"], "force": "true"})
    assert r_genius.status_code == 200
    assert r_genius.json()["youtube_id"] == "woCjlrBBJko"
    assert r_genius.json()["source"] == "itunes+genius"


async def test_rejects_invalid_youtube_ids(video_env):
    c = video_env["client"]
    for bad in ("short", "bad!char123", "twelvechars1", "..%5Cetc%5Cpw"):
        for method, path in (
            ("POST", f"/api/video/prepare/{bad}"),
            ("GET", f"/api/video/stream/{bad}"),
            ("GET", f"/api/video/thumb/{bad}"),
        ):
            r = await c.request(method, path)
            assert r.status_code == 400, (method, path, r.status_code, r.text)

    # Encoded slash traversal is blocked before reaching the handler as well.
    for method, path in (
        ("POST", "/api/video/prepare/..%2Fetc%2Fpasswd"),
        ("GET", "/api/video/stream/..%2Fetc%2Fpasswd"),
        ("GET", "/api/video/thumb/..%2Fetc%2Fpasswd"),
    ):
        r = await c.request(method, path)
        assert r.status_code in (400, 404, 405, 422), (method, path, r.status_code, r.text)

    with pytest.raises(music_videos.ValidationError, match="Некорректный идентификатор видео"):
        music_videos.validate_youtube_id("../etc/passwd")
    with pytest.raises(music_videos.ValidationError, match="Некорректный идентификатор видео"):
        music_videos.validate_youtube_id("LYU-8IFcDPw\n")


async def test_prepare_clip_deduplicates_concurrent_downloads_and_streams_accel(video_env, monkeypatch):
    c = video_env["client"]
    vid = "LYU-8IFcDPw"
    calls = 0
    lock = threading.Lock()

    def fake_download(youtube_id: str) -> Path:
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.05)
        target = music_videos.clips_dir() / f"{youtube_id}.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 40_000)
        return target

    monkeypatch.setattr(music_videos, "_download_clip_sync", fake_download)

    p1, p2 = await asyncio.gather(music_videos.prepare_clip(vid), music_videos.prepare_clip(vid))
    assert p1 == p2
    assert calls == 1
    assert music_videos.is_clip_ready(vid) is True

    prep = await c.post(f"/api/video/prepare/{vid}")
    assert prep.status_code == 200
    assert prep.json() == {"youtube_id": vid, "ready": True, "stream_url": f"/api/video/stream/{vid}"}
    assert calls == 1

    # Behind Caddy (`X-HomeMusic-Accel: 1`), delegate delivery via `X-Accel-Redirect`.
    accel_resp = await c.get(f"/api/video/stream/{vid}", headers={"X-HomeMusic-Accel": "1"})
    assert accel_resp.status_code == 200
    assert accel_resp.headers["x-accel-redirect"] == f"/_files/music/staging/clips/{vid}.mp4"
    assert accel_resp.headers["content-type"] == "video/mp4"
    assert accel_resp.headers["cache-control"] == "private, no-store"
    assert accel_resp.content == b""

    # Direct request (no Caddy header) falls back to FileResponse.
    direct_resp = await c.get(f"/api/video/stream/{vid}")
    assert direct_resp.status_code == 200
    assert "x-accel-redirect" not in direct_resp.headers
    assert direct_resp.headers["content-type"] == "video/mp4"
    assert len(direct_resp.content) > 32_768


async def test_thumbnail_proxy_caches_and_falls_back_to_mqdefault(video_env):
    mock = video_env["mock"]
    c = video_env["client"]
    vid = "LYU-8IFcDPw"
    hq_hits = 0

    def hq_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hq_hits
        hq_hits += 1
        return httpx.Response(404)

    mock.get(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").mock(side_effect=hq_handler)
    mock.get(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg").mock(
        return_value=httpx.Response(200, content=b"\xff\xd8\xff\xe0jpeg", headers={"content-type": "image/jpeg"})
    )

    r1 = await c.get(f"/api/video/thumb/{vid}")
    assert r1.status_code == 200
    assert r1.headers["content-type"] == "image/jpeg"
    assert r1.headers["cache-control"] == "private, max-age=86400"
    assert r1.content == b"\xff\xd8\xff\xe0jpeg"
    assert hq_hits == 1

    # Second fetch is served from disk cache.
    r2 = await c.get(f"/api/video/thumb/{vid}")
    assert r2.status_code == 200
    assert r2.content == b"\xff\xd8\xff\xe0jpeg"
    assert hq_hits == 1


def test_prune_clips_evicts_oldest_mp4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(music_videos, "MAX_CLIPS_BYTES", 100)
    old_clip = tmp_path / "aaaaaaaaaaa.mp4"
    old_thumb = tmp_path / "aaaaaaaaaaa.jpg"
    mid_clip = tmp_path / "bbbbbbbbbbb.mp4"
    new_clip = tmp_path / "ccccccccccc.mp4"
    old_clip.write_bytes(b"a" * 50)
    old_thumb.write_bytes(b"t" * 20)
    mid_clip.write_bytes(b"b" * 50)
    new_clip.write_bytes(b"c" * 50)
    os.utime(old_clip, (1000, 1000))
    os.utime(old_thumb, (1500, 1500))
    os.utime(mid_clip, (2000, 2000))
    os.utime(new_clip, (3000, 3000))

    music_videos._prune_clips(tmp_path, keep=new_clip)
    assert not old_clip.exists()
    assert not old_thumb.exists()
    assert mid_clip.exists()
    assert new_clip.exists()


def test_download_clip_translates_ytdlp_errors(video_env, monkeypatch: pytest.MonkeyPatch):
    class FailingYdl:
        def __init__(self, opts):
            self.cookiejar = None
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            raise DownloadError("ERROR: [youtube] LYU-8IFcDPw: Video unavailable")

    monkeypatch.setattr(music_videos.yt_dlp, "YoutubeDL", FailingYdl)
    recorded_errors: list[str] = []
    orig_record = outbound.record

    def spy_record(**kwargs):
        if kwargs.get("error"):
            recorded_errors.append(str(kwargs["error"]))
        orig_record(**kwargs)

    monkeypatch.setattr(outbound, "record", spy_record)

    with pytest.raises(ExternalError, match="Клип недоступен или удалён на YouTube"):
        music_videos._download_clip_sync("LYU-8IFcDPw")
    assert recorded_errors == ["not_found"]


def test_download_clip_rejects_overlong_duration(video_env, monkeypatch: pytest.MonkeyPatch):
    class LongYdl:
        def __init__(self, opts):
            self.cookiejar = None
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            assert self.opts["max_filesize"] == 250 * 1024 * 1024
            assert download is False
            return {"duration": 1201}

    monkeypatch.setattr(music_videos.yt_dlp, "YoutubeDL", LongYdl)
    with pytest.raises(ExternalError, match="более 20 минут"):
        music_videos._download_clip_sync("LYU-8IFcDPw")


async def test_require_cached_non_admin_and_facts_key_without_track_id(video_env):
    from app.auth import current_user
    from app.models.accounts import User

    c = video_env["client"]
    mock = video_env["mock"]
    vid = "dQw4w9WgXcQ"
    app = c._transport.app

    # SongFactsCache lookup without track_id uses `genius:` prefix via song_facts.make_lookup_key.
    mock.post(music_videos.YTM_API_URL).mock(return_value=httpx.Response(200, json=_ytm_payload([])))
    mock.get(music_videos.ITUNES_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={"resultCount": 1, "results": [{"wrapperType": "track", "artistName": "Rick Astley", "trackName": "Never Gonna Give You Up", "trackTimeMillis": 213_000}]},
        )
    )
    async with session_scope() as s:
        s.add(
            SongFactsCache(
                lookup_key="genius:rick astley|never gonna give you up",
                track_id=None,
                status="found",
                payload_json={"youtube_url": f"https://www.youtube.com/watch?v={vid}"},
            )
        )
    r_facts = await c.get("/api/video/info", params={"artist": "Rick Astley", "title": "Never Gonna Give You Up"})
    assert r_facts.status_code == 200
    assert r_facts.json()["youtube_id"] == vid
    assert r_facts.json()["source"] == "itunes+facts"

    # Non-admin cannot prepare/stream/thumb an unregistered video id.
    unregistered = "zzzzzzzzzzz"
    app.dependency_overrides[current_user] = lambda: User(id=77, nd_username="guest", nd_password_enc="", is_admin=False)
    try:
        assert (await c.post(f"/api/video/prepare/{unregistered}")).status_code == 404
        assert (await c.get(f"/api/video/stream/{unregistered}")).status_code == 404
        assert (await c.get(f"/api/video/thumb/{unregistered}")).status_code == 404

        # Registered video id in MusicVideoCache IS allowed for non-admin thumb.
        mock.get(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").mock(
            return_value=httpx.Response(200, content=b"\xff\xd8\xff\xe0jpeg", headers={"content-type": "image/jpeg"})
        )
        r_ok = await c.get(f"/api/video/thumb/{vid}")
        assert r_ok.status_code == 200
    finally:
        app.dependency_overrides.pop(current_user, None)


async def test_prepare_clip_cancellation_does_not_abort_shared_download(video_env, monkeypatch: pytest.MonkeyPatch):
    vid = "xYz12345678"
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_download(youtube_id: str) -> Path:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5)
        target = music_videos.clips_dir() / f"{youtube_id}.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 40_000)
        return target

    monkeypatch.setattr(music_videos, "_download_clip_sync", slow_download)
    t1 = asyncio.create_task(music_videos.prepare_clip(vid))
    assert await asyncio.to_thread(started.wait, 5)
    t2 = asyncio.create_task(music_videos.prepare_clip(vid))
    await asyncio.sleep(0.01)
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    release.set()
    p2 = await t2
    assert p2.is_file()
    assert calls == 1


async def test_omv_rejected_when_oembed_reveals_official_audio(video_env):
    mock = video_env["mock"]
    c = video_env["client"]

    # YTM strips "(Official Audio)" from title and marks it OMV, while oEmbed has the real YouTube title.
    mock.post(music_videos.YTM_API_URL).mock(
        return_value=httpx.Response(
            200,
            json=_ytm_payload([
                _ytm_row(
                    video_id="UJ3COIHd954",
                    title="Captain",
                    artist="Miyagi",
                    duration="3:30",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                    views="95M views",
                ),
                _ytm_row(
                    video_id="RealClipId1",
                    title="Captain (Official Video)",
                    artist="Miyagi",
                    duration="3:32",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                    views="40M views",
                ),
            ]),
        )
    )

    def oembed_handler(request: httpx.Request) -> httpx.Response:
        target = request.url.params.get("url", "")
        if "UJ3COIHd954" in target:
            return httpx.Response(200, json={"title": "Miyagi - Captain (Official Audio)", "author_name": "Miyagi"})
        if "RealClipId1" in target:
            return httpx.Response(200, json={"title": "Miyagi - Captain (Official Video)", "author_name": "Hajime"})
        return httpx.Response(404)

    oembed_route = mock.get(music_videos.YOUTUBE_OEMBED_URL).mock(side_effect=oembed_handler)

    r1 = await c.get("/api/video/info", params={"track_id": video_env["t_captain"]})
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["found"] is True
    assert d1["youtube_id"] == "RealClipId1"
    assert d1["source"] == "ytm_omv"
    assert oembed_route.call_count == 2

    # When only the disguised Official Audio (or 404/401) exists, discovery rejects it.
    mock.post(music_videos.YTM_API_URL).mock(
        return_value=httpx.Response(
            200,
            json=_ytm_payload([
                _ytm_row(
                    video_id="UJ3COIHd954",
                    title="Captain",
                    artist="Miyagi",
                    duration="3:30",
                    video_type="MUSIC_VIDEO_TYPE_OMV",
                ),
            ]),
        )
    )
    mock.get(music_videos.ITUNES_SEARCH_URL).mock(return_value=httpx.Response(200, json={"resultCount": 0, "results": []}))

    r2 = await c.get("/api/video/info", params={"track_id": video_env["t_captain"], "force": "true"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["found"] is False
