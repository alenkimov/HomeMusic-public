from datetime import date

import pytest

from app.api import search
from app.catalog import artist_page, merged_records, release_matches, release_records
from app.catalog.models import CatalogAlbum, CatalogTrack, SearchResults
from app.db import dispose, session_scope
from app.library import album_names, artists, song_search
from app.library.catalog_tracks import of_catalog
from app.matching import versions
from app.models.library import Album
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3


def release(source, id_, name, song, *, count=1, day=date(2025, 8, 22), duration=161, upc=None, isrc=None):
    ref = f"{source}:{id_}"
    return CatalogAlbum(
        source=source, id=id_, ref=ref, title=name, artist="TAK", artist_ref=f"{source}:artist",
        record_type="single", release_date=day, nb_tracks=count, upc=upc,
        tracks=[CatalogTrack(source=source, id=f"{id_}t", ref=f"{ref}t", title=song, artist="TAK",
                             album_ref=ref, album_title=name, duration_s=duration, track_no=1, isrc=isrc)],
    )


@pytest.fixture
async def db(hub_env):
    yield
    await dispose()


def test_confirmed_recording_uses_individually_credited_artists():
    from app.catalog.identity import same_recording

    deezer = CatalogTrack(source="dz", ref="dz:1", id="1", title="(Not) A Devil",
                          artist="DECO*27, PinocchioP", artists=["DECO*27, PinocchioP"],
                          artist_ref="dz:duo", artist_refs=["dz:duo"], duration_s=163, isrc="JP92Q2200968")
    spotify = CatalogTrack(source="sp", ref="sp:1", id="1", title="デビルじゃないもん",
                           artist="DECO*27", artists=["DECO*27", "PinocchioP", "Hatsune Miku"],
                           artist_ref="sp:deco", artist_refs=["sp:deco", "sp:pinocchio", "sp:miku"],
                           duration_s=164, isrc="JP92Q2200968")
    assert same_recording(deezer, spotify)
    assert not same_recording(deezer, spotify.model_copy(update={"isrc": "JP92Q2200969"}))
    assert not same_recording(deezer, spotify.model_copy(update={"isrc": None}))
    card = merged_records.combined_track([deezer, spotify])
    assert (card.ref, card.artists, card.artist_refs) == (deezer.ref, spotify.artists, spotify.artist_refs)


async def test_catalog_credit_with_a_comma_is_one_artist(db):
    track = CatalogTrack(source="dz", ref="dz:1", id="1", title="September", artist="Earth, Wind & Fire",
                         artists=["Earth, Wind & Fire"], artist_ref="dz:band", artist_refs=["dz:band"])
    async with session_scope() as s:
        local = await of_catalog(s, track)
        credits = (await artists.track_credits(s, [local.id]))[local.id]
        assert [a.name for a in credits] == ["Earth, Wind & Fire"]


async def test_import_keeps_catalog_credit_refs_when_the_names_are_identical(db, monkeypatch):
    from app.imports import row_tracks
    from app.models.imports import ImportItem

    async def no_cached_result(ref):
        pytest.fail(f"The import row already has the Spotify record for {ref}")

    monkeypatch.setattr(row_tracks, "remembered_track", no_cached_result)
    catalog_track = CatalogTrack(source="sp", ref="sp:song", id="song", title="Duet", artist="Bones",
                                 artist_ref="sp:bones-a", artists=["Bones", "Bones"],
                                 artist_refs=["sp:bones-a", "sp:bones-b"])
    item = ImportItem(ref=catalog_track.ref, raw_json={"catalog": catalog_track.model_dump(mode="json")})
    async with session_scope() as s:
        local = await row_tracks.track_of(s, item, None)
        first = await artists.by_ref(s, "sp:bones-a")
        second = await artists.by_ref(s, "sp:bones-b")
        assert first.id != second.id
        assert [a.id for a in (await artists.track_credits(s, [local.id]))[local.id]] == [first.id, second.id]
        # A transfer matching an existing track can restore its identified guest too.
        await artists.credit_track(s, local, [first])
        assert (await row_tracks.track_of(s, item, None)).id == local.id
        assert [a.id for a in (await artists.track_credits(s, [local.id]))[local.id]] == [first.id, second.id]


async def test_restore_performer_links_preserves_manual_credits_and_ignores_conflicts(db):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.models.base import utcnow

    repair = import_module("migrations.versions.30a000000032_restore_track_credits")
    async with session_scope() as s:
        lead = await artists.who(s, "Lead", "sp:lead")
        guest = await artists.who(s, "Bones", "sp:guest")
        namesake = await artists.who(s, "Bones", "sp:namesake")
        tracks = []
        for ident in ("missing", "manual", "conflict"):
            c = CatalogTrack(source="sp", ref=f"sp:{ident}", id=ident, title=ident, artist="Lead",
                             artist_ref="sp:lead", artists=["Lead", "Bones"], artist_refs=["sp:lead", "sp:guest"],
                             isrc="US0000000001")
            track = await of_catalog(s, c)
            await artists.credit_track(s, track, [lead, namesake] if ident == "manual" else [lead])
            tracks.append(track)
        fixed, manual, conflict = tracks
        manual.renamed_at = utcnow()
        conflict.isrc = "US0000000002"
        await s.flush()

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                repair.upgrade()
                repair.upgrade()

        await (await s.connection()).run_sync(migrate)
        got = await artists.track_credits(s, [t.id for t in tracks])
        assert [a.id for a in got[fixed.id]] == [lead.id, guest.id]
        assert [a.id for a in got[manual.id]] == [lead.id, namesake.id]
        assert [a.id for a in got[conflict.id]] == [lead.id]


async def test_folding_an_imported_recording_keeps_its_identified_guest(db):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.library.tracks import fold
    from app.models.accounts import User
    from app.models.imports import Import, ImportCollection, ImportItem

    catalog = CatalogTrack(source="sp", ref="sp:duet", id="duet", title="Duet", artist="Lead",
                           artist_ref="sp:lead", artists=["Lead", "Guest"],
                           artist_refs=["sp:lead", "sp:guest"], isrc="US0000000001")
    single = catalog.model_copy(update={"id": "other", "ref": "sp:other",
                                        "artists": ["Lead"], "artist_refs": ["sp:lead"]})
    async with session_scope() as s:
        stub = await of_catalog(s, catalog)
        keep = await of_catalog(s, single)
        await fold(s, stub, keep)
        people = (await artists.track_credits(s, [keep.id]))[keep.id]
        assert [a.name for a in people] == ["Lead", "Guest"]

        # An older fold left the guest only in the transfer's original record.
        await artists.credit_track(s, keep, people[:1])
        user = User(nd_username="listener", nd_password_enc="unused")
        s.add(user)
        await s.flush()
        imp = Import(user_id=user.id, source="spotify", method="profile")
        s.add(imp)
        await s.flush()
        collection = ImportCollection(import_id=imp.id, kind="likes", external_id="likes", title="Likes")
        s.add(collection)
        await s.flush()
        s.add(ImportItem(import_id=imp.id, collection_id=collection.id, external_id="duet", ref="sp:duet",
                         match="exact", track_id=keep.id, raw_json={"catalog": catalog.model_dump(mode="json")}))
        await s.flush()

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                repair = import_module("migrations.versions.30a000000033_restore_import_credits")
                repair.upgrade()
                repair.upgrade()

        await (await s.connection()).run_sync(migrate)
        assert [a.name for a in (await artists.track_credits(s, [keep.id]))[keep.id]] == ["Lead", "Guest"]


async def test_localized_release_and_track_names_survive_catalog_results(db, monkeypatch):
    deezer = release("dz", "original", "CHUKICHUKI POKOPOKO-PON", "CHUKICHUKI POKOPOKO-PON", isrc="JP92Q2502623")
    spotify = release("sp", "localized", "ちゅきちゅきポコポコポン", "ちゅきちゅきポコポコポン (feat. 初音ミク)")

    async def cover(album):
        return bytes([120] * 768)

    async def unexpected_details(ref):
        pytest.fail(f"Already have details of {ref}")

    monkeypatch.setattr(release_matches, "cover_of", cover)
    monkeypatch.setattr(release_records, "get_album", unexpected_details)

    async with session_scope() as s:
        local = await of_catalog(s, spotify.tracks[0])
        album = Album(uid="local", title=spotify.title, album_artist=spotify.artist)
        s.add(album)
        await s.flush()
        local.album_id = album.id
        local_id, album_id = local.id, album.id
    async with session_scope() as s:
        discography = await artist_page.artist_albums(s, [spotify, deezer])
        assert list(discography) == [spotify.ref]
        combined = discography[spotify.ref][0]
        # the names that read best (Deezer's) are shown, Spotify's Japanese ones are their other names
        assert (combined.title, combined.alternate_titles) == (deezer.title, [spotify.title])
        assert (combined.tracks[0].title, combined.tracks[0].alternate_titles) == (deezer.tracks[0].title, [spotify.tracks[0].title])
    async with session_scope() as s:
        assert (await of_catalog(s, deezer.tracks[0])).id == local_id
        assert [row.name for row in (await album_names.listed(s, [album_id]))[album_id]] == [deezer.title]
        hits = await song_search.found(s, deezer.tracks[0].title, among=[local_id])
        assert [row.id for row, _ in hits] == [local_id]
        for title in (deezer.title, spotify.title):
            _, albums, tracks = await search._catalog_matches(s, [], 1, title, complete=True)
            assert [(a.ref, a.found_in, a.library_album_id) for a in albums] == [(spotify.ref, ["spotify", "deezer"], album_id)]
            assert [(t.ref, t.library_track_id) for t in tracks] == [(spotify.tracks[0].ref, local_id)]


def album(source, id_, name, songs, lengths, *, day=date(2026, 3, 31), isrc=False):
    """A release of several songs, as a catalog gives it: in order, each of its length."""
    ref = f"{source}:{id_}"
    return CatalogAlbum(
        source=source, id=id_, ref=ref, title=name, artist="DECO*27", artist_ref=f"{source}:artist",
        record_type="album", release_date=day, nb_tracks=len(songs),
        tracks=[CatalogTrack(source=source, id=f"{id_}t{n}", ref=f"{ref}t{n}", title=song, artist="DECO*27",
                             album_ref=ref, album_title=name, duration_s=length, track_no=n,
                             isrc=f"JP92Q26004{n:02d}" if isrc else None)
                for n, (song, length) in enumerate(zip(songs, lengths, strict=True), 1)],
    )


async def test_a_release_named_in_two_languages_is_one_by_its_lengths_and_cover():
    """Deezer names the songs in Latin letters, Spotify in Japanese, and gives no recording codes: one release all
    the same — one day, as many songs, each as long as the one in its place (a second apart: the catalogs round
    differently), one cover. Another cover, or one song of another length, and it is not."""
    deezer = album("dz", "942251601", "DecoMiku LIVE starring Hatsune Miku",
                   ["Reunion -Hello ver.-", "Android Girl -Hello ver.-", "Ghost Rule -Hello ver.-"], [77, 210, 209], isrc=True)
    spotify = album("sp", "7baxaElOHbWQiEDRZb1xsP", "デコミク LIVE starring 初音ミク『Hello』",
                    ["Reunion -Hello ver.-", "アンドロイドガール -Hello ver.-", "ゴーストルール -Hello ver.-"], [78, 211, 210])
    covers = {deezer.ref: bytes([120] * 768), spotify.ref: bytes([121] * 768)}

    async def cover(a):
        return covers[a.ref]

    assert release_matches.compatible(deezer, spotify)
    assert (await release_matches.same_release(deezer, spotify, cover)).rule == "cover"

    covers[spotify.ref] = bytes([30] * 768)  # another picture
    assert not (await release_matches.same_release(deezer, spotify, cover)).one

    covers[spotify.ref] = bytes([121] * 768)
    longer = album("sp", "other", spotify.title, [t.title for t in spotify.tracks], [78, 240, 210])
    covers[longer.ref] = covers[spotify.ref]
    assert not (await release_matches.same_release(deezer, longer, cover)).one


async def test_distinct_editions_and_conflicting_recording_codes(db, monkeypatch):
    original = release("dz", "original", "Rejected Diva", "Rejected Diva", upc="4550756199610", isrc="AAA000000001")
    others = [
        release("ym", "expanded", "Rejected Diva", "Rejected Diva", count=3),
        release("sp", "later", "Rejected Diva", "Rejected Diva", day=date(2025, 9, 1)),
        release("ym", "different-code", "Rejected Diva", "Rejected Diva", isrc="AAA000000002"),
        release("sp", "different-barcode", "Rejected Diva", "Rejected Diva", upc="4550756199627"),
    ]

    async def unexpected_cover(album):
        pytest.fail(f"Known distinct release needs no cover check: {album.ref}")

    monkeypatch.setattr(release_matches, "cover_of", unexpected_cover)
    async with session_scope() as s:
        for other in others:
            groups = await release_matches.discover(s, [original, other], unexpected_cover)
            assert groups == {}
        _, albums, _ = await search._catalog_matches(
            s, [SearchResults(albums=[original, *others[:2], others[-1]])], 1, "Rejected Diva", complete=True,
        )
        assert {a.ref for a in albums} == {original.ref, others[0].ref, others[1].ref, others[-1].ref}


async def test_catalog_album_names_can_be_edited_before_it_has_files(env, monkeypatch):
    spotify = release("sp", "album", "Dummy Romance", "Dummy Romance")

    async def get_album(ref, **kwargs):
        assert ref == spotify.ref
        return spotify

    async def album_links(release, progress=None):
        return []

    monkeypatch.setattr(release_records, "get_album", get_album)
    monkeypatch.setattr(release_records, "album_links", album_links)
    client = env["client"]
    edit_path = "/api/library/album-edit"
    target = {"ref": spotify.ref}
    initial = (await client.get(edit_path, params=target)).json()
    assert (initial["album_id"], initial["title"], initial["from_catalog"]) == (None, spotify.title, True)
    # the artist of a catalog's release is the catalog's: renamed as the artist, on their page, never here
    other = await client.patch(edit_path, params=target, json={"title": spotify.title, "album_artist": "Кто-то другой"})
    assert other.status_code == 409 and "странице" in other.json()["detail"]
    made = await client.post(f"{edit_path}/names", params=target, json={"name": "ダミーロマンス"})
    assert made.status_code == 200, made.text
    renamed = await client.patch(edit_path, params=target, json={"title": "ダミーロマンス"})
    assert renamed.status_code == 200, renamed.text
    saved = renamed.json()
    assert saved["album_id"] == made.json()["album_id"]
    assert saved["names"] == [{"id": None, "name": spotify.title, "source": "catalog"}]
    assert (await client.get("/api/catalog/album/sp:album")).json()["title"] == "ダミーロマンス"
    local_target = {"album_id": saved["album_id"]}
    assert (await client.get(edit_path, params=local_target)).json() == saved
    added = (await client.post(f"{edit_path}/names", params=local_target, json={"name": "Другая романтика"})).json()
    manual = next(name for name in added["names"] if name["source"] == "manual")
    hits = (await client.get("/api/library/albums", params={"q": manual["name"]})).json()
    assert [a["id"] for a in hits] == [saved["album_id"]]
    dropped = await client.delete(f"{edit_path}/names/{manual['id']}", params=local_target)
    assert dropped.json() == saved


def test_the_name_that_reads_best_is_shown():
    """Of the names catalogs give a release, the one in Cyrillic, else in Latin letters; never one a listener here does
    not read when another is there."""
    assert merged_records.readable("デコミク LIVE starring 初音ミク『Hello』", ["DecoMiku LIVE starring Hatsune Miku"]) == (
        "DecoMiku LIVE starring Hatsune Miku", ["デコミク LIVE starring 初音ミク『Hello』"])
    assert merged_records.readable("Chernaya Rechka", ["Чёрная речка"]) == ("Чёрная речка", ["Chernaya Rechka"])
    assert merged_records.readable("Reunion -Hello ver.-", ["Reunion -Hello ver.-"]) == ("Reunion -Hello ver.-", [])
    assert merged_records.readable("아이유", []) == ("아이유", [])


def test_what_only_one_catalog_writes_of_a_name_is_left_out():
    assert versions.release_title("Wake Me Up (Single Version)") == "Wake Me Up"
    assert versions.release_title("Live At SoFi Stadium (Live)") == "Live At SoFi Stadium"
    assert versions.release_title("House Of Balloons (Original)") == "House Of Balloons"
    assert versions.release_title("Song (Remix)") == "Song (Remix)"  # another release


async def no_cover(_):
    return None


async def test_copies_of_a_single_from_three_catalogs_are_one_without_their_covers():
    """The nightly look-through fetches no covers: one name, the same day in a week (Deezer's later), the same
    track as long to a second — one release; a remix of it under its own name is not."""
    spotify = release("sp", "1", "Wake Me Up", "Wake Me Up", day=date(2025, 1, 29))
    yandex = release("ym", "2", "Wake Me Up (Single Version)", "Wake Me Up", day=date(2025, 1, 29), duration=162)
    deezer = release("dz", "3", "Wake Me Up (Single Version)", "Wake Me Up", day=date(2025, 2, 5))
    late = release("dz", "4", "Wake Me Up", "Wake Me Up", day=date(2025, 4, 5))
    assert (await release_matches.same_release(spotify, yandex, no_cover)).one
    assert (await release_matches.same_release(yandex, deezer, no_cover)).one
    assert not (await release_matches.same_release(spotify, late, no_cover)).one  # months apart: not told
    remix = release("ym", "5", "Wake Me Up (Remix)", "Wake Me Up (Remix)", day=date(2025, 1, 29))
    assert not (await release_matches.same_release(spotify, remix, no_cover)).one


async def test_a_reissue_dated_by_its_new_day_is_its_release_by_its_recordings():
    """Deezer dates «Thursday (Original)» 2021, Spotify 2011: every track's code the same — one release."""
    spotify = album("sp", "1", "Thursday (Original)", ["Lonely Star", "Life Of The Party", "Thursday"], [276, 290, 315],
                    day=date(2011, 8, 18), isrc=True)
    deezer = album("dz", "2", "Thursday (Original)", ["Lonely Star", "Life Of The Party", "Thursday"], [276, 290, 315],
                   day=date(2021, 8, 18), isrc=True)
    assert (await release_matches.same_release(spotify, deezer, no_cover)).one
    other = album("dz", "3", "Thursday (Original)", ["Lonely Star", "Life Of The Party", "Thursday"], [250, 290, 315],
                  day=date(2021, 8, 18))
    assert not (await release_matches.same_release(spotify, other, no_cover)).one


def test_a_joint_release_a_catalog_lists_under_the_other_artist_is_theirs_alike():
    from app.library.artists import Reader

    spotify, deezer = release("sp", "1", "K-POP", "K-POP"), release("dz", "2", "K-POP", "K-POP")
    spotify.artist, spotify.artist_ref, spotify.artists = "Travis Scott", "sp:travis", ["Travis Scott", "The Weeknd"]
    spotify.artist_refs = ["sp:travis", "sp:weeknd"]
    deezer.artist, deezer.artist_ref = "The Weeknd", "dz:weeknd"
    people = Reader({"sp:weeknd": (919, "The Weeknd"), "dz:weeknd": (919, "The Weeknd"), "sp:travis": (5, "Travis Scott")}, {})
    assert release_matches._same_artist(spotify, deezer, people)
