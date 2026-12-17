"""Unit tests for MusicBrainz catalog integration (discographies, albums, url-rels matching, CAA covers)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app import covers
from app.catalog.musicbrainz import (
    MusicBrainzClient,
    caa_covers,
    extract_streaming_refs,
    map_record_type,
    map_release_album,
    pick_best_release,
)
from app.config import CatalogCfg


def test_extract_streaming_refs_from_url_rels():
    rels = [
        {"url": {"resource": "https://open.spotify.com/artist/0ksNNF08VvPbHDXN06mrYa"}},
        {"url": {"resource": "https://music.apple.com/us/artist/valentin/583558388"}},
        {"url": {"resource": "https://www.deezer.com/artist/16779"}},
        {"url": {"resource": "https://music.yandex.ru/artist/218095"}},
        {"url": {"resource": "https://www.discogs.com/artist/1082592"}},
    ]
    assert extract_streaming_refs(rels) == {
        "sp:0ksNNF08VvPbHDXN06mrYa",
        "am:583558388",
        "dz:16779",
        "ym:218095",
    }


def test_map_record_type_keeps_albums_eps_singles_and_skips_noise():
    assert map_record_type("Album", []) == "album"
    assert map_record_type("EP", []) == "ep"
    assert map_record_type("Single", []) == "single"
    assert map_record_type("Album", ["Compilation"]) == "compile"
    assert map_record_type("Album", ["Mixtape/Street"]) == "album"
    assert map_record_type("Album", ["Interview"]) is None
    assert map_record_type("Album", ["DJ-mix"]) is None
    assert map_record_type("Other", []) is None


def test_pick_best_release_prefers_official_digital_with_durations_and_isrcs():
    bootleg = {
        "id": "boot-1",
        "status": "Bootleg",
        "country": "XW",
        "date": "2012-02-24",
        "media": [{"format": "Digital Media", "tracks": [{"title": "A", "length": 200000}]}],
    }
    no_durations = {
        "id": "rel-empty-dur",
        "status": "Official",
        "country": "UA",
        "date": "2012-02",
        "media": [{"format": "CD", "tracks": [{"title": "A", "length": None, "recording": {"id": "r1"}}]}],
    }
    digital_good = {
        "id": "rel-good",
        "status": "Official",
        "country": "XW",
        "date": "2012-02-24",
        "barcode": "1234567890",
        "media": [
            {
                "format": "Digital Media",
                "tracks": [
                    {
                        "number": "1",
                        "title": "Отель Кооператор",
                        "length": 235000,
                        "recording": {"id": "rec-1", "isrcs": ["USHM91619236"]},
                    }
                ],
            }
        ],
    }
    best = pick_best_release([bootleg, no_durations, digital_good])
    assert best is not None
    assert best["id"] == "rel-good"


def test_map_release_album_maps_tracks_isrcs_and_caa_cover():
    rel = {
        "id": "rel-1",
        "title": "Смирись и расслабься!",
        "date": "2012-02-24",
        "barcode": "859716000000",
        "release-group": {
            "id": "rg-1",
            "title": "Смирись и расслабься!",
            "primary-type": "Album",
            "secondary-types": [],
            "first-release-date": "2012-02-24",
        },
        "artist-credit": [{"name": "Валентин Стрыкало", "artist": {"id": "art-1", "name": "Валентин Стрыкало"}}],
        "media": [
            {
                "position": 1,
                "tracks": [
                    {
                        "number": "1",
                        "title": "Отель Кооператор",
                        "length": 235000,
                        "recording": {"id": "rec-1", "isrcs": ["USHM91619236"]},
                    },
                    {
                        "number": "2",
                        "title": "Фанк",
                        "length": 193000,
                        "recording": {"id": "rec-2", "isrcs": ["USHM91619237"]},
                    },
                ],
            }
        ],
    }
    album = map_release_album(rel)
    assert album.ref == "mb:rg-1"
    assert album.source == "mb"
    assert album.year == 2012
    assert album.nb_tracks == 2
    assert album.upc == "859716000000"
    assert album.cover_url == caa_covers("rg-1")[0]
    assert album.tracks is not None
    assert len(album.tracks) == 2
    assert album.tracks[0].ref == "mb:rec-1"
    assert album.tracks[0].isrc == "USHM91619236"
    assert album.tracks[0].duration_s == 235


def test_covers_allows_cover_art_archive():
    assert covers.allowed("https://coverartarchive.org/release-group/abc/front-500") is True
    assert covers.allowed("https://archive.org/download/mbid-abc/img.jpg") is True


@pytest.mark.asyncio
async def test_client_find_artist_matches_by_url_rels():
    client = MusicBrainzClient(CatalogCfg())

    async def fake_get(path: str, params: dict):
        if path == "artist":
            return {
                "artists": [
                    {"id": "mb-wrong", "name": "Кровосток"},
                    {"id": "mb-right", "name": "Кровосток"},
                ]
            }
        if path == "artist/mb-wrong":
            return {"id": "mb-wrong", "name": "Кровосток", "relations": []}
        if path == "artist/mb-right":
            return {
                "id": "mb-right",
                "name": "Кровосток",
                "relations": [{"url": {"resource": "https://open.spotify.com/artist/0ksNNF08VvPbHDXN06mrYa"}}],
            }
        return {}

    async def no_cache(key, ttl, produce):
        return await produce()

    with patch.object(client, "_get", AsyncMock(side_effect=fake_get)), patch("app.catalog.musicbrainz.cached", no_cache):
        matched = await client.find_artist("Кровосток", known_refs=["sp:0ksNNF08VvPbHDXN06mrYa"])
    assert matched is not None
    assert matched.ref == "mb:mb-right"
    await client.aclose()


@pytest.mark.asyncio
async def test_client_get_artist_page_includes_singles():
    client = MusicBrainzClient(CatalogCfg())

    async def fake_get(path: str, params: dict):
        if path == "artist/art-1":
            return {"id": "art-1", "name": "Валентин Стрыкало"}
        if path == "release-group":
            return {
                "release-group-count": 3,
                "release-groups": [
                    {"id": "rg-alb", "title": "Развлечение", "primary-type": "Album", "first-release-date": "2016-10-13"},
                    {"id": "rg-sng", "title": "Кладбище самолётов", "primary-type": "Single", "first-release-date": "2012-01-01"},
                    {"id": "rg-int", "title": "Интервью", "primary-type": "Album", "secondary-types": ["Interview"]},
                ],
            }
        return {}

    async def no_cache(key, ttl, produce):
        return await produce()

    with patch.object(client, "_get", AsyncMock(side_effect=fake_get)), patch("app.catalog.musicbrainz.cached", no_cache):
        page = await client.get_artist_page("art-1")
    assert [a.ref for a in page.albums] == ["mb:rg-alb", "mb:rg-sng"]
    assert page.albums[0].record_type == "album"
    assert page.albums[1].record_type == "single"
    await client.aclose()
