"""Regression tests for Phase 2 canonical identity, consolidation, ownership, and invariant fixes."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.catalog import clean_editions, identity, registry, release_matches
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.library import layout, owned
from app.matching import normalize, search_keys, versions
from app.models.catalog import CatalogCleanIsrc, CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track, TrackFile
from app.models.playlists import Playlist, PlaylistItem
from app.playlists import counts as playlist_counts
from app.playlists import song_ids as playlist_song_ids
from app.tidy import edition_ties


def _track(
    ref: str,
    title: str,
    *,
    artist: str = "Artist",
    duration_s: int = 200,
    isrc: str | None = None,
    explicit: bool | None = None,
    track_no: int = 1,
) -> CatalogTrack:
    src, _, ident = ref.partition(":")
    return CatalogTrack(
        ref=ref,
        source=src,
        id=ident,
        title=title,
        artist=artist,
        artists=[artist],
        duration_s=duration_s,
        isrc=isrc,
        explicit=explicit,
        track_no=track_no,
    )


def _album(
    ref: str,
    title: str,
    tracks: list[CatalogTrack] | None = None,
    *,
    artist: str = "Artist",
    record_type: str = "album",
    release_date: date | None = date(2020, 5, 1),
    upc: str | None = None,
    explicit: bool | None = None,
    nb_tracks: int | None = None,
) -> CatalogAlbum:
    src, _, ident = ref.partition(":")
    return CatalogAlbum(
        ref=ref,
        source=src,
        id=ident,
        title=title,
        artist=artist,
        artist_ref=f"{src}:a1",
        artist_refs=[f"{src}:a1"],
        record_type=record_type,
        release_date=release_date,
        upc=upc,
        explicit=explicit,
        nb_tracks=nb_tracks if nb_tracks is not None else (len(tracks) if tracks is not None else None),
        tracks=tracks,
    )


def test_canonical_version_kinds_and_signatures():
    assert normalize.version_kind("A Cappella") == "a cappella"
    assert normalize.version_kind("Instrumental") == "instrumental"
    assert normalize.version_kind("2019 Mix") is None
    assert normalize.version_kind("Stereo Mix") is None
    assert normalize.version_kind("Original Mix") is None
    assert normalize.version_kind("Album Mix") is None
    assert normalize.version_kind("Club Mix") == "remix"
    assert normalize.same_version("Live 1995 Remaster", "Live")
    assert normalize.same_version("Acoustic (Stereo)", "Acoustic")
    assert normalize.effective_explicit("ym", False, "Song") is False
    assert normalize.effective_explicit("ym", False, "Song (Clean)") is False
    assert normalize.effective_explicit("am", False, "Song") is False
    assert normalize.effective_explicit("sp", False, "Song") is None
    assert normalize.effective_explicit("dz", False, "Song") is None
    assert normalize.effective_explicit("dz", False, "Song (Clean)") is False
    assert normalize.effective_explicit("dz", False, "Song (Radio Edit)") is None
    assert normalize.effective_explicit("dz", True, "Song") is True


def test_edition_labels_and_translit_split_key():
    assert versions.edition_marks("Album (Super Deluxe Edition)") == frozenset({"super deluxe"})
    assert versions.edition_marks("Album (Deluxe)") == frozenset({"deluxe"})
    assert versions.expanded("Master Of Puppets (Deluxe Box Set / Remastered)") is True
    assert versions.expanded("Sticky Fingers (Super Deluxe Edition) [2010 Remaster]") is True
    assert versions.expanded("Destroyer (45th Anniversary Super Deluxe)") is True
    assert versions.expanded("Master Of Puppets (Remastered)") is False
    assert versions.expanded("Something Special") is False
    assert normalize.normalize_title(versions.without_expanded("Master Of Puppets (Deluxe Box Set / Remastered)")).latin == "master of puppets"
    assert versions.release_title("Album (Clean)") == versions.release_title("Album")
    assert versions.release_title("Album (Edited)") == versions.release_title("Album")
    assert search_keys.album_split_key("Группа крови", "Кино") == search_keys.album_split_key("Gruppa krovi", "Kino")


def test_match_edition_tracks_handles_reissue_isrc_reordering_and_duration_tiebreak():
    left = [
        _track("sp:t1", "Alpha", duration_s=210, isrc="USAAA0000001", track_no=1),
        _track("sp:t2", "Beta", duration_s=307, isrc="USAAA0000002", track_no=2),
    ]
    # Reordered remaster with new ISRCs + unmarked bonus with same title and 1s duration diff.
    right = [
        _track("dz:r1", "Beta (2024 Remaster)", duration_s=307, isrc="USBBB0000002", track_no=1),
        _track("dz:r2", "Alpha (2024 Remaster)", duration_s=210, isrc="USBBB0000001", track_no=2),
        _track("dz:r3", "Beta", duration_s=306, isrc="USBBB0000003", track_no=3),
    ]
    pairs = identity.match_edition_tracks(left, right)
    assert set(pairs) == {(0, 1), (1, 0)}


def test_match_edition_tracks_keeps_sped_up_distinct_despite_same_isrc():
    left = [_track("sp:t1", "Song", duration_s=200, isrc="USAAA0000001", track_no=1)]
    right = [_track("sp:t2", "Song (Sped Up)", duration_s=170, isrc="USAAA0000001", track_no=1)]
    assert identity.match_edition_tracks(left, right) == ()


def test_match_edition_tracks_merges_same_isrc_mix_vs_remix_and_live_label_drift():
    left = [
        _track("am:1", "Sgt. Pepper's Lonely Hearts Club Band (2017 Mix)", duration_s=122, isrc="GBUM71700956", track_no=1),
        _track("dz:2", "Blind (Explicit)", duration_s=328, isrc="NLA321090032", track_no=2),
    ]
    right = [
        _track("am:3", "Sgt. Pepper's Lonely Hearts Club Band (2017 Remix)", duration_s=122, isrc="GBUM71700956", track_no=1),
        _track("am:4", "Blind (Live)", duration_s=328, isrc="NLA321090032", track_no=2),
    ]
    assert set(identity.match_edition_tracks(left, right)) == {(0, 0), (1, 1)}


@pytest.mark.asyncio
async def test_reordered_all_isrc_and_same_upc_isrc_typo_and_cross_script_merge():
    async def no_cover(_: CatalogAlbum) -> bytes | None:
        return None

    # Reordered 100% ISRC (Pusha T: Ye vs Pharrell)
    a1 = _album("dz:p1", "It's Almost Dry: Ye vs. Pharrell", [
        _track("dz:t1", "Dreamin Of The Past", duration_s=163, isrc="USUM72200001", track_no=1),
        _track("dz:t2", "Brambleton", duration_s=185, isrc="USUM72200002", track_no=2),
    ], upc="602445902101", explicit=True)
    b1 = _album("dz:p2", "It's Almost Dry", [
        _track("dz:t3", "Brambleton", duration_s=185, isrc="USUM72200002", track_no=1),
        _track("dz:t4", "Dreamin Of The Past", duration_s=163, isrc="USUM72200001", track_no=2),
    ], upc="602445721269", explicit=True)
    assert (await release_matches.same_release(a1, b1, no_cover)).one is True

    # Same UPC with mistyped ISRC year on one catalog (A Perfect Circle)
    a2 = _album("dz:apc1", "Stone and Echo", [
        _track("dz:a1", "Annihilation (Live)", duration_s=135, isrc="QMEJX0900040", track_no=1),
        _track("dz:a2", "Imagine (Live)", duration_s=295, isrc="QMEJX0900041", track_no=2),
    ], upc="040232044434")
    b2 = _album("am:apc2", "Stone and Echo", [
        _track("am:a1", "Annihilation (Live)", duration_s=135, isrc="QMEJX1300040", track_no=1),
        _track("am:a2", "Imagine (Live)", duration_s=295, isrc="QMEJX1300041", track_no=2),
    ], upc="040232044434")
    assert (await release_matches.same_release(a2, b2, no_cover)).one is True

    # Cross-script localized track titles with identical album title, date, and durations (<=2s)
    a3 = _album("sp:jp1", "REFLECTION", [
        _track("sp:j1", "Solo Dance", duration_s=180, track_no=1),
        _track("sp:j2", "Mirai", duration_s=210, track_no=2),
        _track("sp:j3", "Reflection", duration_s=240, track_no=3),
    ], release_date=date(2022, 5, 18))
    b3 = _album("ym:jp2", "REFLECTION", [
        _track("ym:j1", "ソロ ダンス", duration_s=181, track_no=1),
        _track("ym:j2", "ミライ", duration_s=211, track_no=2),
        _track("ym:j3", "リフレクション", duration_s=239, track_no=3),
    ], release_date=date(2022, 5, 18))
    assert (await release_matches.same_release(a3, b3, no_cover)).one is True


@pytest.mark.asyncio
async def test_same_upc_overrides_explicit_and_kind_drift_and_works_offline():
    a = _album("sp:a1", "Around the Fur", None, upc="093624681021", explicit=True, record_type="album", nb_tracks=10)
    b = _album("dz:a1", "Around the Fur", None, upc="0093624681021", explicit=False, record_type="ep", nb_tracks=10)

    async def no_cover(_: CatalogAlbum) -> bytes | None:
        return None

    verdict = await release_matches.same_release(a, b, no_cover, allow_trackless=True)
    assert verdict.one is True


@pytest.mark.asyncio
async def test_clean_editions_only_marks_genuinely_explicit_tracks(hub_env):
    from app import db
    from app.db import session_scope

    db.init_engine()
    try:
        explicit_alb = _album(
            "sp:exp",
            "Koi No Yokan",
            [
                _track("sp:e1", "Swear Song", isrc="USEXP0000001", explicit=True, track_no=1),
                _track("sp:e2", "Clean Song", isrc="USEXP0000002", explicit=False, track_no=2),
            ],
            explicit=True,
        )
        clean_alb = _album(
            "sp:cln",
            "Koi No Yokan (Clean)",
            [
                _track("sp:c1", "Swear Song", isrc="USCLN0000001", explicit=False, track_no=1),
                _track("sp:c2", "Clean Song", isrc="USCLN0000002", explicit=False, track_no=2),
            ],
            explicit=False,
        )
        async with session_scope() as s:
            r_exp = CatalogRelease(album_json=explicit_alb.model_dump(mode="json"))
            r_cln = CatalogRelease(album_json=clean_alb.model_dump(mode="json"))
            s.add_all([r_exp, r_cln])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref=explicit_alb.ref, release_id=r_exp.id, album_json=explicit_alb.model_dump(mode="json")),
                CatalogReleaseRef(ref=clean_alb.ref, release_id=r_cln.id, album_json=clean_alb.model_dump(mode="json")),
            ])
            await s.flush()
            pairs = list(zip(explicit_alb.tracks or [], clean_alb.tracks or [], strict=True))
            await clean_editions._record_clean_isrcs(s, r_cln.id, pairs)
            rows = list(await s.scalars(select(CatalogCleanIsrc)))
            assert [r.isrc for r in rows] == ["USCLN0000001"]
    finally:
        await db.dispose()


def test_deluxe_folds_into_super_deluxe_when_no_base_exists():
    deluxe = _album(
        "sp:dlx",
        "Record (Deluxe)",
        [_track(f"sp:d{i}", f"Track {i}", isrc=f"USAAA000000{i}", track_no=i) for i in range(1, 5)],
    )
    super_dlx = _album(
        "sp:sdlx",
        "Record (Super Deluxe)",
        [_track(f"sp:sd{i}", f"Track {i}", isrc=f"USAAA000000{i}", track_no=i) for i in range(1, 7)],
    )
    why, confirmed = edition_ties._evidence_and_confirmed(deluxe, super_dlx)
    assert why is not None and confirmed is True


def test_canonical_relpath_resolves_existing_casing(tmp_path):
    artist_dir = tmp_path / "Deftones"
    album_dir = artist_dir / "2012 - Koi No Yokan"
    album_dir.mkdir(parents=True)
    audio = album_dir / "01 - Swerve City.flac"
    audio.write_bytes(b"ok")
    resolved = layout.canonical_relpath("deftones/2012 - koi no yokan/01 - swerve city.flac", root=tmp_path)
    assert resolved == "Deftones/2012 - Koi No Yokan/01 - Swerve City.flac"


@pytest.mark.asyncio
async def test_playlists_counts_and_song_ids_only_include_main_files(hub_env):
    from app import db
    from app.db import session_scope
    from app.models.accounts import User

    db.init_engine()
    try:
        async with session_scope() as s:
            u = User(nd_username="pl_main_only", nd_password_enc="x")
            s.add(u)
            await s.flush()
            t = Track(artist="A", title="T", fingerprint="a|t")
            s.add(t)
            await s.flush()
            s.add_all([
                TrackFile(uid="tf-main", track_id=t.id, path="a/main.flac", main=True, nd_song_id="nd-main"),
                TrackFile(uid="tf-bak", track_id=t.id, path="a/backup.mp3", main=False, nd_song_id="nd-backup"),
            ])
            pl = Playlist(user_id=u.id, name="Test")
            s.add(pl)
            await s.flush()
            s.add(PlaylistItem(playlist_id=pl.id, track_id=t.id, position=0))
            await s.flush()
            assert await playlist_counts(s, [pl.id]) == {pl.id: (1, 1, 0)}
            assert await playlist_song_ids(s, pl.id) == {"nd-main"}
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_annotate_albums_no_phantom_owned_count_without_local_album(hub_env):
    from app import db
    from app.db import session_scope
    from app.models.accounts import User

    db.init_engine()
    try:
        async with session_scope() as s:
            u = User(nd_username="owned_u", nd_password_enc="x")
            s.add(u)
            await s.flush()
            local_alb = Album(uid="alb-other", album_artist="Other", title="Other", split_key="other|other")
            s.add(local_alb)
            await s.flush()
            cat_alb = _album("sp:unowned", "Unowned Album", [_track("sp:u1", "Track 1", isrc="USUNOWN00001")])
            annotated = await owned.annotate_albums(s, [cat_alb], u.id)
            assert len(annotated) == 1
            assert annotated[0].owned_count == 0
            assert annotated[0].library_album_id is None
            r1 = CatalogRelease(album_json=cat_alb.model_dump(mode="json"))
            s.add(r1)
            await s.flush()
            r2 = CatalogRelease(merged_into_id=r1.id)
            s.add(r2)
            await s.flush()
            s.add(CatalogReleaseRef(ref="dz:alias", release_id=r2.id))
            await s.flush()
            found = await registry.by_address(s, "dz:alias")
            assert found is not None and found.id == r1.id
    finally:
        await db.dispose()


def test_expanded_compound_editions_and_release_labels():
    assert versions.expanded("No More Tears (30th Anniversary Expanded Edition)") is True
    assert versions.expanded("Justice (The Complete Edition)") is True
    assert versions.expanded("No More Tears (Bonus Track Version)") is True
    assert normalize.normalize_title(versions.without_expanded("No More Tears (30th Anniversary Expanded Edition)")).latin == "no more tears"
    assert normalize.normalize_title(versions.without_expanded("Justice (The Complete Edition)")).text == "justice"
    assert normalize.normalize_title(versions.without_expanded("Justice (The Complete Edition)")).latin == "yustice"
    assert versions.release_title("The Idol Episode 3 (Music from the HBO Original Series)") == "The Idol Episode 3"
    assert normalize.effective_explicit("nd", False, "ATTENTION") is None
    assert normalize.effective_explicit("", False, "ATTENTION") is None


def test_clean_editions_near_date_trackless_shortened_cut_and_reissue_date():
    # Trackless Apple Music Clean 1 day / 7 days / Jan-1 placeholder apart
    exp = _album("am:e1", "COSM", None, upc="850062280304", explicit=True, nb_tracks=23, release_date=date(2024, 7, 12))
    cln = _album("am:c1", "COSM", None, upc="850062280311", explicit=False, nb_tracks=23, release_date=date(2024, 7, 11))
    assert clean_editions._is_trackless_clean_match(exp, cln) is True

    # Shortened censored track cut (Deftones: Pink Cellphone 304s -> 234s, majority shared ISRCs)
    exp_d = _album("dz:d1", "Saturday Night Wrist", [
        _track("dz:t1", "Hole in the Earth", duration_s=249, isrc="USMV20600281", explicit=False, track_no=1),
        _track("dz:t2", "Rapture", duration_s=205, isrc="USMV20600282", explicit=True, track_no=2),
        _track("dz:t3", "Pink Cellphone", duration_s=304, isrc="USMV20600289", explicit=True, track_no=3),
    ], upc="093624323969", explicit=True, release_date=date(2006, 10, 25))
    cln_d = _album("am:d2", "Saturday Night Wrist", [
        _track("am:t1", "Hole in the Earth", duration_s=249, isrc="USMV20600281", explicit=False, track_no=1),
        _track("am:t2", "Rapture", duration_s=205, isrc="USMV20600282", explicit=False, track_no=2),
        _track("am:t3", "Pink Cellphone", duration_s=234, isrc="USMV20600294", explicit=False, track_no=3),
    ], upc="093624934660", explicit=False, release_date=date(2006, 10, 30))
    assert clean_editions.clean_explicit_track_pairs(exp_d, cln_d) is not None

    # Bogus reissue date on confirmed Apple Music Clean with 100% matching track titles & durations <= 2s
    exp_s = _album("am:s1", "The Gray Chapter", [
        _track(f"am:se{i}", f"Track {i}", duration_s=200 + i, isrc=f"USAAA140000{i}", explicit=True, track_no=i)
        for i in range(1, 5)
    ], upc="016861754549", explicit=True, release_date=date(2014, 10, 17))
    cln_s = _album("am:s2", "The Gray Chapter", [
        _track(f"am:sc{i}", f"Track {i}", duration_s=200 + i, isrc=f"USBBB140000{i}", explicit=False, track_no=i)
        for i in range(1, 5)
    ], upc="016861753436", explicit=False, release_date=date(2017, 10, 19))
    assert clean_editions.clean_explicit_track_pairs(exp_s, cln_s) is not None


@pytest.mark.asyncio
async def test_regional_reupload_same_cover_merges_but_blocks_clean_vs_explicit():
    pix = b"\x80" * (16 * 16 * 3)

    async def same_cover(_: CatalogAlbum) -> bytes | None:
        return pix

    # Regional distributor re-upload (Evanescence/GONE.Fludd): diff UPC & ISRCs, same cover, near date, exp=True on both
    reg_a = _album("dz:r1", "Synthesis", [
        _track("dz:rt1", "Overture", duration_s=58, isrc="USAAA1700001", explicit=True, track_no=1),
        _track("dz:rt2", "Never Go Back", duration_s=291, isrc="USAAA1700002", explicit=True, track_no=2),
    ], upc="886446342153", explicit=True, release_date=date(2017, 11, 10))
    reg_b = _album("am:r2", "Synthesis", [
        _track("am:rt1", "Overture", duration_s=58, isrc="DEE861701448", explicit=True, track_no=1),
        _track("am:rt2", "Never Go Back", duration_s=291, isrc="DEE861701449", explicit=True, track_no=2),
    ], upc="4050538334814", explicit=True, release_date=date(2017, 11, 8))
    assert (await release_matches.same_release(reg_a, reg_b, same_cover)).one is True

    # Clean vs Explicit on Deezer with same cover & durations (The Weeknd Idol Ep3): MUST NOT merge as same master
    cln_a = _album("dz:i1", "The Idol Episode 3", [
        _track("dz:it1", "A Lesser Man", duration_s=299, isrc="USUG12303882", explicit=True, track_no=1),
        _track("dz:it2", "Take Me Back", duration_s=228, isrc="USUG12303887", explicit=False, track_no=2),
    ], upc="602458123180", explicit=True, release_date=date(2023, 6, 19))
    cln_b = _album("dz:i2", "The Idol Episode 3", [
        _track("dz:it3", "A Lesser Man", duration_s=299, isrc="USUG12303894", explicit=False, track_no=1),
        _track("dz:it4", "Take Me Back", duration_s=228, isrc="USUG12303887", explicit=False, track_no=2),
    ], upc="602458123784", explicit=False, release_date=date(2023, 6, 19))
    assert (await release_matches.same_release(cln_a, cln_b, same_cover)).one is False


def test_deluxe_reordered_isrc_tracks_confirmed():
    orig = _album("dz:sl1", "Slipknot", [
        _track("dz:s1", "Track 1", duration_s=180, isrc="NLA329980201", track_no=1),
        _track("dz:s2", "Me Inside", duration_s=159, isrc="NLA329980207", track_no=2),
        _track("dz:s3", "Track 3", duration_s=210, isrc="NLA329980203", track_no=3),
    ])
    anniv = _album("dz:sl2", "Slipknot (10th Anniversary Edition)", [
        _track("dz:a1", "Track 1", duration_s=180, isrc="NLA329980201", track_no=1),
        _track("dz:a2", "Purity", duration_s=254, isrc="NLA329980299", track_no=2),
        _track("dz:a3", "Track 3", duration_s=210, isrc="NLA329980203", track_no=3),
        _track("dz:a4", "Me Inside", duration_s=159, isrc="NLA329980207", track_no=4),
    ])
    why, confirmed = edition_ties._evidence_and_confirmed(orig, anniv)
    assert why is not None and confirmed is True


@pytest.mark.asyncio
async def test_remember_merges_two_parent_roots_and_reparents_children(hub_env):
    from app import db
    from app.db import session_scope

    db.init_engine()
    try:
        a = _album("sp:syn1", "Synthesis", [_track("sp:st1", "Overture", track_no=1)])
        b = _album("am:syn2", "Synthesis", [_track("am:at1", "Overture", track_no=1)])
        async with session_scope() as s:
            r1 = CatalogRelease(album_json=a.model_dump(mode="json"))
            r2 = CatalogRelease(album_json=b.model_dump(mode="json"))
            s.add_all([r1, r2])
            await s.flush()
            k1 = CatalogRelease(edition_of_id=r1.id, album_json=a.model_dump(mode="json"))
            k2 = CatalogRelease(edition_of_id=r2.id, album_json=b.model_dump(mode="json"))
            s.add_all([k1, k2])
            s.add_all([
                CatalogReleaseRef(ref="sp:syn1", release_id=r1.id, album_json=a.model_dump(mode="json")),
                CatalogReleaseRef(ref="am:syn2", release_id=r2.id, album_json=b.model_dump(mode="json")),
            ])
            await s.flush()
            kept = await registry.remember(s, a, ["sp:syn1", "am:syn2"], create=False)
            assert kept is not None and kept.id == r1.id
            await s.refresh(r2)
            await s.refresh(k2)
            assert r2.merged_into_id == r1.id
            assert k2.edition_of_id == r1.id
    finally:
        await db.dispose()


def test_bonus_version_expanded_and_swapped_isrc_deluxe_confirmed():
    assert versions.expanded("NEVER ENOUGH (Bonus Version)") is True
    assert versions.expanded("Road to Revolution: Live at Milton Keynes (Bonus Video Version)") is True
    assert normalize.normalize_title(versions.without_expanded("NEVER ENOUGH (Bonus Version)")).text == "never enough"

    # Finger Eleven pattern: tracks 2 and 4 share the same base title ("Blue Sky Mystery") with swapped ISRCs on Deluxe.
    orig = _album("dz:fe1", "Last Night On Earth", [
        _track("dz:f1", "Adrenaline", duration_s=204, isrc="USDPK2400097", track_no=1),
        _track("dz:f2", "Blue Sky Mystery (feat. Filter)", duration_s=194, isrc="USDPK2500151", track_no=2),
        _track("dz:f3", "Cold Concrete", duration_s=232, isrc="USDPK2500147", track_no=3),
        _track("dz:f4", "Blue Sky Mystery", duration_s=194, isrc="USDPK2500155", track_no=4),
    ])
    dlx = _album("dz:fe2", "Last Night On Earth (Deluxe)", [
        _track("dz:d1", "Adrenaline", duration_s=204, isrc="USDPK2400097", track_no=1),
        _track("dz:d2", "Blue Sky Mystery", duration_s=194, isrc="USDPK2500155", track_no=2),
        _track("dz:d3", "Cold Concrete", duration_s=232, isrc="USDPK2500147", track_no=3),
        _track("dz:d4", "Blue Sky Mystery (feat. Filter)", duration_s=194, isrc="USDPK2500151", track_no=4),
        _track("dz:d5", "Bones and Joints II", duration_s=228, isrc="USDPK2600064", track_no=5),
    ])
    why, confirmed = edition_ties._evidence_and_confirmed(orig, dlx)
    assert why is not None and confirmed is True


@pytest.mark.asyncio
async def test_bridge_conflict_blocks_80pct_isrc_clean_and_regional_tracks_veto_merges():
    # 8/10 shared ISRCs with 2 censored tracks (confirmed Apple Music Clean vs Explicit) MUST NOT bridge-merge!
    exp_tracks = [
        _track(f"am:e{i}", f"Track {i}", duration_s=200, isrc=f"USAAA20000{i:02d}", explicit=(i >= 9), track_no=i)
        for i in range(1, 11)
    ]
    cln_tracks = [
        _track(
            f"am:c{i}", f"Track {i}", duration_s=200,
            isrc=(f"USBBB20000{i:02d}" if i >= 9 else f"USAAA20000{i:02d}"),
            explicit=False, track_no=i,
        )
        for i in range(1, 11)
    ]
    exp = _album("am:exp10", "Ten Tracks", exp_tracks, upc="111111111111", explicit=True, release_date=date(2020, 5, 1))
    cln = _album("am:cln10", "Ten Tracks", cln_tracks, upc="222222222222", explicit=False, release_date=date(2020, 5, 1))
    assert release_matches._bridge_peer_conflict(exp, cln, same_master=False) is True

    # Regional re-upload with one side lacking UPC (so _veto returns 'tracks') + same cover + both explicit
    pix = b"\x77" * (16 * 16 * 3)

    async def same_cover(_: CatalogAlbum) -> bytes | None:
        return pix

    sp_gore = _album("sp:gore1", "Gore", [
        _track("sp:gt1", "Prayers / Triangles", duration_s=218, isrc="USRE11500601", explicit=None, track_no=1),
        _track("sp:gt2", "Doomed User", duration_s=267, isrc="USRE11500603", explicit=None, track_no=2),
    ], upc=None, explicit=None, release_date=date(2016, 4, 8))
    am_gore = _album("am:gore2", "Gore", [
        _track("am:gt1", "Prayers/Triangles", duration_s=218, isrc="USRE11500590", explicit=None, track_no=1),
        _track("am:gt2", "Doomed User", duration_s=267, isrc="USRE11500592", explicit=True, track_no=2),
    ], upc="093624926467", explicit=True, release_date=date(2016, 4, 8))
    assert (await release_matches.same_release(sp_gore, am_gore, same_cover)).one is True
    # _pick_candidate_pairs must NOT filter out this regional re-upload before same_release()!
    from app.library import artists as lib_artists
    picked = release_matches._pick_candidate_pairs([sp_gore, am_gore], {}, lib_artists.NOBODY_KNOWN, None)
    assert len(picked) == 1


@pytest.mark.asyncio
async def test_remember_never_self_cycles_parent_or_drops_distinct_album_id(hub_env):
    from app import db
    from app.db import session_scope

    db.init_engine()
    try:
        a = _album("sp:p1", "Album P", [_track("sp:pt1", "T1", track_no=1)])
        b = _album("am:c1", "Album P", [_track("am:ct1", "T1", track_no=1)])
        c = _album("dz:o1", "Album O", [_track("dz:ot1", "T1", track_no=1)])
        async with session_scope() as s:
            alb1 = Album(uid="alb-rem-1", album_artist="Artist", title="Album P", split_key="artist|album p")
            alb2 = Album(uid="alb-rem-2", album_artist="Artist", title="Album O", split_key="artist|album o")
            s.add_all([alb1, alb2])
            await s.flush()
            parent = CatalogRelease(album_id=alb1.id, album_json=a.model_dump(mode="json"))
            s.add(parent)
            await s.flush()
            child = CatalogRelease(edition_of_id=parent.id, album_json=b.model_dump(mode="json"))
            other = CatalogRelease(album_id=alb2.id, album_json=c.model_dump(mode="json"))
            s.add_all([child, other])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref="sp:p1", release_id=parent.id, album_json=a.model_dump(mode="json")),
                CatalogReleaseRef(ref="am:c1", release_id=child.id, album_json=b.model_dump(mode="json")),
                CatalogReleaseRef(ref="dz:o1", release_id=other.id, album_json=c.model_dump(mode="json")),
            ])
            await s.flush()
            # Origin points to child (`am:c1`), while `external` includes its parent (`sp:p1`) and another local root (`dz:o1`).
            kept = await registry.remember(s, b, ["sp:p1", "am:c1", "dz:o1"], create=False)
            assert kept is not None and kept.id == parent.id
            await s.refresh(parent)
            await s.refresh(child)
            await s.refresh(other)
            assert parent.merged_into_id is None
            assert parent.album_id == alb1.id
            assert child.edition_of_id == parent.id
            assert other.merged_into_id is None
            assert other.album_id == alb2.id

            # Attached child edition (`child` of `parent`) + separate active root (`sep`, having its own child `sep_kid`):
            # `sep` MUST fold into `child` (reparenting `sep_kid` onto `parent` and setting `sep.merged_into_id = parent.id`).
            d_alb = _album("dz:sep1", "Album P", [_track("dz:st1", "T1", track_no=1)])
            sep = CatalogRelease(album_json=d_alb.model_dump(mode="json"))
            s.add(sep)
            await s.flush()
            sep_kid = CatalogRelease(edition_of_id=sep.id, is_clean_edition=True, album_json=d_alb.model_dump(mode="json"))
            s.add(sep_kid)
            s.add(CatalogReleaseRef(ref="dz:sep1", release_id=sep.id, album_json=d_alb.model_dump(mode="json")))
            await s.flush()
            kept2 = await registry.remember(s, b, ["am:c1", "dz:sep1"], create=False)
            assert kept2 is not None and kept2.id == child.id
            await s.refresh(sep)
            await s.refresh(sep_kid)
            assert sep.merged_into_id == parent.id
            assert sep_kid.edition_of_id == parent.id
    finally:
        await db.dispose()
