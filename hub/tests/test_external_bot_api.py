"""Integration tests for Personal Access Tokens (`hm_pat_...`) and `/api/ext/v1/*`."""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import GetChatMember
from PIL import Image
from sqlalchemy import func, select

from app import (
    activity,
    api_tokens,
    auth,
    covers,
    external_api,
    external_telegram,
    light,
    listen,
    song_facts,
    telegram,
    telegram_chats,
    telegram_deferred,
)
from app.api import listen as listen_api
from app.catalog.models import CatalogNotFound, CatalogTrack
from app.catalog.schemas import FileOut
from app.config import get_settings
from app.db import dispose, init_engine, session_scope
from app.imports import core as imports_core
from app.library.importer import album_reldir
from app.library.navidrome import NavidromeClient
from app.listen import resolve as listen_resolve
from app.listen import state as listen_state
from app.lyrics import translate as lyrics_translate
from app.lyrics import translations as lyrics_translations
from app.main import create_app
from app.matching.normalize import fingerprint
from app.models.accounts import ApiToken, User
from app.models.enrichment import SongFactsCache
from app.models.integrations import TelegramAccount, TelegramGroup, TelegramRecentShare
from app.models.library import Album, Song, SongTrack, Track, TrackLink
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.mixes import DiscoveryIssue, Mix, MixItem
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import Dislike, PlayEvent
from app.models.system import Job
from app.providers.base import Candidate
from app.search_schemas import SearchOut, SearchTrackOut
from app.security import encrypt, hash_token
from app.services import svc
from tests.support import filed_track


@pytest.fixture
async def ext_env(hub_env: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict]:
    init_engine()
    app = create_app()
    async with session_scope() as s:
        user = User(
            nd_username="alice",
            nd_password_enc=encrypt("secretpw"),
            is_admin=True,
            role="admin",
            last_seen_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3),
        )
        s.add(user)
        await s.flush()
        user_id = user.id
        token = await auth.create_session(s, user_id)
        await s.commit()

    old_last_seen = user.last_seen_at
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://hub",
        cookies={auth.COOKIE: token},
    ) as cookie_client, httpx.AsyncClient(
        transport=transport,
        base_url="http://hub",
    ) as anon_client:
        yield {
            "music": hub_env,
            "user_id": user_id,
            "old_last_seen": old_last_seen,
            "cookie": cookie_client,
            "anon": anon_client,
            "cookie_value": token,
            "monkeypatch": monkeypatch,
        }
    await listen.reset()
    await dispose()


async def _add_library_track(
    music: Path,
    *,
    filename: str,
    title: str,
    artist: str,
    album: str = "Тестовый альбом",
    codec: str = "mp3",
    size_bytes: int = 2048,
    cover_bytes: bytes | None = None,
) -> tuple[int, Path]:
    async with session_scope() as s:
        alb = Album(uid=str(uuid.uuid4()), title=album, album_artist=artist)
        s.add(alb)
        await s.flush()
        rel_dir = album_reldir(alb)
        full_dir = music / "library" / rel_dir
        full_dir.mkdir(parents=True, exist_ok=True)
        audio = full_dir / filename
        audio.write_bytes(b"A" * size_bytes)
        if cover_bytes is not None:
            (full_dir / "cover.jpg").write_bytes(cover_bytes)
            alb.cover_path = (rel_dir / "cover.jpg").as_posix()
        rel_path = (rel_dir / filename).as_posix()
        track = filed_track(
            uid=str(uuid.uuid4()),
            path=rel_path,
            nd_song_id=f"nd-{filename}",
            ref=f"ym:lib-{filename}",
            artist=artist,
            title=title,
            album=album,
            album_id=alb.id,
            duration_s=180,
            source="hitmoz",
            codec=codec,
            bitrate_kbps=320,
            fingerprint=fingerprint(artist, title),
        )
        s.add(track)
        await s.commit()
        return track.id, audio


def _make_big_png() -> bytes:
    img = Image.new("RGBA", (1200, 1200), (20, 140, 220, 255))
    for y in range(0, 1200, 8):
        for x in range(0, 1200, 8):
            img.putpixel((x, y), ((x * 3) % 256, (y * 5) % 256, ((x + y) * 7) % 256, 200))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def test_pat_lifecycle_hashing_and_immediate_revoke(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    user_id = ext_env["user_id"]

    # Create PAT
    r = await cookie.post("/api/auth/tokens", json={"name": "Telegram-бот", "expires_in_days": 30})
    assert r.status_code == 201, r.text
    created = r.json()
    raw_token = created["token"]
    assert raw_token.startswith("hm_pat_")
    assert created["token_prefix"] == raw_token[:13]
    assert created["scopes"] == ["ext:audio"]
    assert created["expires_at"] is not None

    # DB stores only SHA-256 hash, never plaintext
    async with session_scope() as s:
        row = await s.get(ApiToken, created["id"])
        assert row is not None
        assert row.user_id == user_id
        assert row.token_hash == hash_token(raw_token)
        assert row.token_hash != raw_token
        assert raw_token not in row.token_prefix

    # Listing omits plaintext secret
    r_list = await cookie.get("/api/auth/tokens")
    assert r_list.status_code == 200
    items = r_list.json()
    assert len(items) == 1
    assert "token" not in items[0]
    assert items[0]["name"] == "Telegram-бот"

    # Invalid scope rejected
    r_bad_scope = await cookie.post("/api/auth/tokens", json={"name": "bad", "scopes": ["admin:all"]})
    assert r_bad_scope.status_code == 422

    # Warm PAT cache with a valid request
    track_id, _ = await _add_library_track(
        ext_env["music"],
        filename="song.mp3",
        title="Группа крови",
        artist="Кино",
    )
    bearer = {"Authorization": f"Bearer {raw_token}"}
    ok = await anon.get(f"/api/ext/v1/resolve?ref={track_id}", headers=bearer)
    assert ok.status_code == 200, ok.text

    # Revoke immediately invalidates even the warm 60s in-memory cache
    r_del = await cookie.delete(f"/api/auth/tokens/{created['id']}")
    assert r_del.status_code == 200
    after_revoke = await anon.get(f"/api/ext/v1/resolve?ref={track_id}", headers=bearer)
    assert after_revoke.status_code == 401

    # Cap per user
    for idx in range(api_tokens.MAX_TOKENS_PER_USER):
        res = await cookie.post("/api/auth/tokens", json={"name": f"Key {idx}"})
        assert res.status_code == 201
    over = await cookie.post("/api/auth/tokens", json={"name": "Too many"})
    assert over.status_code == 409


async def test_pat_least_privilege_boundaries(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    track_id, _ = await _add_library_track(
        ext_env["music"],
        filename="guard.mp3",
        title="Перемен",
        artist="Кино",
    )

    r = await cookie.post("/api/auth/tokens", json={"name": "Bot"})
    assert r.status_code == 201
    token = r.json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Allowed read-only endpoints
    assert (await anon.get(f"/api/ext/v1/resolve?ref=lib:{track_id}", headers=bearer)).status_code == 200
    assert (await anon.get(f"/api/listen/stream?ref=lib:{track_id}", headers=bearer)).status_code == 200

    # Forbidden mutating, security, and admin endpoints
    for method, url, payload in (
        ("POST", "/api/auth/tokens", {"name": "escalate"}),
        ("GET", "/api/auth/tokens", None),
        ("DELETE", f"/api/auth/tokens/{r.json()['id']}", None),
        ("POST", "/api/auth/password/change", {"current_password": "secretpw", "new_password": "newpassword123"}),
        ("DELETE", f"/api/library/tracks/{track_id}", None),
        ("POST", "/api/search/history", {"kind": "query", "title": "Кино"}),
        ("GET", "/api/admin/users", None),
        ("GET", "/api/telegram", None),
        ("GET", "/api/backup", None),
        ("GET", "/api/auth/me", None),
    ):
        resp = await anon.request(method, url, json=payload, headers=bearer)
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}: {resp.text}"

    # Token management endpoints reject PAT even when a valid browser cookie is ALSO attached
    both_headers = {**bearer, "Cookie": f"{auth.COOKIE}={ext_env['cookie_value']}"}
    assert (await anon.post("/api/auth/tokens", json={"name": "sneaky"}, headers=both_headers)).status_code == 403
    assert (await anon.get("/api/auth/tokens", headers=both_headers)).status_code == 403
    assert (await anon.delete(f"/api/auth/tokens/{r.json()['id']}", headers=both_headers)).status_code == 403

    # Revoked/invalid PAT fails closed (401) even if cookie is present
    bad_pat = {"Authorization": "Bearer hm_pat_invalid_token_value", "Cookie": f"{auth.COOKIE}={ext_env['cookie_value']}"}
    assert (await anon.get(f"/api/ext/v1/resolve?ref=lib:{track_id}", headers=bad_pat)).status_code == 401
    assert (await anon.get(f"/api/ext/v1/resolve?ref=lib:{track_id}", headers={"Authorization": "Bearer opaque"})).status_code == 401


async def test_zero_listener_side_effects_for_pat_and_query_flag(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]
    old_last_seen = ext_env["old_last_seen"]
    user_id = ext_env["user_id"]

    track_id, quiet_path = await _add_library_track(
        ext_env["music"],
        filename="quiet.mp3",
        title="Спокойная ночь",
        artist="Кино",
    )

    ephemeral_path = ext_env["music"].parent / "data" / "staging" / "listen" / "ephemeral.mp3"
    ephemeral_path.parent.mkdir(parents=True, exist_ok=True)
    ephemeral_path.write_bytes(b"E" * 1024)

    cand = Candidate(
        provider="hitmoz",
        provider_id="hm-999",
        artist="Test Artist",
        title="Ephemeral Song",
        duration_s=200,
        bitrate_kbps=320,
        download_url="https://example.invalid/ephemeral.mp3",
        page_url="https://example.invalid/page",
    )
    ephemeral_choice = listen_state.Choice(
        ref="hm:999",
        kind="full",
        artist="Test Artist",
        title="Ephemeral Song",
        duration_s=200,
        candidate=cand,
        local=ephemeral_path,
        verified=True,
        query={"album_title": "Временный альбом"},
    )

    async def fake_choose(ref: str, *, background: bool = False, stale=None):
        if ref == f"lib:{track_id}":
            return listen_state.Choice(
                ref=ref,
                kind="library",
                artist="Кино",
                title="Спокойная ночь",
                duration_s=180,
                path=quiet_path,
                nd_song_id="nd-quiet.mp3",
            )
        if ref in ("hm:999", "ym:ephemeral"):
            return ephemeral_choice
        raise listen_state.ListenError(404, "Не найдено")

    async def fake_open_media(ref: str, range_header: str | None, **kwargs):
        assert kwargs.get("record_heard") is False
        c = await fake_choose(ref)
        path = c.path or c.local
        return listen_state.Media(choice=c, path=path, media_type="audio/mpeg")

    listened_calls: list[tuple[int, str]] = []

    async def spy_listened(uid: int, ref: str) -> None:
        listened_calls.append((uid, ref))

    mp.setattr(listen_resolve, "choose", fake_choose)
    mp.setattr(listen, "choose", fake_choose)
    mp.setattr(listen, "open_media", fake_open_media)
    mp.setattr(imports_core, "listened", spy_listened)
    mp.setattr(activity, "_last", float("-inf"))
    # Pre-seed completed server copy so `listen.materialize_file` runs its real `_server_copy` path offline.
    listen_state._copies["hm:999"] = listen_state._Copy(
        cand=cand,
        path=ephemeral_path,
        prio=listen_state.Priority(False),
        media_type="audio/mpeg",
        size=1024,
        have=1024,
        done=True,
    )

    async def _no_nd_ping(self) -> None:
        return None

    mp.setattr(NavidromeClient, "ping", _no_nd_ping)

    r_tok = await cookie.post("/api/auth/tokens", json={"name": "QuietBot"})
    token = r_tok.json()["token"]
    token_id = r_tok.json()["id"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Reset last_seen_at after the interactive cookie call created the PAT so only PAT calls are measured.
    async with session_scope() as s:
        u = await s.get(User, user_id)
        assert u is not None
        u.last_seen_at = old_last_seen
        await s.commit()
    auth.clear_auth_cache()

    # Track count before calling ephemeral catalog refs (`hitmoz:` alias normalized to `hm:`)
    async with session_scope() as s:
        tracks_before = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_before = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)
        user_before = await s.get(User, ext_env["user_id"])
        assert user_before is not None
        user_before.last_seen_at = ext_env["old_last_seen"]
        await s.commit()

    # PAT calls across /api/ext/v1/* and /api/listen/stream
    assert (await anon.get(f"/api/ext/v1/resolve?ref={track_id}", headers=bearer)).status_code == 200
    r_eph = await anon.get("/api/ext/v1/resolve?ref=hitmoz:999", headers=bearer)
    assert r_eph.status_code == 200
    assert r_eph.json()["album_title"] == "Временный альбом"
    assert (await anon.get("/api/ext/v1/audio?ref=hitmoz:999", headers=bearer)).status_code == 200
    assert (await anon.get("/api/ext/v1/audio?ref=ym:ephemeral", headers=bearer)).status_code == 200
    assert (await anon.get("/api/listen/stream?ref=ym:ephemeral", headers=bearer)).status_code == 200

    # PAT calls must never touch User.last_seen_at
    async with session_scope() as s:
        db_user_after_pat = await s.get(User, user_id)
        db_token = await s.get(ApiToken, token_id)
    assert db_user_after_pat is not None and db_user_after_pat.last_seen_at == old_last_seen
    assert db_token is not None and db_token.last_used_at is not None

    # Repeat call within 5 minutes keeps the exact same `last_used_at` (throttled)
    first_used = db_token.last_used_at
    assert (await anon.get(f"/api/ext/v1/resolve?ref={track_id}", headers=bearer)).status_code == 200
    async with session_scope() as s:
        db_token_2 = await s.get(ApiToken, token_id)
    assert db_token_2 is not None and db_token_2.last_used_at == first_used

    # Interactive cookie session with explicit `?side_effects=0`
    r_listen_meta = await cookie.get("/api/listen?ref=ym:ephemeral&side_effects=0")
    assert r_listen_meta.status_code == 200
    assert "side_effects=0" in r_listen_meta.json()["stream_url"]
    assert (await cookie.get("/api/listen/stream?ref=ym:ephemeral&side_effects=0")).status_code == 200

    # Verify zero side-effects across both PAT and explicit ?side_effects=0 calls
    assert listened_calls == []
    assert activity.listening() is False

    async with session_scope() as s:
        tracks_after = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_after = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)

    assert tracks_after == tracks_before
    assert plays_after == plays_before


async def test_audio_transcode_accel_search_and_thumb_guarantees(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]

    big_png = _make_big_png()
    mp3_id, mp3_path = await _add_library_track(
        ext_env["music"],
        filename="direct.mp3",
        title="Звезда по имени Солнце",
        artist="Кино",
        codec="mp3",
        size_bytes=2048,
        cover_bytes=big_png,
    )
    opus_id, opus_path = await _add_library_track(
        ext_env["music"],
        filename="voice.opus",
        title="Opus Track",
        artist="Tester",
        codec="opus",
        size_bytes=1024,
    )
    flac_id, flac_path = await _add_library_track(
        ext_env["music"],
        filename="heavy.flac",
        title="Heavy Lossless",
        artist="Tester",
        codec="flac",
        size_bytes=4096,
    )

    convert_calls: list[str] = []

    async def fake_convert(src: Path, ident: str, enc):
        convert_calls.append(f"{src.name}:{enc.name}")
        out = src.with_suffix(f".{enc.name}.m4a")
        out.write_bytes(b"M" * 512)
        return out

    async def fake_codec(src: Path, ident: str) -> str | None:
        return "opus" if src.suffix == ".opus" else "aac"

    async def fake_materialize(ref: str):
        mapping = {
            f"lib:{mp3_id}": (mp3_path, "audio/mpeg", "Кино", "Звезда по имени Солнце"),
            f"lib:{opus_id}": (opus_path, "audio/ogg", "Tester", "Opus Track"),
            f"lib:{flac_id}": (flac_path, "audio/flac", "Tester", "Heavy Lossless"),
        }
        path, mime, artist, title = mapping[ref]
        choice = listen_state.Choice(ref=ref, kind="library", artist=artist, title=title, duration_s=180, path=path)
        return choice, path, f"lib:{path}", mime

    async def fake_search(q: str, user: User, s, *, include_personal: bool = True):
        assert include_personal is False
        return SearchOut(
            tracks=[
                SearchTrackOut(
                    ref=f"lib:{mp3_id}",
                    source="ym",
                    id="1",
                    title="Звезда по имени Солнце",
                    artist="Кино",
                    artists=["Кино"],
                    album_title="Тестовый альбом",
                    duration_s=180,
                    owned=True,
                    file=FileOut(codec="mp3", bitrate_kbps=320),
                )
            ]
        )

    mp.setattr(light, "convert", fake_convert)
    mp.setattr(light, "codec", fake_codec)
    mp.setattr(listen, "materialize_file", fake_materialize)
    mp.setattr(external_api, "catalog_search", fake_search)
    mp.setattr(external_api, "TELEGRAM_MAX_FILE_BYTES", 2048)

    r_tok = await cookie.post("/api/auth/tokens", json={"name": "MediaBot"})
    bearer = {"Authorization": f"Bearer {r_tok.json()['token']}"}

    # 1. Search reuses canonical catalog_search
    r_search = await anon.get("/api/ext/v1/search?q=Кино&limit=5", headers=bearer)
    assert r_search.status_code == 200, r_search.text
    item = r_search.json()["items"][0]
    assert item["ref"] == f"lib:{mp3_id}"
    assert item["owned"] is True
    assert item["codec"] == "mp3"
    assert item["audio_url"].startswith("/api/ext/v1/audio?ref=")
    assert item["resolve_url"].startswith("/api/ext/v1/resolve?ref=")
    assert item["thumb_url"].startswith("/api/ext/v1/thumb?ref=")

    # 2. MP3 <= limit served directly without re-encoding
    r_mp3_meta = await anon.get(f"/api/ext/v1/resolve?ref={mp3_id}", headers=bearer)
    assert r_mp3_meta.status_code == 200
    assert r_mp3_meta.json()["transcoded"] is False
    assert r_mp3_meta.json()["media_type"] == "audio/mpeg"
    assert r_mp3_meta.json()["filename"].endswith(".mp3")
    assert convert_calls == []

    # Direct mode FileResponse + HEAD support
    r_audio = await anon.get(f"/api/ext/v1/audio?ref={mp3_id}", headers=bearer)
    assert r_audio.status_code == 200
    assert r_audio.headers["x-homemusic-transcoded"] == "0"
    assert "filename*=UTF-8''" in r_audio.headers["content-disposition"]
    assert len(r_audio.content) == 2048

    r_head = await anon.head(f"/api/ext/v1/audio?ref={mp3_id}", headers=bearer)
    assert r_head.status_code == 200
    assert r_head.content == b""

    # X-Accel-Redirect mode behind Caddy
    r_accel = await anon.get(
        f"/api/ext/v1/audio?ref={mp3_id}",
        headers={**bearer, listen_api.ACCEL_HEADER: "1"},
    )
    assert r_accel.status_code == 200
    assert r_accel.headers["x-accel-redirect"].startswith("/_files/music/")
    assert r_accel.headers["content-type"] == "audio/mpeg"
    assert r_accel.headers["content-length"] == "2048"
    assert "filename*=UTF-8''" in r_accel.headers["content-disposition"]
    assert r_accel.content == b""

    # 3. Opus source -> transcoded to AAC .m4a
    r_opus = await anon.get(f"/api/ext/v1/resolve?ref={opus_id}", headers=bearer)
    assert r_opus.status_code == 200
    assert r_opus.json()["transcoded"] is True
    assert r_opus.json()["media_type"] == "audio/mp4"
    assert r_opus.json()["filename"].endswith(".m4a")
    assert "voice.opus:playable" in convert_calls

    # 4. Oversize FLAC -> transcoded to AAC .m4a within limit
    r_flac = await anon.get(f"/api/ext/v1/audio?ref={flac_id}", headers=bearer)
    assert r_flac.status_code == 200
    assert r_flac.headers["content-type"] == "audio/mp4"
    assert r_flac.headers["x-homemusic-transcoded"] == "1"
    assert "heavy.flac:aac" in convert_calls

    # 5. Thumbnail endpoint returns baseline RGB JPEG <= 320x320 and <= 200 KB
    r_thumb = await anon.get(f"/api/ext/v1/thumb?ref={mp3_id}", headers=bearer)
    assert r_thumb.status_code == 200
    assert r_thumb.headers["content-type"] == "image/jpeg"
    assert len(r_thumb.content) <= external_api.TELEGRAM_THUMB_MAX_BYTES
    with Image.open(io.BytesIO(r_thumb.content)) as im:
        assert im.format == "JPEG"
        assert im.mode == "RGB"
        assert im.width <= 320 and im.height <= 320
        assert not im.info.get("progression")

    # 6. Missing artwork returns 404
    assert (await anon.get(f"/api/ext/v1/thumb?ref={opus_id}", headers=bearer)).status_code == 404

    # 7. External catalog artwork fetched through `covers.fetch_cover` (never bare httpx)
    async def fake_fetch_cover(url: str, *, max_bytes: int | None = None) -> bytes | None:
        return big_png

    async def fake_remembered(ref: str):
        if ref == "ym:cov1":
            return CatalogTrack(
                ref="ym:cov1",
                source="ym",
                id="cov1",
                title="T",
                artist="A",
                cover_url="https://avatars.yandex.net/get-music-content/1/cover/400x400",
            )
        return None

    mp.setattr(external_api, "remembered_track", fake_remembered)
    mp.setattr(covers, "fetch_cover", fake_fetch_cover)
    r_ext_thumb = await anon.get("/api/ext/v1/thumb?ref=ym:cov1", headers=bearer)
    assert r_ext_thumb.status_code == 200
    assert r_ext_thumb.headers["content-type"] == "image/jpeg"
    assert len(r_ext_thumb.content) <= external_api.TELEGRAM_THUMB_MAX_BYTES


async def test_expanded_resolve_version_open_url_service_links_and_timeout_resilience(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]

    mp.setattr(get_settings(), "public_hub_url", "https://music.example.com")

    track_id, track_path = await _add_library_track(
        ext_env["music"],
        filename="remaster.mp3",
        title="Группа крови",
        artist="Кино",
        album="Группа крови",
    )
    eph_path = ext_env["music"].parent / "data" / "staging" / "listen" / "ym_eph.mp3"
    eph_path.parent.mkdir(parents=True, exist_ok=True)
    eph_path.write_bytes(b"Y" * 1024)

    async with session_scope() as s:
        song = Song(preferred_track_id=track_id)
        s.add(song)
        await s.flush()
        s.add(SongTrack(track_id=track_id, song_id=song.id, label="Remastered"))
        s.add(TrackLink(track_id=track_id, service="spotify", external_id="3spTrackId123"))
        s.add(TrackLink(track_id=track_id, service="yandex", external_id="551122"))
        s.add(TrackLink(track_id=track_id, service="deezer", external_id="998877"))
        await s.commit()

    async def fake_materialize(ref: str):
        if ref == f"lib:{track_id}":
            choice = listen_state.Choice(
                ref=ref,
                kind="library",
                artist="Кино",
                title="Группа крови",
                duration_s=285,
                path=track_path,
            )
            return choice, track_path, f"lib:{track_id}", "audio/mpeg"
        if ref == "ym:777888":
            choice = listen_state.Choice(
                ref=ref,
                kind="full",
                artist="Deftones",
                title="Change",
                duration_s=300,
                local=eph_path,
                query={"album_title": "White Pony"},
            )
            return choice, eph_path, "ym:777888", "audio/mpeg"
        raise listen_state.ListenError(404, "Не найдено")

    class BrokenSpotify:
        async def search(self, *args, **kwargs):
            raise httpx.ReadTimeout("spotify timed out")

    mp.setattr(listen, "materialize_file", fake_materialize)
    mp.setattr(svc, "spotify", BrokenSpotify())

    r_tok = await cookie.post("/api/auth/tokens", json={"name": "ResolveBot"})
    bearer = {"Authorization": f"Bearer {r_tok.json()['token']}"}

    r_lib = await anon.get(f"/api/ext/v1/resolve?ref={track_id}", headers=bearer)
    assert r_lib.status_code == 200, r_lib.text
    body_lib = r_lib.json()
    assert body_lib["version_label"] == "Remastered"
    assert body_lib["display_title"] == "Группа крови (Remastered)"
    assert body_lib["open_url"].startswith("https://music.example.com/open?")
    assert "sp=3spTrackId123" in body_lib["open_url"]
    services = {item["service"]: item["url"] for item in body_lib["service_links"]}
    assert services["spotify"] == "https://open.spotify.com/track/3spTrackId123"
    assert services["yandex"] == "https://music.yandex.ru/track/551122"
    assert "deezer" not in services

    async with session_scope() as s:
        tracks_before = int(await s.scalar(select(func.count(Track.id))) or 0)
        links_before = int(await s.scalar(select(func.count()).select_from(TrackLink)) or 0)

    r_eph = await anon.get("/api/ext/v1/resolve?ref=ym:777888", headers=bearer)
    assert r_eph.status_code == 200, r_eph.text
    body_eph = r_eph.json()
    assert body_eph["version_label"] is None
    assert body_eph["display_title"] == "Change"
    assert body_eph["open_url"].startswith("https://music.example.com/open?")
    eph_services = {item["service"]: item["url"] for item in body_eph["service_links"]}
    assert eph_services == {"yandex": "https://music.yandex.ru/track/777888"}

    async with session_scope() as s:
        tracks_after = int(await s.scalar(select(func.count(Track.id))) or 0)
        links_after = int(await s.scalar(select(func.count()).select_from(TrackLink)) or 0)
    assert tracks_after == tracks_before
    assert links_after == links_before


async def test_ext_social_scope_isolation_rbac_and_privacy_hidden(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    alice_id = ext_env["user_id"]

    async with session_scope() as s:
        bob = User(nd_username="bob", nd_password_enc=encrypt("pw"), is_admin=False, role="user", show_stats=True)
        charlie = User(
            nd_username="charlie",
            nd_password_enc=encrypt("pw"),
            is_admin=False,
            role="user",
            show_stats=False,
        )
        s.add_all([bob, charlie])
        await s.flush()
        bob_id, charlie_id = bob.id, charlie.id
        bob_cookie = await auth.create_session(s, bob_id)
        s.add_all(
            [
                TelegramAccount(user_id=alice_id, bot_id="bot1", telegram_id="1001", name="Алиса"),
                TelegramAccount(user_id=bob_id, bot_id="bot1", telegram_id="2002", name="Боб"),
                TelegramAccount(user_id=charlie_id, bot_id="bot1", telegram_id="3003", name="Чарли"),
            ]
        )
        await s.commit()

    # 1. Default ext:audio token has zero access to /api/ext/v1/social/* or internal user routes
    r_audio = await cookie.post("/api/auth/tokens", json={"name": "AudioOnly"})
    assert r_audio.status_code == 201
    assert r_audio.json()["scopes"] == ["ext:audio"]
    audio_bearer = {"Authorization": f"Bearer {r_audio.json()['token']}"}

    for url in (
        "/api/ext/v1/social/squad-tastes?telegram_ids=1001",
        "/api/ext/v1/social/recommendations?telegram_ids=1001",
        "/api/ext/v1/social/match-track?telegram_ids=1001&artist=Кино&title=Перемен",
        "/api/ext/v1/social/recent-shares?chat_id=-100555",
        "/api/users",
        "/api/dislikes",
        "/api/for-you",
        "/api/mixes/today",
        "/api/links/share-friends?artist=Кино&title=Перемен",
        "/api/playlists",
        "/api/starred",
        "/api/search/history",
        "/api/taste/exclusions",
    ):
        resp = await anon.get(url, headers=audio_bearer)
        assert resp.status_code == 403, f"{url} -> {resp.status_code}: {resp.text}"

    # 2. Non-admin can create ext:social token and read ONLY their own telegram_id
    r_bob_tok = await anon.post(
        "/api/auth/tokens",
        json={"name": "BobSocial", "scopes": ["ext:audio", "ext:social"]},
        cookies={auth.COOKIE: bob_cookie},
    )
    assert r_bob_tok.status_code == 201
    bob_bearer = {"Authorization": f"Bearer {r_bob_tok.json()['token']}"}

    own_ok = await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=2002", headers=bob_bearer)
    assert own_ok.status_code == 200
    assert own_ok.json()["items"][0]["hm_username"] == "bob"

    assert (
        await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=2002,1001", headers=bob_bearer)
    ).status_code == 403
    assert (
        await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=9999", headers=bob_bearer)
    ).status_code == 403
    assert (
        await anon.get("/api/ext/v1/social/recent-shares?chat_id=-100555", headers=bob_bearer)
    ).status_code == 403

    # 3. Admin ext:social token can read squad members, but show_stats=False remains strictly hidden
    t_hidden, _ = await _add_library_track(
        ext_env["music"],
        filename="secret_charlie.mp3",
        title="Секретный трек",
        artist="Секретный артист",
    )
    async with session_scope() as s:
        pl = Playlist(user_id=charlie_id, kind="liked", name="Любимое")
        s.add(pl)
        await s.flush()
        s.add(PlaylistItem(playlist_id=pl.id, track_id=t_hidden, position=0))
        s.add(Dislike(user_id=charlie_id, artist_ref="sp:bad", artist="Скрытый дизлайк", source="pwa"))
        await s.commit()

    r_admin_tok = await cookie.post(
        "/api/auth/tokens",
        json={"name": "AdminSquadBot", "scopes": ["ext:audio", "ext:social"]},
    )
    assert r_admin_tok.status_code == 201
    admin_bearer = {"Authorization": f"Bearer {r_admin_tok.json()['token']}"}

    r_squad = await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=1001,3003,9999", headers=admin_bearer)
    assert r_squad.status_code == 200, r_squad.text
    by_tg = {it["telegram_id"]: it for it in r_squad.json()["items"]}

    assert by_tg["3003"]["linked"] is True
    assert by_tg["3003"]["privacy_hidden"] is True
    assert by_tg["3003"]["top_artists"] == []
    assert by_tg["3003"]["top_genres"] == []
    assert by_tg["3003"]["recent_obsessions"] == []
    assert by_tg["3003"]["disliked_artists"] == []
    assert by_tg["3003"]["disliked_refs"] == []

    assert by_tg["9999"]["linked"] is False
    assert by_tg["9999"]["hm_username"] is None

    # 4. Personal-only tracks never leak into squad-tastes, recommendations, or match-track by ref
    t_personal, _ = await _add_library_track(
        ext_env["music"],
        filename="private_memo.mp3",
        title="Личный черновик",
        artist="Приватный автор",
    )
    async with session_scope() as s:
        p_tr = await s.get(Track, t_personal)
        assert p_tr is not None
        p_tr.personal_only = True
        pl_alice = Playlist(user_id=alice_id, kind="liked", name="Любимое")
        s.add(pl_alice)
        await s.flush()
        s.add(PlaylistItem(playlist_id=pl_alice.id, track_id=t_personal, position=0))
        await s.commit()

    r_after_personal = await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=1001", headers=admin_bearer)
    assert r_after_personal.status_code == 200
    assert "Приватный автор" not in r_after_personal.json()["items"][0]["top_artists"]
    assert (
        await anon.get(f"/api/ext/v1/social/match-track?telegram_ids=1001&ref=lib:{t_personal}", headers=admin_bearer)
    ).status_code == 404
    assert (
        await anon.get("/api/ext/v1/social/recent-shares?chat_id=--100555", headers=admin_bearer)
    ).status_code == 400

    # 5. Live DB admin demotion revokes cross-user ext:social access immediately without waiting for PAT cache TTL
    async with session_scope() as s:
        alice_row = await s.get(User, alice_id)
        assert alice_row is not None
        alice_row.is_admin = False
        alice_row.role = "user"
        await s.commit()

    assert (
        await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=1001,2002", headers=admin_bearer)
    ).status_code == 403


async def test_ext_social_squad_tastes_recommendations_and_match_track_zero_side_effects(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]
    alice_id = ext_env["user_id"]

    t_kino, _ = await _add_library_track(
        ext_env["music"],
        filename="kino_post.mp3",
        title="Спокойная ночь",
        artist="Кино",
    )
    t_deftones, _ = await _add_library_track(
        ext_env["music"],
        filename="deftones.mp3",
        title="Change",
        artist="Deftones",
    )
    t_bad, _ = await _add_library_track(
        ext_env["music"],
        filename="disliked.mp3",
        title="Плохой трек",
        artist="Хейтер",
    )

    now_naive = datetime.now(UTC).replace(tzinfo=None)
    async with session_scope() as s:
        bob = User(nd_username="roman", nd_password_enc=encrypt("pw"), is_admin=False, role="user", show_stats=True)
        s.add(bob)
        await s.flush()
        bob_id = bob.id

        tr_k = await s.get(Track, t_kino)
        tr_d = await s.get(Track, t_deftones)
        assert tr_k is not None and tr_d is not None
        tr_k.genre = "Пост-панк"
        tr_d.genre = "Шугейз"

        s.add_all(
            [
                TelegramAccount(user_id=alice_id, bot_id="bot1", telegram_id="1001", name="Алиса"),
                TelegramAccount(user_id=bob_id, bot_id="bot1", telegram_id="2002", name="Роман"),
            ]
        )

        pl_a = Playlist(user_id=alice_id, kind="liked", name="Любимое")
        pl_b = Playlist(user_id=bob_id, kind="liked", name="Любимое")
        s.add_all([pl_a, pl_b])
        await s.flush()
        s.add_all(
            [
                PlaylistItem(playlist_id=pl_a.id, track_id=t_kino, position=0),
                PlaylistItem(playlist_id=pl_a.id, track_id=t_deftones, position=1),
                PlaylistItem(playlist_id=pl_b.id, track_id=t_deftones, position=0),
            ]
        )

        for idx in range(3):
            s.add(
                PlayEvent(
                    user_id=alice_id,
                    event_id=f"rep-{idx}",
                    ts=now_naive - timedelta(days=2, hours=idx),
                    kind="finish",
                    track_id=t_kino,
                    client="pwa",
                )
            )

        s.add(Dislike(user_id=bob_id, ref=f"lib:{t_bad}", artist="Хейтер", title="Плохой трек", source="pwa"))
        s.add(Dislike(user_id=alice_id, artist_ref="sp:inst", artist="Инстасамка", source="pwa"))

        daily_mix = Mix(user_id=alice_id, kind="daily", title="Микс дня", mode="normal", status="active")
        weekly_mix = Mix(user_id=bob_id, kind="weekly", title="Открытия недели", mode="discover", status="active")
        s.add_all([daily_mix, weekly_mix])
        await s.flush()

        s.add_all(
            [
                MixItem(
                    mix_id=daily_mix.id,
                    position=0,
                    state="active",
                    familiar=True,
                    track_id=t_deftones,
                    nd_song_id="nd-deftones.mp3",
                    generator="favorites",
                    score=0.92,
                    features_json={
                        "track": {
                            "ref": "ym:lib-deftones.mp3",
                            "source": "ym",
                            "id": "lib-deftones.mp3",
                            "title": "Change",
                            "artist": "Deftones",
                            "duration_s": 180,
                        }
                    },
                ),
                MixItem(
                    mix_id=weekly_mix.id,
                    position=0,
                    state="active",
                    familiar=False,
                    ref="sp:fresh123",
                    generator="playlist_cooccurrence",
                    score=0.88,
                    features_json={
                        "track": {
                            "ref": "sp:fresh123",
                            "source": "sp",
                            "id": "fresh123",
                            "title": "Судно",
                            "artist": "Molchat Doma",
                            "album_title": "Этажи",
                            "duration_s": 141,
                        }
                    },
                ),
                MixItem(
                    mix_id=weekly_mix.id,
                    position=1,
                    state="active",
                    familiar=False,
                    ref="sp:banned999",
                    generator="scene_2hop",
                    score=0.99,
                    features_json={
                        "track": {
                            "ref": "sp:banned999",
                            "source": "sp",
                            "id": "banned999",
                            "title": "Запрещённый хит",
                            "artist": "Инстасамка",
                            "duration_s": 120,
                        }
                    },
                ),
                MixItem(
                    mix_id=daily_mix.id,
                    position=1,
                    state="active",
                    familiar=False,
                    track_id=t_bad,
                    generator="ytm_radio",
                    score=0.95,
                    features_json={
                        "track": {
                            "ref": "ym:lib-disliked.mp3",
                            "source": "ym",
                            "id": "lib-disliked.mp3",
                            "title": "Плохой трек",
                            "artist": "Хейтер",
                            "duration_s": 180,
                        }
                    },
                ),
            ]
        )
        s.add(
            DiscoveryIssue(
                user_id=alice_id,
                week=now_naive.date(),
                tracks_json=[
                    {
                        "ref": "sp:fresh123",
                        "source": "sp",
                        "id": "fresh123",
                        "title": "Судно",
                        "artist": "Molchat Doma",
                        "album_title": "Этажи",
                        "duration_s": 141,
                    }
                ],
            )
        )
        await s.commit()

    mp.setattr(activity, "_last", float("-inf"))
    r_tok = await cookie.post(
        "/api/auth/tokens",
        json={"name": "RinSocialBot", "scopes": ["ext:audio", "ext:social"]},
    )
    bearer = {"Authorization": f"Bearer {r_tok.json()['token']}"}

    async with session_scope() as s:
        tracks_before = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_before = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)
        user_before = await s.get(User, ext_env["user_id"])
        assert user_before is not None
        user_before.last_seen_at = ext_env["old_last_seen"]
        await s.commit()

    # 1. Squad tastes
    r_tastes = await anon.get("/api/ext/v1/social/squad-tastes?telegram_ids=1001,2002", headers=bearer)
    assert r_tastes.status_code == 200, r_tastes.text
    alice_taste, bob_taste = r_tastes.json()["items"]
    assert "Кино" in alice_taste["top_artists"]
    assert "Deftones" in alice_taste["top_artists"]
    assert "Пост-панк" in alice_taste["top_genres"]
    assert alice_taste["recent_obsessions"][0]["ref"] == f"lib:{t_kino}"
    assert alice_taste["recent_obsessions"][0]["plays_7d"] == 3
    assert "Инстасамка" in alice_taste["disliked_artists"]
    assert "Любит" in alice_taste["summary_ru"]
    assert f"lib:{t_bad}" in bob_taste["disliked_refs"]

    # 2. Recommendations (auto, weekly, daily, overlap) — disliked artists & tracks strictly filtered out
    r_auto = await anon.get("/api/ext/v1/social/recommendations?telegram_ids=1001,2002&kind=auto&limit=5", headers=bearer)
    assert r_auto.status_code == 200, r_auto.text
    auto_items = r_auto.json()["items"]
    assert len(auto_items) == 1
    assert auto_items[0]["ref"] == "sp:fresh123"
    assert auto_items[0]["is_new_discovery"] is True
    assert set(auto_items[0]["for_telegram_ids"]) == {"1001", "2002"}
    assert set(auto_items[0]["for_names"]) == {"Алиса", "Роман"}
    assert auto_items[0]["audio_url"].startswith("/api/ext/v1/audio?ref=")

    r_daily = await anon.get("/api/ext/v1/social/recommendations?telegram_ids=1001,2002&kind=daily", headers=bearer)
    assert r_daily.status_code == 200
    daily_refs = [it["ref"] for it in r_daily.json()["items"]]
    assert f"lib:{t_deftones}" in daily_refs
    assert f"lib:{t_bad}" not in daily_refs

    r_overlap = await anon.get("/api/ext/v1/social/recommendations?telegram_ids=1001,2002&kind=overlap", headers=bearer)
    assert r_overlap.status_code == 200
    assert r_overlap.json()["items"][0]["ref"] == f"lib:{t_deftones}"

    # 3. Match-track by ref and by artist+title text
    r_match_fav = await anon.get(
        f"/api/ext/v1/social/match-track?telegram_ids=1001,2002&ref=lib:{t_deftones}",
        headers=bearer,
    )
    assert r_match_fav.status_code == 200, r_match_fav.text
    for m in r_match_fav.json()["matches"]:
        assert m["verdict"] == "already_favorite"
        assert m["affinity"] == 1.0

    r_match_text = await anon.get(
        "/api/ext/v1/social/match-track?telegram_ids=1001,2002&artist=Кино&title=Печаль",
        headers=bearer,
    )
    assert r_match_text.status_code == 200
    by_uid = {m["telegram_id"]: m for m in r_match_text.json()["matches"]}
    assert by_uid["1001"]["verdict"] in ("love", "likely_like")
    assert by_uid["1001"]["affinity"] >= 0.6

    r_match_disliked = await anon.get(
        "/api/ext/v1/social/match-track?telegram_ids=1001,2002&artist=Инстасамка&title=Любой",
        headers=bearer,
    )
    assert r_match_disliked.status_code == 200
    dis_by_uid = {m["telegram_id"]: m for m in r_match_disliked.json()["matches"]}
    assert dis_by_uid["1001"]["verdict"] == "disliked"
    assert dis_by_uid["1001"]["affinity"] < 0

    # Zero side-effects guarantee
    assert activity.listening() is False
    async with session_scope() as s:
        tracks_after = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_after = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)
    assert tracks_after == tracks_before
    assert plays_after == plays_before


async def test_ext_social_recent_shares_from_single_playlist_anonymous_and_7d_prune(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]
    alice_id = ext_env["user_id"]

    mp.setattr(get_settings(), "public_hub_url", "https://music.example.com")
    t1_id, _ = await _add_library_track(
        ext_env["music"],
        filename="share1.mp3",
        title="Пачка сигарет",
        artist="Кино",
    )
    t2_id, _ = await _add_library_track(
        ext_env["music"],
        filename="share2.mp3",
        title="Кончится лето",
        artist="Кино",
    )

    group_chat_id = "-100777888999"
    async with session_scope() as s:
        s.add(TelegramAccount(user_id=alice_id, bot_id="bot1", telegram_id="1001", name="Алиса"))
        grp = TelegramGroup(bot_id="bot1", chat_id=group_chat_id, kind="supergroup", title="Чат друзей")
        pl = Playlist(user_id=alice_id, kind="user", name="Вечерний плейлист", is_public=True)
        s.add_all([grp, pl])
        await s.flush()
        grp_pk = grp.id
        pl_id = pl.id
        s.add(PlaylistItem(playlist_id=pl_id, track_id=t2_id, position=0))
        s.add(
            TelegramRecentShare(
                shared_at=datetime.now(UTC) - timedelta(days=8),
                chat_id=group_chat_id,
                sender_telegram_id="1001",
                sender_username="alice",
                ref=f"lib:{t1_id}",
                artist="Старый",
                title="Протухший шеринг",
            )
        )
        await s.commit()

    class DummyBotClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def fake_shared_bot():
        return telegram.SharedBot(token="123:TEST", id="bot1", username="hm_test_bot")

    async def fake_can_send(client, bot, row, telegram_id: str) -> bool:
        return True

    async def fake_send_audio(*args, **kwargs) -> None:
        return None

    async def fake_send_playlist(*args, **kwargs) -> None:
        return None

    mp.setattr(telegram, "shared_bot", fake_shared_bot)
    mp.setattr(telegram, "bot_of", lambda token, timeout=10: DummyBotClient())
    mp.setattr(telegram_chats, "can_send", fake_can_send)
    mp.setattr(telegram, "send_audio", fake_send_audio)
    mp.setattr(telegram, "send_playlist", fake_send_playlist)

    # 1. Private DM share (chat=None) is never recorded in group recent-shares
    r_dm = await cookie.post("/api/telegram/send", json={"ref": "ym:lib-share1.mp3"})
    assert r_dm.status_code == 200, r_dm.text

    # 2. Group single-track share (named)
    r_grp1 = await cookie.post(
        "/api/telegram/send",
        json={"ref": "ym:lib-share1.mp3", "chat": grp_pk, "anonymous": False},
    )
    assert r_grp1.status_code == 200, r_grp1.text

    # 3. Group single-track share (anonymous=True hides sender identity)
    r_grp_anon = await cookie.post(
        "/api/telegram/send",
        json={"ref": "ym:lib-share1.mp3", "chat": grp_pk, "anonymous": True},
    )
    assert r_grp_anon.status_code == 200, r_grp_anon.text

    # 4. Group playlist share
    r_pl = await cookie.post(
        "/api/telegram/send-playlist",
        json={"playlist_id": str(pl_id), "track_ids": [t2_id], "chat": grp_pk, "anonymous": False},
    )
    assert r_pl.status_code == 200, r_pl.text

    r_tok = await cookie.post(
        "/api/auth/tokens",
        json={"name": "ShareWatcher", "scopes": ["ext:audio", "ext:social"]},
    )
    bearer = {"Authorization": f"Bearer {r_tok.json()['token']}"}

    r_recent = await anon.get(
        f"/api/ext/v1/social/recent-shares?chat_id={group_chat_id}&since_minutes=60",
        headers=bearer,
    )
    assert r_recent.status_code == 200, r_recent.text
    items = r_recent.json()["items"]
    assert len(items) == 3

    # Latest first: playlist track, anonymous track, named track
    assert items[0]["ref"] == f"lib:{t2_id}"
    assert items[0]["title"] == "Кончится лето"
    assert items[0]["sender_telegram_id"] == "1001"
    assert items[0]["sender_username"] == "alice"
    assert items[0]["open_url"].startswith("https://music.example.com/open?")

    assert items[1]["ref"] == f"lib:{t1_id}"
    assert items[1]["sender_telegram_id"] is None
    assert items[1]["sender_username"] is None

    assert items[2]["ref"] == f"lib:{t1_id}"
    assert items[2]["sender_telegram_id"] == "1001"
    assert items[2]["sender_username"] == "alice"

    # 8-day-old row was pruned automatically
    async with session_scope() as s:
        total_rows = int(await s.scalar(select(func.count(TelegramRecentShare.id))) or 0)
    assert total_rows == 3


async def test_ext_track_context_and_pat_song_facts_zero_side_effects(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]

    track_id, _ = await _add_library_track(
        ext_env["music"],
        filename="context_song.mp3",
        title="Digital Bath",
        artist="Deftones",
        album="White Pony",
    )
    personal_id, _ = await _add_library_track(
        ext_env["music"],
        filename="secret_demo.mp3",
        title="Private Voice Memo",
        artist="Secret Author",
    )

    long_verse = "\n".join(f"Line {idx}: You move like I want to see the world" for idx in range(1, 65))
    long_ru = [f"Строка {idx}: Ты движешься так, как я хочу видеть мир" for idx in range(1, 65)]
    src_lines = long_verse.split("\n")
    sig = lyrics_translations.sig_of(src_lines)

    async with session_scope() as s:
        p_tr = await s.get(Track, personal_id)
        assert p_tr is not None
        p_tr.personal_only = True

        s.add(
            Lyrics(
                track_id=track_id,
                kind="plain",
                source="lrclib",
                plain=long_verse,
                search_text=long_verse.casefold(),
            )
        )
        s.add(
            Lyrics(
                track_id=personal_id,
                kind="plain",
                source="file",
                plain="Secret personal words",
                search_text="secret personal words",
            )
        )
        s.add(
            LyricsTranslation(
                track_id=track_id,
                lang="ru",
                source_sig=sig,
                provider="amalgama",
                model="amalgama",
                prompt_ver=lyrics_translate.PROMPT_VERSION,
                lines_json=long_ru,
            )
        )
        s.add(
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Deftones", "Digital Bath"),
                track_id=track_id,
                status="found",
                genius_song_id=101,
                genius_url="https://genius.com/Deftones-digital-bath-lyrics",
                source_lang="en",
                payload_json={
                    "title": "Digital Bath",
                    "artist": "Deftones",
                    "about": "Recorded in Los Angeles during the White Pony sessions.",
                    "annotations": [
                        {"fragment": "Frag 1", "body": "Body 1", "verified": False, "votes": 10},
                        {"fragment": "Frag 2", "body": "Body 2", "verified": True, "votes": 5},
                        {"fragment": "Frag 3", "body": "Body 3", "verified": False, "votes": 40},
                        {"fragment": "Frag 4", "body": "Body 4", "verified": False, "votes": 25},
                        {"fragment": "Frag 5", "body": "Body 5", "verified": False, "votes": 2},
                    ],
                    "relations": [
                        {"kind": "samples", "artist": " Boards of Canada ", "title": "Music Is Math"},
                    ],
                    "release_date": "2000-06-20",
                    "writers": ["Chino Moreno", "Abe Cunningham"],
                    "producers": ["Terry Date"],
                },
                ru_json={
                    "about": "Записана в Лос-Анджелесе во время сессий альбома White Pony.",
                    "annotations": [
                        "Разбор 1",
                        "Авторская заметка Чино Морено",
                        "Разбор 3",
                        "Разбор 4",
                        "Разбор 5",
                    ],
                },
            )
        )
        s.add(
            SongFactsCache(
                lookup_key=song_facts.make_lookup_key("Molchat Doma", "Судно"),
                track_id=None,
                status="found",
                genius_song_id=202,
                genius_url="https://genius.com/Molchat-doma-sudno-lyrics",
                source_lang="ru",
                payload_json={
                    "title": "Судно",
                    "artist": "Molchat Doma",
                    "about": "Песня написана на стихи Бориса Рыжего.",
                    "annotations": [
                        {"fragment": "Эмалированное судно", "body": "Стихотворение 1997 года.", "verified": True, "votes": 33}
                    ],
                    "relations": [],
                    "release_date": "2018-09-07",
                    "writers": ["Борис Рыжий", "Егор Шкутко"],
                    "producers": ["Роман Комогорцев"],
                },
            )
        )
        await s.commit()

    def forbid_llm(*args, **kwargs):
        raise AssertionError("On-demand lyrics LLM translation must never be called by track-context")

    async def fake_genius_fetch(artist: str, title: str):
        return song_facts._FetchedFacts(None, None, None, False, {})

    async def fake_remembered(ref: str):
        if ref == "sp:eph_sudno":
            return CatalogTrack(ref="sp:eph_sudno", source="sp", id="eph_sudno", title="Судно", artist="Molchat Doma")
        return None

    mp.setattr(lyrics_translate, "translate_with_model", forbid_llm)
    mp.setattr(song_facts, "_fetch_genius_facts", fake_genius_fetch)
    mp.setattr("app.external_context.remembered_track", fake_remembered)

    r_tok = await cookie.post("/api/auth/tokens", json={"name": "ContextAudioBot"})
    assert r_tok.status_code == 201
    assert r_tok.json()["scopes"] == ["ext:audio"]
    bearer = {"Authorization": f"Bearer {r_tok.json()['token']}"}

    async with session_scope() as s:
        tracks_before = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_before = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)
        user_before = await s.get(User, ext_env["user_id"])
        assert user_before is not None
        user_before.last_seen_at = ext_env["old_last_seen"]
        await s.commit()

    # 1. GET /api/song-facts is allowed for ext:audio PAT, ignores ?force=true, and shields personal_only
    r_sf = await anon.get(f"/api/song-facts?track_id={track_id}&force=true", headers=bearer)
    assert r_sf.status_code == 200, r_sf.text
    assert r_sf.json()["found"] is True
    assert "White Pony" in r_sf.json()["about"]

    r_sf_priv = await anon.get(f"/api/song-facts?track_id={personal_id}", headers=bearer)
    assert r_sf_priv.status_code == 200
    assert r_sf_priv.json()["found"] is False

    # 2. Library track context: lyrics + Russian translation capped <= 1500 chars + top-4 ranked annotations
    r_ctx = await anon.get(f"/api/ext/v1/track-context?ref={track_id}", headers=bearer)
    assert r_ctx.status_code == 200, r_ctx.text
    ctx = r_ctx.json()
    assert ctx["found"] is True
    assert ctx["ref"] == f"lib:{track_id}"
    assert ctx["artist"] == "Deftones"
    assert ctx["title"] == "Digital Bath"
    assert ctx["lyrics_excerpt"] is not None and len(ctx["lyrics_excerpt"]) <= 1500
    assert ctx["lyrics_excerpt"].startswith("Line 1:")
    assert ctx["translation_ru_excerpt"] is not None and len(ctx["translation_ru_excerpt"]) <= 1500
    assert ctx["translation_ru_excerpt"].startswith("Строка 1:")
    assert "White Pony" in ctx["about_ru"]
    assert len(ctx["annotations"]) == 4
    assert ctx["annotations"][0]["verified"] is True
    assert ctx["annotations"][0]["body"] == "Авторская заметка Чино Морено"
    assert [a["votes"] for a in ctx["annotations"][1:]] == [40, 25, 10]
    assert ctx["relations"] == [{"kind": "samples", "artist": "Boards of Canada", "title": "Music Is Math"}]
    assert ctx["release_date"] == "2000-06-20"
    assert ctx["writers"] == ["Chino Moreno", "Abe Cunningham"]
    assert ctx["producers"] == ["Terry Date"]

    # 3. Ephemeral catalog ref resolves context without creating a Track row
    r_eph = await anon.get("/api/ext/v1/track-context?ref=sp:eph_sudno", headers=bearer)
    assert r_eph.status_code == 200, r_eph.text
    eph = r_eph.json()
    assert eph["found"] is True
    assert eph["ref"] == "sp:eph_sudno"
    assert eph["lyrics_excerpt"] is None
    assert eph["translation_ru_excerpt"] is None
    assert "Бориса Рыжего" in eph["about_ru"]
    assert eph["writers"] == ["Борис Рыжий", "Егор Шкутко"]

    # 4. Private personal_only track never leaks via track-context?ref=lib:<id> (nor via existence oracle with artist/title)
    r_priv_ctx = await anon.get(f"/api/ext/v1/track-context?ref=lib:{personal_id}", headers=bearer)
    assert r_priv_ctx.status_code == 200
    assert r_priv_ctx.json()["found"] is False
    assert r_priv_ctx.json()["lyrics_excerpt"] is None

    r_priv_combo = await anon.get(
        f"/api/ext/v1/track-context?ref=lib:{personal_id}&artist=Deftones&title=Digital+Bath",
        headers=bearer,
    )
    assert r_priv_combo.status_code == 200
    assert r_priv_combo.json()["found"] is True
    assert r_priv_combo.json()["ref"] == f"lib:{personal_id}"
    assert r_priv_combo.json()["lyrics_excerpt"] is None
    assert r_priv_combo.json()["translation_ru_excerpt"] is None

    # 5. Unknown song, broken catalog ref on /api/song-facts, and malformed/overflow ref validation
    r_miss = await anon.get("/api/ext/v1/track-context?artist=NoSuchBand999&title=NoSuchTrack999", headers=bearer)
    assert r_miss.status_code == 200
    assert r_miss.json()["found"] is False
    assert (await anon.get("/api/ext/v1/track-context", headers=bearer)).status_code == 400
    assert (await anon.get("/api/ext/v1/track-context?ref=%C2%B2", headers=bearer)).status_code == 400
    assert (await anon.get("/api/ext/v1/track-context?ref=lib:999999999999999", headers=bearer)).status_code == 400

    async def broken_catalog_track(ref: str):
        raise CatalogNotFound(f"missing {ref}")

    mp.setattr("app.song_facts.track_records.catalog_track", broken_catalog_track)
    r_sf_broken = await anon.get("/api/song-facts?ref=sp:missing_id", headers=bearer)
    assert r_sf_broken.status_code == 200
    assert r_sf_broken.json()["found"] is False

    # Zero side-effects guarantee (no Track/PlayEvent rows and no User.last_seen_at mutation)
    async with session_scope() as s:
        tracks_after = int(await s.scalar(select(func.count(Track.id))) or 0)
        plays_after = int(await s.scalar(select(func.count(PlayEvent.id))) or 0)
        user_after = await s.get(User, ext_env["user_id"])
    assert tracks_after == tracks_before
    assert plays_after == plays_before
    assert user_after is not None and user_after.last_seen_at == ext_env["old_last_seen"]


async def test_ext_social_send_track_delegated_bot_delivery_queued_fallbacks_and_share_log(ext_env: dict) -> None:
    cookie = ext_env["cookie"]
    anon = ext_env["anon"]
    mp = ext_env["monkeypatch"]

    mp.setattr(get_settings(), "public_hub_url", "https://music.example.com")
    track_id, _ = await _add_library_track(
        ext_env["music"],
        filename="delegated_send.mp3",
        title="Спокойная ночь",
        artist="Кино",
        album="Группа крови",
    )
    personal_id, _ = await _add_library_track(
        ext_env["music"],
        filename="delegated_private.mp3",
        title="Личный черновик",
        artist="Секрет",
    )
    queued_ready_id, _ = await _add_library_track(
        ext_env["music"],
        filename="deferred_downloaded.mp3",
        title="Digital Bath",
        artist="Deftones",
    )
    async with session_scope() as s:
        p_tr = await s.get(Track, personal_id)
        assert p_tr is not None
        p_tr.personal_only = True
        q_tr = await s.get(Track, queued_ready_id)
        assert q_tr is not None
        q_tr.ref = "sp:deferred_bath"
        bob = User(nd_username="bob_member", nd_password_enc=encrypt("pw"), is_admin=False, role="user")
        s.add(bob)
        await s.flush()
        bob_id = bob.id
        bob_cookie = await auth.create_session(s, bob_id)
        await s.commit()

    r_audio_tok = await cookie.post("/api/auth/tokens", json={"name": "SendAudioScopeBot"})
    assert r_audio_tok.status_code == 201
    audio_bearer = {"Authorization": f"Bearer {r_audio_tok.json()['token']}"}

    r_social_tok = await cookie.post(
        "/api/auth/tokens",
        json={"name": "SendSocialScopeBot", "scopes": ["ext:social"]},
    )
    assert r_social_tok.status_code == 201
    social_bearer = {"Authorization": f"Bearer {r_social_tok.json()['token']}"}

    r_bob_tok = await anon.post(
        "/api/auth/tokens",
        json={"name": "BobSendKey", "scopes": ["ext:audio"]},
        cookies={auth.COOKIE: bob_cookie},
    )
    assert r_bob_tok.status_code == 201
    bob_bearer = {"Authorization": f"Bearer {r_bob_tok.json()['token']}"}

    # 1. Bot not configured -> HTTP 200 with reason="bot_not_configured"
    async def no_bot():
        return None

    mp.setattr(telegram, "shared_bot", no_bot)
    r_unconf = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=audio_bearer,
        json={"chat_id": -100555111222, "ref": f"lib:{track_id}"},
    )
    assert r_unconf.status_code == 200, r_unconf.text
    assert r_unconf.json() == {
        "ok": False,
        "sent_via_bot": False,
        "queued": False,
        "reason": "bot_not_configured",
        "ref": None,
        "artist": None,
        "title": None,
    }

    # Configure shared bot + fake aiogram client
    bot_id_str = "777000111"
    good_chat_id = -100555111222
    foreign_chat_id = -100999888777
    kicked_chat_id = -100444333222
    sent_calls: list[dict] = []

    class FakeMemberBot:
        def __init__(self) -> None:
            self.session = SimpleNamespace(close=self._close)

        async def _close(self) -> None:
            return None

        async def get_chat_member(self, chat_id, user_id):
            method = GetChatMember(chat_id=1, user_id=int(user_id))
            if str(chat_id) == "@public_music_chan":
                if int(user_id) == int(bot_id_str):
                    return SimpleNamespace(status="administrator", can_post_messages=True)
                if int(user_id) == 2002:
                    return SimpleNamespace(status="member")
            if int(chat_id) == good_chat_id and int(user_id) == int(bot_id_str):
                return SimpleNamespace(status="administrator", can_post_messages=True)
            if int(chat_id) == kicked_chat_id and int(user_id) == int(bot_id_str):
                raise TelegramForbiddenError(method=method, message="Forbidden: bot was kicked from the supergroup chat")
            raise TelegramBadRequest(method=method, message="Bad Request: chat not found")

        async def get_chat(self, chat_id, **kw):
            if str(chat_id) == "@public_music_chan":
                return SimpleNamespace(id=-100888111000, type="channel", title="Канал", permissions=None)
            return SimpleNamespace(
                id=int(chat_id),
                type="supergroup",
                title="Чат друзей",
                permissions=None,
                username="friend_nick",
            )

    async def active_shared_bot():
        return telegram.SharedBot(id=bot_id_str, username="hm_shared_bot", token="777000111:TEST_KEY")

    async def capture_send_audio(token: str, chat_id: str, path: Path, **kw) -> None:
        sent_calls.append({"token": token, "chat_id": chat_id, "path": path, **kw})

    mp.setattr(telegram, "shared_bot", active_shared_bot)
    mp.setattr(telegram, "make_bot", lambda token, wait_s=30: FakeMemberBot())
    mp.setattr(telegram, "send_audio", capture_send_audio)
    external_telegram.clear_bot_chat_cache()

    # 2. Bot not in chat (positive DM chat_id, foreign group, or kicked group) -> HTTP 200 reason="bot_not_in_chat"
    for absent_chat in (4815162342, foreign_chat_id, str(kicked_chat_id)):
        r_absent = await anon.post(
            "/api/ext/v1/social/send-track",
            headers=audio_bearer,
            json={"chat_id": absent_chat, "ref": f"lib:{track_id}"},
        )
        assert r_absent.status_code == 200, r_absent.text
        assert r_absent.json() == {
            "ok": False,
            "sent_via_bot": False,
            "queued": False,
            "reason": "bot_not_in_chat",
            "ref": None,
            "artist": None,
            "title": None,
        }
    assert sent_calls == []

    # Non-admin without linked Telegram / group membership cannot delegate drops into admin groups
    r_bob_denied = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=bob_bearer,
        json={"chat_id": good_chat_id, "ref": f"lib:{track_id}"},
    )
    assert r_bob_denied.status_code == 403

    # Even with linked Telegram, a non-admin ordinary channel subscriber ("member") cannot post into a channel
    async with session_scope() as s:
        s.add(TelegramAccount(user_id=bob_id, bot_id=bot_id_str, telegram_id="2002", name="Боб"))
        await s.commit()
    r_bob_chan = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=bob_bearer,
        json={"chat_id": "@public_music_chan", "ref": f"lib:{track_id}"},
    )
    assert r_bob_chan.status_code == 403

    # Malformed refs and boolean IDs return 400/422 (never 500)
    for bad_ref in ("not_a_ref", "sp:", "nd:"):
        r_bad_ref = await anon.post(
            "/api/ext/v1/social/send-track",
            headers=audio_bearer,
            json={"chat_id": good_chat_id, "ref": bad_ref},
        )
        assert r_bad_ref.status_code == 400, f"{bad_ref} -> {r_bad_ref.status_code}"
    r_bool_id = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=audio_bearer,
        json={"chat_id": good_chat_id, "ref": f"lib:{track_id}", "reply_to_message_id": True},
    )
    assert r_bool_id.status_code == 422

    # PAT GET /api/ext/v1/search never leaks owner's personal_only uploads
    r_search_pat = await anon.get("/api/ext/v1/search?q=Личный+черновик", headers=audio_bearer)
    assert r_search_pat.status_code == 200
    assert all(it["ref"] != f"lib:{personal_id}" for it in r_search_pat.json()["items"])

    # Private personal_only upload cannot be broadcast via send-track
    r_priv_denied = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=audio_bearer,
        json={"chat_id": good_chat_id, "ref": f"lib:{personal_id}"},
    )
    assert r_priv_denied.status_code == 404

    # 3. Immediate delivery (queued=False) with default record_share_log=False, anonymous=True, reply_to_message_id, and ext:social scope
    r_ok = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=social_bearer,
        json={
            "chat_id": str(good_chat_id),
            "ref": f"lib:{track_id}",
            "reply_to_message_id": 918,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json() == {
        "ok": True,
        "sent_via_bot": True,
        "queued": False,
        "reason": None,
        "ref": f"lib:{track_id}",
        "artist": "Кино",
        "title": "Спокойная ночь",
    }
    assert len(sent_calls) == 1
    assert sent_calls[0]["chat_id"] == str(good_chat_id)
    assert sent_calls[0]["reply_to_message_id"] == 918
    assert sent_calls[0]["sender_id"] is None
    assert sent_calls[0]["favorite_data"].startswith(f"like:{track_id}:")
    assert sent_calls[0]["queue_data"].startswith(f"queue:{track_id}:")

    # Verify record_share_log=False left TelegramRecentShare completely empty!
    r_recent_empty = await anon.get(
        f"/api/ext/v1/social/recent-shares?chat_id={good_chat_id}&since_minutes=60",
        headers=social_bearer,
    )
    assert r_recent_empty.status_code == 200
    assert r_recent_empty.json()["items"] == []

    # 4. Query resolution via `q` + explicit record_share_log=True writes to recent-shares
    async def fake_search_tracks(s, user, q: str, limit: int = 10, *, include_personal: bool = True):
        audio_u, res_u, th_u = external_api.audio_urls(f"lib:{track_id}")
        return external_api.ExtSearchOut(
            query=q,
            items=[
                external_api.ExtSearchItemOut(
                    ref=f"lib:{track_id}",
                    title="Спокойная ночь",
                    artist="Кино",
                    owned=True,
                    audio_url=audio_u,
                    resolve_url=res_u,
                    thumb_url=th_u,
                )
            ],
        )

    mp.setattr(external_api, "search_tracks", fake_search_tracks)
    r_q = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=audio_bearer,
        json={
            "chat_id": good_chat_id,
            "q": "Кино - Спокойная ночь",
            "record_share_log": True,
        },
    )
    assert r_q.status_code == 200, r_q.text
    assert r_q.json()["queued"] is False
    assert r_q.json()["ref"] == f"lib:{track_id}"
    assert len(sent_calls) == 2

    r_recent_one = await anon.get(
        f"/api/ext/v1/social/recent-shares?chat_id={good_chat_id}&since_minutes=60",
        headers=social_bearer,
    )
    assert len(r_recent_one.json()["items"]) == 1
    assert r_recent_one.json()["items"][0]["title"] == "Спокойная ночь"

    # 5. External unowned catalog track queues deferred send (queued=True) and respects record_share_log=False in worker job
    class FakeCatalogSvc:
        async def track(self, ref: str) -> CatalogTrack:
            if ref == "sp:new_unowned_song":
                return CatalogTrack(
                    ref=ref,
                    source="sp",
                    id="new_unowned_song",
                    title="Be Quiet and Drive",
                    artist="Deftones",
                )
            raise CatalogNotFound(ref)

    mp.setattr(telegram_deferred, "svc", FakeCatalogSvc())
    r_queued = await anon.post(
        "/api/ext/v1/social/send-track",
        headers=audio_bearer,
        json={
            "chat_id": good_chat_id,
            "ref": "sp:new_unowned_song",
            "reply_to_message_id": 1024,
            "record_share_log": False,
        },
    )
    assert r_queued.status_code == 200, r_queued.text
    assert r_queued.json() == {
        "ok": True,
        "sent_via_bot": True,
        "queued": True,
        "reason": None,
        "ref": "sp:new_unowned_song",
        "artist": "Deftones",
        "title": "Be Quiet and Drive",
    }

    # Execute the queued `telegram_deferred_send` job after binding the downloaded track and verify share log stays untouched
    async with session_scope() as s:
        job = await s.scalar(
            select(Job).where(Job.kind == "telegram_deferred_send").order_by(Job.id.desc()).limit(1)
        )
        assert job is not None
        assert job.payload_json["record_share_log"] is False
        assert job.payload_json["reply_to_message_id"] == 1024
        assert job.payload_json["notify_sender_on_fail"] is False
        q_tr2 = await s.get(Track, queued_ready_id)
        assert q_tr2 is not None
        q_tr2.ref = "sp:new_unowned_song"
        await s.commit()

    await telegram_deferred.handle_deferred_telegram_send(job)
    assert len(sent_calls) == 3
    assert sent_calls[2]["reply_to_message_id"] == 1024

    r_recent_still_one = await anon.get(
        f"/api/ext/v1/social/recent-shares?chat_id={good_chat_id}&since_minutes=60",
        headers=social_bearer,
    )
    assert len(r_recent_still_one.json()["items"]) == 1
