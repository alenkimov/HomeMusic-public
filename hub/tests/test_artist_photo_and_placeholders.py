"""Regression tests for artist avatar source priority and Deezer/Last.fm placeholder eviction."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app import config, covers, db
from app.catalog.models import ArtistPage, CatalogArtist
from app.library import looks
from app.models.artists import Artist, ArtistLook, ArtistRef
from app.services import svc
from tests.support import offline_respx


def test_rank_photo_refs_orders_sources_and_preserves_ties() -> None:
    assert looks.rank_photo_refs(["dz:1", "ym:2", "sp:3", "am:4"]) == ["sp:3", "am:4", "ym:2", "dz:1"]
    assert looks.rank_photo_refs(["mb:9", "dz:1", "sp:2", "dz:3", "sp:4", "am:5", "ym:6"]) == [
        "sp:2",
        "sp:4",
        "am:5",
        "ym:6",
        "dz:1",
        "dz:3",
        "mb:9",
    ]


def test_placeholder_url_and_known_md5_detection() -> None:
    assert covers.is_placeholder_url(None) is True
    assert covers.is_placeholder_url("") is True
    assert covers.is_placeholder_url("https://cdn-images.dzcdn.net/images/artist//250x250-000000-80-0-0.jpg") is True
    assert covers.is_placeholder_url("https://cdn-images.dzcdn.net/images/cover//500x500-000000-80-0-0.jpg") is True
    assert (
        covers.is_placeholder_url(
            "https://cdn-images.dzcdn.net/images/artist/d41d8cd98f00b204e9800998ecf8427e/250x250-000000-80-0-0.jpg"
        )
        is True
    )
    assert covers.is_placeholder_url("https://lastfm.freetls.fastly.net/i/u/300x300/2a96cbd8b46e442fc41c2b86b821562f.png") is True
    assert covers.is_placeholder_url("https://i.scdn.co/image/ab6761610000e5eb123456") is False
    assert "b372fc4d25d7d1e5a51d27deaad15786" in covers._PLACEHOLDER_MD5S


async def test_fetch_cover_rejects_and_evicts_placeholders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    try:
        placeholder_bytes = b"deezer-generic-silhouette-bytes"
        real_bytes = b"\xff\xd8\xff\xe0real-artist-jpeg"
        monkeypatch.setattr(
            covers,
            "_PLACEHOLDER_MD5S",
            covers._PLACEHOLDER_MD5S | {hashlib.md5(placeholder_bytes).hexdigest()},
        )
        monkeypatch.setattr(covers, "_DZ_PACE_S", 0.001)
        covers._nets.clear()

        with offline_respx() as router:
            # Placeholder URLs are rejected immediately without hitting the network.
            assert (
                await covers.fetch_cover("https://cdn-images.dzcdn.net/images/artist//250x250-000000-80-0-0.jpg")
                is None
            )

            # Upstream placeholder bytes are rejected and never written to disk.
            upstream_ph_url = "https://i.scdn.co/image/upstream-placeholder"
            router.get(upstream_ph_url).mock(
                return_value=httpx.Response(200, content=placeholder_bytes, headers={"content-type": "image/jpeg"})
            )
            assert await covers.fetch_cover(upstream_ph_url) is None
            assert not covers.kept_path(upstream_ph_url).exists()

            # Poisoned placeholder file on disk is evicted and replaced by the real upstream cover.
            healed_url = "https://i.scdn.co/image/healed-artist"
            kept = covers.kept_path(healed_url)
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(placeholder_bytes)
            router.get(healed_url).mock(
                return_value=httpx.Response(200, content=real_bytes, headers={"content-type": "image/jpeg"})
            )
            assert await covers.fetch_cover(healed_url) == real_bytes
            assert kept.read_bytes() == real_bytes

            # Deezer URLs also evict poisoned files and fall through to live host retries.
            dz_url = "https://cdn-images.dzcdn.net/images/artist/somehash/250x250-000000-80-0-0.jpg"
            dz_kept = covers.kept_path(dz_url)
            dz_kept.write_bytes(placeholder_bytes)
            for host in covers._DZ_HOSTS:
                router.get(dz_url.replace("cdn-images.dzcdn.net", host)).mock(
                    return_value=httpx.Response(200, content=real_bytes, headers={"content-type": "image/jpeg"})
                )
            assert await covers.fetch_cover(dz_url) == real_bytes
            assert dz_kept.read_bytes() == real_bytes
    finally:
        config.get_settings.cache_clear()


async def test_profile_card_supports_yandex_and_apple(monkeypatch: pytest.MonkeyPatch) -> None:
    ym_artist = CatalogArtist(ref="ym:5181458", source="ym", id="5181458", name="May Wave$", picture_url="https://avatars.yandex.net/ym-lg.jpg")
    am_artist = CatalogArtist(ref="am:1252888679", source="am", id="1252888679", name="May Wave$", picture_url="https://mzstatic.com/am-lg.jpg")
    pages = {
        "ym:5181458": ArtistPage(artist=ym_artist),
        "am:1252888679": ArtistPage(artist=am_artist),
    }

    async def fake_artist_page(ref: str) -> ArtistPage:
        return pages[ref]

    monkeypatch.setattr(svc, "artist_page", fake_artist_page)
    assert await looks.profile_card("ym:5181458") == ym_artist
    assert await looks.profile_card("am:1252888679") == am_artist


@pytest.fixture
async def db_env(hub_env: Path):
    db.init_engine()
    try:
        yield hub_env
    finally:
        await db.dispose()


async def test_looks_prioritizes_sources_uses_kept_cards_and_honors_override(
    db_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unexpected_network(ref: str | None) -> CatalogArtist | None:
        raise AssertionError(f"profile_card should not be called when page_json has photos ({ref})")

    monkeypatch.setattr(looks, "profile_card", unexpected_network)

    base_time = datetime(2026, 11, 16, 12, 0, 0)
    cards = {
        "dz:13261511": CatalogArtist(
            ref="dz:13261511",
            source="dz",
            id="13261511",
            name="May Wave$",
            picture_url="https://cdn-images.dzcdn.net/images/artist/realdz/1000x1000-000000-80-0-0.jpg",
            picture_small_url="https://cdn-images.dzcdn.net/images/artist/realdz/250x250-000000-80-0-0.jpg",
        ),
        "sp:5auClyVdRZ8U6qfqPSONig": CatalogArtist(
            ref="sp:5auClyVdRZ8U6qfqPSONig",
            source="sp",
            id="5auClyVdRZ8U6qfqPSONig",
            name="May Wave$",
            picture_url="https://i.scdn.co/image/sp-large",
            picture_small_url="https://i.scdn.co/image/sp-small",
        ),
        "ym:5181458": CatalogArtist(
            ref="ym:5181458",
            source="ym",
            id="5181458",
            name="May Wave$",
            picture_url="https://avatars.yandex.net/ym-large",
            picture_small_url="https://avatars.yandex.net/ym-small",
        ),
        "am:1252888679": CatalogArtist(
            ref="am:1252888679",
            source="am",
            id="1252888679",
            name="May Wave$",
            picture_url="https://mzstatic.com/am-large",
            picture_small_url="https://mzstatic.com/am-small",
        ),
    }

    async with db.session_scope() as s:
        artist = Artist(name="May Wave$")
        s.add(artist)
        await s.flush()
        artist_id = artist.id
        for day_offset, ref in (
            (0, "dz:13261511"),
            (4, "sp:5auClyVdRZ8U6qfqPSONig"),
            (10, "ym:5181458"),
            (29, "am:1252888679"),
        ):
            s.add(
                ArtistRef(
                    ref=ref,
                    artist_id=artist_id,
                    tied_at=base_time + timedelta(days=day_offset),
                    page_json={"artist": cards[ref].model_dump(mode="json")},
                )
            )
        await s.flush()

        # Automatic selection prefers sp > am > ym > dz despite dz being tied earliest.
        assert await looks.photo(s, artist) == ("https://i.scdn.co/image/sp-large", "https://i.scdn.co/image/sp-small")
        assert await looks.kept_photos(s, [artist_id]) == {artist_id: "https://i.scdn.co/image/sp-small"}

        opts = await looks.options(s, artist)
        assert [(p["choice"], p["note"]) for p in opts["photos"]] == [
            ("profile:sp:5auClyVdRZ8U6qfqPSONig", "Spotify"),
            ("profile:am:1252888679", "Apple Music"),
            ("profile:ym:5181458", "Яндекс Музыка"),
            ("profile:dz:13261511", "Deezer"),
        ]

        # Explicit manual override still wins.
        s.add(ArtistLook(artist_id=artist_id, photo_choice="profile:dz:13261511"))
        await s.flush()
        assert await looks.photo(s, artist) == (
            "https://cdn-images.dzcdn.net/images/artist/realdz/1000x1000-000000-80-0-0.jpg",
            "https://cdn-images.dzcdn.net/images/artist/realdz/250x250-000000-80-0-0.jpg",
        )
        assert await looks.kept_photos(s, [artist_id]) == {
            artist_id: "https://cdn-images.dzcdn.net/images/artist/realdz/250x250-000000-80-0-0.jpg"
        }


async def test_looks_skips_placeholder_urls_and_falls_back_by_priority(
    db_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_remote(ref: str | None) -> CatalogArtist | None:
        return None

    monkeypatch.setattr(looks, "profile_card", no_remote)

    base_time = datetime(2026, 11, 16, 12, 0, 0)
    async with db.session_scope() as s:
        artist = Artist(name="Placeholder Artist")
        s.add(artist)
        await s.flush()
        artist_id = artist.id

        # Deezer has empty "//" placeholder URLs; Spotify has no photo; Yandex has a real photo.
        s.add_all([
            ArtistRef(
                ref="dz:1",
                artist_id=artist_id,
                tied_at=base_time,
                page_json={
                    "artist": CatalogArtist(
                        ref="dz:1",
                        source="dz",
                        id="1",
                        name="Placeholder Artist",
                        picture_url="https://cdn-images.dzcdn.net/images/artist//1000x1000-000000-80-0-0.jpg",
                        picture_small_url="https://cdn-images.dzcdn.net/images/artist//250x250-000000-80-0-0.jpg",
                    ).model_dump(mode="json")
                },
            ),
            ArtistRef(
                ref="sp:2",
                artist_id=artist_id,
                tied_at=base_time + timedelta(days=1),
                page_json={"artist": CatalogArtist(ref="sp:2", source="sp", id="2", name="Placeholder Artist").model_dump(mode="json")},
            ),
            ArtistRef(
                ref="ym:3",
                artist_id=artist_id,
                tied_at=base_time + timedelta(days=2),
                page_json={
                    "artist": CatalogArtist(
                        ref="ym:3",
                        source="ym",
                        id="3",
                        name="Placeholder Artist",
                        picture_url="https://avatars.yandex.net/ym-real-lg",
                        picture_small_url="https://avatars.yandex.net/ym-real-sm",
                    ).model_dump(mode="json")
                },
            ),
        ])
        await s.flush()

        assert await looks.photo(s, artist) == (
            "https://avatars.yandex.net/ym-real-lg",
            "https://avatars.yandex.net/ym-real-sm",
        )
        assert await looks.kept_photos(s, [artist_id]) == {artist_id: "https://avatars.yandex.net/ym-real-sm"}
