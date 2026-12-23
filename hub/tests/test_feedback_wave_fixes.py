from __future__ import annotations

from pathlib import Path

import pytest
from starlette.requests import Request

from app import vocal
from app.api import listen as listen_api
from app.config import get_settings
from app.db import dispose, init_engine, session_scope
from app.listen import resolve as listen_resolve
from app.mixes import sources
from app.models.library import Track
from app.providers.base import Candidate, TrackQuery


def _make_request(*, peer_ip: str, headers: dict[str, str]) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/api/listen/stream",
        "raw_path": b"/api/listen/stream",
        "query_string": b"",
        "headers": raw_headers,
        "client": (peer_ip, 54321),
    }
    return Request(scope)


def test_accel_path_rejects_untrusted_public_peer_ip(hub_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True, exist_ok=True)
    audio_file = music_dir / "library" / "song.mp3"
    audio_file.parent.mkdir(parents=True, exist_ok=True)
    audio_file.write_bytes(b"ID3")
    monkeypatch.setattr(get_settings(), "music_root", music_dir)

    local_req = _make_request(peer_ip="172.18.0.5", headers={"X-HomeMusic-Accel": "1"})
    assert listen_api.accel_path(local_req, audio_file) == "/_files/music/library/song.mp3"

    public_req = _make_request(peer_ip="93.184.216.34", headers={"X-HomeMusic-Accel": "1"})
    assert listen_api.accel_path(public_req, audio_file) is None

    reserved_req = _make_request(peer_ip="203.0.113.42", headers={"X-HomeMusic-Accel": "1"})
    assert listen_api.accel_path(reserved_req, audio_file) is None


def test_same_recording_respects_configured_tolerance_and_missing_duration(hub_env) -> None:
    tol = get_settings().cfg.matching.duration_tolerance_s
    assert tol >= 3
    q = TrackQuery(artist="Кино", title="Группа крови", duration_s=285, explicit=False)
    within = Candidate(
        provider="ytm", provider_id="1", artist="Кино", title="Группа крови",
        page_url="https://music.youtube.com/watch?v=1", duration_s=285 + tol,
    )
    missing_dur = Candidate(
        provider="ytm", provider_id="2", artist="Кино", title="Группа крови",
        page_url="https://music.youtube.com/watch?v=2", duration_s=None,
    )
    far_off = Candidate(
        provider="ytm", provider_id="3", artist="Кино", title="Группа крови",
        page_url="https://music.youtube.com/watch?v=3", duration_s=285 + tol + 25,
    )

    assert listen_resolve._same_recording(q, within) is True
    assert listen_resolve._same_recording(q, missing_dur) is True
    assert listen_resolve._same_recording(q, far_off) is False
    assert listen_resolve.MISSING_RECORDING_S <= 3600
    assert vocal.OFFSET_MIN_APPLY_MS == 200


@pytest.fixture
async def feedback_db(hub_env, db_url: str):
    init_engine(db_url)
    try:
        yield
    finally:
        await dispose()


async def test_artist_map_near_falls_back_to_listenbrainz_without_lastfm(
    feedback_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with session_scope() as s:
        s.add(Track(title="Группа крови", artist="Кино", ref="dz:9901", fingerprint="fp-9901", duration_s=285))

    seen: list[tuple[str, int, str | None]] = []

    async def fake_lfm_configured() -> bool:
        return False

    async def fake_lb_near(artist: str, limit: int = 30, *, title: str | None = None) -> list[tuple[str, float]]:
        seen.append((artist, limit, title))
        return [("Алиса", 0.91), ("Наутилус Помпилиус", 0.84)]

    monkeypatch.setattr(sources, "lastfm_configured", fake_lfm_configured)
    monkeypatch.setattr(sources, "listenbrainz_near_artists", fake_lb_near)

    async with session_scope() as s:
        near = await sources.artist_map_near(s, "Кино", 15)

    assert near == [("Алиса", 0.91), ("Наутилус Помпилиус", 0.84)]
    assert seen == [("Кино", 15, "Группа крови")]
