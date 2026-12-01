import json
from datetime import date

from alembic import command
from sqlalchemy import create_engine, select, text

from app.api import catalog
from app.catalog import discographies, registry
from app.catalog.cache import cache_delete, cache_set
from app.catalog.models import ArtistPage, CatalogAlbum, CatalogArtist, CatalogTrack
from app.db import get_database_url, migration_config, run_migrations, session_scope
from app.library import artists
from app.models import Album, ArtistCatalogRelease, CatalogReleaseRef, Job
from app.services import svc
from app.tidy import editions
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3

PROFILE = CatalogArtist(source="sp", id="artist", ref="sp:artist", name="Example")


def release(id_, name, songs, kind="album"):
    return CatalogAlbum(
        ref=f"sp:{id_}", id=id_, source="sp", title=name, artist=PROFILE.name, artist_ref=PROFILE.ref,
        record_type=kind, nb_tracks=len(songs), tracks=[
            CatalogTrack(ref=f"sp:{id_}-{i}", id=f"{id_}-{i}", source="sp", title=song, artist=PROFILE.name,
                         artist_ref=PROFILE.ref, duration_s=150 + i, track_no=i, album_ref=f"sp:{id_}", album_title=name)
            for i, song in enumerate(songs, 1)
        ],
    )


def test_migration_seeds_cached_and_registered_releases(db_url):
    profile_album = release("profile", "Profile release", ("One",))
    cache_album = release("cache", "Full discography release", ("Two", "Three"))
    engine = create_engine(get_database_url(db_url))
    try:
        with engine.begin() as conn:
            config = migration_config()
            config.attributes["connection"] = conn
            command.downgrade(config, "30a000000035")
            artist_id = conn.scalar(text("INSERT INTO artists (name, created_at) VALUES ('Example', now()) RETURNING id"))
            page = ArtistPage(artist=PROFILE, albums=[profile_album]).model_dump_json()
            conn.execute(text("INSERT INTO artist_refs (ref, artist_id, tied_at, page_json) "
                              "VALUES ('sp:artist', :id, now(), cast(:page as jsonb))"), {"id": artist_id, "page": page})
            saved_id = conn.scalar(text("INSERT INTO catalog_releases (album_json) "
                                        "VALUES (cast(:album as jsonb)) RETURNING id"), {"album": profile_album.model_dump_json()})
            conn.execute(text("INSERT INTO catalog_release_refs (ref, release_id) VALUES ('sp:profile', :id)"), {"id": saved_id})
            conn.execute(text("INSERT INTO catalog_cache (key, payload_json, fetched_at, ttl_s) "
                              "VALUES ('sp:discography:artist', cast(:cache as jsonb), now() - interval '1 day', 3600)"),
                         {"cache": json.dumps({"v": {"albums": [cache_album.model_dump(mode="json")]}})})
        run_migrations(db_url)
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT r.ref, r.release_id, jsonb_array_length(r.album_json->'tracks') "
                                     "FROM artist_catalog_releases a JOIN catalog_release_refs r ON r.ref=a.release_ref "
                                     "WHERE a.profile_ref='sp:artist' ORDER BY r.ref")).all()
            assert rows[0][0] == "sp:cache" and rows[0][2] == 2
            assert rows[1] == ("sp:profile", saved_id, 1)
    finally:
        engine.dispose()


async def test_discography_survives_cache_cleanup_and_provider_outage(env, monkeypatch):
    basic = release("album", "Album", ("One", "Two"))
    deluxe = release("deluxe", "Album Deluxe", ("One", "Two", "Bonus"))

    async def artist_page(ref):
        return ArtistPage(artist=PROFILE, albums=[basic])

    replies = [[basic, deluxe]]

    async def spotify_discography(id_, *, wait=False):
        return replies[0], not wait, not wait

    monkeypatch.setattr(catalog, "get_artist_page", artist_page)
    monkeypatch.setattr(svc.spotify, "discography", spotify_discography)
    c = env["client"]
    path = "/api/catalog/artist/sp:artist/discography"
    first = await c.get(path)
    assert first.status_code == 200 and first.json()["refreshing"], first.text
    artists_id = first.json()["artist"]["hub_artist_id"]
    assert {a["title"] for a in first.json()["albums"]} == {"Album", "Album Deluxe"}
    async with session_scope() as s:
        jobs = list(await s.scalars(select(Job).where(Job.kind == discographies.JOB)))
        assert len(jobs) == 1
        job = jobs[0]
        assert await s.scalar(select(Album.id)) is None

    replies[0] = [basic.model_copy(update={"tracks": None})]

    async def album_unavailable(ref, **kwargs):
        raise OSError("no album details")

    monkeypatch.setattr(catalog, "get_album", album_unavailable)
    await discographies.refresh(job)
    async with session_scope() as s:
        row = await s.get(CatalogReleaseRef, deluxe.ref)
        assert row and [t["title"] for t in row.album_json["tracks"]] == ["One", "Two", "Bonus"]
        missing = await s.get(ArtistCatalogRelease, (PROFILE.ref, deluxe.ref))
        assert missing and not missing.listed

    await cache_set("sp:discography:artist", {"albums": []}, 0)
    await cache_delete("sp:discography:artist")
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(catalog, "get_artist_page", album_unavailable)
    saved = await c.get(f"/api/catalog/artist/{artists_id}/discography")
    assert saved.status_code == 200 and not saved.json()["refreshing"], saved.text
    assert saved.json()["observed_at"]
    assert {a["title"] for a in saved.json()["albums"] if a["catalog_unlisted"]} == {"Album Deluxe"}
    assert {a["title"]: [t["title"] for t in a["tracks"]] for a in saved.json()["albums"]} == {
        "Album": ["One", "Two"], "Album Deluxe": ["One", "Two", "Bonus"],
    }
    artist_page = await c.get(f"/api/catalog/artist/{artists_id}")
    assert artist_page.status_code == 200, artist_page.text
    assert {a["title"] for a in artist_page.json()["albums"]} == {"Album", "Album Deluxe"}


async def test_tidy_offers_only_clear_editions_and_merges_using_saved_releases(env, monkeypatch):
    records = [
        release("album", "Album", ("One", "Two")),
        release("deluxe", "Album (Deluxe Edition)", ("One", "Two", "Bonus")),
        release("wrong", "Album - Deluxe", ("One", "Else", "Bonus")),
        release("single", "Song", ("Song",), "single"),
        release("fast", "Song Sped Up", ("Song",), "single"),
        release("slow", "Song (Slowed + Reverb)", ("Song (Slowed)",), "single"),
        release("unrelated", "Other Song", ("Other Song (Slowed)",), "single"),
    ]
    async with session_scope() as s:
        who = await artists.who(s, PROFILE.name, PROFILE.ref)
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        assert await editions.offer_for_artist(s, who.id) == 3
        assert await editions.offer_for_artist(s, who.id) == 0
    c = env["client"]
    r = await c.get("/api/tidy/proposals", params={"section": "albums"})
    assert r.status_code == 200, r.text
    proposed = {p["was"]: p for p in r.json()}
    assert set(proposed) == {"Album (Deluxe Edition)", "Song Sped Up", "Song (Slowed + Reverb)"}
    assert all(not p["sure"] and p["kind"] == "album_edition" for p in proposed.values())
    slow = proposed["Song (Slowed + Reverb)"]["id"]
    assert (await c.post(f"/api/tidy/proposals/{slow}/reject")).status_code == 200
    fast = proposed["Song Sped Up"]["id"]
    r = await c.post(f"/api/tidy/proposals/{fast}/accept")
    assert r.status_code == 200, r.text
    monkeypatch.setattr(svc, "spotify", None)
    p = await c.get("/api/catalog/album/sp:fast/editions")
    assert p.status_code == 200 and [a["title"] for a in p.json()] == ["Song", "Song Sped Up"], p.text
    r = await c.post(f"/api/tidy/proposals/{fast}/revert")
    assert r.status_code == 200 and r.json()["state"] == "reverted", r.text
    async with session_scope() as s:
        assert (await registry.by_address(s, "sp:fast")).edition_of_id is None
        assert await editions.offer_for_artist(s, who.id) == 0


async def test_kiss_land_track_alignment_keeps_the_unmarked_bonus_recording(env, monkeypatch):
    songs = ["Track " + str(i) for i in range(1, 11)]
    songs[6] = "Wanderlust"
    original = release("kiss", "Kiss Land", songs)
    deluxe = release("kiss-deluxe", "Kiss Land (Deluxe)", [*songs, "Wanderlust", "Odd Look"])
    original.tracks[6].duration_s = deluxe.tracks[6].duration_s = 307
    deluxe.tracks[10].duration_s = 306
    async with session_scope() as s:
        who = await artists.who(s, PROFILE.name, PROFILE.ref)
        await discographies.save(s, [original, deluxe], {PROFILE.ref: {original.ref, deluxe.ref}}, set())
        assert await editions.offer_for_artist(s, who.id) == 1
        root = (await registry.by_address(s, original.ref)).id
        other = (await registry.by_address(s, deluxe.ref)).id
    monkeypatch.setattr(svc, "spotify", None)
    c = env["client"]
    response = await c.get(f"/api/catalog/album/{other}/editions", params={"compare_with": root})
    assert response.status_code == 200, response.text
    assert [t["title"] for t in response.json()[0]["tracks"] if t["additional"]] == ["Wanderlust", "Odd Look"]
    merged = await c.post(f"/api/catalog/album/{root}/editions", json={"source_ref": str(other)})
    assert merged.status_code == 200, merged.text
    response = await c.get(f"/api/catalog/album/{root}")
    assert response.status_code == 200, response.text
    assert response.json()["edition_count"] == 2
    tracks = response.json()["tracks"]
    assert len(tracks) == 12
    assert [t["ref"] for t in tracks if t["title"] == "Wanderlust"] == [original.tracks[6].ref, deluxe.tracks[10].ref]


async def test_album_questions_reconcile_provider_copies_and_count_one_question_per_original(env):
    main = release("main", "Album", ("One", "Two"))
    copy = release("main-copy", "Album", ("One", "Two"))
    short = release("short", "Album (Deluxe)", ("One", "Two", "Bonus"))
    short_copy = release("short-copy", "Album (Deluxe)", ("One", "Two", "Bonus"))
    long = release("long", "Album (Deluxe)", ("One", "Two", *(f"Bonus {i}" for i in range(1, 9))))
    long_copy = release("long-copy", long.title, [t.title for t in long.tracks])
    records = [main, copy, short, short_copy, long, long_copy]
    for record in records:
        record.release_date = date(2026, 9, 21)
        record.cover_url = "https://i.scdn.co/image/front"
    copy.release_date = date(2026, 9, 22)
    long_copy.cover_url = None
    async with session_scope() as s:
        who = await artists.who(s, PROFILE.name, PROFILE.ref)
        await discographies.save(s, records, {PROFILE.ref: {album.ref for album in records}}, set())
        old_main = (await registry.by_address(s, copy.ref)).id
        assert await editions.offer_for_artist(s, who.id) == 2
        primary = (await registry.by_address(s, main.ref)).id
        assert (await registry.by_address(s, copy.ref)).id == primary
        assert (await registry.by_address(s, str(old_main))).id == primary
        assert (await registry.by_address(s, short_copy.ref)).id == (await registry.by_address(s, short.ref)).id
        assert (await registry.by_address(s, long_copy.ref)).id == (await registry.by_address(s, long.ref)).id
    c = env["client"]
    overview = await c.get("/api/tidy")
    assert next(row for row in overview.json()["sections"] if row["id"] == "albums")["count"] == 1
    proposals = (await c.get("/api/tidy/proposals", params={"section": "albums"})).json()
    assert {row["show"]["target_edition"]["id"] for row in proposals} == {primary}
    assert {row["show"]["source_edition"]["tracks"] for row in proposals} == {3, 10}
    assert all(len(row["show"]["target_edition"]["links"]) == 2 for row in proposals)
