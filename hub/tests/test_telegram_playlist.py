"""Tests for one-message Telegram playlist sharing, inline buttons, and /open playlist links."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import config, links, telegram, telegram_chats
from app.api.telegram import TelegramSendPlaylistIn


def test_playlist_open_url(monkeypatch):
    monkeypatch.setenv("PUBLIC_DOMAIN", "music.example.com")
    monkeypatch.setenv("PUBLIC_HUB_URL", "")
    config.get_settings.cache_clear()
    try:
        assert links.playlist_open_url(42) == "https://music.example.com/open?pl=42"
        assert links.playlist_open_url(0) is None
    finally:
        config.get_settings.cache_clear()


def test_playlist_send_schema_enforces_max_5_tracks():
    ok = TelegramSendPlaylistIn(playlist_id="7", track_ids=[1, 2, 3, 4, 5])
    assert len(ok.track_ids) == 5
    with pytest.raises(ValidationError):
        TelegramSendPlaylistIn(playlist_id="7", track_ids=[1, 2, 3, 4, 5, 6])


def test_playlist_button_data_hmac_format(monkeypatch):
    monkeypatch.setenv("HUB_SECRET_KEY", "test-secret-key")
    config.get_settings.cache_clear()
    try:
        pl = SimpleNamespace(id=19, created_at=datetime(2026, 12, 18, 10, 0, 0))
        like_cb = telegram_chats.playlist_button_data(pl, "like")
        queue_cb = telegram_chats.playlist_button_data(pl, "queue")
        assert telegram_chats._PLAYLIST_BUTTON.fullmatch(like_cb)
        assert telegram_chats._PLAYLIST_BUTTON.fullmatch(queue_cb)
        assert like_cb.startswith("pl_like:19:")
        assert queue_cb.startswith("pl_queue:19:")
        assert like_cb != queue_cb
    finally:
        config.get_settings.cache_clear()


async def test_send_playlist_modes_strictly_one_message(monkeypatch, tmp_path: Path):
    calls: list[tuple[str, dict]] = []

    class FakeBot:
        async def get_chat(self, **kw):
            return SimpleNamespace(username="tester")

        async def send_photo(self, **kw):
            calls.append(("send_photo", kw))

        async def send_message(self, **kw):
            calls.append(("send_message", kw))

        async def send_audio(self, **kw):
            calls.append(("send_audio", kw))

        async def send_media_group(self, **kw):
            calls.append(("send_media_group", kw))

    @asynccontextmanager
    async def fake_bot_of(token: str, wait_s: float = 30):
        yield FakeBot()

    monkeypatch.setattr(telegram, "bot_of", fake_bot_of)

    f1 = tmp_path / "a.mp3"
    f2 = tmp_path / "b.mp3"
    f1.write_bytes(b"mp3-a")
    f2.write_bytes(b"mp3-b")

    # 0 tracks with cover -> 1 send_photo with inline buttons
    await telegram.send_playlist(
        "tok", "123", name="Night Drive", total_tracks=12, items=[],
        favorite_data="pl_like:1:abc", queue_data="pl_queue:1:def",
        cover=b"fake-jpg", playlist_url="https://music.example.com/open?pl=1", sender_id=123,
    )
    assert len(calls) == 1 and calls[-1][0] == "send_photo"
    assert "Night Drive" in calls[-1][1]["caption"]
    assert "12 треков" in calls[-1][1]["caption"]
    assert "От @tester" in calls[-1][1]["caption"]
    assert calls[-1][1]["reply_markup"] is not None

    # 0 tracks without cover -> 1 send_message with inline buttons
    calls.clear()
    await telegram.send_playlist(
        "tok", "123", name="No Cover", total_tracks=3, items=[],
        favorite_data="pl_like:1:abc", queue_data="pl_queue:1:def",
        cover=None, playlist_url="https://music.example.com/open?pl=1", sender_id=None,
    )
    assert len(calls) == 1 and calls[-1][0] == "send_message"
    assert "От @" not in calls[-1][1]["text"]
    assert calls[-1][1]["reply_markup"] is not None

    # 1 track -> 1 send_audio with inline buttons
    calls.clear()
    item1 = telegram.PlaylistAudioItem(path=f1, filename="a.mp3", title="Song A", performer="Artist A", duration_s=180)
    await telegram.send_playlist(
        "tok", "123", name="One Track", total_tracks=5, items=[item1],
        favorite_data="pl_like:1:abc", queue_data="pl_queue:1:def",
        playlist_url="https://music.example.com/open?pl=1", sender_id=123,
    )
    assert len(calls) == 1 and calls[-1][0] == "send_audio"
    assert calls[-1][1]["reply_markup"] is not None

    # 2..5 tracks -> 1 send_media_group with unified caption on the last item
    calls.clear()
    item2 = telegram.PlaylistAudioItem(path=f2, filename="b.mp3", title="Song B", performer="Artist B", duration_s=200)
    await telegram.send_playlist(
        "tok", "123", name="Mix Five", total_tracks=21, items=[item1, item2],
        favorite_data="pl_like:1:abc", queue_data="pl_queue:1:def",
        playlist_url="https://music.example.com/open?pl=1", sender_id=123,
    )
    assert len(calls) == 1 and calls[-1][0] == "send_media_group"
    media = calls[-1][1]["media"]
    assert len(media) == 2
    assert media[0].caption is None
    assert media[1].caption is not None and "Mix Five" in media[1].caption and "21 трек" in media[1].caption
