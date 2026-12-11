"""Tests for GPU vocal karaoke upgrade (`synced` -> `word`) and broken/shifted timing repair with audit history."""

from __future__ import annotations

from sqlalchemy import select

from app.db import session_scope
from app.lyrics import archive
from app.mixes.embedder import VocalAnalysis, VocalWord
from app.models.library import LibraryEvent, Track, TrackFile
from app.models.lyrics import Lyrics, LyricsVariant
from app.models.tidy import TidyProposal
from app.vocal import apply_vocal_result, is_intentional_cut, prepare_vocal_request
from tests.test_plays import env as env  # pytest fixture

_ALIGNED = [
    {"t": 1000, "text": "hello world", "words": [{"t": 1000, "end": 1400, "text": "hello "}, {"t": 1450, "end": 1900, "text": "world"}]},
    {"t": 3000, "text": "singing loud", "words": [{"t": 3000, "end": 3500, "text": "singing "}, {"t": 3550, "end": 4100, "text": "loud"}]},
]
_WORDS = [
    VocalWord(w="hello", start_ms=1000, end_ms=1400),
    VocalWord(w="world", start_ms=1450, end_ms=1900),
    VocalWord(w="singing", start_ms=3000, end_ms=3500),
    VocalWord(w="loud", start_ms=3550, end_ms=4100),
]


async def _make_track_with_lyrics(s, *, idx: int, kind: str, source: str, pinned: bool = False, offset_ms: int = 0):
    track = Track(title=f"Song {idx}", artist="Tester", fingerprint=f"tester|song {idx}")
    s.add(track)
    await s.flush()
    tf = TrackFile(track_id=track.id, uid=f"uid-vocal-{idx}", path=f"Tester/Song {idx}.mp3", main=True)
    s.add(tf)
    lines = [{"t": 1000, "text": "hello world"}, {"t": 3000, "text": "singing loud"}] if kind != "plain" else None
    variant = await archive.keep(s, track.id, source, kind, lines, "hello world\nsinging loud")
    lyr = Lyrics(track_id=track.id, kind="none", pinned=pinned, offset_ms=offset_ms)
    s.add(lyr)
    await s.flush()
    archive.activate(lyr, variant)
    lyr.offset_ms = offset_ms
    lyr.pinned = pinned
    await s.flush()
    return track, tf, lyr, variant


async def test_synced_upgrade_word_offset_drift_repair_and_pinned(env):
    async with session_scope() as s:
        # 1. Line-only synced -> upgraded to word-level `aligned`, original kept via parent_id, audited.
        t1, f1, l1, orig1 = await _make_track_with_lyrics(s, idx=1, kind="synced", source="lrclib", offset_ms=500)
        req1 = await prepare_vocal_request(s, t1, f1)
        await apply_vocal_result(
            s, t1, f1, req1,
            VocalAnalysis(
                vocal_ratio=0.4, language="en", words=_WORDS, match_ratio=0.92,
                suggested_offset_ms=100, offset_iqr_ms=80, forced_aligned=True, aligned_lines=_ALIGNED,
            ),
        )
        assert l1.kind == "word"
        assert l1.source == "aligned"
        assert l1.offset_ms == 0
        aligned_v1 = await s.get(LyricsVariant, l1.variant_id)
        assert aligned_v1 is not None and aligned_v1.parent_id == orig1.id

        # 2. Word-level from service with constant shift -> calibrates offset_ms without replacing variant.
        t2, f2, l2, orig2 = await _make_track_with_lyrics(s, idx=2, kind="word", source="lrclib")
        req2 = await prepare_vocal_request(s, t2, f2)
        await apply_vocal_result(
            s, t2, f2, req2,
            VocalAnalysis(
                vocal_ratio=0.4, language="en", words=_WORDS, match_ratio=0.95,
                suggested_offset_ms=1800, offset_iqr_ms=120, forced_aligned=True, aligned_lines=_ALIGNED,
            ),
        )
        assert l2.source == "lrclib"
        assert l2.variant_id == orig2.id
        assert l2.offset_ms == 1800

        # 3. Word-level from service with drifting/broken timings (high IQR) -> replaced by `aligned`.
        t3, f3, l3, orig3 = await _make_track_with_lyrics(s, idx=3, kind="word", source="netease")
        req3 = await prepare_vocal_request(s, t3, f3)
        await apply_vocal_result(
            s, t3, f3, req3,
            VocalAnalysis(
                vocal_ratio=0.4, language="en", words=_WORDS, match_ratio=0.9,
                suggested_offset_ms=900, offset_iqr_ms=2600, forced_aligned=True, aligned_lines=_ALIGNED,
            ),
        )
        assert l3.source == "aligned"
        assert l3.offset_ms == 0
        aligned_v3 = await s.get(LyricsVariant, l3.variant_id)
        assert aligned_v3 is not None and aligned_v3.parent_id == orig3.id

        # 4. Pinned synced lyrics -> never overwritten or shifted.
        t4, f4, l4, orig4 = await _make_track_with_lyrics(s, idx=4, kind="synced", source="lrclib", pinned=True)
        req4 = await prepare_vocal_request(s, t4, f4)
        await apply_vocal_result(
            s, t4, f4, req4,
            VocalAnalysis(
                vocal_ratio=0.4, language="en", words=_WORDS, match_ratio=0.95,
                suggested_offset_ms=2000, offset_iqr_ms=3000, forced_aligned=True, aligned_lines=_ALIGNED,
            ),
        )
        assert l4.variant_id == orig4.id
        assert l4.source == "lrclib"
        assert l4.offset_ms == 0

        # Verify library_events recorded AI actions for t1, t2, t3 and nothing for t4.
        events = (await s.scalars(
            select(LibraryEvent).where(LibraryEvent.entity_id.in_([t1.id, t2.id, t3.id, t4.id]))
        )).all()
        by_track = {e.entity_id: e for e in events}
        assert by_track[t1.id].kind == "lyrics.updated"
        assert by_track[t1.id].actor_kind == "ai"
        assert by_track[t2.id].kind == "lyrics.offset"
        assert by_track[t3.id].kind == "lyrics.updated"
        assert t4.id not in by_track


async def test_trimmed_cut_trims_lyrics_and_flags_unlabeled_truncated_audio(env):
    assert is_intentional_cut("Sir, This Is A Cut Throat Fashion (cut)") is True
    assert is_intentional_cut("Opening Song (TV Size)") is True
    assert is_intentional_cut("Normal Track", version="Radio Edit") is True
    assert is_intentional_cut("Normal Track") is False

    async with session_scope() as s:
        # 1. Intentionally labeled `(cut)` track -> lyrics trimmed & aligned, NO `truncated_audio` proposal.
        t_cut = Track(
            title="Sir, This Is A Cut Throat Fashion (cut)",
            artist="Her Words Kill",
            version="cut",
            fingerprint="hwk|cutthroat-cut",
        )
        s.add(t_cut)
        await s.flush()
        f_cut = TrackFile(track_id=t_cut.id, uid="uid-cut-1", path="HWK/cut.mp3", main=True)
        s.add(f_cut)
        orig_cut = await archive.keep(s, t_cut.id, "ovh", "plain", None, "full lyrics\n" * 21)
        l_cut = Lyrics(track_id=t_cut.id, kind="none")
        s.add(l_cut)
        await s.flush()
        archive.activate(l_cut, orig_cut)
        req_cut = await prepare_vocal_request(s, t_cut, f_cut)
        await apply_vocal_result(
            s, t_cut, f_cut, req_cut,
            VocalAnalysis(
                vocal_ratio=0.36, language="en", words=_WORDS, match_ratio=0.72,
                forced_aligned=True, trimmed=True, total_lines=21, kept_lines=10,
                trimmed_start_lines=6, trimmed_end_lines=5, aligned_lines=_ALIGNED,
            ),
        )
        assert l_cut.kind == "word"
        assert l_cut.source == "aligned"
        v_cut = await s.get(LyricsVariant, l_cut.variant_id)
        assert v_cut is not None and v_cut.parent_id == orig_cut.id
        assert (v_cut.details or {}).get("trimmed") is True

        # 2. Normal track WITHOUT cut/edit label -> lyrics trimmed AND `truncated_audio` proposal offered.
        t_norm = Track(title="Full Song Name", artist="Some Band", fingerprint="band|full-song")
        s.add(t_norm)
        await s.flush()
        f_norm = TrackFile(track_id=t_norm.id, uid="uid-trunc-2", path="Band/full.mp3", main=True)
        s.add(f_norm)
        orig_norm = await archive.keep(s, t_norm.id, "lrclib", "word", _ALIGNED, "hello world\nsinging loud")
        l_norm = Lyrics(track_id=t_norm.id, kind="none")
        s.add(l_norm)
        await s.flush()
        archive.activate(l_norm, orig_norm)
        req_norm = await prepare_vocal_request(s, t_norm, f_norm)
        await apply_vocal_result(
            s, t_norm, f_norm, req_norm,
            VocalAnalysis(
                vocal_ratio=0.41, language="en", words=_WORDS, match_ratio=0.80,
                forced_aligned=True, trimmed=True, total_lines=20, kept_lines=9,
                trimmed_start_lines=0, trimmed_end_lines=11, aligned_lines=_ALIGNED,
            ),
        )
        assert l_norm.source == "aligned"

        props = (await s.scalars(
            select(TidyProposal).where(
                TidyProposal.kind == "truncated_audio",
                TidyProposal.subject_id.in_([t_cut.id, t_norm.id]),
            )
        )).all()
        assert len(props) == 1
        assert props[0].subject_id == t_norm.id
        assert props[0].show_json["kept_lines"] == 9
        assert props[0].show_json["total_lines"] == 20
        assert "обрезан конец" in props[0].why


async def test_manual_lyrics_aligns_while_staying_pinned_and_skips_wrong_lyrics(env):
    async with session_scope() as s:
        # 1. Manual plain lyrics (pinned=True) with 0.42 match -> upgraded to word-level `aligned`, stays pinned!
        t1, f1, l1, orig1 = await _make_track_with_lyrics(
            s, idx=101, kind="plain", source=archive.MANUAL_SOURCE, pinned=True,
        )
        req1 = await prepare_vocal_request(s, t1, f1)
        await apply_vocal_result(
            s, t1, f1, req1,
            VocalAnalysis(
                vocal_ratio=0.55, language="ru", words=_WORDS, match_ratio=0.42,
                forced_aligned=True, aligned_lines=_ALIGNED,
            ),
        )
        assert l1.kind == "word"
        assert l1.source == "aligned"
        assert l1.pinned is True
        aligned_v = await s.get(LyricsVariant, l1.variant_id)
        assert aligned_v is not None and aligned_v.parent_id == orig1.id

        # 2. Manual lyrics with very low Whisper match -> kept intact, NO `wrong_lyrics` proposal created.
        t2, f2, l2, orig2 = await _make_track_with_lyrics(
            s, idx=102, kind="plain", source=archive.MANUAL_SOURCE, pinned=True,
        )
        req2 = await prepare_vocal_request(s, t2, f2)
        await apply_vocal_result(
            s, t2, f2, req2,
            VocalAnalysis(
                vocal_ratio=0.5, language="en", words=_WORDS, match_ratio=0.05,
                forced_aligned=False, aligned_lines=[],
            ),
        )
        assert l2.variant_id == orig2.id
        assert l2.source == archive.MANUAL_SOURCE
        wrong_props = (await s.scalars(
            select(TidyProposal).where(TidyProposal.kind == "wrong_lyrics", TidyProposal.subject_id == t2.id)
        )).all()
        assert wrong_props == []
