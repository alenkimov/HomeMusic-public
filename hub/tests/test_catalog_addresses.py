import json
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app import search
from app.catalog import artist_page, profiles, registry, release_editions, release_matches, release_records
from app.catalog.models import ArtistPage, CatalogArtist, SearchResults
from app.db import session_scope
from app.library import artists
from app.models.artists import Artist
from app.models.catalog import CatalogRelease
from app.models.library import Album, Track
from app.services import svc
from tests.test_flow import download_one
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3
from tests.test_release_matches import release


async def test_album_artwork_prefers_the_library_cover_and_reuses_saved_catalog_images(env, monkeypatch):
    saved = release("sp", "saved", "Saved release", "Song").model_copy(
        update={"cover_small_url": "https://i.scdn.co/image/saved"},
    )
    async with session_scope() as s:
        local = Album(uid=str(uuid4()), title="Local release", album_artist="Artist", cover_path="cover.jpg")
        s.add(local)
        await s.flush()
        local_album_id = local.id
        linked = await registry.remember(s, saved, [saved.ref], local_album_id)
        remote = await registry.remember(s, saved.model_copy(update={"ref": "sp:cached"}), ["sp:cached"])
        local_release_id, remote_release_id = linked.id, remote.id

    requested = []

    async def get_album(ref, *, credited=False):
        requested.append((ref, credited))
        return saved

    monkeypatch.setattr(release_records, "get_album", get_album)
    client = env["client"]
    for address in (str(local_release_id), f"lib:{local_album_id}", saved.ref):
        result = await client.get(f"/api/catalog/album/{address}/artwork")
        assert result.status_code == 200, result.text
        assert result.json()["url"].startswith(f"/api/library/albums/{local_album_id}/cover?")
        assert result.json()["name"] == "Local release"
    result = await client.get(f"/api/catalog/album/{remote_release_id}/artwork")
    assert result.json() == {"url": saved.cover_small_url, "name": saved.title}
    assert requested == []
    result = await client.get("/api/catalog/album/sp:unopened/artwork")
    assert result.json() == {"url": saved.cover_small_url, "name": saved.title}
    assert requested == [("sp:unopened", False)]


async def test_artist_photo_includes_the_destination_name_without_a_picture(env):
    async with session_scope() as s:
        artist = await artists.who(s, "Canonical artist name")
        ident = artist.id
    result = await env["client"].get(f"/api/catalog/artist/{ident}/photo")
    assert result.status_code == 200, result.text
    assert result.json() == {"url": None, "name": "Canonical artist name"}


async def test_search_then_open_artist_and_keep_its_address_without_deezer(env, monkeypatch):
    dz = CatalogArtist(ref="dz:71", source="dz", id="71", name="New Artist")
    sp = CatalogArtist(ref="sp:artist", source="sp", id="artist", name="New Artist")
    pages = {a.ref: ArtistPage(artist=a) for a in (dz, sp)}

    class TrapDeezer:
        async def get_artist_page(self, *_args, **_kwargs):
            raise AssertionError("artist_page must not call Deezer get_artist_page")

        async def search(self, *_args, **_kwargs):
            raise AssertionError("artist_page must not call Deezer search")

    async def provider_page(ref):
        if ref == dz.ref:
            raise AssertionError("artist_page must not fetch dz:71")
        return pages[ref]

    async def no_new_spotify(*args):
        return None

    monkeypatch.setattr(svc, "deezer", TrapDeezer())
    monkeypatch.setattr(artist_page, "get_artist_page", provider_page)
    monkeypatch.setattr(artist_page, "spotify_profile", no_new_spotify)
    async with session_scope() as s:
        before = await s.scalar(select(func.count(Artist.id)))
        found, _, _ = await search.catalog_matches(s, [SearchResults(artists=[dz])], 1, dz.name, complete=True)
        assert found[0].hub_artist_id is None
        assert await s.scalar(select(func.count(Artist.id))) == before
    client = env["client"]
    assert (await client.get("/api/catalog/artist/dz:71")).status_code == 404
    async with session_scope() as s:
        who = await artists.who(s, dz.name, dz.ref)
        assert who is not None
        ident = who.id
        await profiles.tie_profile(s, ident, sp.ref)
        old = await artists.who(s, "Old duplicate spelling")
        await artists.merge(s, None, await artists.by_id(s, ident), old)
        old_id = old.id
    monkeypatch.setattr(svc, "deezer", None)
    for address in ("dz:71", str(ident), str(old_id)):
        result = await client.get(f"/api/catalog/artist/{address}")
        assert result.status_code == 200, result.text
        assert result.json()["artist"]["hub_artist_id"] == ident
        assert result.json()["artist"]["ref"] == sp.ref


async def test_releases_keep_addresses_after_confirmation_and_catalog_shutdown(env, monkeypatch):
    dz = release("dz", "71", "Dummy Romance", "Dummy Romance")
    sp = release("sp", "new", "ダミーロマンス", "ダミーロマンス")
    expanded = release("ym", "expanded", "Dummy Romance", "Dummy Romance", count=3)
    albums = {a.ref: a for a in (dz, sp, expanded)}

    async def provider_album(ref, **kwargs):
        if ref == dz.ref and svc.deezer is None:
            raise HTTPException(404, "Deezer is off")
        return albums[ref]

    async def no_links(album, progress=None):
        return []

    async def cover(album):
        return bytes(768)

    client = env["client"]
    monkeypatch.setattr(release_records, "get_album", provider_album)
    monkeypatch.setattr(release_records, "album_links", no_links)
    monkeypatch.setattr(release_matches, "cover_of", cover)
    monkeypatch.setattr(svc, "yandex", object())
    async with session_scope() as s:
        _, out, _ = await search.catalog_matches(s, [SearchResults(albums=[dz])], 1, dz.title, complete=True)
        assert out[0].release_id is None
        assert not await s.scalar(select(func.count(CatalogRelease.id)))

    async def open_album(ref):
        r = await client.get(f"/api/catalog/album/{ref}")
        assert r.status_code == 200, r.text
        return r.json()

    first, second, third = [(await open_album(row.ref))["release_id"] for row in (dz, sp, expanded)]
    assert len({first, second, third}) == 3
    async with session_scope() as s:
        await release_matches.discover(s, albums.values(), lambda a: provider_album(a.ref))
    monkeypatch.setattr(svc, "deezer", None)
    for addr in (dz.ref, sp.ref, str(first), str(second)):
        opened = await open_album(addr)
        assert opened["release_id"] == first
        assert opened["ref"] == sp.ref
        # the name that reads best is shown; Spotify's Japanese one is among the others
        assert (opened["title"], opened["alternate_titles"]) == (dz.title, [sp.title])
    assert (await open_album(expanded.ref))["release_id"] == third


async def test_owned_track_plays_by_hub_id_with_deezer_off(env, monkeypatch):
    client = env["client"]
    await download_one(client, {"artist": "Кино", "title": "Группа крови"})
    async with session_scope() as s:
        track = await s.scalar(select(Track).where(Track.ref == "dz:100"))
        ident = track.id
    monkeypatch.setattr(svc, "deezer", None)
    for ref in (f"lib:{ident}", "dz:100"):
        resolved = await client.get("/api/listen", params={"ref": ref})
        assert resolved.status_code == 200, resolved.text
        choice = resolved.json()
        assert (choice["kind"], choice["track_id"]) == ("library", ident)
        media = await client.get(choice["stream_url"], headers={"Range": "bytes=0-31"})
        assert media.status_code == 206 and len(media.content) == 32


async def test_manual_catalog_editions_keep_sources_and_distinct_recordings(env, monkeypatch):
    head = release("sp", "original", "Single", "Song", isrc="USABC2500001")
    sped = release("sp", "sped", "Single (Sped Up)", "Song (Sped Up)", isrc="USABC2500001")
    deluxe = release("ym", "deluxe", "Single (Deluxe)", "Song", isrc="USABC2500001")
    deluxe.tracks.append(deluxe.tracks[0].model_copy(update={
        "id": "extra", "ref": "ym:extra", "title": "Bonus", "isrc": "USABC2500002", "track_no": 2,
    }))
    async with session_scope() as s:
        rows = [await registry.remember(s, album, [album.ref]) for album in (head, sped, deluxe)]
        primary_id, sped_id, deluxe_id = [row.id for row in rows]
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "yandex", None)
    c = env["client"]
    for selected in (str(sped_id), deluxe.ref, sped.ref):
        merged = await c.post(f"/api/catalog/album/{primary_id}/editions", json={"source_ref": selected})
        assert merged.status_code == 200 and merged.json() == {"release_id": primary_id}, merged.text
    for address in (head.ref, sped.ref, deluxe.ref, str(deluxe_id)):
        opened = await c.get(f"/api/catalog/album/{address}")
        assert opened.status_code == 200, opened.text
        album = opened.json()
        assert album["release_id"] == primary_id and album["title"] == "Single"
        assert [x["title"] for x in album["tracks"]] == ["Song", "Song (Sped Up)", "Bonus"]
        assert [x["track_no"] for x in album["tracks"]] == [1, 2, 3]
        assert set(album["found_in"]) == {"spotify", "yandex"}
    entries = (await c.get(f"/api/catalog/album/{primary_id}/editions")).json()
    assert [a["title"] for a in entries] == [head.title, sped.title, deluxe.title]
    assert {a["links"][0]["url"] for a in entries} == {
        "https://open.spotify.com/album/original", "https://open.spotify.com/album/sped",
        "https://music.yandex.ru/album/deluxe",
    }
    async with session_scope() as s:
        _, cards, _ = await search.catalog_matches(s, [SearchResults(albums=[head, sped, deluxe])], 1, "Single", complete=False)
        assert [(a.release_id, a.title) for a in cards] == [(primary_id, head.title)]
        from app.library.importer import get_or_create_album
        from app.library.layout import lock_library
        from app.models.accounts import User

        await lock_library(s)
        user = await s.scalar(select(User).where(User.is_admin.is_(True)).limit(1))
        local = await get_or_create_album(s, release_editions.release_spec(sped, user))
        assert local.title == head.title
        assert (await get_or_create_album(s, release_editions.release_spec(deluxe, user))).id == local.id


async def test_library_merge_is_visible_in_the_same_editions_panel(env):
    async with session_scope() as s:
        first = Album(uid=str(uuid4()), title="Original", album_artist="Artist", deezer_album_id="101")
        second = Album(uid=str(uuid4()), title="Deluxe", album_artist="Artist", deezer_album_id="102")
        s.add_all([first, second])
        await s.flush()
        first_id, second_id = first.id, second.id
        s.add_all([
            Track(title="Song", artist="Artist", album=first.title, album_id=first.id, fingerprint="one"),
            Track(title="Bonus", artist="Artist", album=second.title, album_id=second.id, fingerprint="two"),
        ])
    c = env["client"]
    merged = await c.post("/api/library/albums/merge", json={"target_id": first_id, "source_ids": [second_id]})
    assert merged.status_code == 200, merged.text
    entries = await c.get("/api/catalog/album/dz:102/editions")
    assert entries.status_code == 200, entries.text
    assert [(a["title"], a["links"][0]["url"]) for a in entries.json()] == [
        ("Original", "https://www.deezer.com/album/101"),
        ("Deluxe", "https://www.deezer.com/album/102"),
    ]
    opened = await c.get("/api/catalog/album/dz:102")
    assert opened.status_code == 200, opened.text
    assert opened.json()["library_album_id"] == first_id
    assert {t["title"] for t in opened.json()["tracks"]} == {"Song", "Bonus"}
    assert (await c.get(f"/api/catalog/album/lib:{second_id}")).json()["release_id"] == opened.json()["release_id"]


async def test_artist_progress_reports_each_catalog(env, monkeypatch):
    from types import SimpleNamespace

    from app.models.artists import ArtistRef

    class Spotify:
        async def artist_page(self, id_):
            return ArtistPage(artist=CatalogArtist(ref=f"sp:{id_}", source="sp", id=id_, name="Кино"))

    async def unavailable(_id):
        from app.catalog.ym import YandexError
        raise YandexError("unavailable", "offline")

    async with session_scope() as s:
        holder = Artist(name="Кино")
        s.add(holder)
        await s.flush()
        ident = holder.id
        # Use two clean catalogs (sp + ym): Deezer is intentionally skipped when a clean catalog profile is tied.
        s.add_all([ArtistRef(ref="sp:kino", artist_id=ident), ArtistRef(ref="ym:1", artist_id=ident)])
    monkeypatch.setattr(svc, "spotify", Spotify())
    monkeypatch.setattr(svc, "yandex", SimpleNamespace(get_artist=unavailable))
    monkeypatch.setattr(svc, "musicbrainz", None)

    response = await env["client"].get(f"/api/catalog/artist/{ident}", headers={"Accept": "application/x-ndjson"})
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    states = [(e["data"]["service"], e["data"]["state"]) for e in events if e["type"] == "source"]
    assert set(states) == {("yandex", "searching"), ("yandex", "error"), ("spotify", "searching"), ("spotify", "ready")}
    for service, final in [("yandex", "error"), ("spotify", "ready")]:
        assert states.index((service, "searching")) < states.index((service, final))
    assert events[-1]["type"] == "done"
    assert events[-1]["data"]["artist"]["hub_artist_id"] == ident


async def test_import_and_recommendations_resolve_with_deezer_disabled(env, monkeypatch):
    from app.catalog.models import CatalogTrack
    from app.imports.resolve import catalog_track
    from app.mixes.resolve import resolve_hit
    from app.mixes.sources import Hit

    track = CatalogTrack(ref="sp:single", id="single", source="sp", title="Здесь и сейчас", artist="Исполнитель",
                         duration_s=180)

    async def search(query, **kwargs):
        assert query == f"{track.artist} {track.title}"
        return SearchResults(tracks=[track])

    monkeypatch.setattr(svc, "deezer", None)
    monkeypatch.setattr(svc.spotify, "search", search)
    from_import = await catalog_track({"artist": track.artist, "title": track.title, "duration_s": 180})
    assert (from_import.match, from_import.ref) == ("exact", track.ref)
    from_mix = await resolve_hit("lastfm", Hit(artist=track.artist, title=track.title, duration_s=180))
    assert from_mix == track
