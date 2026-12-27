"""A track's card is drawn once and kept, and the database marks it stale itself when anything it was drawn from
changes (`app.library.cards`, migration 30a000000004)."""

import pytest
from sqlalchemy import select, text, update

from app import db
from app.library import cards
from app.models.artists import Artist, ArtistName
from app.models.base import utcnow
from app.models.catalog import CatalogCache
from app.models.library import Song, SongTrack, Track, TrackCard, TrackFile
from tests.support import filed_track


@pytest.fixture
async def env(hub_env):
    db.init_engine()
    try:
        async with db.session_scope() as s:
            owned = filed_track(path="a.mp3", artist="Artist", title="With a file", ref="dz:1", fingerprint="artist|with a file")
            bare = Track(artist="Artist", title="Without one", ref="dz:2", fingerprint="artist|without one",
                         catalog={"artist": "Artist", "artist_ref": "dz:art", "cover_url": "https://i.scdn.co/image/x"})
            s.add_all([owned, bare])
            await s.flush()
            ids = (owned.id, bare.id)
        yield ids
    finally:
        await db.dispose()


async def kept(track_id: int) -> TrackCard | None:
    async with db.session_scope() as s:
        return await s.get(TrackCard, track_id)


async def stale(track_id: int) -> bool:
    return (await kept(track_id)).dirty


async def test_a_card_is_drawn_as_a_list_draws_the_track_and_kept(env):
    owned, bare = env
    async with db.session_scope() as s:
        read = await cards.read(s, [owned, bare])
        rows = list((await s.execute(select(Track).where(Track.id.in_([owned, bare])).order_by(Track.id))).scalars())
        drawn = {o.library_track_id: o.model_dump(mode="json", exclude=cards.NOT_CARD) for o in await cards.draw(s, rows)}
    assert read == drawn
    assert read[owned]["owned"] and not read[bare]["owned"]
    card = await kept(bare)
    assert not card.dirty and "k:artist" in card.deps and "r:dz:art" in card.deps
    # read again: the kept card, not drawn anew
    async with db.session_scope() as s:
        await s.execute(text("UPDATE track_cards SET card = card || '{\"title\": \"kept\"}' WHERE track_id = :i"), {"i": bare})
    async with db.session_scope() as s:
        assert (await cards.read(s, [bare]))[bare]["title"] == "kept"


async def test_what_a_card_is_drawn_from_marks_it_stale(env):
    owned, bare = env
    async with db.session_scope() as s:
        await cards.read(s, [owned, bare])

    async def changed(statement, *, which: int, params=None):
        async with db.session_scope() as s:
            await s.execute(text("UPDATE track_cards SET dirty = false"))
        async with db.session_scope() as s:
            await s.execute(text(statement) if isinstance(statement, str) else statement, params or {})
        return await stale(which), await stale(owned if which == bare else bare)

    # the track itself — but not what the card does not show
    assert await changed(update(Track).where(Track.id == bare).values(title="Renamed"), which=bare) == (True, False)
    assert await changed(update(Track).where(Track.id == bare).values(genres_checked_at=utcnow()), which=bare) == (False, False)
    assert await changed(update(TrackFile).where(TrackFile.track_id == owned).values(bitrate_kbps=128), which=owned) == (True, False)
    # an artist known by one of its names now
    async with db.session_scope() as s:
        a = Artist(name="Artist")
        s.add(a)
        await s.flush()
        artist_id = a.id
    async with db.session_scope() as s:
        await s.execute(text("UPDATE track_cards SET dirty = false"))
    async with db.session_scope() as s:
        s.add(ArtistName(artist_id=artist_id, name="Artist", key="artist"))
    assert await stale(owned) and await stale(bare)
    # a search of its recording
    assert await changed(
        "INSERT INTO catalog_cache (key, payload_json, fetched_at, ttl_s) VALUES ('listen:dz:2', '{}', now(), 60)",
        which=bare) == (True, False)
    # a search that is no search of a recording
    assert await changed(
        "INSERT INTO catalog_cache (key, payload_json, fetched_at, ttl_s) VALUES ('search:x', '{}', now(), 60)",
        which=bare) == (False, False)


async def test_versions_of_a_song_mark_each_of_them(env):
    owned, bare = env
    async with db.session_scope() as s:
        await cards.read(s, [owned, bare])
        song = Song()
        s.add(song)
        await s.flush()
        song_id = song.id
        s.add(SongTrack(track_id=owned, song_id=song_id))
    async with db.session_scope() as s:
        await s.execute(text("UPDATE track_cards SET dirty = false"))
    async with db.session_scope() as s:
        s.add(SongTrack(track_id=bare, song_id=song_id))
    assert await stale(owned) and await stale(bare)


async def test_a_stale_card_is_read_drawn_anew_and_the_background_draws_the_rest(env):
    owned, bare = env
    async with db.session_scope() as s:
        await cards.read(s, [owned, bare])
        await s.execute(update(Track).where(Track.id == bare).values(title="Renamed"))
    async with db.session_scope() as s:
        assert (await cards.read(s, [bare]))[bare]["title"] == "Renamed"
    assert not await stale(bare)
    async with db.session_scope() as s:
        await s.execute(update(Track).where(Track.id == owned).values(title="Renamed too"))
        await s.execute(text("DELETE FROM track_cards WHERE track_id = :i"), {"i": bare})
    assert await cards.refresh_some() == 2
    assert (await kept(owned)).card["title"] == "Renamed too" and (await kept(bare)) is not None


async def test_a_card_marked_while_it_was_drawn_stays_marked(env, monkeypatch):
    _, bare = env
    draw = cards.draw

    async def meanwhile(s, rows, **kw):
        out = await draw(s, rows, **kw)
        async with db.session_scope() as other:  # the track changes while its card is being drawn
            await other.execute(update(Track).where(Track.id == bare).values(title="Changed meanwhile"))
        return out

    async with db.session_scope() as s:
        await cards.read(s, [bare])
        await s.execute(update(Track).where(Track.id == bare).values(title="Changed"))
    monkeypatch.setattr(cards, "draw", meanwhile)
    async with db.session_scope() as s:
        await cards.build(s, [bare])
    monkeypatch.setattr(cards, "draw", draw)
    assert await stale(bare)
    async with db.session_scope() as s:
        assert (await cards.read(s, [bare]))[bare]["title"] == "Changed meanwhile"


async def test_a_card_is_drawn_in_the_transaction_that_marked_it(env):
    """A request that changed what a card is drawn from (the database marked the card stale in its transaction)
    reads the card before it commits: drawn in that transaction, not waited for by another that waits for it."""
    import asyncio

    _, bare = env
    async with db.session_scope() as s:
        await cards.read(s, [bare])
    async with db.session_scope() as s:
        await s.execute(update(Track).where(Track.id == bare).values(title="Renamed"))
        got = await asyncio.wait_for(cards.read(s, [bare]), timeout=10)
        assert got[bare]["title"] == "Renamed"
    assert not await stale(bare)


async def test_a_card_whose_search_runs_out_is_drawn_anew(env):
    _, bare = env
    async with db.session_scope() as s:
        s.add(CatalogCache(key="listen:dz:2", payload_json={"v": {"kind": "unavailable"}}, fetched_at=utcnow(), ttl_s=3600))
    async with db.session_scope() as s:
        assert (await cards.read(s, [bare]))[bare]["unavailable"] is True
        await s.execute(text("UPDATE track_cards SET valid_until = now() - interval '1 second', dirty = false"))
        await s.execute(text("UPDATE catalog_cache SET fetched_at = fetched_at - interval '2 hours'"))
        await s.execute(text("UPDATE track_cards SET dirty = false"))
    async with db.session_scope() as s:
        assert (await cards.read(s, [bare]))[bare]["unavailable"] is False


def test_a_version_is_known_as_a_compressing_proxy_gives_it_back():
    tag = '"abc123"'
    for said in ('"abc123"', 'W/"abc123"', '"abc123-gzip"', 'W/"abc123-zstd"', '"other", W/"abc123"', "*"):
        assert cards.unchanged(said, tag), said
    for said in (None, "", '"abc12"', '"other"', 'W/"abc1234-gzip"'):
        assert not cards.unchanged(said, tag), said


async def test_a_card_that_changed_is_told_to_everybody_and_one_that_did_not_is_not(env):
    import json

    from app.events import bus

    owned, bare = env
    async with db.session_scope() as s:
        await cards.read(s, [owned, bare])
    one, other = bus.subscribe(1), bus.subscribe(2)
    try:
        async with db.session_scope() as s:
            await s.execute(update(Track).where(Track.id == bare).values(title="Renamed"))
            await s.execute(text("UPDATE track_cards SET dirty = true WHERE track_id = :i"), {"i": owned})
        async with db.session_scope() as s:
            await cards.build(s, [owned, bare])
            assert one.empty()  # not before they are there to take: after the commit
        for q in (one, other):
            said = json.loads(q.get_nowait())
            assert said == {"event": "cards", "data": {"ids": [bare]}}  # drawn again the same: not told
            assert q.empty()
    finally:
        bus.unsubscribe(1, one)
        bus.unsubscribe(2, other)


async def test_a_track_without_a_file_is_named_by_the_artists_here(env):
    """A track the library has no file of speaks as its catalog spoke («Mikhail Krug»): its card names the artists
    as the Hub knows them — the artist that spelling is of («Михаил Круг») — and the change of a name draws it anew."""
    from app.library import artists

    async with db.session_scope() as s:
        krug = Artist(name="Михаил Круг")
        irina = Artist(name="Ирина Круг")
        s.add_all([krug, irina])
        await s.flush()
        s.add_all([ArtistName(artist_id=krug.id, name="Михаил Круг", key=artists.key("Михаил Круг"), source="catalog"),
                   ArtistName(artist_id=krug.id, name="Mikhail Krug", key=artists.key("Mikhail Krug"), source="catalog"),
                   ArtistName(artist_id=irina.id, name="Ирина Круг", key=artists.key("Ирина Круг"), source="catalog")])
        t = Track(artist="Mikhail Krug, Ирина Круг", title="Тебе, моя последняя любовь", ref="sp:t1",
                  fingerprint="круг|тебе", catalog={"artists": ["Mikhail Krug", "Ирина Круг"], "artist_ref": None})
        s.add(t)
        await s.flush()
        tid, krug_id = t.id, krug.id
    async with db.session_scope() as s:
        card = (await cards.read(s, [tid]))[tid]
    assert card["artists"] == ["Михаил Круг", "Ирина Круг"] and card["hub_artist_ids"][0] == krug_id


async def test_a_track_without_a_file_found_in_the_library_becomes_that_track(env):
    """A like made a track of a catalog's record before its song was downloaded; the download found the song in the
    library under another record of it: the two are one — «Любимое» has the track with its file, once, and the record
    names that track from now on."""
    from app import playlists
    from app.library import tracks
    from app.models.accounts import User
    from app.models.playlists import PlaylistItem

    owned, _ = env
    async with db.session_scope() as s:
        user = User(nd_username="u", nd_password_enc="x")
        s.add(user)
        await s.flush()
        stub = Track(artist="Mikhail Krug", title="With a file", ref="dz:99", fingerprint="artist|with a file", catalog={})
        s.add(stub)
        await s.flush()
        liked = await playlists.liked(s, user.id)
        await playlists.add(s, liked, [stub.id])
        other = await playlists.create(s, user.id, "Both")
        await playlists.add(s, other, [owned, stub.id])
        stub_id, liked_id, other_id = stub.id, liked.id, other.id
    async with db.session_scope() as s:
        changed = await tracks.fold(s, await s.get(Track, stub_id), await s.get(Track, owned))
    assert changed == {liked_id, other_id}
    async with db.session_scope() as s:
        assert await s.get(Track, stub_id) is None
        rows = (await s.execute(select(PlaylistItem.playlist_id, PlaylistItem.track_id).order_by(PlaylistItem.playlist_id))).all()
        assert sorted(rows) == sorted([(liked_id, owned), (other_id, owned)])  # once in each
        assert (await tracks.by_ref(s, "dz:99")).id == owned
        # a track with a file is never folded
        assert await tracks.fold(s, await s.get(Track, owned), await s.get(Track, env[1])) == set()


async def test_a_track_whose_album_has_no_picture_shows_the_catalogs(env):
    """Navidrome names a picture of every file, there or not: a track whose album has no picture of its own (its
    download did not get it) shows the catalog's, as the window that changes it does — not Navidrome's empty one."""
    from app.library.owned import with_cover_fallbacks
    from app.library.schemas import NdSongOut

    async with db.session_scope() as s:
        t = Track(artist="курящих нет", title="Утро", ref="ym:1", fingerprint="курящих нет|утро",
                  catalog={"cover_url": "https://avatars.yandex.net/x/1000x1000"})
        s.add(t)
        await s.flush()
        out = NdSongOut(ref="ym:1", source="ym", id="1", title="Утро", artist="курящих нет", owned=True,
                        cover_url="/api/nd/cover/mf-1?size=600", cover_small_url="/api/nd/cover/mf-1")
        await with_cover_fallbacks(s, [(out, t)])
        assert out.cover_url == "https://avatars.yandex.net/x/1000x1000"
        # no catalog's picture: Navidrome's stays
        bare = Track(artist="X", title="Y", fingerprint="x|y")
        other = NdSongOut(ref="nd:2", source="nd", id="2", title="Y", artist="X", owned=True, cover_url="/api/nd/cover/mf-2")
        await with_cover_fallbacks(s, [(other, bare)])
        assert other.cover_url == "/api/nd/cover/mf-2"


async def test_library_cards_and_annotate_tracks_populate_album_ref_and_release_id(env):
    import uuid

    from app.catalog.models import CatalogTrack
    from app.library.owned import annotate_tracks
    from app.models.catalog import CatalogRelease, CatalogReleaseRef
    from app.models.library import Album

    async with db.session_scope() as s:
        alb = Album(uid=str(uuid.uuid4()), title="Midnight Album", album_artist="Artist")
        s.add(alb)
        await s.flush()
        rel = CatalogRelease(album_id=alb.id)
        s.add(rel)
        await s.flush()
        s.add(CatalogReleaseRef(ref=f"lib:{alb.id}", release_id=rel.id))
        t_filed = filed_track(
            path="midnight.mp3",
            nd_song_id="nd-mid",
            artist="Artist",
            title="Midnight",
            album="Midnight Album",
            album_id=alb.id,
            fingerprint="artist|midnight",
        )
        t_unfiled = Track(
            artist="Artist",
            title="Dawn",
            album="Midnight Album",
            album_id=alb.id,
            ref="am:dawn1",
            fingerprint="artist|dawn",
            catalog={"artist": "Artist"},
        )
        s.add_all([t_filed, t_unfiled])
        await s.flush()
        alb_id, rel_id, f_id, u_id = alb.id, rel.id, t_filed.id, t_unfiled.id

    async with db.session_scope() as s:
        drawn_cards = await cards.read(s, [f_id, u_id])
        assert drawn_cards[f_id]["album_ref"] == f"lib:{alb_id}"
        assert drawn_cards[f_id]["release_id"] == rel_id
        assert drawn_cards[u_id]["album_ref"] == f"lib:{alb_id}"
        assert drawn_cards[u_id]["release_id"] == rel_id

        # Navidrome song dict via draw_songs also populates album_ref + release_id
        nd_rows = await cards.draw_songs(s, [{
            "id": "nd-mid",
            "title": "Midnight",
            "artist": "Artist",
            "album": "Midnight Album",
            "albumId": "nd-alb-1",
            "duration": 200,
        }])
        assert len(nd_rows) == 1
        assert nd_rows[0].album_ref == f"lib:{alb_id}"
        assert nd_rows[0].release_id == rel_id
        assert nd_rows[0].nd_album_id == "nd-alb-1"

        # Catalog search track matched to library track without catalog album_ref gets lib:<album_id> + release_id
        cat = CatalogTrack(ref="am:dawn1", source="am", id="dawn1", title="Dawn", artist="Artist", album_ref=None)
        annotated = await annotate_tracks(s, [cat])
        assert len(annotated) == 1
        assert annotated[0].album_ref == f"lib:{alb_id}"
        assert annotated[0].album_title == "Midnight Album"
        assert annotated[0].release_id == rel_id
