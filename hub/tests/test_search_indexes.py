"""Indexed SQL queries for song_search.found, albums.found, album_splits and artists.find/suggestions."""

from __future__ import annotations

import pytest

from app.db import dispose, session_scope
from app.library import album_names, album_splits, albums, artists, song_search, track_names
from app.models.accounts import User
from app.models.artists import Artist, ArtistName, TrackArtist
from app.models.library import Album, Track
from tests.support import filed_track


@pytest.fixture
async def db(hub_env):
    yield
    await dispose()


async def test_song_search_uses_folded_keys_across_names_and_updates(db):
    async with session_scope() as s:
        a = Album(uid="alb-1", title="Группа крови", album_artist="Кино")
        s.add(a)
        await s.flush()
        await album_names.add(s, a, "Blood Type", "manual")

        art = Artist(name="Кино")
        s.add(art)
        await s.flush()
        s.add(ArtistName(artist_id=art.id, name="Kino", key=artists.key("Kino"), source="manual"))

        t = filed_track(
            uid="f-1",
            path="kino/1.mp3",
            artist="Кино",
            title="Звезда по имени Солнце",
            album="Группа крови",
            fingerprint="kino|zvezda",
            album_id=a.id,
        )
        t.catalog = {"title": "Star Called Sun"}
        s.add(t)
        await s.flush()
        s.add(TrackArtist(track_id=t.id, position=0, artist_id=art.id))
        await track_names.add_title(s, t, "Солнце", "manual")

        unfiled = Track(artist="TAK", title="ミラーミラー", fingerprint="tak|mira")
        s.add(unfiled)
        await s.flush()
        tid, unfiled_id = t.id, unfiled.id

    async with session_scope() as s:
        # Match by Cyrillic/Latin folding, catalog title, album alternate name, artist spelling, track alternate name
        for q in ("zvezda solntse", "Star Called Sun", "blood type kino", "kino солнц"):
            hits = await song_search.found(s, q)
            assert [row.id for row, _ in hits] == [tid], q

        # `found_by` records the alternate name used when not in shown fields
        hits = await song_search.found(s, "Blood Type")
        assert [(row.id, by) for row, by in hits] == [(tid, ["Blood Type"])]

        # Unfiled track is excluded by default, included via `among` (and Katakana folds via unidecode)
        assert await song_search.found(s, "ミラー") == []
        for q in ("ミラー", "mira"):
            hits = await song_search.found(s, q, among=[tid, unfiled_id])
            assert [row.id for row, _ in hits] == [unfiled_id], q

        # Updating a track updates `search_folded` automatically
        row = await s.get(Track, tid)
        assert row is not None
        row.title = "Перемен"
        await s.flush()
        assert [r.id for r, _ in await song_search.found(s, "peremen")] == [tid]


async def test_albums_found_and_split_groups_update_on_rename(db):
    async with session_scope() as s:
        user = User(nd_username="listener", nd_password_enc="x", is_admin=False)
        s.add(user)
        await s.flush()
        a1 = Album(uid="u1", title="Чёрный альбом", album_artist="Кино", created_by=user.id)
        a2 = Album(uid="u2", title="Чёрный альбом", album_artist="Кино, Гость", created_by=user.id)
        a3 = Album(uid="u3", title="Другой релиз", album_artist="Ноль", created_by=user.id)
        s.add_all([a1, a2, a3])
        await s.flush()
        await album_names.add(s, a3, "Cherniy Alt", "manual")
        user_id, a1_id, a2_id, a3_id = user.id, a1.id, a2.id, a3.id

    async with session_scope() as s:
        user = await s.get(User, user_id)
        assert user is not None

        page = await albums.found(s, user, None, offset=0, limit=2)
        assert len(page) == 2
        hits = await albums.found(s, user, "cherniy", offset=0, limit=10)
        assert {a.id for a in hits} == {a1_id, a2_id, a3_id}

        groups = await album_splits.split_groups(s, user)
        assert [{a.id for a in g} for g in groups] == [{a1_id, a2_id}]
        assert await album_splits.waiting(s, user) == 1

        # Renaming removes it from the split group via updated split_key
        a2_row = await s.get(Album, a2_id)
        assert a2_row is not None
        a2_row.title = "Совсем другой"
        await s.flush()
        assert await album_splits.split_groups(s, user) == []
        assert await album_splits.waiting(s, user) == 0


async def test_artists_find_and_suggestions_use_folded_columns(db):
    async with session_scope() as s:
        a1 = Artist(name="ЛСП")
        a2 = Artist(name="LSP")
        a3 = Artist(name="Земфира")
        s.add_all([a1, a2, a3])
        await s.flush()
        s.add(ArtistName(artist_id=a1.id, name="ЛСП", key=artists.key("ЛСП"), source="library"))
        s.add(ArtistName(artist_id=a2.id, name="LSP", key=artists.key("LSP"), source="library"))
        s.add(ArtistName(artist_id=a3.id, name="Zemfira", key=artists.key("Zemfira"), source="manual"))
        await s.flush()
        a1_id, a2_id, a3_id = a1.id, a2.id, a3.id

    async with session_scope() as s:
        a1 = await s.get(Artist, a1_id)
        assert a1 is not None
        assert [a.id for a in await artists.suggestions(s, a1)] == [a2_id]
        found = await artists.find(s, "zemfira")
        assert [x["id"] for x in found] == [a3_id]
