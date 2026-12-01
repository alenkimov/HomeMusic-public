import json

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
