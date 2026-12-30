"""Apple Music `amp-api` catalog client and external YouTube Music / SoundCloud artist profile links."""

from __future__ import annotations

import base64
import json

import httpx
import respx

from app.catalog.apple_catalog import AppleMusicCatalog, album_of, track_of
from app.catalog.models import CatalogArtist


def _fake_jwt() -> str:
    head = base64.urlsafe_b64encode(json.dumps({"alg": "ES256", "kid": "TESTKEY123"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"iss": "APPLETEST", "exp": 4000000000}).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(b"0" * 32).decode().rstrip("=")
    return f"{head}.{body}.{sig}"


def test_apple_album_and_track_mapping_strips_single_ep_suffix_and_generic_music_genre():
    al = album_of({
        "id": "170001",
        "attributes": {
            "name": "MAKEMESUPERSAD - EP",
            "artistName": "Ayatsuno Yuni",
            "releaseDate": "2025-11-12",
            "trackCount": 4,
            "upc": "8800344689457",
            "contentRating": "explicit",
            "genreNames": ["Music", "K-Pop"],
            "artwork": {"url": "https://is1-ssl.mzstatic.com/image/thumb/a/{w}x{h}bb.jpg"},
        },
        "relationships": {"artists": {"data": [{"id": "999", "attributes": {"name": "Ayatsuno Yuni"}}]}},
    })
    assert (al.ref, al.title, al.record_type, al.upc, al.genre, al.explicit) == (
        "am:170001", "MAKEMESUPERSAD", "ep", "8800344689457", "K-Pop", True,
    )
    assert al.cover_url == "https://is1-ssl.mzstatic.com/image/thumb/a/1000x1000bb.jpg"
    assert al.artist_ref == "am:999"

    tr = track_of({
        "id": "170002",
        "attributes": {
            "name": "How to be mine",
            "artistName": "Ayatsuno Yuni",
            "durationInMillis": 133200,
            "trackNumber": 1,
            "discNumber": 1,
            "isrc": "ZZA0P2308956",
        },
        "relationships": {"albums": {"data": [{"id": "170001"}]}, "artists": {"data": [{"id": "999"}]}},
    })
    assert tr is not None
    assert (tr.ref, tr.duration_s, tr.isrc, tr.album_ref, tr.artist_ref) == (
        "am:170002", 133, "ZZA0P2308956", "am:170001", "am:999",
    )


async def test_apple_catalog_extracts_web_token_searches_and_refreshes_on_401(hub_env):
    from app import db

    tok1 = _fake_jwt()
    tok2 = tok1[:-4] + "ABCD"
    calls = {"search": 0}
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://music.apple.com/us/browse").mock(
            return_value=httpx.Response(200, text='<script src="/assets/index~abc123.js"></script>'),
        )
        js_calls = 0

        def js_reply(_req: httpx.Request) -> httpx.Response:
            nonlocal js_calls
            js_calls += 1
            return httpx.Response(200, text=f'const devToken="{tok1 if js_calls == 1 else tok2}";')

        mock.get("https://music.apple.com/assets/index~abc123.js").mock(side_effect=js_reply)

        def search_reply(req: httpx.Request) -> httpx.Response:
            calls["search"] += 1
            if req.headers.get("Authorization") == f"Bearer {tok1}":
                return httpx.Response(401)
            return httpx.Response(200, json={
                "results": {
                    "artists": {"data": [{"id": "555", "attributes": {"name": "TAK"}}]},
                    "albums": {"data": [{"id": "777", "attributes": {"name": "MOCHI - Single", "artistName": "TAK", "releaseDate": "2025-08-22", "trackCount": 1, "isSingle": True}}]},
                    "songs": {"data": [{"id": "888", "attributes": {"name": "MOCHI", "artistName": "TAK", "durationInMillis": 161000, "isrc": "JP92Q2500001"}}]},
                },
            })

        mock.get("https://amp-api.music.apple.com/v1/catalog/us/search").mock(side_effect=search_reply)

        db.init_engine()
        try:
            async with httpx.AsyncClient() as http:
                client = AppleMusicCatalog(client=http)
                res = await client.search("TAK", limit=5)
        finally:
            from app import checks
            await checks.flush()
            await db.dispose()

    assert calls["search"] == 2
    assert [a.ref for a in res.artists] == ["am:555"]
    assert [(a.ref, a.title, a.record_type) for a in res.albums] == [("am:777", "MOCHI", "single")]
    assert [(t.ref, t.isrc) for t in res.tracks] == [("am:888", "JP92Q2500001")]


async def test_external_profiles_verifies_ytm_and_soundcloud_against_known_titles(hub_env, monkeypatch):
    from app import db
    from app.catalog import external_profiles

    monkeypatch.setenv("EXTERNAL_ARTIST_LINKS", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        with respx.mock(assert_all_called=False) as mock:
            mock.post("https://music.youtube.com/youtubei/v1/search").mock(return_value=httpx.Response(200, json={
                "contents": {"musicResponsiveListItemRenderer": {
                    "navigationEndpoint": {"browseEndpoint": {"browseId": "UC_TAK_REAL"}},
                    "flexColumns": [{"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "TAK"}]}}}],
                }},
            }))
            mock.post("https://music.youtube.com/youtubei/v1/browse").mock(return_value=httpx.Response(200, json={
                "header": {"h": {"title": {"runs": [{"text": "TAK"}]}}},
                "body": {"musicTwoRowItemRenderer": {"title": {"runs": [{"text": "CHUKICHUKI POKOPOKO-PON"}]}}},
            }))
            mock.get("https://soundcloud.com").mock(
                return_value=httpx.Response(200, text='<script src="https://a-v2.sndcdn.com/assets/app-1.js"></script>'),
            )
            mock.get("https://a-v2.sndcdn.com/assets/app-1.js").mock(
                return_value=httpx.Response(200, text='client_id:"ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"'),
            )
            mock.get("https://api-v2.soundcloud.com/search/users").mock(return_value=httpx.Response(200, json={
                "collection": [
                    {"id": 101, "username": "TAK", "permalink": "tak-fake", "permalink_url": "https://soundcloud.com/tak-fake", "track_count": 5, "followers_count": 10},
                    {"id": 202, "username": "TAK", "permalink": "tak-real", "permalink_url": "https://soundcloud.com/tak-real", "track_count": 20, "followers_count": 5000},
                ],
            }))
            mock.get("https://api-v2.soundcloud.com/users/101/tracks").mock(
                return_value=httpx.Response(200, json={"collection": [{"title": "Unrelated Beat"}]}),
            )
            mock.get("https://api-v2.soundcloud.com/users/202/tracks").mock(
                return_value=httpx.Response(200, json={"collection": [{"title": "CHUKICHUKI POKOPOKO-PON"}]}),
            )

            db.init_engine()
            try:
                links = await external_profiles.links_for(
                    CatalogArtist(ref="sp:tak", source="sp", id="tak", name="TAK"),
                    ["CHUKICHUKI POKOPOKO-PON"],
                )
            finally:
                await db.dispose()
    finally:
        get_settings.cache_clear()

    by_svc = {x.service: x for x in links}
    assert set(by_svc) == {"ytm", "soundcloud"}
    assert by_svc["ytm"].url == "https://music.youtube.com/channel/UC_TAK_REAL"
    assert by_svc["soundcloud"].url == "https://soundcloud.com/tak-real"
    assert by_svc["soundcloud"].followers == 5000


async def test_banners_look_caches_ytm_channel_for_external_profiles(hub_env, monkeypatch):
    from app import db
    from app.catalog import banners, external_profiles

    artist = CatalogArtist(ref="sp:tak2", source="sp", id="tak2", name="TAK")
    wide = {"thumbnail": {"musicThumbnailRenderer": {"thumbnail": {"thumbnails": [{"url": "https://img.test/w", "width": 1440, "height": 600}]}}}}
    ytm_search_calls = 0

    with respx.mock(assert_all_called=False) as mock:
        def search_handler(_req: httpx.Request) -> httpx.Response:
            nonlocal ytm_search_calls
            ytm_search_calls += 1
            return httpx.Response(200, json={
                "contents": {"musicResponsiveListItemRenderer": {
                    "navigationEndpoint": {"browseEndpoint": {"browseId": "UC_TAK_SHARED"}},
                    "flexColumns": [{"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "TAK"}]}}}],
                }},
            })

        mock.post("https://music.youtube.com/youtubei/v1/search").mock(side_effect=search_handler)
        mock.post("https://music.youtube.com/youtubei/v1/browse").mock(return_value=httpx.Response(200, json={
            "header": {"h": {"title": {"runs": [{"text": "TAK"}]}, **wide}},
            "body": {"musicTwoRowItemRenderer": {"title": {"runs": [{"text": "Mochimochi"}]}}},
        }))
        mock.get("https://img.test/w").mock(return_value=httpx.Response(200, content=b"jpeg"))
        monkeypatch.setattr(banners, "_jpeg", lambda data: b"kept:" + data)

        db.init_engine()
        try:
            await banners._look(artist, ["Mochimochi"])
            assert ytm_search_calls == 1
            # `external_profiles._find_ytm` hits the `remember_ytm` cache populated by `banners._look`.
            ytm_profile = await external_profiles._find_ytm(artist, ["Mochimochi"])
            assert ytm_profile is not None
            assert ytm_profile.ref == "ytm:UC_TAK_SHARED"
            assert ytm_profile.url == "https://music.youtube.com/channel/UC_TAK_SHARED"
            assert ytm_search_calls == 1
        finally:
            await db.dispose()


async def test_apple_catalog_disables_http2_on_shared_client():
    cat = AppleMusicCatalog()
    client = cat._http()
    try:
        assert client._transport.http2 is False
    finally:
        await cat.aclose()


def test_apple_track_of_extracts_album_ref_from_url_when_relationships_omitted():
    # Standard slug + album_id URL
    t1 = track_of({
        "id": "1440857790",
        "attributes": {
            "name": "October",
            "artistName": "Antent",
            "albumName": "Hope - EP",
            "url": "https://music.apple.com/us/album/hope-ep/1440857781?i=1440857790",
        },
    })
    assert t1 is not None
    assert t1.album_ref == "am:1440857781"
    assert t1.album_title == "Hope"

    # Numeric-only /album/<id> URL without slug
    t2 = track_of({
        "id": "9990002",
        "attributes": {
            "name": "Track Two",
            "artistName": "Artist",
            "url": "https://music.apple.com/ru/album/9990001?i=9990002",
        },
    })
    assert t2 is not None
    assert t2.album_ref == "am:9990001"

    # Non-album URL keeps album_ref=None
    t3 = track_of({
        "id": "555",
        "attributes": {
            "name": "Track Three",
            "artistName": "Artist",
            "url": "https://music.apple.com/us/song/555",
        },
    })
    assert t3 is not None
    assert t3.album_ref is None
