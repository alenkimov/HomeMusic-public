"""Tests for explicit-flag semantics across catalogs, clean-edition folding, and censored ISRC tracking."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app import db
from app.catalog import clean_editions, registry, release_consolidation
from app.catalog import release_matches as rm
from app.catalog.models import CatalogAlbum, CatalogTrack, RecordType, Source
from app.jobs.source_search import _annotate_known_censored
from app.library.recording_checks import code_peers, recording_codes
from app.models.catalog import CatalogCleanIsrc, CatalogRelease, CatalogReleaseRef
from app.models.library import Track, TrackIsrc
from app.providers.base import Candidate


async def _same_cover(_album: CatalogAlbum) -> bytes:
    return bytes([90] * 768)


def _make_album(
    source: Source,
    ident: str,
    title: str,
    tracks: list[tuple[str, int, bool | None, str | None]],
    *,
    explicit: bool | None = None,
    upc: str | None = None,
    release_date: date = date(2025, 3, 21),
    record_type: RecordType = "album",
) -> CatalogAlbum:
    ref = f"{source}:{ident}"
    items = [
        CatalogTrack(
            source=source,
            id=f"{ident}-{i}",
            ref=f"{ref}-{i}",
            title=t_title,
            artist="GONE.Fludd",
            artists=["GONE.Fludd"],
            artist_ref=f"{source}:artist1",
            album_ref=ref,
            duration_s=dur,
            track_no=i,
            explicit=t_exp,
            isrc=isrc,
        )
        for i, (t_title, dur, t_exp, isrc) in enumerate(tracks, 1)
    ]
    return CatalogAlbum(
        source=source,
        id=ident,
        ref=ref,
        title=title,
        artist="GONE.Fludd",
        artist_ref=f"{source}:artist1",
        artists=["GONE.Fludd"],
        artist_refs=[f"{source}:artist1"],
        record_type=record_type,
        release_date=release_date,
        year=release_date.year,
        nb_tracks=len(items),
        explicit=explicit,
        upc=upc,
        tracks=items,
    )


async def test_deezer_spotify_untagged_false_merges_with_yandex_explicit():
    """VK Акустика regression: Deezer/Spotify `explicit=False` means untagged, not clean, so all 4 catalogs merge
    and `combined()` preserves `explicit=True` from Yandex."""
    am = _make_album(
        "am", "1802927309", "VK Акустика",
        [("Рапсодия Конца Света", 144, None, "RUAGW2500983"), ("Не Одиноко", 153, None, "RUAGW2500988")],
        explicit=None, upc="4660285018860",
    )
    dz = _make_album(
        "dz", "730615291", "VK Акустика",
        [("Рапсодия Конца Света", 144, False, "RUAGW2500983"), ("Не Одиноко", 153, False, "RUAGW2500988")],
        explicit=False, upc="4660285018860",
    )
    sp = _make_album(
        "sp", "4cSbDvrl", "VK Акустика",
        [("Рапсодия Конца Света", 144, False, None), ("Не Одиноко", 153, False, None)],
        explicit=None,
    )
    ym = _make_album(
        "ym", "35904052", "VK Акустика",
        [("Рапсодия Конца Света", 144, True, None), ("Не Одиноко", 153, True, None)],
        explicit=True,
    )

    assert (await rm.same_release(dz, ym, _same_cover)).one
    assert (await rm.same_release(sp, ym, _same_cover)).one
    assert (await rm.same_release(am, ym, _same_cover)).one
    assert rm.compatible(dz, ym, linked_profiles=True)
    assert rm.compatible(sp, ym, linked_profiles=True)

    merged = rm.combined([sp, am, dz, ym])
    assert merged.explicit is True
    assert merged.upc == "4660285018860"
    assert merged.tracks is not None
    assert [t.explicit for t in merged.tracks] == [True, True]
    assert [t.isrc for t in merged.tracks] == ["RUAGW2500983", "RUAGW2500988"]


async def test_apple_music_clean_edition_is_not_merged_as_same_master():
    """Apple Music `explicit=False` (`contentRating == 'clean'`) IS a confirmed clean edition and stays vetoed."""
    am_exp = _make_album(
        "am", "1672446197", "Love Sick",
        [("LoveSickness", 120, True, "USAT22301673"), ("Clean Track", 140, None, "USAT22301674")],
        explicit=True, upc="075679699893", release_date=date(2023, 2, 24),
    )
    am_cln = _make_album(
        "am", "1674022160", "Love Sick",
        [("LoveSickness", 120, False, "USAT22301686"), ("Clean Track", 140, None, "USAT22301674")],
        explicit=False, upc="075679699916", release_date=date(2023, 2, 24),
    )
    assert not (await rm.same_release(am_exp, am_cln, _same_cover)).one
    pairs = clean_editions.clean_explicit_track_pairs(am_exp, am_cln)
    assert pairs is not None and len(pairs) == 2


@pytest.mark.asyncio
async def test_fold_clean_editions_records_censored_isrcs_and_hides_duplicate(hub_env, monkeypatch):
    """Folding a Clean edition sets `edition_of_id` + `is_clean_edition=True`, records differing Clean ISRCs into
    `catalog_clean_isrcs` and `track_isrcs(censored=True)`, does not append duplicate tracks to `combined_edition`,
    excludes censored ISRCs from `recording_codes`/`code_peers`, and marks download candidates as `explicit=False`."""
    am_exp = _make_album(
        "am", "1672446197", "Love Sick",
        [("LoveSickness", 120, True, "USAT22301673"), ("Unedited Song", 140, None, "USAT22301674")],
        explicit=True, upc="075679699893", release_date=date(2023, 2, 24),
    )
    am_cln = _make_album(
        "am", "1674022160", "Love Sick",
        [("LoveSickness", 120, False, "USAT22301686"), ("Unedited Song", 140, None, "USAT22301674")],
        explicit=False, upc="075679699916", release_date=date(2023, 2, 24),
    )

    monkeypatch.setattr(rm, "kept_cover", _same_cover)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            r_exp = CatalogRelease(album_json=am_exp.model_dump(mode="json"))
            r_cln = CatalogRelease(album_json=am_cln.model_dump(mode="json"))
            s.add_all([r_exp, r_cln])
            await s.flush()
            s.add_all([
                CatalogReleaseRef(ref=am_exp.ref, release_id=r_exp.id, album_json=am_exp.model_dump(mode="json")),
                CatalogReleaseRef(ref=am_cln.ref, release_id=r_cln.id, album_json=am_cln.model_dump(mode="json")),
            ])
            owned = Track(
                artist="GONE.Fludd", title="LoveSickness", duration_s=120,
                fingerprint="gonefludd|lovesickness", isrc="USAT22301673", explicit=True,
            )
            s.add(owned)
            await s.flush()
            owned_id = owned.id
            exp_id, cln_id = r_exp.id, r_cln.id

            # Consolidation does NOT merge them as identical master.
            assert not await release_consolidation.consolidate(s, {exp_id: [am_exp], cln_id: [am_cln]})

            # Clean-edition folding folds `am_cln` under `am_exp` and persists differing clean ISRC only.
            folded = await clean_editions.fold_clean_editions(s, {exp_id: [am_exp], cln_id: [am_cln]})
            assert folded == 1

            cln_row = await s.get_one(CatalogRelease, cln_id)
            assert cln_row.edition_of_id == exp_id
            assert cln_row.is_clean_edition is True

            clean_rows = list(await s.scalars(select(CatalogCleanIsrc)))
            assert len(clean_rows) == 1
            assert clean_rows[0].isrc == "USAT22301686"
            assert clean_rows[0].explicit_isrc == "USAT22301673"
            assert clean_rows[0].release_id == exp_id

            # Synced to TrackIsrc with censored=True, excluded from recording_codes/code_peers.
            ti = await s.get(TrackIsrc, "USAT22301686")
            assert ti is not None and ti.track_id == owned_id and ti.censored is True
            codes = await recording_codes(s, {owned_id})
            assert codes[owned_id] == {"USAT22301673"}
            assert await code_peers(s, owned_id) == set()

            # combined_edition ignores clean edition so track count stays 2 (no duplicate clean tracks appended).
            combined = await registry.combined_edition(s, [r_exp, cln_row])
            assert combined.tracks is not None and len(combined.tracks) == 2

            # known_censored_isrcs finds it immediately.
            assert await clean_editions.known_censored_isrcs(s, ["USAT22301686", "USAT22301673"]) == {"USAT22301686"}

        # Candidate annotation marks a clean-ISRC candidate as explicit=False.
        cands = [
            Candidate(provider="hitmoz", provider_id="1", artist="GONE.Fludd", title="LoveSickness",
                      duration_s=120, page_url="https://example.test/1", extra={"isrc": "USAT22301686"}),
            Candidate(provider="hitmoz", provider_id="2", artist="GONE.Fludd", title="LoveSickness",
                      duration_s=120, page_url="https://example.test/2", extra={"isrc": "USAT22301673"}),
        ]
        annotated = await _annotate_known_censored(cands)
        assert annotated[0].explicit is False
        assert annotated[1].explicit is None
    finally:
        await db.dispose()
