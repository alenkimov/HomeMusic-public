"""Tests for FkCensorData audio & LRC lyrics provider integration."""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import MatchingCfg
from app.lyrics import providers as lyrics_providers
from app.lyrics.base import Query as LyricsQuery
from app.matching.select import trusted_original
from app.providers.base import TrackQuery
from app.providers.fkcensor import (
    FkCensorIndex,
    FkCensorProvider,
    _sniff_audio_ext,
    parse_list_v2,
)
from app.services import Services


SAMPLE_LIST_V2 = {
    "sources": [
        {
            "albums": {
                "2000000001": {
                    "title": "Смирись и расслабься!",
                    "artists": [{"name": "Валентин Стрыкало"}],
                    "volumes": [[{"id": "600000001000001"}]],
                }
            },
            "tracks": {
                "1001": {"__fckCensor": {"lyrics": "raw.githubusercontent.com/fcensor-data/FkCensorData/main/lyrics/1001.lrc"}},
                "1002": {"__fckCensor": {"lyrics": "https://example.org/1002.lrc"}},
                "1003": {"title": "No lyrics"},
                "600000001000001": {
                    "title": "Отель Кооператор",
                    "__fckCensor": {"lyrics": "https://example.org/600000001000001.lrc"},
                },
            },
            "tracksStorages": [
                {
                    "urlTemplate": "raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/%%",
                    "trackIds": [1001, {"id": "1002", "durationMs": 215000, "v": 2}, {"id": "600000001000001", "durationMs": 235000}],
                    "tracks": {
                        "1003": {"url": "1003_alt", "durationMs": 180400, "v": 3},
                    },
                }
            ],
        },
        {
            # Later source in `sources` prepends its storages (newer source overrides older track IDs)
            "tracksStorages": [
                {
                    "urlTemplate": "raw.githubusercontent.com/fcensor-data/FkCensorData_02/refs/heads/main/tracks/%%",
                    "trackIds": [1001],
                }
            ],
        },
    ]
}


def test_parse_list_v2_precedence_and_templates():
    parsed = parse_list_v2(SAMPLE_LIST_V2)
    assert set(parsed.audio.keys()) == {"1001", "1002", "1003", "600000001000001"}
    # Source 2 overrides 1001
    assert parsed.audio["1001"].url == "https://raw.githubusercontent.com/fcensor-data/FkCensorData_02/refs/heads/main/tracks/1001"
    assert parsed.audio["1002"].url == "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/1002?v=2"
    assert parsed.audio["1002"].duration_ms == 215000
    assert parsed.audio["1003"].url == "https://raw.githubusercontent.com/fcensor-data/FkCensorData_01/refs/heads/main/tracks/1003_alt?v=3"
    assert parsed.audio["1003"].duration_ms == 180400

    assert parsed.lyrics == {
        "1001": "https://raw.githubusercontent.com/fcensor-data/FkCensorData/main/lyrics/1001.lrc",
        "1002": "https://example.org/1002.lrc",
        "600000001000001": "https://example.org/600000001000001.lrc",
    }
    # Secondary (artist, title) index picks up album-derived artists for removed synthetic tracks
    assert len(parsed.audio_by_name) == 1
    assert len(parsed.lyrics_by_name) == 1


def test_sniff_audio_ext():
    assert _sniff_audio_ext(b"fLaC\x00\x00", None, "https://x/123") == ".flac"
    assert _sniff_audio_ext(b"ID3\x03\x00", None, "https://x/123") == ".mp3"
    assert _sniff_audio_ext(b"\xff\xfb\x90\x00", None, "https://x/123") == ".mp3"
    assert _sniff_audio_ext(b"OggS\x00\x02", None, "https://x/123") == ".ogg"
    assert _sniff_audio_ext(b"\x00\x00\x00\x20ftypM4A ", None, "https://x/123") == ".m4a"
    assert _sniff_audio_ext(b"RIFF\x24\x00\x00\x00WAVE", None, "https://x/123") == ".wav"
    assert _sniff_audio_ext(b"\x00\x00", "audio/flac", "https://x/123") == ".flac"
    assert _sniff_audio_ext(b"\x00\x00", None, "https://x/track.ogg") == ".ogg"
    assert _sniff_audio_ext(b"\x00\x00", None, "https://x/123") == ".mp3"


@pytest.mark.asyncio
async def test_index_disk_cache_and_etag_304(tmp_path: Path):
    idx = FkCensorIndex()
    cache_dir = tmp_path / "fkcensor"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "list_v2.json").write_text(json.dumps(SAMPLE_LIST_V2), encoding="utf-8")
    (cache_dir / "meta.json").write_text(json.dumps({"etag": '"abc"', "fetched_at": time.time()}), encoding="utf-8")

    with patch.object(idx, "_cache_dir", return_value=cache_dir), patch.object(idx, "_enabled", return_value=True):
        entry = await idx.get_audio("1002")
        assert entry is not None
        assert entry.duration_ms == 215000
        assert idx.status()["audio_count"] == 4
        assert idx.status()["lyrics_count"] == 3

        # Force ETag 304 revalidation
        mock_resp = MagicMock(status_code=304)
        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        mock_cm = MagicMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cm.__aexit__ = AsyncMock(return_value=None)
        with patch("app.providers.fkcensor.make_client", return_value=mock_cm):
            refreshed = await idx.ensure(force=True)
        assert "1001" in refreshed.audio
        assert mock_client.get.await_count == 1


@pytest.mark.asyncio
async def test_provider_search_trusted_original(tmp_path: Path):
    idx = FkCensorIndex()
    idx._parsed = parse_list_v2(SAMPLE_LIST_V2)
    idx._fetched_at = time.time()
    provider = FkCensorProvider(index=idx)

    # Without yandex_id: empty
    assert await provider.search(TrackQuery(artist="GONE.Fludd", title="Test")) == []

    # With matching yandex_id: returns trusted uncensored candidate
    cands = await provider.search(TrackQuery(artist="GONE.Fludd", title="Test", yandex_id="1002"))
    assert len(cands) == 1
    c = cands[0]
    assert c.provider == "fkcensor"
    assert c.provider_id == "1002"
    assert c.duration_s == 215
    assert c.extra.get("uncensored") is True
    assert trusted_original(c, MatchingCfg()) is True

    # Without yandex_id: matches removed album track via secondary (artist, title) index!
    by_name = await provider.search(TrackQuery(artist="Валентин Стрыкало", title="Отель Кооператор", duration_s=235))
    assert len(by_name) == 1
    assert by_name[0].provider_id == "600000001000001"
    # Duration mismatch (>12s) rejects false positive
    assert await provider.search(TrackQuery(artist="Валентин Стрыкало", title="Отель Кооператор", duration_s=100)) == []


@pytest.mark.asyncio
async def test_lyrics_provider_parses_lrc():
    lrc_text = "[00:01.00]Первая строка\n[00:05.50]Вторая строка\n"
    with patch("app.providers.fkcensor.fetch_fkcensor_lyrics", AsyncMock(return_value=lrc_text)):
        found = await lyrics_providers.from_fkcensor(LyricsQuery(artist="Artist", title="Song", yandex_id="1001"))
    assert found is not None
    assert found.source == "fkcensor"
    assert found.kind == "synced"
    assert len(found.lines) == 2
    assert found.lines[0]["text"] == "Первая строка"


def test_services_provider_order_prepends_fkcensor_for_yandex_id_or_russian():
    s = Services()
    s.providers = {name: MagicMock(name=name) for name in ("fkcensor", "yandex", "hitmoz", "ytdlp")}
    for k, v in s.providers.items():
        v.name = k

    with_ym = [p.name for p in s.provider_order(TrackQuery(artist="Radiohead", title="Creep", yandex_id="1001"))]
    ru_without_ym = [p.name for p in s.provider_order(TrackQuery(artist="Кишлак", title="Тест"))]
    en_without_ym = [p.name for p in s.provider_order(TrackQuery(artist="Radiohead", title="Creep"))]
    assert with_ym[0] == "fkcensor"
    assert ru_without_ym[0] == "fkcensor"
    assert "fkcensor" not in en_without_ym
