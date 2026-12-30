"""«Открытия недели» v2: multi-catalog novelty, personal isolation, anti-slop, co-occurrence, bell-curve & quotas."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.catalog.models import ArtistPage, CatalogArtist, CatalogPlaylist, CatalogTrack, SearchResults, Source
from app.catalog.spotify import SpotifyArtistDiscovery, SpotifyLocalTrack, _parse_artist_discovery
from app.mixes import build as b
from app.mixes import candidates
from app.mixes import discover as d
from app.mixes import discover_sources as ds
from app.mixes.embedder import GeometryDiagnostics, GeometryProfile, TasteFacet
from app.mixes.taste import TasteTrack
from app.mixes.taste_math import V2Profile
from app.services import svc
from tests.test_mix_build import NOW, known, profile


def cand(
    n: int | str,
    artist: str,
    *,
    pos: int = 0,
    artist_ref: str | None = None,
    title: str = "",
    source: Source = "dz",
    gen: str = "ytm_radio",
    album_title: str | None = None,
    spotify_plays: int | None = None,
) -> candidates.Cand:
    track = CatalogTrack(
        ref=f"{source}:{n}",
        source=source,
        id=str(n),
        title=title or f"Песня {n}",
        artist=artist,
        artists=[artist],
        duration_s=200,
        artist_ref=artist_ref or f"{source}:a{n}",
        album_title=album_title,
        spotify_plays=spotify_plays,
    )
    return candidates.Cand(track=track, gens={gen: pos})


@pytest.fixture
async def db(hub_env, db_url: str):
    from app.db import dispose, init_engine

    init_engine(db_url)
    yield
    await dispose()


async def test_only_the_unknown_and_bell_curve_scene_first(monkeypatch: pytest.MonkeyPatch) -> None:
    fans = {
        "sp:a1": 5_000_000,   # stadium mainstream -> popular
        "sp:a2": 900,         # tiny -> low bell-curve score
        "ym:a3": 150_000,     # emerging sweet spot -> 1.0
        "am:a7": 40_000,      # duplicate artist of a2
        "dz:a10": 120,        # nobody
        "sp:a12": 80_000,     # sweet spot Spotify artist
    }

    async def fans_of(ref: str | None) -> int | None:
        return fans.get(ref or "")

    async def no_sound(p, cands, stats):
        return {}

    monkeypatch.setattr(d, "fans_of", fans_of)
    monkeypatch.setattr(b, "sound", no_sound)
    p = profile(known(50, "Слышанный"), listens={"Слушаю Давно": 3})
    owned = cand(6, "Новый, но скачан", source="sp")
    owned.nd_song_id = "nd6"
    known_track = known(50, "Слышанный").track
    assert known_track is not None
    cands = [
        cand(1, "Звезда", source="sp"),
        cand(2, "Ноунейм", pos=1, source="sp"),
        cand(3, "Средний", pos=0, source="ym"),
        cand(4, "Слушаю Давно", source="sp"),
        cand(5, "Из Библиотеки", source="am"),
        owned,
        cand(7, "Ноунейм", pos=2, artist_ref="sp:a2", title="Вторая", source="am"),
        candidates.Cand(track=known_track, gens={"ytm_radio": 0}),
        cand(8, "Был На Прошлой Неделе", source="dz"),
        cand(9, "Дуэт", title="Песня (Live)", source="sp"),
        cand(10, "Никто", source="dz"),
        cand(11, "Слышанный", title="Другая", source="sp"),
        cand(12, "Свежий", pos=1, source="sp"),
    ]
    stats: dict = {}
    out = await d.pick(p, cands, known_artists={b.artist_key("Из Библиотеки")}, past={"dz:8"}, stats=stats)

    assert [c.track.artist for c in out] == ["Средний", "Свежий", "Ноунейм"]
    assert stats["rejected"] == {
        "popular": 1,
        "nobody": 1,
        "known_artist": 3,
        "library": 1,
        "heard": 1,
        "earlier_issue": 1,
        "version": 1,
    }


def test_novel_accepts_all_streaming_catalogs_and_personal_ownership() -> None:
    p = profile()
    sources_list: tuple[Source, ...] = ("sp", "am", "ym", "mb", "dz")
    for src in sources_list:
        c = cand(f"ok-{src}", f"Artist {src}", source=src)
        c.nd_song_id = "shared-disk-song-from-friend"
        assert d.novel(c, p, set(), set(), owned_tracks={"sp:mine", "other|track"}) is None
    own_by_ref = cand("mine", "My Artist", source="sp")
    assert d.novel(own_by_ref, p, set(), set(), owned_tracks={"sp:mine"}) == "library"
    own_by_nd = cand("other", "Other Artist", source="ym")
    own_by_nd.nd_song_id = "nd-mine"
    assert d.novel(own_by_nd, p, set(), set(), owned_tracks={"nd:nd-mine"}) == "library"
    nd_only = cand("local-1", "Local", source="nd")
    assert d.novel(nd_only, p, set(), set(), owned_tracks=set()) == "library"


def test_anti_slop_rejects_farms_and_keeps_electronic_instrumental() -> None:
    bad = [
        cand(1, "Streaming Music Studios", title="Great Fairy Fountain", source="sp"),
        cand(2, "Some Pianist", title='Great Fairy Fountain (From "The Legend of Zelda") Piano Version', source="sp"),
        cand(3, "Sleep Music", title="After Work Relaxation 10", source="sp"),
        cand(4, "Regular Artist", title="Track [From \"Anime\"]", source="sp"),
        cand(5, "Video Game Players", title="Main Theme", source="sp"),
        cand(6, "Normal Band", title="Hit Song (8-Bit)", source="sp"),
        cand(7, "Lullaby Baby", title="Sweet Dreams", source="sp"),
        cand(8, "Normal", title="Song (Karaoke)", source="sp"),
        cand(9, "Normal", title="Rain Sounds", source="sp"),
    ]
    for c in bad:
        assert ds.slop_reason(c.track) == "slop", c.track.title

    good = [
        cand(10, "Cynthoni", title="Lexapro Delirium", source="sp"),
        cand(11, "Sewerslvt", title="Mr. Kill Myself", source="sp"),
        cand(12, "Deathbrain", title="Floating Through Static", source="sp"),
        cand(13, "mindvacy", title="Digital Haze", source="sp"),
    ]
    for c in good:
        assert ds.slop_reason(c.track) is None, c.track.artist


def test_the_week_begins_on_monday_morning() -> None:
    assert d.week_of(datetime(2026, 11, 12, 15, 0)) == date(2026, 11, 9)
    assert d.week_of(datetime(2026, 11, 9, 4, 59)) == date(2026, 11, 2)
    assert d.week_of(datetime(2026, 11, 9, 5, 0)) == date(2026, 11, 9)


def test_calibrated_popularity_bell_curve() -> None:
    assert ds.calibrated_popularity(5_000) == 1.0
    assert ds.calibrated_popularity(150_000) == 1.0
    assert ds.calibrated_popularity(450_000) == 1.0
    assert 0.15 < ds.calibrated_popularity(1_000) < 1.0
    assert 0.15 < ds.calibrated_popularity(1_500_000) < 1.0
    assert ds.calibrated_popularity(500) == pytest.approx(0.15)
    assert ds.calibrated_popularity(3_500_000) == pytest.approx(0.15)
    assert ds.calibrated_popularity(None, 500_000) == 1.0
    assert ds.calibrated_popularity(None, None) == pytest.approx(0.45)
    assert ds.popularity_reject_reason(400, 1_500) == "nobody"
    assert ds.popularity_reject_reason(400, 5_000) is None
    assert ds.popularity_reject_reason(4_000_000, None) == "popular"
    assert ds.popularity_reject_reason(None, 90_000_000) == "popular"


def test_parse_artist_discovery_extracts_related_and_playlists() -> None:
    aid = "1111111111111111111111"
    pid1 = "aaaaaaaaaaaaaaaaaaaaaa"
    pid2 = "bbbbbbbbbbbbbbbbbbbbbb"
    raw = {
        "relatedContent": {
            "relatedArtists": {
                "items": [
                    {
                        "uri": f"spotify:artist:{aid}",
                        "profile": {"name": "Cynthoni"},
                        "visuals": {
                            "avatarImage": {
                                "sources": [
                                    {"url": "https://img/640.jpg", "width": 640},
                                    {"url": "https://img/240.jpg", "width": 240},
                                ]
                            }
                        },
                    },
                    {"uri": f"spotify:artist:{aid}", "profile": {"name": "Duplicate"}},
                    {"uri": "spotify:track:bad", "profile": {"name": "Not Artist"}},
                ]
            },
            "discoveredOnV2": {
                "items": [
                    None,
                    {"data": {"uri": "spotify:album:cccccccccccccccccccccc", "name": "Album"}},
                    {"data": {"uri": f"spotify:playlist:{pid1}", "name": "Breakcore Underground"}},
                    {"data": {"uri": f"spotify:playlist:{pid1}", "name": "Dup"}},
                    {"data": {"uri": f"spotify:playlist:{pid2}", "name": "Late Night Jungle"}},
                ]
            },
        }
    }
    parsed = _parse_artist_discovery(raw)
    assert len(parsed.related_artists) == 1
    assert parsed.related_artists[0].ref == f"sp:{aid}"
    assert parsed.related_artists[0].picture_url == "https://img/640.jpg"
    assert parsed.related_artists[0].picture_small_url == "https://img/240.jpg"
    assert parsed.discovered_playlists == [
        (pid1, "Breakcore Underground"),
        (pid2, "Late Night Jungle"),
    ]


async def test_functional_seed_isolation_excludes_ost_when_music_exists() -> None:
    p = V2Profile(user_id=1, now=NOW)
    entries = [
        ("sp:f1", "C418", "Sweden", "Minecraft - Volume Alpha"),
        ("sp:f2", "Rain Sounds", "Gentle Rain", "Sleep Music"),
        ("sp:m1", "Cynthoni", "Flicker", "Sewers"),
        ("sp:m2", "Sewerslvt", "Jvnko Loves You", "Draining Love Story"),
        ("sp:m3", "Deathbrain", "Static", "Echo"),
        ("sp:m4", "mindvacy", "Pulse", "Night"),
    ]
    for ref, artist, title, album in entries:
        t = CatalogTrack(ref=ref, source="sp", id=ref[3:], artist=artist, artists=[artist], title=title, album_title=album)
        p.tracks[ref] = TasteTrack(
            key=ref, ref=ref, artist=artist, title=title, score=5.0, liked=True, heard30=True,
            last_heard=NOW - timedelta(days=5), track=t,
        )
    p.geometry = GeometryProfile(
        model="m", space_id="s1", dim=2,
        facets=[
            TasteFacet(id="f1", weight=0.6, members=["sp:m1", "sp:m2"], center=[1.0, 0.0]),
            TasteFacet(id="f2", weight=0.4, members=["sp:m3", "sp:m4"], center=[0.0, 1.0]),
        ],
        negatives=[], missing=[], diagnostics=GeometryDiagnostics(available=4, zero_residual=[], invalid=[]),
    )

    clusters = await ds.select_discover_clusters(p, 16, 30)
    picked_artists = {t.artist for cl in clusters for t in cl.seeds}
    assert "C418" not in picked_artists
    assert "Rain Sounds" not in picked_artists
    assert picked_artists == {"Cynthoni", "Sewerslvt", "Deathbrain", "mindvacy"}
    assert sum(cl.quota for cl in clusters) == 30
    assert 3 <= len(clusters) <= 5


async def test_functional_seed_fallback_when_only_ost_exists() -> None:
    p = V2Profile(user_id=1, now=NOW)
    for idx, (artist, title) in enumerate([("C418", "Sweden"), ("C418", "Wet Hands")]):
        ref = f"sp:o{idx}"
        t = CatalogTrack(ref=ref, source="sp", id=f"o{idx}", artist=artist, artists=[artist], title=title,
                         album_title="Minecraft - Volume Alpha")
        p.tracks[ref] = TasteTrack(key=ref, ref=ref, artist=artist, title=title, score=4.0, liked=True, track=t)

    clusters = await ds.select_discover_clusters(p, 16, 30)
    assert [t.artist for cl in clusters for t in cl.seeds] == ["C418", "C418"]


async def test_playlist_cooccurrence_boosts_multi_playlist_and_skips_this_is(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_a = CatalogTrack(ref="sp:sa", source="sp", id="sa", artist="Seed A", artists=["Seed A"],
                          artist_ref="sp:aaaaaaaaaaaaaaaaaaaaaa", title="A1")
    seed_b = CatalogTrack(ref="sp:sb", source="sp", id="sb", artist="Seed B", artists=["Seed B"],
                          artist_ref="sp:bbbbbbbbbbbbbbbbbbbbbb", title="B1")
    shared_track = CatalogTrack(ref="sp:tx", source="sp", id="tx", artist="Breakcore Hero",
                                artists=["Breakcore Hero"], artist_ref="sp:hero111111111111111111",
                                title="Shared Cut", spotify_plays=200_000)
    dump_only = CatalogTrack(ref="sp:ty", source="sp", id="ty", artist="Dump Artist",
                             artists=["Dump Artist"], artist_ref="sp:dump111111111111111111",
                             title="Lost In 500", spotify_plays=200_000)
    slop_track = CatalogTrack(ref="sp:ts", source="sp", id="ts", artist="Streaming Music Studios",
                              artists=["Streaming Music Studios"], title="Zelda Piano Version")

    class FakeSpotify:
        async def artist_discovery(self, aid: str) -> SpotifyArtistDiscovery:
            return SpotifyArtistDiscovery(
                related_artists=[],
                discovered_playlists=[
                    ("p_this_is", "This Is Seed A"),
                    ("p_tight_1", "Tight Scene 1"),
                    ("p_tight_2", "Tight Scene 2"),
                    ("p_dump", "Giant 500 Track Dump"),
                ],
            )

        async def search(self, q: str, *, kinds=("playlist",), limit=4) -> SearchResults:
            return SearchResults(playlists=[CatalogPlaylist(id="p_tight_1", title="Tight Scene 1", total_tracks=30)])

        async def playlist(self, pid: str, *, max_items: int | None = None):
            assert max_items == ds.MAX_PLAYLIST_ITEMS
            local = SpotifyLocalTrack(uri="spotify:local:::x:1", title="Local", artist="Nobody")
            if pid == "p_tight_1":
                return (
                    CatalogPlaylist(id=pid, title="Tight Scene 1", total_tracks=30),
                    [seed_a, seed_b, shared_track, slop_track, local],
                    0,
                )
            if pid == "p_tight_2":
                return (
                    CatalogPlaylist(id=pid, title="Tight Scene 2", total_tracks=40),
                    [seed_a, shared_track],
                    0,
                )
            if pid == "p_dump":
                return (
                    CatalogPlaylist(id=pid, title="Giant 500 Track Dump", total_tracks=500),
                    [dump_only],
                    0,
                )
            raise AssertionError(f"should not fetch {pid}")

    monkeypatch.setattr(svc, "spotify", FakeSpotify())
    cluster = ds.SeedCluster(
        cluster_id="c0",
        seeds=(
            TasteTrack(key="sp:sa", ref="sp:sa", artist="Seed A", title="A1", track=seed_a),
            TasteTrack(key="sp:sb", ref="sp:sb", artist="Seed B", title="B1", track=seed_b),
        ),
        quota=30,
        artist_keys=frozenset({b.artist_key("Seed A"), b.artist_key("Seed B")}),
        track_keys=frozenset({"sp:sa", "sp:sb"}),
    )
    ctx = ds.DiscoveryContext(clusters=[cluster])
    out = await ds.fetch_playlist_cooccurrence(
        profile(), [cluster], set(),
        {b.artist_key("Seed A"): "aaaaaaaaaaaaaaaaaaaaaa", b.artist_key("Seed B"): "bbbbbbbbbbbbbbbbbbbbbb"},
        ctx,
    )
    assert [t.artist for t in out] == ["Breakcore Hero", "Dump Artist"]
    assert ctx.playlist_co["sp:tx"] == 2
    assert ctx.playlist_affinity["sp:tx"] > ctx.playlist_affinity["sp:ty"]


async def test_scene_2hop_skips_known_and_captures_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    seed = CatalogTrack(ref="sp:s1", source="sp", id="s1", artist="Seed", artists=["Seed"],
                        artist_ref="sp:1111111111111111111111", title="S1")
    hop1_known = CatalogArtist(ref="sp:2222222222222222222222", source="sp", id="2222222222222222222222",
                               name="Known Artist")
    hop1_new = CatalogArtist(ref="sp:3333333333333333333333", source="sp", id="3333333333333333333333",
                             name="Hop1 New")
    hop2_new = CatalogArtist(ref="sp:4444444444444444444444", source="sp", id="4444444444444444444444",
                             name="Hop2 Gem")
    fetched_pages: list[str] = []

    class FakeSpotify:
        async def artist_discovery(self, aid: str) -> SpotifyArtistDiscovery:
            if aid == "1111111111111111111111":
                return SpotifyArtistDiscovery(related_artists=[hop1_known, hop1_new])
            if aid == "3333333333333333333333":
                return SpotifyArtistDiscovery(related_artists=[hop2_new])
            return SpotifyArtistDiscovery()

        async def artist_page(self, aid: str) -> ArtistPage:
            fetched_pages.append(aid)
            name = "Hop1 New" if aid == "3333333333333333333333" else "Hop2 Gem"
            return ArtistPage(
                artist=CatalogArtist(ref=f"sp:{aid}", source="sp", id=aid, name=name, monthly_listeners=55_000),
                top_tracks=[
                    CatalogTrack(ref=f"sp:t-{aid}", source="sp", id=f"t-{aid}", title="Signature", artist=name,
                                 artists=[name], artist_ref=f"sp:{aid}", spotify_plays=120_000),
                    CatalogTrack(ref=f"sp:live-{aid}", source="sp", id=f"live-{aid}", title="Signature (Live)",
                                 artist=name, artists=[name], artist_ref=f"sp:{aid}"),
                ],
            )

    monkeypatch.setattr(svc, "spotify", FakeSpotify())
    monkeypatch.setattr(svc, "yandex", None)
    monkeypatch.setattr(ds.sources, "listenbrainz_near_artists", lambda *a, **kw: _empty_list())
    cluster = ds.SeedCluster(
        cluster_id="c0",
        seeds=(TasteTrack(key="sp:s1", ref="sp:s1", artist="Seed", title="S1", track=seed),),
        quota=30,
        artist_keys=frozenset({b.artist_key("Seed")}),
        track_keys=frozenset({"sp:s1"}),
    )
    ctx = ds.DiscoveryContext(clusters=[cluster])
    out = await ds.fetch_scene_2hop(
        profile(), [cluster], {b.artist_key("Known Artist")},
        {b.artist_key("Seed"): "1111111111111111111111"}, ctx,
    )
    assert "2222222222222222222222" not in fetched_pages
    assert {t.artist for t in out} == {"Hop1 New", "Hop2 Gem"}
    assert ctx.metrics_for(out[0]).listeners == 55_000
    assert ctx.metrics_for(out[0]).plays == 120_000


async def _empty_list() -> list:
    return []


async def test_cluster_quotas_prevent_monopoly_and_fill_with_overflow() -> None:
    clusters = [
        ds.SeedCluster("c0", (), quota=10, artist_keys=frozenset(), track_keys=frozenset()),
        ds.SeedCluster("c1", (), quota=10, artist_keys=frozenset(), track_keys=frozenset()),
        ds.SeedCluster("c2", (), quota=10, artist_keys=frozenset(), track_keys=frozenset()),
    ]
    pool: list[candidates.Cand] = []
    mapping: dict[str, str] = {}
    for i in range(25):
        c = cand(f"c0-{i}", f"A0-{i}", source="sp")
        c.score = 10.0 - i * 0.01
        pool.append(c)
        mapping[c.track.ref] = "c0"
    for i in range(12):
        c = cand(f"c1-{i}", f"A1-{i}", source="sp")
        c.score = 5.0 - i * 0.01
        pool.append(c)
        mapping[c.track.ref] = "c1"
    for i in range(5):
        c = cand(f"c2-{i}", f"A2-{i}", source="sp")
        c.score = 4.0 - i * 0.01
        pool.append(c)
        mapping[c.track.ref] = "c2"

    chosen = ds.select_with_quotas(pool, 30, clusters, mapping, max_per_artist=1)
    assert len(chosen) == 30
    counts = {cid: sum(1 for c in chosen if mapping[c.track.ref] == cid) for cid in ("c0", "c1", "c2")}
    # c2 only has 5 tracks, so its 5 unfilled slots overflow cleanly to c0/c1 to reach 30.
    assert counts["c2"] == 5
    assert counts["c0"] >= 10 and counts["c1"] >= 10
    assert len({c.artist for c in chosen}) == 30


async def test_known_artists_of_is_strictly_personal_to_user(db) -> None:
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.library import Track, TrackFile
    from app.models.playlists import Playlist, PlaylistItem
    from app.models.plays import ListenHistory, PlayEvent

    async with session_scope() as s:
        u1 = User(id=1, nd_username="alice", nd_password_enc="x")
        u2 = User(id=2, nd_username="bob", nd_password_enc="x")
        s.add_all([u1, u2])
        await s.flush()
        t_pl = Track(id=1, artist="Alice Playlist Artist", title="T1", ref="sp:1", fingerprint="alice playlist artist|t1")
        t_like = Track(id=2, artist="Alice Liked Artist", title="T2", ref="sp:2", fingerprint="alice liked artist|t2")
        t_play = Track(id=3, artist="Alice Played Artist", title="T3", ref="sp:3", fingerprint="alice played artist|t3")
        t_skip = Track(id=4, artist="Alice Skipped Artist", title="T4", ref="sp:4", fingerprint="alice skipped artist|t4")
        t_created = Track(id=5, artist="Alice Created Artist", title="T5", ref="sp:5", fingerprint="alice created artist|t5",
                          created_by=1)
        t_bob = Track(id=6, artist="Bob Only Artist", title="T6", ref="sp:6", fingerprint="bob only artist|t6",
                      created_by=2)
        t_nd = Track(id=7, artist="Alice Navidrome Artist", title="T7", ref="sp:7", fingerprint="alice navidrome artist|t7")
        s.add_all([t_pl, t_like, t_play, t_skip, t_created, t_bob, t_nd])
        await s.flush()
        s.add(TrackFile(track_id=6, uid="uid-bob", path="bob/t6.flac", nd_song_id="nd-bob", main=True))
        pl_alice = Playlist(id=10, user_id=1, kind="user", name="Favorites")
        pl_bob = Playlist(id=11, user_id=2, kind="user", name="Bob Mix")
        s.add_all([pl_alice, pl_bob])
        await s.flush()
        s.add_all([PlaylistItem(playlist_id=10, track_id=1, position=0), PlaylistItem(playlist_id=11, track_id=6, position=0)])
        s.add_all([
            PlayEvent(user_id=1, event_id="e-like", ts=NOW, kind="like", ref="sp:2", track_id=2,
                      target_type="track", target_data={"artist": "Alice Liked Artist", "title": "T2"}, client="pwa"),
            PlayEvent(user_id=1, event_id="e-play", ts=NOW, kind="finish", ref="sp:3", track_id=3,
                      listened_ms=45_000, target_type="track", client="pwa"),
            PlayEvent(user_id=1, event_id="e-nd", ts=NOW, kind="finish", ref="sp:7", track_id=7,
                      listened_ms=None, target_type="track", client="navidrome"),
            PlayEvent(user_id=1, event_id="e-skip", ts=NOW, kind="skip", ref="sp:4", track_id=4,
                      listened_ms=5_000, target_type="track", client="pwa"),
            ListenHistory(user_id=1, ts=NOW, ms=60_000, key="sp:hist", spotify_id="hist",
                          title="H1", artist="Alice History Artist"),
            ListenHistory(user_id=1, ts=NOW, ms=4_000, key="sp:brief", spotify_id="brief",
                          title="H2", artist="Alice Brief Skip Artist"),
        ])

    artists, owned = await d.user_library_footprint(1)
    assert {
        b.artist_key("Alice Playlist Artist"),
        b.artist_key("Alice Liked Artist"),
        b.artist_key("Alice Played Artist"),
        b.artist_key("Alice Navidrome Artist"),
        b.artist_key("Alice Created Artist"),
        b.artist_key("Alice History Artist"),
    } <= artists
    assert b.artist_key("Bob Only Artist") not in artists
    assert b.artist_key("Alice Skipped Artist") not in artists
    assert b.artist_key("Alice Brief Skip Artist") not in artists
    assert "sp:6" not in owned
    assert "nd:nd-bob" not in owned
    assert "sp:1" in owned and "sp:hist" in owned and "sp:brief" not in owned


def test_gens_has_no_deezer_radio_and_weights_present() -> None:
    assert "deezer_radio" not in d.GENS
    assert d.WEIGHTS["playlist_cooccurrence"] == pytest.approx(1.65)
    assert d.WEIGHTS["scene_2hop"] == pytest.approx(1.3)
    assert d.WEIGHTS["listenbrainz"] == pytest.approx(1.2)


def test_parse_artist_discovery_falls_back_to_discovered_on() -> None:
    pid = "dddddddddddddddddddddd"
    parsed = _parse_artist_discovery(
        {
            "relatedContent": {
                "discoveredOn": {
                    "items": [
                        {"uri": f"spotify:playlist:{pid}", "name": "Fallback Scene"},
                    ]
                }
            }
        }
    )
    assert parsed.related_artists == []
    assert parsed.discovered_playlists == [(pid, "Fallback Scene")]


async def test_functional_seed_keys_and_v2_unscored_penalty(db, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.library import Track
    from app.models.playlists import Playlist, PlaylistItem

    async with session_scope() as s:
        s.add(User(id=1, nd_username="alice", nd_password_enc="x"))
        await s.flush()
        s.add(Track(id=20, artist="Quiet Synth", title="Night Block", ref="sp:20", fingerprint="quiet synth|night block"))
        s.add(Playlist(id=20, user_id=1, kind="user", name="MINECRAFT SLEEP"))
        await s.flush()
        s.add(PlaylistItem(playlist_id=20, track_id=20, position=0))

    func_tracks, func_artists = await d.functional_seed_keys(1)
    assert "sp:20" in func_tracks
    assert b.artist_key("Quiet Synth") in func_artists

    p = V2Profile(user_id=1, now=NOW, maturity=0.8)
    p.geometry = GeometryProfile(
        model="m", space_id="s1", dim=2,
        facets=[TasteFacet(id="f1", weight=1.0, members=["sp:s1"], center=[1.0, 0.0])],
        negatives=[], missing=[], diagnostics=GeometryDiagnostics(available=1, zero_residual=[], invalid=[]),
    )

    async def fake_sound(_p, cands, stats):
        cands[0].sim = 0.5
        cands[1].sim = None
        return {}

    async def fake_fans(_ref):
        return 50_000

    monkeypatch.setattr(b, "sound", fake_sound)
    monkeypatch.setattr(d, "fans_of", fake_fans)
    c1 = cand(101, "Scored Artist", source="sp", pos=0)
    c2 = cand(102, "Unscored Artist", source="sp", pos=0)
    out = await d.pick(p, [c1, c2], known_artists=set(), past=set(), stats={})
    assert [c.track.artist for c in out] == ["Scored Artist", "Unscored Artist"]
    assert out[0].parts is not None and out[1].parts is not None
    assert out[0].parts["maturity"] == pytest.approx(0.8)
    assert out[0].parts["sound"] == pytest.approx(b.SIM_WEIGHT * 0.8 * 0.5)
    assert out[1].parts["sound"] == pytest.approx(b.SIM_WEIGHT * 0.8 * b.UNSCORED_SIM_PENALTY)


async def test_balanced_pool_and_apple_name_fan_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    many_co = [cand(f"co-{i}", f"Co {i}", source="sp", gen="playlist_cooccurrence", pos=i) for i in range(18)]
    other = [cand(f"sc-{i}", f"Sc {i}", source="sp", gen="scene_2hop", pos=i) for i in range(6)]
    pooled = d._balanced_pool(many_co + other, 10, d.WEIGHTS)
    assert len(pooled) == 10
    assert sum(1 for c in pooled if "playlist_cooccurrence" in c.gens) == 7
    assert sum(1 for c in pooled if "scene_2hop" in c.gens) == 3

    class FakeSpotify:
        async def search(self, q: str, *, kinds=("artist",), limit=3) -> SearchResults:
            return SearchResults(artists=[CatalogArtist(ref="sp:star", source="sp", id="star", name="Stadium Star")])

        async def artist_page(self, aid: str) -> ArtistPage:
            return ArtistPage(artist=CatalogArtist(ref=f"sp:{aid}", source="sp", id=aid, name="Stadium Star",
                                                   monthly_listeners=9_000_000))

    async def no_sound(_p, _cands, _stats):
        return {}

    monkeypatch.setattr(svc, "spotify", FakeSpotify())
    monkeypatch.setattr(b, "sound", no_sound)
    am_star = cand("am1", "Stadium Star", source="am")
    stats: dict[str, object] = {}
    out = await d.pick(profile(), [am_star], known_artists=set(), past=set(), stats=stats)
    assert out == []
    assert stats["rejected"] == {"popular": 1}
