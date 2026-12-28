"""Tests for cross-service regional subset release folding, duplicate `album_id` roots, and presentation guards."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import pytest
from sqlalchemy import select

from app import db
from app.catalog import registry, release_editions
from app.catalog.models import CatalogAlbum, CatalogTrack, RecordType, Source
from app.catalog.schemas import AlbumOut
from app.models.artists import AlbumArtist, Artist, ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogCache, CatalogRelease, CatalogReleaseRef
from app.models.library import Album, AlbumSplitDismissal
from app.models.plays import FavoriteSubject
from app.models.tidy import TidyProposal
from app.tidy import edition_ties, reconcile_editions


def _make_track(
    source: Source,
    album_id: str,
    idx: int,
    title: str,
    duration_s: int,
    *,
    artist: str = "Artist Example",
    isrc: str | None = None,
    explicit: bool | None = None,
) -> CatalogTrack:
    ref = f"{source}:{album_id}-{idx}"
    return CatalogTrack(
        source=source,
        id=f"{album_id}-{idx}",
        ref=ref,
        title=title,
        artist=artist,
        artists=[artist],
        artist_ref=f"{source}:art1",
        album_ref=f"{source}:{album_id}",
        duration_s=duration_s,
        track_no=idx,
        explicit=explicit,
        isrc=isrc,
    )


def _make_album(
    source: Source,
    ident: str,
    title: str,
    tracks: Sequence[tuple[str, int, str | None]],
    *,
    artist: str = "Artist Example",
    release_date: date = date(2024, 5, 25),
    record_type: RecordType = "album",
    explicit: bool | None = None,
    artist_ref: str | None = None,
) -> CatalogAlbum:
    art_ref = artist_ref or f"{source}:art1"
    built = [
        _make_track(source, ident, i, t_title, dur, artist=artist, isrc=isrc)
        for i, (t_title, dur, isrc) in enumerate(tracks, 1)
    ]
    for tr in built:
        tr.artist_ref = art_ref
    return CatalogAlbum(
        source=source,
        id=ident,
        ref=f"{source}:{ident}",
        title=title,
        artist=artist,
        artist_ref=art_ref,
        artists=[artist],
        artist_refs=[art_ref],
        record_type=record_type,
        release_date=release_date,
        year=release_date.year,
        nb_tracks=len(built),
        explicit=explicit,
        tracks=built,
    )


_FULL_11 = [
    ("Трек 1", 124, "RUAAA2400001"),
    ("Трек 2", 118, "RUAAA2400002"),
    ("Трек 3", 80, "RUAAA2400003"),
    ("Трек 4", 114, "RUAAA2400004"),
    ("Трек 5", 141, "RUAAA2400005"),
    ("Клубничный сок", 86, "RUAAA2400006"),
    ("Трек 7", 112, "RUAAA2400007"),
    ("Трек 8", 90, "RUAAA2400008"),
    ("Трек 9", 134, "RUAAA2400009"),
    ("Трек 10", 95, "RUAAA2400010"),
    ("Трек 11", 93, "RUAAA2400011"),
]

_CENSORED_10 = [(t, d, None) for idx, (t, d, _) in enumerate(_FULL_11, 1) if idx != 6]


def test_subset_evidence_confirms_censored_regional_album_and_rejects_false_positives():
    full_sp = _make_album("sp", "full11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    sub_ym = _make_album("ym", "sub10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 5, 24))

    why, confirmed = edition_ties._evidence_and_confirmed(full_sp, sub_ym)
    assert why is not None and why.startswith("Неполное региональное издание")
    assert confirmed is True
    assert edition_ties.subset_confirmed(full_sp, sub_ym) is True
    assert edition_ties.deluxe_confirmed(full_sp, sub_ym) is False
    # Polarity is strictly smaller -> larger (never fold 11 into 10).
    assert edition_ties._evidence_and_confirmed(sub_ym, full_sp) == (None, False)

    # Different albums or Part 1 vs Part 2 with non-overlapping tracks are rejected.
    part1 = _make_album("sp", "pt1", "Серия, часть 1", _FULL_11[:6], release_date=date(2024, 5, 25))
    part2 = _make_album("ym", "pt2", "Серия, часть 2", _FULL_11[6:], release_date=date(2024, 5, 25))
    assert edition_ties._evidence_and_confirmed(part1, part2) == (None, False)

    # Same title and dates but completely different tracks -> rejected.
    unrelated = _make_album(
        "ym", "other10", "Опасная малышка",
        [(f"Другая песня {i}", 150 + i, None) for i in range(1, 11)],
        release_date=date(2024, 5, 24),
    )
    assert edition_ties._evidence_and_confirmed(full_sp, unrelated) == (None, False)

    # Different artist with identical title & tracks -> rejected.
    wrong_artist = _make_album(
        "ym", "art10", "Опасная малышка", _CENSORED_10, artist="Completely Other Artist", release_date=date(2024, 5, 24),
    )
    assert edition_ties._evidence_and_confirmed(full_sp, wrong_artist) == (None, False)

    # Dates far apart (>45 days without year-only Jan 1 marker) -> rejected.
    far_date = _make_album("ym", "old10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 1, 10))
    assert edition_ties._evidence_and_confirmed(full_sp, far_date) == (None, False)

    # Year-only Jan 1 marker in same release year is accepted.
    year_only = _make_album("ym", "jan10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 1, 1))
    assert edition_ties.subset_confirmed(full_sp, year_only) is True

    # 10-track subset with 9 matching and 1 non-matching track stays unconfirmed (manual review only).
    partial_10 = [*_CENSORED_10[:9], ("Несовпадающий бонус", 210, None)]
    partial_ym = _make_album("ym", "part10", "Опасная малышка", partial_10, release_date=date(2024, 5, 24))
    p_why, p_conf = edition_ties._evidence_and_confirmed(full_sp, partial_ym)
    assert p_why is not None and p_conf is False


@pytest.mark.asyncio
async def test_subset_reconcile_folds_to_11_tracks_keeps_album_id_and_merges_found_in(hub_env):
    full_sp = _make_album("sp", "sp11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    full_am = _make_album("am", "am11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    sub_ym = _make_album("ym", "ym10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 5, 24))

    db.init_engine()
    try:
        async with db.session_scope() as s:
            art = Artist(name="Artist Example")
            alb = Album(uid="sub-alb-1", title="Опасная малышка", album_artist="Artist Example", year=2024, release_type="album")
            s.add_all([art, alb])
            await s.flush()
            s.add(AlbumArtist(album_id=alb.id, artist_id=art.id, position=0))
            s.add_all([
                ArtistRef(ref="sp:art1", artist_id=art.id),
                ArtistRef(ref="am:art1", artist_id=art.id),
                ArtistRef(ref="ym:art1", artist_id=art.id),
            ])
            r_full = CatalogRelease(album_id=alb.id, album_json=full_sp.model_dump(mode="json"))
            r_sub = CatalogRelease(album_id=alb.id, album_json=sub_ym.model_dump(mode="json"))
            s.add_all([r_full, r_sub])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref=full_sp.ref, release_id=r_full.id, album_json=full_sp.model_dump(mode="json")),
                CatalogReleaseRef(ref=full_am.ref, release_id=r_full.id, album_json=full_am.model_dump(mode="json")),
                CatalogReleaseRef(ref=sub_ym.ref, release_id=r_sub.id, album_json=sub_ym.model_dump(mode="json")),
            ])
            await s.flush()
            s.add_all([
                ArtistCatalogRelease(profile_ref="sp:art1", release_ref=full_sp.ref),
                ArtistCatalogRelease(profile_ref="am:art1", release_ref=full_am.ref),
                ArtistCatalogRelease(profile_ref="ym:art1", release_ref=sub_ym.ref),
                FavoriteSubject(target_type="album", canonical_key=f"rel:{r_full.id}", ref=str(r_full.id)),
                CatalogCache(key=f"artistpage:{art.id}", payload_json={"v": {}}, ttl_s=3600),
            ])
            await s.flush()

            preview = await reconcile_editions.reconcile_duplicate_album_releases(s, dry_run=True)
            assert preview["duplicate_album_ids_scanned"] == 1
            assert preview["album_id_roots_folded"] == 1
            await s.refresh(r_sub)
            assert r_sub.edition_of_id is None

            stats = await reconcile_editions.reconcile_duplicate_album_releases(s)
            assert stats["album_id_roots_folded"] == 1
            assert stats["artist_pages_invalidated"] == 1
            await s.refresh(r_full)
            await s.refresh(r_sub)
            assert r_full.edition_of_id is None
            assert r_full.album_id == alb.id
            assert r_sub.edition_of_id == r_full.id
            assert r_sub.album_id is None
            assert await s.get(CatalogCache, f"artistpage:{art.id}") is None

            # Idempotent second run makes zero further changes.
            second = await reconcile_editions.reconcile_duplicate_album_releases(s)
            assert second["album_id_roots_folded"] == 0
            assert second["subset_pairs_folded"] == 0

            # Collapse editions renders one 11-track card with all three services and library album_id preserved.
            combined = await registry.combined_edition(s, await registry.editions(s, r_full))
            assert combined.tracks is not None and len(combined.tracks) == 11
            card_in = AlbumOut.model_validate({
                **full_sp.model_dump(),
                "release_id": r_full.id,
                "library_album_id": alb.id,
                "found_in": ["spotify", "applemusic"],
            })
            collapsed = await release_editions.collapse_editions(s, [card_in], user_id=1)
            assert len(collapsed) == 1
            assert collapsed[0].release_id == r_full.id
            assert collapsed[0].library_album_id == alb.id
            assert collapsed[0].nb_tracks == 11
            assert set(collapsed[0].found_in) == {"spotify", "applemusic", "yandex"}
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_remember_folds_secondary_root_sharing_album_id_and_respects_dismissals(hub_env):
    full_sp = _make_album("sp", "rem11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    sub_ym = _make_album("ym", "rem10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 5, 24))
    other_alb = _make_album("dz", "oth10", "Совершенно другой альбом", _CENSORED_10, release_date=date(2024, 5, 24))

    db.init_engine()
    try:
        async with db.session_scope() as s:
            alb = Album(uid="rem-alb-1", title="Опасная малышка", album_artist="Artist Example", year=2024, release_type="album")
            alb_dis = Album(uid="rem-alb-2", title="Опасная малышка", album_artist="Artist Example", year=2024, release_type="album")
            s.add_all([alb, alb_dis])
            await s.flush()

            r_full = await registry.remember(s, full_sp, [full_sp.ref], album_id=alb.id)
            assert r_full is not None and r_full.album_id == alb.id
            r_folded = await registry.remember(s, sub_ym, [sub_ym.ref], album_id=alb.id)
            assert r_folded is not None and r_folded.id == r_full.id

            r_sub_row = await s.scalar(select(CatalogRelease).join(CatalogReleaseRef).where(CatalogReleaseRef.ref == sub_ym.ref))
            assert r_sub_row is not None
            assert r_sub_row.edition_of_id == r_full.id
            assert r_sub_row.album_id is None

            # Distinct title manually placed on the same library album stays separate.
            r_other = await registry.remember(s, other_alb, [other_alb.ref], album_id=alb.id)
            assert r_other is not None and r_other.id != r_full.id
            assert r_other.edition_of_id is None

            # Dismissed album_id is never auto-folded in remember().
            s.add(AlbumSplitDismissal(key=f"{alb_dis.id},999999", album_ids=[alb_dis.id, 999999]))
            await s.flush()
            r_d1 = await registry.remember(
                s, _make_album("sp", "dis11", "Опасная малышка", _FULL_11), ["sp:dis11"], album_id=alb_dis.id,
            )
            r_d2 = await registry.remember(
                s, _make_album("ym", "dis10", "Опасная малышка", _CENSORED_10), ["ym:dis10"], album_id=alb_dis.id,
            )
            assert r_d1 is not None and r_d2 is not None and r_d1.id != r_d2.id
            assert r_d2.edition_of_id is None
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_reconcile_cross_service_subset_transfers_album_id_and_skips_rejected(hub_env):
    full_sp = _make_album("sp", "xs11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    sub_ym = _make_album("ym", "xs10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 5, 24))
    rej_sp = _make_album("sp", "rj11", "Отклонённый релиз", _FULL_11, release_date=date(2024, 5, 25))
    rej_ym = _make_album("ym", "rj10", "Отклонённый релиз", _CENSORED_10, release_date=date(2024, 5, 24))

    db.init_engine()
    try:
        async with db.session_scope() as s:
            alb = Album(uid="xs-alb-1", title="Опасная малышка", album_artist="Artist Example", year=2024, release_type="album")
            s.add(alb)
            await s.flush()
            # Even when the 10-track censored Yandex row originally held `album_id`, folding keeps all 11 tracks AND preserves `album_id`.
            r_full = CatalogRelease(album_id=None, album_json=full_sp.model_dump(mode="json"))
            r_sub = CatalogRelease(album_id=alb.id, album_json=sub_ym.model_dump(mode="json"))
            r_rj_full = CatalogRelease(album_json=rej_sp.model_dump(mode="json"))
            r_rj_sub = CatalogRelease(album_json=rej_ym.model_dump(mode="json"))
            s.add_all([r_full, r_sub, r_rj_full, r_rj_sub])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref=full_sp.ref, release_id=r_full.id, album_json=full_sp.model_dump(mode="json")),
                CatalogReleaseRef(ref=sub_ym.ref, release_id=r_sub.id, album_json=sub_ym.model_dump(mode="json")),
                CatalogReleaseRef(ref=rej_sp.ref, release_id=r_rj_full.id, album_json=rej_sp.model_dump(mode="json")),
                CatalogReleaseRef(ref=rej_ym.ref, release_id=r_rj_sub.id, album_json=rej_ym.model_dump(mode="json")),
                TidyProposal(
                    key="rejected-subset-test",
                    kind="album_edition",
                    section="albums",
                    subject_type="release",
                    subject_id=r_rj_sub.id,
                    was_json={"artist_id": 1, "into": r_rj_full.id},
                    to_json={"into": r_rj_full.id},
                    by="rule",
                    state="rejected",
                ),
            ])
            await s.flush()

            stats = await reconcile_editions.reconcile_duplicate_album_releases(s)
            assert stats["subset_pairs_folded"] == 1
            await s.refresh(r_full)
            await s.refresh(r_sub)
            await s.refresh(r_rj_sub)
            assert r_full.album_id == alb.id
            assert r_sub.edition_of_id == r_full.id
            assert r_sub.album_id is None
            assert r_rj_sub.edition_of_id is None
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_collapse_editions_dedupes_cards_sharing_library_album_id(hub_env):
    full_sp = _make_album("sp", "p11", "Опасная малышка", _FULL_11, release_date=date(2024, 5, 25))
    sub_ym = _make_album("ym", "p10", "Опасная малышка", _CENSORED_10, release_date=date(2024, 5, 24))
    card_sub = AlbumOut.model_validate({
        **sub_ym.model_dump(),
        "release_id": 2001,
        "library_album_id": 777,
        "found_in": ["yandex"],
    })
    card_full = AlbumOut.model_validate({
        **full_sp.model_dump(),
        "release_id": 2002,
        "library_album_id": 777,
        "found_in": ["spotify", "applemusic"],
    })

    db.init_engine()
    try:
        async with db.session_scope() as s:
            collapsed = await release_editions.collapse_editions(s, [card_sub, card_full], user_id=1)
            assert len(collapsed) == 1
            assert collapsed[0].release_id == 2002
            assert collapsed[0].library_album_id == 777
            assert collapsed[0].nb_tracks == 11
            assert set(collapsed[0].found_in) == {"yandex", "spotify", "applemusic"}
            assert collapsed[0].edition_count == 2
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_fold_guards_and_three_way_split_dismissal(hub_env):
    db.init_engine()
    try:
        async with db.session_scope() as s:
            art = Artist(name="Guard Artist")
            alb = Album(uid="guard-alb-1", title="Same Name", album_artist="Guard Artist", year=2024, release_type="album")
            alb_match = Album(uid="guard-alb-2", title="Trackless Match", album_artist="Guard Artist", year=2024, release_type="album")
            s.add_all([art, alb, alb_match])
            await s.flush()
            s.add(ArtistRef(ref="sp:guard1", artist_id=art.id))
            s.add(ArtistRef(ref="ym:guard1", artist_id=art.id))

            # 1) ep vs album with mismatched counts/tracks must NOT fold.
            r_alb = CatalogRelease(
                album_id=alb.id,
                album_json=_make_album("sp", "galb12", "Same Name", [(f"Track {i}", 180, None) for i in range(1, 13)], artist="Guard Artist", artist_ref="sp:guard1").model_dump(mode="json"),
            )
            r_ep = CatalogRelease(
                album_id=alb.id,
                album_json=_make_album("ym", "gep4", "Same Name", [(f"Track {i}", 180, None) for i in range(1, 5)], artist="Guard Artist", record_type="ep", artist_ref="ym:guard1").model_dump(mode="json"),
            )
            # 2) Trackless roots with same record_type & matching counts DO fold; differing counts (>0) do NOT.
            tless_a = CatalogAlbum(source="sp", id="tl1", ref="sp:tl1", title="Trackless Match", artist="Guard Artist", record_type="album", nb_tracks=10, tracks=None)
            tless_b = CatalogAlbum(source="ym", id="tl2", ref="ym:tl2", title="Trackless Match", artist="Guard Artist", record_type="album", nb_tracks=10, tracks=None)
            tless_c = CatalogAlbum(source="dz", id="tl3", ref="dz:tl3", title="Trackless Match", artist="Guard Artist", record_type="album", nb_tracks=8, tracks=None)
            r_tl1 = CatalogRelease(album_id=alb_match.id, album_json=tless_a.model_dump(mode="json"))
            r_tl2 = CatalogRelease(album_id=alb_match.id, album_json=tless_b.model_dump(mode="json"))
            r_tl3 = CatalogRelease(album_id=alb_match.id, album_json=tless_c.model_dump(mode="json"))
            s.add_all([r_alb, r_ep, r_tl1, r_tl2, r_tl3])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref="sp:galb12", release_id=r_alb.id, album_json=r_alb.album_json),
                CatalogReleaseRef(ref="ym:gep4", release_id=r_ep.id, album_json=r_ep.album_json),
                CatalogReleaseRef(ref="sp:tl1", release_id=r_tl1.id, album_json=r_tl1.album_json),
                CatalogReleaseRef(ref="ym:tl2", release_id=r_tl2.id, album_json=r_tl2.album_json),
                CatalogReleaseRef(ref="dz:tl3", release_id=r_tl3.id, album_json=r_tl3.album_json),
            ])
            await s.flush()

            await reconcile_editions.reconcile_duplicate_album_releases(s)
            await s.refresh(r_ep)
            await s.refresh(r_tl2)
            await s.refresh(r_tl3)
            assert r_ep.edition_of_id is None
            assert r_tl2.edition_of_id == r_tl1.id
            assert r_tl3.edition_of_id is None

            # 3) 3-way AlbumSplitDismissal blocks proposing (1, 2) in edition_ties.plan.
            a1 = Album(uid="d3-1", title="Split Trio", album_artist="Guard Artist", year=2024, release_type="album")
            a2 = Album(uid="d3-2", title="Split Trio", album_artist="Guard Artist", year=2024, release_type="album")
            a3 = Album(uid="d3-3", title="Split Trio", album_artist="Guard Artist", year=2024, release_type="album")
            s.add_all([a1, a2, a3])
            await s.flush()
            s.add(AlbumSplitDismissal(key=f"{a1.id},{a2.id},{a3.id}", album_ids=[a1.id, a2.id, a3.id]))

            alb1 = _make_album("sp", "sp_trio1", "Split Trio", _FULL_11, artist="Guard Artist", artist_ref="sp:guard1")
            alb2 = _make_album("ym", "ym_trio2", "Split Trio", _CENSORED_10, artist="Guard Artist", release_date=date(2024, 5, 24), artist_ref="ym:guard1")
            cr1 = CatalogRelease(album_id=a1.id, album_json=alb1.model_dump(mode="json"))
            cr2 = CatalogRelease(album_id=a2.id, album_json=alb2.model_dump(mode="json"))
            s.add_all([cr1, cr2])
            await s.flush()

            _, proposals = await edition_ties.plan(s, {cr1.id: [alb1], cr2.id: [alb2]})
            assert not any(src == cr2.id and dst == cr1.id for src, dst, _, _ in proposals)
    finally:
        await db.dispose()
