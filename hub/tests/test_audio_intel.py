"""Tests for Blocks B, C, and D: BPM/Key extraction, extended MuQ-MuLan context tags, GPU vocal sync
(instrumental detection, Whisper lyrics, plain->word alignment, wrong_lyrics, censored_audio), and lyrics similarity."""

from __future__ import annotations


def test_moods_extended_contexts_and_instrumental():
    from app.moods import is_likely_instrumental, pick_audio_contexts

    assert pick_audio_contexts({"Акустика": 1.5, "Концерт": 0.4}) == ["Акустика"]
    assert pick_audio_contexts({"Акустика": 1.4, "Концерт": 1.6}) == ["Акустика", "Концерт"]
    assert is_likely_instrumental({"_instrumental": 1.4, "_vocal": -0.2}) is True
    assert is_likely_instrumental({"_instrumental": 1.2, "_vocal": 0.9}) is False


async def test_audio_features_extract_batch(hub_env, monkeypatch):
    from app import audio_features, db
    from app.mixes import embedder
    from app.models.library import Track, TrackFile

    class FakeEmbedder:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def features(self, items):
            return embedder.FeaturesResult(
                results={items[0]["key"]: embedder.AudioFeature(bpm=128, musical_key="Am")},
                failed=[],
            )

    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", FakeEmbedder)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            t = Track(artist="DJ", title="Pulse", fingerprint="dj|pulse")
            s.add(t)
            await s.flush()
            f = TrackFile(track_id=t.id, path="dj/pulse.mp3", uid="uid-feat-1", main=True)
            s.add(f)
            await s.flush()
            fid = f.id

        n = await audio_features.extract_batch(limit=10)
        assert n == 1

        async with db.session_scope() as s:
            row = await s.get(TrackFile, fid)
            assert row is not None
            assert row.bpm == 128 and row.musical_key == "Am" and row.features_checked_at is not None
    finally:
        await db.dispose()


async def test_vocal_pipeline_plain_to_word_wrong_lyrics_and_censor_hits(hub_env):
    from sqlalchemy import select

    from app import db, vocal
    from app.mixes import embedder
    from app.models.library import Track, TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal

    class FakeClient(embedder.EmbedderClient):
        def __init__(self, responses: dict[str, embedder.VocalAnalysis]):
            self.responses = responses

        async def analyze_vocal(self, path: str, **_kwargs) -> embedder.VocalAnalysis:
            return self.responses[path]

    db.init_engine()
    try:
        async with db.session_scope() as s:
            t_inst = Track(artist="A", title="Instrumental", fingerprint="a|instrumental")
            t_plain = Track(artist="B", title="Plain Song", fingerprint="b|plain song")
            t_bad_lyr = Track(artist="C", title="Wrong Text", fingerprint="c|wrong text")
            s.add_all([t_inst, t_plain, t_bad_lyr])
            await s.flush()
            f_inst = TrackFile(track_id=t_inst.id, path="inst.mp3", uid="uid-v-1", main=True)
            f_plain = TrackFile(track_id=t_plain.id, path="plain.mp3", uid="uid-v-2", main=True)
            f_bad = TrackFile(track_id=t_bad_lyr.id, path="bad.mp3", uid="uid-v-3", main=True)
            s.add_all([f_inst, f_plain, f_bad])
            s.add(Lyrics(track_id=t_plain.id, kind="plain", source="lrclib", plain="line one\nline two",
                         search_text="line one\nline two"))
            s.add(Lyrics(track_id=t_bad_lyr.id, kind="plain", source="lrclib", plain="totally unrelated text",
                         search_text="totally unrelated text"))
            await s.flush()

            fake_words = [embedder.VocalWord(w=f"word{i}", start_ms=i * 300, end_ms=i * 300 + 250) for i in range(24)]
            client = FakeClient({
                "inst.mp3": embedder.VocalAnalysis(vocal_ratio=0.01, words=[]),
                "plain.mp3": embedder.VocalAnalysis(
                    vocal_ratio=0.45,
                    language="en",
                    words=fake_words[:4],
                    match_ratio=0.92,
                    aligned_lines=[
                        {"t": 500, "text": "line one", "words": [{"t": 500, "end": 800, "text": "line"}, {"t": 850, "end": 1100, "text": "one"}]},
                        {"t": 2000, "text": "line two", "words": [{"t": 2000, "end": 2300, "text": "line"}, {"t": 2350, "end": 2600, "text": "two"}]},
                    ],
                    censor_hits=[embedder.VocalCensorHit(at_ms=1500, end_ms=1900, word="fuck", kind="mute", confidence=0.88)],
                ),
                "bad.mp3": embedder.VocalAnalysis(
                    vocal_ratio=0.52,
                    language="en",
                    words=fake_words,
                    match_ratio=0.08,
                ),
            })

            await vocal.analyze_track_file(s, t_inst, f_inst, client=client)
            await vocal.analyze_track_file(s, t_plain, f_plain, client=client)
            await vocal.analyze_track_file(s, t_bad_lyr, f_bad, client=client)

            # 1. Instrumental marked as instrumental
            l_inst = await s.get(Lyrics, t_inst.id)
            assert l_inst is not None and l_inst.kind == "none" and l_inst.source == "instrumental"

            # 2. Plain lyrics upgraded to word-level karaoke + audio censor proposal created
            l_plain = await s.get(Lyrics, t_plain.id)
            assert l_plain is not None and l_plain.kind == "word" and l_plain.source == "aligned"
            cens = list((await s.execute(select(TidyProposal).where(TidyProposal.kind == "censored_audio"))).scalars())
            assert len(cens) == 1 and cens[0].subject_id == t_plain.id

            # 3. Mismatched lyrics created a wrong_lyrics proposal
            wrong = list((await s.execute(select(TidyProposal).where(TidyProposal.kind == "wrong_lyrics"))).scalars())
            assert len(wrong) == 1 and wrong[0].subject_id == t_bad_lyr.id

            # Analysis rows cached by file_uid
            cached = await s.get(TrackAudioAnalysis, "uid-v-2")
            assert cached is not None and len(cached.censor_hits_json) == 1
    finally:
        await db.dispose()


async def test_lyrics_similarity_and_fuzzy_search(hub_env):
    from app import db
    from app.lyrics import similarity
    from app.models.library import Track
    from app.models.lyrics import Lyrics

    text_orig = (
        "дождь стучит по крышам темного города ночью\n"
        "поезд уходит далеко за горизонт без нас\n"
        "мы стоим на перроне и смотрим вслед огням\n"
        "тихий ветер уносит последние слова любви\n"
        "завтра наступит новый день и солнце взойдет\n"
    )
    text_cover = text_orig + "акустическая концовка без лишних слов\n"
    text_other = (
        "bright neon lights flashing across the midnight highway\n"
        "dancing till morning with electric guitars playing loud\n"
        "never looking back at yesterday shadows anymore\n"
    )

    db.init_engine()
    try:
        async with db.session_scope() as s:
            t1 = Track(artist="Band A", title="Ночной поезд", fingerprint="band a|ночной поезд")
            t2 = Track(artist="Singer B", title="Night Train (Cover)", fingerprint="singer b|night train")
            t3 = Track(artist="Synth C", title="Neon Drive", fingerprint="synth c|neon drive")
            s.add_all([t1, t2, t3])
            await s.flush()
            s.add_all([
                Lyrics(track_id=t1.id, kind="plain", plain=text_orig, search_text=text_orig.casefold()),
                Lyrics(track_id=t2.id, kind="plain", plain=text_cover, search_text=text_cover.casefold()),
                Lyrics(track_id=t3.id, kind="plain", plain=text_other, search_text=text_other.casefold()),
            ])
            await s.flush()

            sim = await similarity.similar_tracks(s, t1.id)
            assert len(sim) == 1 and sim[0].track_id == t2.id and sim[0].kind == "same_lyrics"

            twins = await similarity.find_lyric_twin_pairs(s)
            assert len(twins) == 1 and {twins[0][0], twins[0][1]} == {t1.id, t2.id}

            hits = await similarity.fuzzy_search(s, "поезд уходит горизонт дождь")
            assert hits and hits[0].track_id in {t1.id, t2.id}
            assert "поезд" in hits[0].snippet.casefold()
    finally:
        await db.dispose()


async def test_audio_status_snapshot_and_live_states(hub_env, monkeypatch):
    from app import db
    from app.mixes import embedder
    from app.models.base import utcnow
    from app.models.library import Track, TrackAudioAnalysis, TrackFile
    from app.tidy import audio_status

    monkeypatch.setattr(embedder, "configured", lambda: True)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            now = utcnow()
            t1 = Track(artist="Daft Punk", title="One More Time", fingerprint="daft punk|one more time", moods_checked_at=now)
            t2 = Track(artist="Frou Frou", title="Let Go", fingerprint="frou frou|let go")
            s.add_all([t1, t2])
            await s.flush()
            f1 = TrackFile(track_id=t1.id, path="dp.mp3", uid="uid-st-1", main=True, bpm=123, musical_key="D")
            f2 = TrackFile(track_id=t2.id, path="ff.mp3", uid="uid-st-2", main=True)
            s.add_all([f1, f2])
            await s.flush()
            s.add(TrackAudioAnalysis(file_uid="uid-st-1", track_id=t1.id, vocal_ratio=0.4, checked_at=now))
            await s.flush()

        await audio_status.set_live("working", artist="Frou Frou", title="Let Go")
        async with db.session_scope() as s:
            snap = await audio_status.snapshot(s)
            assert snap.enabled is True
            assert snap.state == "working"
            assert snap.current_artist == "Frou Frou" and snap.current_title == "Let Go"
            assert (snap.total_files, snap.vocal_done, snap.moods_done, snap.bpm_done) == (2, 1, 1, 1)

        await audio_status.set_live("paused_gpu", note="Игра на GPU")
        async with db.session_scope() as s:
            snap2 = await audio_status.snapshot(s)
            assert snap2.state == "paused_gpu" and snap2.note == "Игра на GPU"
    finally:
        await db.dispose()
