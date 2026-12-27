"""Regression tests for Phase 3 Tidy algorithm upgrades (editions, compilations, live policy, album splits,
ISRC-year anchors, master duplicates, artist namesakes/cross-country veto, vocal math, censor filters, and
Verify-Before-Swap audio replacement)."""

from __future__ import annotations

import asyncio
import shutil
from datetime import date
from pathlib import Path
from typing import Literal

from sqlalchemy import select, update

from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3
from tests.test_tidy import _add


def test_pure_filters_homoglyphs_speed_splits_vocal_and_censor():
    from app.catalog import edition_filters, release_links
    from app.catalog.models import CatalogAlbum, CatalogTrack
    from app.identity.recordings import Recording, compare
    from app.library import recording_checks
    from app.lyrics import vocal_math
    from app.matching import versions
    from app.matching.normalize import normalize_title
    from app.matching.search_keys import album_split_key
    from app.mixes import embedder
    from app.tidy import edition_ties, rules
    from app.vocal_repair import filter_censor_hits

    # 1. Mixed-script homoglyphs & zero-width chars (without corrupting 2-letter "MC")
    assert normalize_title("Под cоседями\u200c").text == normalize_title("Под соседями").text
    assert normalize_title("Wildеst Dreams").text == normalize_title("Wildest Dreams").text
    assert normalize_title("CЕВЕРОЗАПАД").text == normalize_title("СЕВЕРОЗАПАД").text
    assert normalize_title("MC").latin == "mc"

    # 2. Sped Up + Reverb (feat. Guest) -> "sped up" (never "slowed")
    stem, sp_kind = versions.speed("Bad Habit - Sped Up + Reverb (feat. Guest)")
    assert stem == "bad habit"
    assert sp_kind == "sped up"

    # 3. Compilation, Live LP, Remix LP, and ISRC[5:7] year extraction
    assert edition_filters.isrc_recording_year("USPR37300012") == 1973
    assert edition_filters.isrc_recording_year("RUB422401111") == 2024

    def _alb(
        ref: str,
        title: str,
        songs: list[tuple[str, str | None, int]],
        kind: Literal["album", "single", "ep", "compile"] = "album",
        yr: int = 2024,
    ) -> CatalogAlbum:
        src: Literal["sp", "ym"] = "ym" if ref.startswith("ym:") else "sp"
        return CatalogAlbum(
            ref=ref, id=ref.split(":")[1], source=src, title=title, artist="Rammstein",
            artist_ref="sp:ramm", record_type=kind, release_date=date(yr, 5, 1), nb_tracks=len(songs),
            tracks=[
                CatalogTrack(
                    ref=f"{ref}-{i}", id=f"t{i}", source=src, title=t,
                    artist="Rammstein", artist_ref="sp:ramm", isrc=code, duration_s=dur, track_no=i,
                )
                for i, (t, code, dur) in enumerate(songs, 1)
            ],
        )

    best_of = _alb("sp:best", "Made in Germany (Greatest Hits)", [("Sonne", "DEUM70100001", 272), ("Ich Will", "DEUM70100002", 217)])
    multi_era = _alb("sp:era", "Selected Works", [
        (f"Song {i}", f"DEUM7{yy:02d}0000{i}", 200)
        for i, yy in enumerate((1, 4, 8, 11, 15, 19, 22, 24), 1)
    ])
    studio_lp = _alb("sp:mut", "Mutter", [("Sonne", "DEUM70100001", 272), ("Ich Will", "DEUM70100002", 217)], yr=2001)
    remix_lp = _alb("sp:rem", "Mutter (The Remixes)", [("Sonne (Clawfinger Remix)", "DEUM70100099", 250), ("Ich Will", "DEUM70100002", 217)], yr=2001)
    live_lp = _alb("sp:mex", "Live in Mexico City", [("Sonne - Live", "DEUM71700001", 290), ("Ich Will - Live", "DEUM71700002", 240)], yr=2017)
    live_single_claimed = _alb("sp:ls1", "Sonne (Live)", [("Sonne - Live", "DEUM71700001", 290)], kind="single", yr=2017)
    live_single_standalone = _alb("sp:ls2", "Ich Will (Audiotree Live)", [("Ich Will (Audiotree Live)", None, 245)], kind="single", yr=2022)
    studio_single = _alb("sp:ss1", "Sonne", [("Sonne", "DEUM70100001", 272)], kind="single", yr=2001)

    assert edition_filters.is_compilation_or_mix_album(best_of) is True
    assert edition_filters.is_compilation_or_mix_album(multi_era) is True
    assert edition_filters.is_compilation_or_mix_album(studio_lp) is False
    assert edition_filters.is_live_album(live_lp) is True
    assert edition_filters.is_remix_album(remix_lp) is True

    # Studio single prefers base studio LP over Remix LP and never attaches to Live LP
    att_studio = edition_ties._attachment(
        studio_single, {1: studio_lp, 2: remix_lp, 3: live_lp}, set(), all_albums=[studio_lp, remix_lp, live_lp],
    )
    assert att_studio is not None and att_studio[0] == 1

    # Live single claimed by Live LP goes to Live LP (never stolen by Studio LP)
    att_claimed = edition_ties._attachment(
        live_single_claimed, {1: studio_lp, 3: live_lp}, set(), all_albums=[studio_lp, live_lp],
    )
    assert att_claimed is not None and att_claimed[0] == 3

    # Standalone Live single (no Live LP for that song) attaches under Studio LP
    only_other_live = _alb("sp:mex2", "Live in Paris", [("Du Hast - Live", "DEUM71700055", 260)], yr=2017)
    att_standalone = edition_ties._attachment(
        live_single_standalone, {1: studio_lp, 4: only_other_live}, set(), all_albums=[studio_lp, only_other_live],
    )
    assert att_standalone is not None and att_standalone[0] == 1

    # Reassigned distributor ISRC guard (different title AND Δdur > 4s -> weight 0)
    reassigned = _alb("sp:bad", "Totally Different Song", [("Totally Different Song", "DEUM70100001", 190)], kind="single")
    assert studio_lp.tracks is not None and reassigned.tracks is not None
    assert release_links.recording_weight(studio_lp.tracks[0], reassigned.tracks[0]) == 0

    # Yandex ±3s codeless _proved & Explicit+Clean 2-track single _missing_spotify_refs
    ym_single = _alb("ym:s1", "Sonne", [("Sonne", None, 274)], kind="single", yr=2001)
    [ym_pair] = release_links.matches(studio_lp, ym_single)
    assert release_links._proved(ym_pair) is True

    exp_clean_single = CatalogAlbum(
        ref="sp:ec", id="ec", source="sp", title="Sonne", artist="Rammstein", artist_ref="sp:ramm",
        record_type="single", nb_tracks=2,
        tracks=[
            CatalogTrack(ref="sp:ec1", id="ec1", source="sp", title="Sonne", artist="Rammstein",
                         artist_ref="sp:ramm", isrc="DEUM70100001", duration_s=272, explicit=True),
            CatalogTrack(ref="sp:ec2", id="ec2", source="sp", title="Sonne (Clean)", artist="Rammstein",
                         artist_ref="sp:ramm", isrc="DEUM70100009", duration_s=272, explicit=False),
        ],
    )
    assert exp_clean_single.tracks is not None
    ec_matches = [
        release_links.Match(exp_clean_single.tracks[0], studio_lp.tracks[0], 10, None),
        release_links.Match(exp_clean_single.tracks[1], studio_lp.tracks[0], 4, None),
    ]
    assert release_links._missing_spotify_refs([ec_matches]) == set()

    # 4. album_split_key preserves derivative modifiers, Remix/Live LPs, Clean, and OST season markers
    assert album_split_key("Album", "Artist") == album_split_key("Album (Deluxe Edition)", "Artist")
    assert album_split_key("Song", "Artist") != album_split_key("Song (Slowed + Reverb)", "Artist")
    assert album_split_key("Song", "Artist") != album_split_key("Song (Phonk Remix)", "Artist")
    assert album_split_key("Album", "Artist") != album_split_key("Album (The Remixes)", "Artist")
    assert album_split_key("Album", "Artist") != album_split_key("Album (Edited Version)", "Artist")
    assert album_split_key("Theme (OST S10)", "Composer") != album_split_key("Theme (OST S11)", "Composer")

    # 5. Same-master duplicate confirmation: requires explicit DB clean/censor safety (`allow_isrc_master_dup=True`)
    rec_a = Recording(title="Track", artists=("Artist",), codes=frozenset({"USAAA2400001"}), duration=200.0)
    rec_b = Recording(title="Track", artists=("Artist",), codes=frozenset({"USAAA2400002"}), duration=201.0)
    ev_real = compare(rec_a, rec_b, sound=0.98)
    assert recording_checks.confirmed_duplicate(ev_real, left_title="Track", right_title="Track") is False
    assert recording_checks.confirmed_duplicate(
        ev_real, left_title="Track", right_title="Track", allow_isrc_master_dup=True,
    ) is True
    # Without probed durations (duration_delta=None), conflicting ISRCs still ask a human even when allowed
    rec_nodur_a = Recording(title="Track", artists=("Artist",), codes=frozenset({"USAAA2400001"}), duration=None)
    rec_nodur_b = Recording(title="Track", artists=("Artist",), codes=frozenset({"USAAA2400002"}), duration=None)
    assert recording_checks.confirmed_duplicate(
        compare(rec_nodur_a, rec_nodur_b, sound=0.98), allow_isrc_master_dup=True,
    ) is False

    # 6. rules.fits rejects punctuation/fragment hallucinations (`{Orlando,}`, `b-`)
    assert rules.fits("****", "{Orlando,}") is None
    assert rules.fits("**", "b-") is None
    assert rules.fits("f**k", "fuck") == "strict"

    # 7. vocal_math: Kazakh/Russian cross-script phonetic match (>=12 tokens), RU->EN Whisper auto-translation guard, distinctive words
    kz_cyr = [
        "Жұлдыздар жанып тұр аспанда мәңгілік жарқырап түнгі самал еседі алыстан жүрекке жылу беріп"
    ]
    kz_lat = [
        "Juldyzdar janyp tur aspanda mangilik jarkirap tungi samal esedi alystan jurekke jylu berip"
    ]
    assert vocal_math.classify_match(kz_cyr, kz_lat, vocal_ratio=0.5)[0] == "same"

    ru_lyr = [
        "Холодный ветер уносит последние листья осеннего парка за горизонт и фонари качаются в тишине пустых аллей"
    ]
    en_trans = [
        "The cold wind carries the last leaves of the autumn park beyond the horizon and you know that streetlights sway"
    ]
    assert vocal_math.classify_match(ru_lyr, en_trans, vocal_ratio=0.5)[0] == "unusable"

    other_song_same_artist = [
        "Я снова один в пустой квартире и телефон молчит до самого рассвета пока машины едут по мосту мимо дома"
    ]
    ov_right, mw_right = vocal_math.distinctive_word_overlap(
        ru_lyr,
        ["ветер уносит последние листья осеннего парка за горизонт и фонари качаются в тишине пустых аллей"],
        title="Осенний парк",
    )
    ov_wrong, mw_wrong = vocal_math.distinctive_word_overlap(ru_lyr, other_song_same_artist, title="Осенний парк")
    assert mw_right >= 6 and ov_right >= 0.5
    assert mw_wrong == 0 and ov_wrong == 0.0

    # 8. filter_censor_hits filters non-profanity, <160ms, >2500ms, outro, and Whisper-heard-uncensored words
    hits = [
        embedder.VocalCensorHit(at_ms=15000, end_ms=15400, word="molly", kind="mute", confidence=0.92),
        embedder.VocalCensorHit(at_ms=25000, end_ms=25090, word="fuck", kind="mute", confidence=0.95),
        embedder.VocalCensorHit(at_ms=40000, end_ms=44000, word="shit", kind="mute", confidence=0.90),
        embedder.VocalCensorHit(at_ms=178500, end_ms=179200, word="fuck", kind="bleep", confidence=0.95),
        embedder.VocalCensorHit(at_ms=60000, end_ms=60400, word="сука", kind="mute", confidence=0.92),
    ]
    w_words = [embedder.VocalWord(w="сука", start_ms=59950, end_ms=60450)]
    assert filter_censor_hits(hits, duration_ms=180000, whisper_words=w_words) == []

    real_hit = [embedder.VocalCensorHit(at_ms=60000, end_ms=60450, word="блядь", kind="bleep", confidence=0.93)]
    assert len(filter_censor_hits(real_hit, duration_ms=180000, whisper_words=[])) == 1


async def test_sibling_edition_chain_and_distinct_track_json_safety(env):
    """`autopilot.apply` merges `Deluxe -> Standard` BEFORE `Remix Single -> Deluxe`, resolving the chain cleanly,
    and `_existing_version_track` works on `Track` rows with JSON `genre_sources` without `SELECT DISTINCT` crash."""
    from app.catalog import discographies, registry, release_editions
    from app.catalog.models import CatalogAlbum, CatalogArtist, CatalogTrack
    from app.catalog.release_links import Match
    from app.db import session_scope
    from app.library import artists
    from app.models.catalog import CatalogReleaseTrackLink
    from app.models.library import Track, TrackCatalogRef
    from app.models.tidy import TidyProposal
    from app.tidy import areas, autopilot, editions

    prof = CatalogArtist(source="sp", id="chain_art", ref="sp:chain_art", name="Chain Artist")

    def mk(
        id_: str,
        title: str,
        songs: list[tuple[str, str]],
        kind: Literal["album", "single", "ep", "compile"] = "album",
    ) -> CatalogAlbum:
        return CatalogAlbum(
            ref=f"sp:{id_}", id=id_, source="sp", title=title, artist=prof.name, artist_ref=prof.ref,
            record_type=kind, nb_tracks=len(songs),
            tracks=[
                CatalogTrack(
                    ref=f"sp:{id_}-{i}", id=f"{id_}-{i}", source="sp", title=s,
                    artist=prof.name, artist_ref=prof.ref, isrc=code, duration_s=180 + i, track_no=i,
                )
                for i, (s, code) in enumerate(songs, 1)
            ],
        )

    std = mk("std", "Core Album", [("Alpha", "USCHN2400001"), ("Beta", "USCHN2400002")])
    dlx = mk("dlx", "Core Album (Deluxe)", [("Alpha", "USCHN2400001"), ("Beta", "USCHN2400002"), ("Gamma", "USCHN2400003")])
    rmx = mk("rmx", "Gamma (Remix)", [("Gamma (Club Remix)", "USCHN2400099")], kind="single")

    async with session_scope() as s:
        who = await artists.who(s, prof.name, prof.ref)
        assert who is not None
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(areas.AREAS, "auto")}))
        await discographies.save(s, [std, dlx], {prof.ref: {std.ref, dlx.ref}}, set())
        await editions.offer_for_artist(s, who.id)
        # Also create an attachment proposal pointing at `dlx` BEFORE `dlx` folds into `std`
        await discographies.save(s, [rmx], {prof.ref: {rmx.ref}}, set())
        dlx_row = await registry.by_address(s, dlx.ref)
        rmx_row = await registry.by_address(s, rmx.ref)
        std_row = await registry.by_address(s, std.ref)
        assert dlx_row is not None and rmx_row is not None and std_row is not None
        # Verify `_existing_version_track` directly with populated JSON `genre_sources`
        t_orig = Track(title="Gamma", artist=prof.name, fingerprint="ca|gamma", genre_sources={"sp": ["pop"]})
        t_ver = Track(title="Gamma (Club Remix)", artist=prof.name, fingerprint="ca|gamma-rmx", isrc="USCHN2400099",
                      duration_s=181, genre_sources={"sp": ["dance"]})
        s.add_all([t_orig, t_ver])
        await s.flush()
        s.add_all([
            TrackCatalogRef(track_id=t_orig.id, ref="sp:dlx-3"),
            TrackCatalogRef(track_id=t_ver.id, ref="sp:rmx-1-prior"),
            CatalogReleaseTrackLink(
                release_id=rmx_row.id, track_ref="sp:rmx-1-prior", album_track_ref="sp:dlx-3",
                relation="version", label="club remix",
            ),
        ])
        await s.flush()
        assert rmx.tracks is not None and dlx.tracks is not None
        reused = await release_editions._existing_version_track(
            s, t_orig, Match(rmx.tracks[0], dlx.tracks[2], 1, "club remix"),
        )
        assert reused is not None and reused.id == t_ver.id

    done = await autopilot.apply(None, areas={areas.ALBUM_ATTACHMENTS})
    assert done >= 1
    async with session_scope() as s:
        std_root = await registry.by_address(s, std.ref)
        dlx_after = await registry.by_address(s, dlx.ref)
        assert std_root is not None and dlx_after is not None
        assert dlx_after.edition_of_id == std_root.id
        open_ed = list(await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "album_edition", TidyProposal.state == "open",
        )))
        assert open_ed == []


async def test_split_albums_rekey_and_complementary_auto_merge(env):
    """`album_splits.reconcile_and_auto_merge` splits apart false Slowed collisions, merges complementary
    album halves `{track 1}` + `{track 2}` into the clean canonical album, and reverts cleanly via `TidyProposal`."""
    import uuid

    from app import db
    from app.library import album_splits
    from app.models.accounts import User
    from app.models.library import Album, Track
    from app.models.tidy import TidyProposal
    from app.tidy import kinds

    t1 = await _add(artist="Split Band", title="Opening Song", album="Split LP", track_no=1, duration_s=180)
    t2 = await _add(artist="Split Band feat. Guest", title="Second Song", album="Split LP", track_no=2, duration_s=195)
    t_slow = await _add(artist="Split Band", title="Opening Song (Slowed)", album="Split LP (Slowed)", track_no=1, duration_s=220)

    async with db.session_scope() as s:
        tr1, tr2, tr_s = await s.get(Track, t1), await s.get(Track, t2), await s.get(Track, t_slow)
        assert tr1 is not None and tr2 is not None and tr_s is not None
        a1 = Album(uid=str(uuid.uuid4()), title="Split LP", album_artist="Split Band", upc="123456789012", year=2024, split_key="stale\x1fsplitband")
        a2 = Album(uid=str(uuid.uuid4()), title="Split LP", album_artist="Split Band feat. Guest", year=2024, split_key="stale\x1fsplitband")
        a_slow = Album(uid=str(uuid.uuid4()), title="Split LP (Slowed)", album_artist="Split Band", year=2024, split_key="stale\x1fsplitband")
        s.add_all([a1, a2, a_slow])
        await s.flush()
        tr1.album_id, tr2.album_id, tr_s.album_id = a1.id, a2.id, a_slow.id
        a1_id, a2_id, aslow_id = a1.id, a2.id, a_slow.id
        await s.execute(update(Album).where(Album.id.in_([a1_id, a2_id, aslow_id])).values(split_key="stale\x1fsplitband"))

    rekeyed, merged = await album_splits.reconcile_and_auto_merge(allow_auto_merge=True)
    assert rekeyed >= 3
    assert merged == 1

    async with db.session_scope() as s:
        assert await s.get(Album, a1_id) is not None
        assert await s.get(Album, a2_id) is None
        assert await s.get(Album, aslow_id) is not None
        tr1, tr2, tr_s = await s.get(Track, t1), await s.get(Track, t2), await s.get(Track, t_slow)
        assert tr1 is not None and tr2 is not None and tr_s is not None
        assert tr1.album_id == a1_id and tr2.album_id == a1_id
        assert tr_s.album_id == aslow_id
        # Verify 1-click Undo restores the split album cleanly!
        prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "album_edition", TidyProposal.auto.is_(True)))
        admin = await s.scalar(select(User).where(User.is_admin).limit(1))
        assert prop is not None and admin is not None
        await kinds.revert(s, admin, prop)
        assert await s.get(Album, a2_id) is not None


async def test_artists_cross_country_veto_namesakes_and_null_page_official_latin(env):
    """`Lil Keed` (`US` ISRC) is never merged with `лил кидд` (`RU` ISRC); proven disjoint catalog namesakes are
    dropped while corroborated registrant-sharing profiles become `sure=True`; `ALEKSEEV` with `page_json=None`
    is protected by `_official_latin` via solo `CatalogReleaseRef`."""
    from app import db
    from app.models.artists import Artist, ArtistRef
    from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
    from app.models.library import Track
    from app.models.tidy import TidyProposal
    from app.tidy import kinds, scan_names, scan_reconcile

    t_us = await _add(artist="Lil Keed", title="Nameless", isrc="USAT21812345", duration_s=180)
    t_ru = await _add(artist="лил кидд", title="Безымянный", isrc="RUA1D2300001", duration_s=175)
    t_ns1 = await _add(artist="Aura", title="Northern Lights", isrc="SEAAA2000001", duration_s=200)
    t_ns2 = await _add(artist="Aura tmp", title="Tokyo Drift Phonk", isrc="BRBBB2300002", duration_s=140)
    await _add(artist="ALEKSEEV", title="Пьяное солнце", duration_s=215)

    async with db.session_scope() as s:
        assert await s.get(Track, t_us) is not None and await s.get(Track, t_ru) is not None
        assert await s.get(Track, t_ns1) is not None and await s.get(Track, t_ns2) is not None
        a_us = await s.scalar(select(Artist).where(Artist.name == "Lil Keed"))
        a_ru = await s.scalar(select(Artist).where(Artist.name == "лил кидд"))
        a_ns1 = await s.scalar(select(Artist).where(Artist.name == "Aura"))
        a_ns2 = await s.scalar(select(Artist).where(Artist.name == "Aura tmp"))
        a_alek = await s.scalar(select(Artist).where(Artist.name == "ALEKSEEV"))
        assert a_us and a_ru and a_ns1 and a_ns2 and a_alek
        a_ns2.name = "Aura"
        s.add_all([
            ArtistRef(ref="sp:aura1", artist_id=a_ns1.id),
            ArtistRef(ref="sp:aura2", artist_id=a_ns2.id),
            ArtistRef(ref="ym:alek", artist_id=a_alek.id, page_json=None),
        ])
        r1, r2, r3 = CatalogRelease(), CatalogRelease(), CatalogRelease()
        s.add_all([r1, r2, r3])
        await s.flush()
        s.add_all([
            CatalogReleaseRef(
                ref="sp:r_aura1", release_id=r1.id,
                album_json={"title": "Northern Lights", "artist": "Aura", "artists": ["Aura"], "release_date": "2020-05-10"},
            ),
            CatalogReleaseRef(
                ref="sp:r_aura2", release_id=r2.id,
                album_json={"title": "Tokyo Drift Phonk", "artist": "Aura", "artists": ["Aura"], "release_date": "2023-08-14"},
            ),
            CatalogReleaseRef(
                ref="ym:r_alek", release_id=r3.id,
                album_json={"title": "Пьяное солнце", "artist": "ALEKSEEV", "artists": ["ALEKSEEV"]},
            ),
        ])
        await s.flush()
        s.add_all([
            ArtistCatalogRelease(profile_ref="sp:aura1", release_ref="sp:r_aura1"),
            ArtistCatalogRelease(profile_ref="sp:aura2", release_ref="sp:r_aura2"),
            ArtistCatalogRelease(profile_ref="ym:alek", release_ref="ym:r_alek"),
        ])
        await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a_ru.id,
            was={"apart": True}, to={"into": a_us.id}, show={}, by="rule", sure=False, why="Читаются похоже",
        )
        await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a_ns2.id,
            was={"apart": True}, to={"into": a_ns1.id}, show={}, by="rule", sure=False, why="Одно имя, тёзки",
        )
        await kinds.offer(
            s, kind="cyrillic", subject_type="artist", subject_id=a_alek.id,
            was={"name": "ALEKSEEV"}, to={"name": "Алексеев"}, show={}, by="ai", sure=False, why="Русское имя",
        )
        await s.flush()

        said = await scan_names._catalog_names(s, [a_alek.id])
        assert scan_names._official_latin(said[a_alek.id], "ALEKSEEV") is True

        dropped = await scan_reconcile.reconcile_open(s)
        assert dropped == 3
        assert list(await s.scalars(select(TidyProposal).where(TidyProposal.state == "open"))) == []


async def test_wrong_lyrics_routes_bad_audio_to_wrong_file_and_verify_before_swap_reverts(env, monkeypatch, src_mp3):
    """Corroborated 2-source lyrics + low preview likeness converts `wrong_lyrics` -> `wrong_file` (saving good lyrics),
    and `auto_replace_audio.replace_confirmed_bad_files` verifies preview BEFORE swapping and reverts cleanly."""
    from app import db
    from app.library import acoustic, verify
    from app.library.layout import library_abs
    from app.library.probe import ProbeInfo
    from app.models.accounts import User
    from app.models.library import Track, TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics, LyricsVariant
    from app.models.tidy import TidyProposal
    from app.providers.base import Candidate
    from app.services import svc
    from app.tidy import areas, auto_replace_audio, autopilot, kind_common, kinds, vocal_match

    tid = await _add(artist="Swap Artist", title="Right Song", duration_s=190)
    bad_rel = "swap_bad.mp3"
    bad_abs = library_abs(bad_rel)
    bad_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_mp3, bad_abs)
    good_bytes = bad_abs.read_bytes() + b"VERIFIED_PREVIEW_AUDIO"

    good_lyrics = (
        "серебряный корабль плывет сквозь облака ночного сентября\n"
        "хрустальные маяки горят на берегу далекого залива\n"
        "мы открываем двери в тишину пустого маяка"
    )
    wrong_vocal = (
        "совершенно чужой припев другой песни про машины и бетон в пустом квартале под желтыми фонарями у моста"
    )

    class FakeProvider:
        name = "yandex"

        async def search(self, _q, limit=5):
            return [Candidate(
                provider="yandex", provider_id="ym_right_1",
                title="Right Song", artist="Swap Artist", duration_s=190,
                bitrate_kbps=320, page_url="https://music.yandex.ru/track/1",
            )]

        async def fetch(self, _cand, dest_dir: Path) -> Path:
            out = dest_dir / "ym_right_1.mp3"
            out.write_bytes(good_bytes)
            return out

    async def fake_fetch_preview_ref(**_kwargs):
        return verify.PreviewRef(chroma=[1, 2, 3], duration_s=30.0, source="dz", url="https://example.test/p.mp3")

    async def fake_preview_likeness(path: Path, _prev) -> float:
        raw = await asyncio.to_thread(path.read_bytes)
        return 0.94 if raw.endswith(b"VERIFIED_PREVIEW_AUDIO") else 0.18

    async def fake_probe(_path: Path) -> ProbeInfo:
        return ProbeInfo(codec="mp3", bitrate_kbps=320, duration_s=190.0, sample_rate=44100, channels=2)

    monkeypatch.setattr(acoustic, "available", lambda: True)
    monkeypatch.setattr(verify, "fetch_preview_ref", fake_fetch_preview_ref)
    monkeypatch.setattr(verify, "preview_likeness", fake_preview_likeness)
    monkeypatch.setattr(auto_replace_audio.probe, "probe", fake_probe)
    monkeypatch.setattr(svc, "providers", {"yandex": FakeProvider()})

    async with db.session_scope() as s:
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(areas.AREAS, "auto")}))
        tr = await s.get(Track, tid)
        tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
        assert tr is not None and tf is not None
        tr.ref = "dz:999111"
        tr.catalog = {"duration_s": 190}
        tf.path = bad_rel
        tf.codec = "mp3"
        tf.bitrate_kbps = 192
        tf.preview_likeness = 0.18
        v1 = LyricsVariant(track_id=tid, kind="plain", source="genius", digest="g1", plain=good_lyrics)
        v2 = LyricsVariant(track_id=tid, kind="plain", source="musixmatch", digest="m1", plain=good_lyrics)
        s.add_all([v1, v2])
        await s.flush()
        lyr = Lyrics(track_id=tid, kind="plain", source="genius", variant_id=v1.id, plain=good_lyrics, search_text=good_lyrics)
        s.add(lyr)
        s.add(TrackAudioAnalysis(
            file_uid=tf.uid, track_id=tid, vocal_ratio=0.45,
            transcript_json=[{"t": 1000, "text": wrong_vocal}],
            lyrics_match_ratio=0.04,
        ))
        await s.flush()
        await kinds.offer(
            s, kind="wrong_lyrics", subject_type="track", subject_id=tid,
            was={"hash": kind_common.text_hash(lyr), "variant_id": v1.id, "file_uid": tf.uid},
            to={"clear": True}, show={}, by="rule", sure=False, why="Не совпадает",
        )
        await s.flush()

        created, dropped = await vocal_match.reconcile_wrong_lyrics(s, None)
        assert (created, dropped) == (1, 1)
        # Good lyrics were NOT deleted, and a `wrong_file` proposal was created instead!
        lyr_after = await s.get(Lyrics, tid)
        assert lyr_after is not None and lyr_after.kind == "plain"
        wf_prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "wrong_file", TidyProposal.subject_id == tid))
        assert wf_prop is not None and wf_prop.state == "open"
        wf_id = wf_prop.id

    replaced = await auto_replace_audio.replace_confirmed_bad_files(limit=5)
    assert replaced == 1

    async with db.session_scope() as s:
        wf_prop = await s.get(TidyProposal, wf_id)
        assert wf_prop is not None and wf_prop.state == "accepted" and wf_prop.auto is True
        new_tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
        assert new_tf is not None and library_abs(new_tf.path).read_bytes().endswith(b"VERIFIED_PREVIEW_AUDIO")
        assert new_tf.preview_likeness == 0.94

        # Revert via `kinds.revert` -> restores original file from `.trash`!
        admin = await s.scalar(select(User).where(User.is_admin).limit(1))
        assert admin is not None
        await kinds.revert(s, admin, wf_prop)
        restored_tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
        assert restored_tf is not None
        assert not library_abs(restored_tf.path).read_bytes().endswith(b"VERIFIED_PREVIEW_AUDIO")


async def test_phase3_1_live_precision_refinements(env):
    """Covers Phase 3.1 root-cause fixes found on the live library:
    - folded Deluxe guest-duet bonus tracks never turn a studio LP into `is_compilation_or_mix_album`
    - `_deluxe_pairs_confirmed` matches `(2022 Mix)` vs `- 2022 Mix` and studio vs `(2023 Remastered)` uniquely
    - `is_sure_lyric_cross_version` confirms curated-lyric shorter remixes/covers with >=14-18 shared shingles
    - `album_split_key` separates `(Slowed/Sped Up)` packs while `album_splits` merges >3-year reissue splits
    - `artist_pair_signals` prunes proven solo namesakes even when `release_date` is missing (`is_solo=False`).
    """
    import uuid

    from app import db
    from app.catalog import edition_filters
    from app.catalog.models import CatalogAlbum, CatalogTrack
    from app.library import album_splits
    from app.matching.search_keys import album_split_key
    from app.models.artists import Artist, ArtistRef
    from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
    from app.models.library import Album, Track
    from app.tidy import edition_ties, scan_artists, scan_cross_versions

    # 1. Studio LP with folded Deluxe guest-duet bonus tracks (`alternate_titles` expanded) is NOT a compilation
    studio_with_deluxe = CatalogAlbum(
        ref="sp:love-hyp", source="sp", id="love-hyp", title="Love & Hyperbole", artist="Alessia Cara",
        record_type="album", alternate_titles=["Love & Hyperbole (Deluxe)"],
        tracks=[
            *[CatalogTrack(ref=f"sp:lh-{i}", source="sp", id=f"lh-{i}", title=f"Track {i}", artist="Alessia Cara",
                           isrc=f"USUM724032{i:02d}") for i in range(1, 13)],
            CatalogTrack(ref="sp:lh-d1", source="sp", id="lh-d1", title="Track 1 (with Julia Michaels)",
                         artist="Alessia Cara", isrc="USUM72506912"),
            CatalogTrack(ref="sp:lh-d2", source="sp", id="lh-d2", title="Track 2 (feat. Lucky Daye)",
                         artist="Alessia Cara", isrc="USUM72506910"),
            CatalogTrack(ref="sp:lh-d3", source="sp", id="lh-d3", title="Track 3 (feat. Tiny Habits)",
                         artist="Alessia Cara", isrc="USUM72506913"),
        ],
    )
    assert edition_filters.is_compilation_or_mix_album(studio_with_deluxe) is False

    # 2. Deluxe confirmation across `(2022 Mix)` vs `- 2022 Mix` when bonus takes share the stem
    base_lp = CatalogAlbum(
        ref="am:rev22", source="am", id="rev22", title="Revolver (2022 Mix)", artist="The Beatles",
        record_type="album",
        tracks=[
            CatalogTrack(ref="am:r1", source="am", id="r1", title="Taxman (2022 Mix)", artist="The Beatles", duration_s=158),
            CatalogTrack(ref="am:r2", source="am", id="r2", title="Eleanor Rigby (2022 Mix)", artist="The Beatles", duration_s=126),
        ],
    )
    super_dlx = CatalogAlbum(
        ref="sp:revsd", source="sp", id="revsd", title="Revolver (Super Deluxe)", artist="The Beatles",
        record_type="album",
        tracks=[
            CatalogTrack(ref="sp:s1", source="sp", id="s1", title="Taxman - 2022 Mix", artist="The Beatles", duration_s=158),
            CatalogTrack(ref="sp:s2", source="sp", id="s2", title="Eleanor Rigby - 2022 Mix", artist="The Beatles", duration_s=126),
            CatalogTrack(ref="sp:s3", source="sp", id="s3", title="Taxman (Take 11)", artist="The Beatles", duration_s=170),
        ],
    )
    assert edition_ties.deluxe_confirmed(base_lp, super_dlx) is True

    # 3. Curated-lyric shorter derivative remix (high containment 0.88, lower Jaccard 0.42, 20 shingles) -> sure=True
    t_orig = Track(id=1, title="All The Things She Said", artist="t.A.T.u.", fingerprint="p31|1")
    t_rmx = Track(id=2, title="all the things she said (jerk / hoodtrap)", artist="unforgiven", fingerprint="p31|2")
    assert scan_cross_versions.is_sure_lyric_cross_version(
        t_orig, t_rmx, "all the things she said",
        cont=0.88, jac=0.42, tok_count=120, shingle_count=20, both_curated_lyrics=True,
    ) is True

    # 4. `(Slowed/Sped Up)` album split key stays separate; >3-year classic reissue split merges safely
    assert album_split_key("Make You Whole", "Andronicus") != album_split_key("Make You Whole (Slowed/Sped Up)", "Andronicus")

    tid_a = await _add(artist="Nirvana", title="Heart-Shaped Box", album="In Utero", track_no=3, duration_s=279)
    tid_b1 = await _add(artist="Nirvana", title="Rape Me", album="In Utero", track_no=4, duration_s=169)
    tid_b2 = await _add(artist="Nirvana", title="Dumb", album="In Utero", track_no=6, duration_s=150)

    # 5. Proven solo namesakes without `release_date` (`is_solo=False`) are still detected via `album_json`
    _ = await _add(artist="Rocket", title="Track One", duration_s=180)
    _ = await _add(artist="ROCKET tmp", title="Track Two", duration_s=185)

    async with db.session_scope() as s:
        tr_a, tr_b1, tr_b2 = await s.get(Track, tid_a), await s.get(Track, tid_b1), await s.get(Track, tid_b2)
        assert tr_a is not None and tr_b1 is not None and tr_b2 is not None
        alb_93 = Album(uid=str(uuid.uuid4()), title="In Utero (20th Anniversary Deluxe Edition)", album_artist="Nirvana", year=1993)
        alb_13 = Album(uid=str(uuid.uuid4()), title="In Utero", album_artist="Nirvana", year=2013, upc="602537502950")
        s.add_all([alb_93, alb_13])
        await s.flush()
        tr_a.album_id, tr_b1.album_id, tr_b2.album_id = alb_93.id, alb_13.id, alb_13.id

        r_lo = await s.scalar(select(Artist).where(Artist.name == "Rocket"))
        r_hi = await s.scalar(select(Artist).where(Artist.name == "ROCKET tmp"))
        assert r_lo is not None and r_hi is not None
        r_hi.name = "ROCKET"
        s.add_all([ArtistRef(ref="dz:r_lo", artist_id=r_lo.id), ArtistRef(ref="dz:r_hi", artist_id=r_hi.id)])
        cr1, cr2 = CatalogRelease(), CatalogRelease()
        s.add_all([cr1, cr2])
        await s.flush()
        s.add_all([
            CatalogReleaseRef(ref="dz:rel_lo", release_id=cr1.id, album_json={"title": "404 Utopia", "artist": "Rocket", "artists": ["Rocket"]}),
            CatalogReleaseRef(ref="dz:rel_hi", release_id=cr2.id, album_json={"title": "OMG SEASON", "artist": "ROCKET", "artists": ["ROCKET"]}),
        ])
        await s.flush()
        s.add_all([
            ArtistCatalogRelease(profile_ref="dz:r_lo", release_ref="dz:rel_lo"),
            ArtistCatalogRelease(profile_ref="dz:r_hi", release_ref="dz:rel_hi"),
        ])
        await s.flush()
        _, _, _, namesakes, _ = await scan_artists.artist_pair_signals(
            s, {r_lo.id: r_lo, r_hi.id: r_hi}, {(r_lo.id, r_hi.id), (r_hi.id, r_lo.id)},
        )
        assert (min(r_lo.id, r_hi.id), max(r_lo.id, r_hi.id)) in namesakes

    _, merged_reissue = await album_splits.reconcile_and_auto_merge(allow_auto_merge=True)
    assert merged_reissue == 1


async def test_exhausted_censored_audio_tab_and_monthly_recheck(env, monkeypatch, src_mp3):
    """Exhausted `censored_audio` cards (`checked_count >= 6` or `no_clean_found=True` without `clean_candidate`)
    move out of active `overview.total` into `overview.no_clean_audio` / `fix='no_clean_audio'`, `< 6`-candidate
    exhausted searches stamp `no_clean_found=True` instead of looping, and 30-day stale rows re-enter `process_batch`."""
    import shutil
    from datetime import timedelta

    from app import db, uncensor_audio
    from app.library.layout import library_abs
    from app.mixes import embedder
    from app.models.accounts import User
    from app.models.base import utcnow
    from app.models.library import CandidateCheck, TrackFile
    from app.models.tidy import TidyProposal
    from app.tidy import kinds, page

    t_exhausted = await _add(artist="Cleanless Artist", title="Radio Master Only", duration_s=180)
    t_few_cands = await _add(artist="Rare Artist", title="Two Sources Only", duration_s=185)
    t_has_low_clean = await _add(artist="Choice Artist", title="Has 96kbps Clean", duration_s=190)

    async with db.session_scope() as s:
        admin = await s.scalar(select(User).where(User.is_admin.is_(True)).limit(1))
        assert admin is not None
        f_ex = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_exhausted, TrackFile.main.is_(True)))
        f_few = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_few_cands, TrackFile.main.is_(True)))
        f_low = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_has_low_clean, TrackFile.main.is_(True)))
        assert f_ex is not None and f_few is not None and f_low is not None
        few_abs = library_abs(f_few.path)
        few_abs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_mp3, few_abs)

        await kinds.offer(
            s, kind="censored_audio", subject_type="track", subject_id=t_exhausted,
            was={"file_uid": f_ex.uid}, to={"action": "replace"},
            show={"file_uid": f_ex.uid, "checked_count": 6}, by="ai", sure=False,
            why="В вокальной дорожке обнаружена цензура · проверено вариантов: 6, чистой пока нет",
        )
        await kinds.offer(
            s, kind="censored_audio", subject_type="track", subject_id=t_few_cands,
            was={"file_uid": f_few.uid}, to={"action": "replace"},
            show={"file_uid": f_few.uid, "checked_count": 2}, by="ai", sure=False,
            why="В вокальной дорожке обнаружена цензура · проверено вариантов: 2, чистой пока нет",
        )
        await kinds.offer(
            s, kind="censored_audio", subject_type="track", subject_id=t_has_low_clean,
            was={"file_uid": f_low.uid}, to={"action": "replace"},
            show={
                "file_uid": f_low.uid,
                "checked_count": 7,
                "clean_candidate": {"ref": "file:soundcloud:999", "provider": "soundcloud", "quality": "AAC 96 kbps"},
            },
            by="ai", sure=False,
            why="В вокальной дорожке обнаружена цензура · найдена чистая версия (soundcloud, AAC 96 kbps)",
        )
        s.add_all([
            CandidateCheck(track_id=t_few_cands, ref="file:ytdlp:1", provider="ytdlp", title="A", artist="B", verdict="censored"),
            CandidateCheck(track_id=t_few_cands, ref="file:soundcloud:2", provider="soundcloud", title="A", artist="B", verdict="censored"),
        ])
        await s.flush()

        ov_before = await page.overview(s, admin)
        assert ov_before.no_clean_audio == 1
        active_before = await page.proposals(s, admin, tab="tracks", fix="censored_audio", offset=0, limit=20, focus=None)
        assert {p.subject_id for p in active_before} == {t_few_cands, t_has_low_clean}

    # Simulate background pass where `t_few_cands` has 0 unchecked candidates left across all providers
    class DummyClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def empty_search(*_args, **_kwargs):
        return []

    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", DummyClient)
    monkeypatch.setattr(uncensor_audio, "_search_candidates", empty_search)

    await uncensor_audio.process_batch(limit=2)

    async with db.session_scope() as s:
        admin = await s.scalar(select(User).where(User.is_admin.is_(True)).limit(1))
        assert admin is not None
        ov_after = await page.overview(s, admin)
        assert ov_after.no_clean_audio == 2
        active_after = await page.proposals(s, admin, tab="tracks", fix="censored_audio", offset=0, limit=20, focus=None)
        assert [p.subject_id for p in active_after] == [t_has_low_clean]
        hidden_after = await page.proposals(s, admin, tab="tracks", fix="no_clean_audio", offset=0, limit=20, focus=None)
        assert {p.subject_id for p in hidden_after} == {t_exhausted, t_few_cands}

        # Age `t_few_cands` past 30 days -> monthly recheck expires its old non-clean CandidateChecks!
        old_ts = utcnow() - timedelta(days=31)
        p_few = await s.scalar(select(TidyProposal).where(TidyProposal.subject_id == t_few_cands))
        assert p_few is not None and (p_few.show_json or {}).get("no_clean_found") is True
        p_few.show_json = {**(p_few.show_json or {}), "exhausted_at": old_ts.isoformat()}
        for chk in await s.scalars(select(CandidateCheck).where(CandidateCheck.track_id == t_few_cands)):
            chk.checked_at = old_ts

    await uncensor_audio.process_batch(limit=2)

    async with db.session_scope() as s:
        rem_checks = list(await s.scalars(select(CandidateCheck).where(CandidateCheck.track_id == t_few_cands)))
        assert rem_checks == []
