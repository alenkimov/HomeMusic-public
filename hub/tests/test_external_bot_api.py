"""Integration tests for Personal Access Tokens (`hm_pat_...`) and `/api/ext/v1/*`."""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from PIL import Image
from sqlalchemy import func, select

from app import activity, api_tokens, auth, covers, external_api, light, listen
from app.api import listen as listen_api
from app.catalog.models import CatalogTrack
from app.catalog.schemas import FileOut
from app.db import dispose, init_engine, session_scope
from app.imports import core as imports_core
from app.library.importer import album_reldir
from app.library.navidrome import NavidromeClient
from app.listen import resolve as listen_resolve
from app.listen import state as listen_state
from app.main import create_app
from app.matching.normalize import fingerprint
from app.models.accounts import ApiToken, User
from app.models.library import Album, Track
from app.models.plays import PlayEvent
from app.providers.base import Candidate
from app.search_schemas import SearchOut, SearchTrackOut
from app.security import encrypt, hash_token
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

    async def fake_search(q: str, user: User, s):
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
