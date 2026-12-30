"""«Релизы»: what followed artists have put out; following is the ♥ of an artist, not of a track."""

from __future__ import annotations

from datetime import date, timedelta

from tests.test_plays import env as env  # the fixture


def album(id_: str, title: str, days_ago: int, kind: str = "album"):
    from app.catalog.models import CatalogAlbum

    return CatalogAlbum(ref=f"sp:{id_}", source="sp", id=id_, title=title, artist="Кино", artist_ref="sp:7",
                        record_type=kind, release_date=date.today() - timedelta(days=days_ago), nb_tracks=3)


async def feed(c) -> dict:
    """The feed once what opening it looks up has come (`api.releases._look`): as the page has it after the event."""
    import asyncio

    from app.api import releases as api

    await c.get("/api/releases")
    await asyncio.gather(*api._tasks)
    return (await c.get("/api/releases")).json()


async def like(c, **target):
    r = await c.post("/api/star", json={"targets": [target], "event_id": f"e-{target.get('ref')}-{target.get('unstar', '')}",
                                        "unstar": bool(target.pop("unstar", False)), "client": "pwa"})
    assert r.status_code == 200, r.text


async def test_the_feed_of_followed_artists(env, monkeypatch):
    from app import releases

    c = env["client"]
    asked: list[str] = []
    shelf = {"sp:7": [album("71", "Новый альбом", 3), album("72", "Сингл", 10, "single"), album("73", "Старое", 400)]}

    async def albums_of(ref, name):
        asked.append(ref)
        return shelf.get(ref, [])

    monkeypatch.setattr(releases, "albums_of", albums_of)

    async def tracks_of(album_ref):
        from app.catalog.models import CatalogTrack

        n = album_ref.split(":")[1]
        return [CatalogTrack(ref=f"sp:{n}{i}", source="sp", id=f"{n}{i}", title=f"Трек {i}", artist="Кино", artist_ref="sp:7",
                             album_ref=album_ref) for i in (1, 2)]

    monkeypatch.setattr(releases, "tracks_of", tracks_of)

    # a liked track does not follow its artist
    await like(c, target_type="track", ref="sp:1001", target_data={"title": "Песня", "artist": "Кино", "artist_ref": "sp:7"})
    r = await feed(c)
    assert (r["artists"], r["items"], asked) == (0, [], [])

    await like(c, target_type="artist", ref="sp:7", target_data={"name": "Кино"})
    r = await feed(c)
    assert r["artists"] == 1 and r["unseen"] == 2
    assert [(x["title"], x["record_type"], x["new"]) for x in r["items"]] == [("Новый альбом", "album", True), ("Сингл", "single", True)]
    assert (await c.get("/api/releases/count")).json() == {"unseen": 2, "artists": 1}
    # each release comes with its tracks; the artist — with what they released last, however long ago it was
    assert [[x["title"] for x in i["tracks"]] for i in r["items"]] == [["Трек 1", "Трек 2"]] * 2
    assert r["items"][0]["tracks"][0]["ref"] == "sp:711" and r["items"][0]["tracks"][0]["owned"] is False
    assert [(f["ref"], f["name"], f["like_ref"], f["new"], f["last_release_title"]) for f in r["following"]] == [
        ("sp:7", "Кино", "sp:7", 2, "Новый альбом")]
    assert r["following"][0]["last_release_date"] == (date.today() - timedelta(days=3)).isoformat()

    # a release kept without its tracks (the catalog did not answer then) gets them at the next opening
    from sqlalchemy import update

    from app.db import session_scope
    from app.models.releases import ArtistRelease
    async with session_scope() as s:
        await s.execute(update(ArtistRelease).where(ArtistRelease.album_ref == "sp:72").values(tracks_json=None))
    r = await feed(c)
    assert [len(i["tracks"]) for i in r["items"]] == [2, 2]

    # A cached page or an artist filter may have shown only one of the two releases.
    ids = r["items"][0]["unseen_ids"]
    assert len(ids) == 1
    for batch in ([], ids, ids):
        assert (await c.post("/api/releases/seen", json={"ids": batch})).status_code == 200
    r = await feed(c)
    assert [item["new"] for item in r["items"]] == [False, True]
    assert r["unseen"] == r["following"][0]["new"] == 1
    assert r["items"][0]["unseen_ids"] == []
    assert (await c.post("/api/releases/seen", json={"ids": [1] * 301})).status_code == 422

    # opened: nothing is new any more; the artist is not looked up again before its time
    assert (await c.post("/api/releases/seen")).status_code == 200
    r = await feed(c)
    assert r["unseen"] == 0 and asked == ["sp:7"]

    # the next look finds what has come out since, once
    shelf["sp:7"].insert(0, album("74", "Вчерашний", 1, "ep"))
    monkeypatch.setattr(releases, "CHECK_EVERY", timedelta(0))
    assert await releases.refresh(1) == 1
    assert await releases.refresh(1) == 0
    r = await feed(c)
    assert [(x["title"], x["new"]) for x in r["items"]] == [("Вчерашний", True), ("Новый альбом", False), ("Сингл", False)]

    # not followed any more: out of the feed
    await like(c, target_type="artist", ref="sp:7", target_data={"name": "Кино"}, unstar=True)
    r = await feed(c)
    assert (r["artists"], r["items"]) == (0, [])
    assert (await c.get("/api/releases/count")).json() == {"unseen": 0, "artists": 0}


async def test_releases_never_calls_deezer_for_albums_photos_or_credit_repair(env, monkeypatch):
    from sqlalchemy import select

    from app import releases
    from app.catalog.models import CatalogTrack
    from app.db import session_scope
    from app.models.base import utcnow
    from app.models.releases import ArtistRelease
    from app.services import svc

    class TrapDeezer:
        async def artist_albums_now(self, *_args, **_kwargs):
            raise AssertionError("releases must not call Deezer artist_albums_now")

        async def get_artist(self, *_args, **_kwargs):
            raise AssertionError("releases must not call Deezer get_artist")

        async def get_album_credited(self, *_args, **_kwargs):
            raise AssertionError("releases must not call Deezer get_album_credited")

        async def get_album(self, *_args, **_kwargs):
            raise AssertionError("releases must not call Deezer get_album")

        async def search(self, *_args, **_kwargs):
            raise AssertionError("releases must not call Deezer search")

    original = CatalogTrack(ref="dz:1000", id="1000", source="dz", title="БЕССЕРДЕШНЫЙ", artist="OSA", artists=["OSA"])
    monkeypatch.setattr(svc, "deezer", TrapDeezer())
    stamp = utcnow()
    async with session_scope() as s:
        s.add(ArtistRelease(user_id=1, artist_ref="dz:7", artist="OSA", album_ref="dz:71", title=original.title,
                            record_type="single", release_date=date.today(), seen_at=stamp,
                            tracks_json=[original.model_dump(mode="json")]))

    assert await releases.albums_of("dz:7", "OSA") == []
    assert await releases.picture_of("dz:7") is None
    assert await releases.tracks_of("dz:71") == []
    assert await releases.fill_tracks(1, repair_credits=True) == 0
    await like(env["client"], target_type="artist", ref="dz:7", target_data={"name": "OSA"})
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "yandex", None)
    monkeypatch.setattr(svc, "apple", None)
    assert await releases.refresh(1) == 0
    async with session_scope() as s:
        row = await s.scalar(select(ArtistRelease).where(ArtistRelease.album_ref == "dz:71"))
        assert row is not None and row.seen_at == stamp
        assert row.tracks_json[0]["artists"] == ["OSA"]


async def test_late_catalog_arrival_does_not_duplicate_or_re_mark_unseen(env, monkeypatch):
    from sqlalchemy import select

    from app import releases
    from app.catalog import profiles, release_matches
    from app.catalog.models import CatalogAlbum, CatalogTrack
    from app.db import session_scope
    from app.library import artists
    from app.models.releases import ArtistRelease
    from app.services import svc

    c = env["client"]
    day = date.today() - timedelta(days=2)
    sp_track = CatalogTrack(
        ref="sp:t1", id="t1", source="sp", title="замри", artist="семьсот семь",
        artist_ref="sp:art1", album_ref="sp:alb1", duration_s=104, track_no=1,
    )
    ym_track = CatalogTrack(
        ref="ym:t2", id="t2", source="ym", title="замри", artist="семьсот семь",
        artist_ref="ym:art1", album_ref="ym:alb2", duration_s=104, track_no=1,
    )
    sp_album = CatalogAlbum(
        ref="sp:alb1", source="sp", id="alb1", title="замри", artist="семьсот семь",
        artist_ref="sp:art1", record_type="single", release_date=day, nb_tracks=1,
        cover_url="https://example.test/cover.jpg", tracks=[sp_track],
    )
    ym_album = CatalogAlbum(
        ref="ym:alb2", source="ym", id="alb2", title="замри", artist="семьсот семь",
        artist_ref="ym:art1", record_type="single", release_date=day, nb_tracks=1,
        cover_url="https://example.test/cover.jpg", tracks=[ym_track],
    )

    async with session_scope() as s:
        who = await artists.who(s, "семьсот семь", "sp:art1")
        assert who is not None
        await profiles.tie_profile(s, who.id, "ym:art1")

    shelves: dict[str, list[CatalogAlbum]] = {"sp:art1": [sp_album.model_copy(update={"tracks": None})], "ym:art1": []}

    async def albums_of(ref, name):
        return shelves.get(ref, [])

    async def tracks_of(album_ref):
        return [sp_track] if album_ref == "sp:alb1" else [ym_track]

    async def fake_album(album_ref, credited=False):
        return sp_album if album_ref == "sp:alb1" else ym_album

    async def no_cover(_album):
        return None

    monkeypatch.setattr(svc, "yandex", object())
    monkeypatch.setattr(releases, "albums_of", albums_of)
    monkeypatch.setattr(releases, "picture_of", no_cover)
    monkeypatch.setattr(releases, "tracks_of", tracks_of)
    monkeypatch.setattr(svc, "album", fake_album)
    monkeypatch.setattr(release_matches, "cover_of", no_cover)
    monkeypatch.setattr(releases, "CHECK_EVERY", timedelta(0))

    await like(c, target_type="artist", ref="sp:art1", target_data={"name": "семьсот семь"})
    r = await feed(c)
    assert len(r["items"]) == 1 and r["unseen"] == 1
    assert (await c.post("/api/releases/seen")).status_code == 200
    assert (await c.get("/api/releases/count")).json()["unseen"] == 0

    # Days later Yandex publishes the same single: must attach to the existing release without duplicating or resurfacing.
    shelves["ym:art1"] = [ym_album.model_copy(update={"tracks": None})]
    assert await releases.refresh(1) == 0

    r = await feed(c)
    assert len(r["items"]) == 1
    assert r["items"][0]["new"] is False
    assert r["unseen"] == 0
    assert (await c.get("/api/releases/count")).json()["unseen"] == 0
    async with session_scope() as s:
        rows = list((await s.scalars(select(ArtistRelease).where(ArtistRelease.user_id == 1))).all())
        assert [row.album_ref for row in rows] == ["sp:alb1"]
