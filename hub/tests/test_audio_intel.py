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


async def test_audio_features_ensure_algo_version_resets_once_and_is_idempotent(hub_env):
    from app import audio_features, db
    from app.models.base import utcnow
    from app.models.library import Track, TrackFile
    from app.models.system import AppSetting

    db.init_engine()
    try:
        async with db.session_scope() as s:
            t1 = Track(artist="A", title="Old Algo", fingerprint="a|old algo")
            t2 = Track(artist="B", title="Unchecked", fingerprint="b|unchecked")
            s.add_all([t1, t2])
            await s.flush()
            f1 = TrackFile(
                track_id=t1.id, path="a/old.mp3", uid="uid-algo-1", main=True,
                bpm=120, musical_key="Dm", features_checked_at=utcnow(),
            )
            f2 = TrackFile(track_id=t2.id, path="b/new.mp3", uid="uid-algo-2", main=True)
            s.add_all([f1, f2])
            await s.flush()
            f1_id = f1.id

        reset_first = await audio_features.ensure_algo_version()
        assert reset_first == 1

        async with db.session_scope() as s:
            refreshed = await s.get(TrackFile, f1_id)
            assert refreshed is not None
            assert refreshed.bpm is None
            assert refreshed.musical_key is None
            assert refreshed.features_checked_at is None
            setting = await s.get(AppSetting, audio_features.ALGO_SETTING_KEY)
            assert setting is not None
            assert setting.value_json.get("version") == audio_features.FEATURES_ALGO_VERSION

        # Second call is a no-op returning 0 (and does not touch newly extracted values).
        async with db.session_scope() as s:
            refreshed = await s.get(TrackFile, f1_id)
            assert refreshed is not None
            refreshed.bpm = 128
            refreshed.musical_key = "Am"
            refreshed.features_checked_at = utcnow()

        assert await audio_features.ensure_algo_version() == 0

        async with db.session_scope() as s:
            kept = await s.get(TrackFile, f1_id)
            assert kept is not None and kept.bpm == 128 and kept.musical_key == "Am"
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

            # Verify LSH-backed similar_tracks AFTER signatures are synced, plus `ё -> е` and 1-word typo fallback
            sim_after_lsh = await similarity.similar_tracks(s, t1.id)
            assert len(sim_after_lsh) == 1 and sim_after_lsh[0].track_id == t2.id
            hits_yo = await similarity.fuzzy_search(s, "солнце взойдёт новый день")
            assert hits_yo and hits_yo[0].track_id in {t1.id, t2.id}
            hits_typo = await similarity.fuzzy_search(s, "акустическя")
            assert hits_typo and hits_typo[0].track_id == t2.id
            assert await similarity.fuzzy_search(s, "я") == []
            assert await similarity.fuzzy_search(s, "zzzzqqqqxxxx") == []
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


def test_vocal_match_partial_cjk_hallucinations_and_wrong():
    from app.tidy import vocal_match

    # Partial Russian match ("Луч" case: Whisper captured 2 verses out of many) -> same!
    luch_lyrics = [
        "Где ты, мой посланник солнечных миров",
        "Расскажи мне тайну самых светлых снов",
        "Отзовись скорее, слышишь, я кричу",
        "Ждать я не умею, не хочу",
        "Вечную разлуку верить не хочу",
        "Протяни мне руку как к лучу",
        "Ещё длинный куплет которого нет в расшифровке совсем и снова припев",
        "И ещё один куплет и повторение финала песни много раз подряд",
    ]
    luch_whisper = [
        "Субтитры сделал DimaTorzok",
        "Где ты мой посланник солнечных миров",
        "Расскажи мне тайну самых светлых снов",
        "Отзовись скорее слышишь я кричу Ждать я не умею не хочу",
    ]
    bucket, score = vocal_match.classify_match(luch_lyrics, luch_whisper)
    assert bucket == "same" and score >= 0.7

    # Space-less Japanese lyrics vs space-separated Whisper CJK tokens -> same!
    jp_lyrics = ["想いは輝き", "涙の跡乾いたら", "そっと迎えに行くよ", "ときに些細なすれ違いで"]
    jp_whisper = ["ご 視 聴 ありがとうございました", "思 い は 輝 き 涙 の 跡 乾 い た ら そ っ と 迎 え に 行 く よ"]
    bucket_jp, score_jp = vocal_match.classify_match(jp_lyrics, jp_whisper)
    assert bucket_jp == "same" and score_jp >= 0.6

    # Whisper hallucination / repetition loop -> unusable (must never raise wrong_lyrics!)
    bucket_noise, _ = vocal_match.classify_match(
        ["Some real song lyrics with many different words"],
        ["Субтитры создавал DimaTorzok", "Thank you Thank you Thank you Thank you"],
    )
    assert bucket_noise == "unusable"

    # Cross-script CJK (Romaji or wrong-language vs Japanese) -> grey zone for LLM arbiter
    bucket_xs, _ = vocal_match.classify_match(
        ["言えないことばかり増えてくから", "後悔多めの今日の数", "どうか触れちゃうなら抱きしめて"],
        ["I didn't ask for much I just wanted to feel your touch when your eyes met mine"],
    )
    assert bucket_xs == "grey"

    # Clear placeholder lyrics vs real same-script song -> wrong
    bucket_wrong, score_wrong = vocal_match.classify_match(
        ["EM BREVE"],
        ["Esse e meu mano original chegando na pista cantando sem parar toda a noite inteira"],
    )
    assert bucket_wrong == "wrong" and score_wrong < 0.14


async def test_reconcile_wrong_lyrics_drops_false_and_arbitrates_grey(hub_env, monkeypatch):
    from sqlalchemy import select

    from app import db
    from app.models.library import Track, TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import ai, kinds, vocal_match

    db.init_engine()
    try:
        async with db.session_scope() as s:
            # 1. False open proposal (partial Russian match like "Луч") -> dropped by Stage 1 math
            t_same = Track(artist="Жанна Агузарова", title="Луч", fingerprint="жанна агузарова|луч")
            # 2. Grey open proposal cleared by LLM as same song -> dropped by Stage 2 AI
            t_grey_ok = Track(artist="Phonk Artist", title="Night Drive", fingerprint="phonk artist|night drive")
            # 3. Grey open proposal confirmed by LLM as different song -> kept with updated AI explanation
            t_grey_bad = Track(artist="Mimi", title="gyutte", fingerprint="mimi|gyutte")
            s.add_all([t_same, t_grey_ok, t_grey_bad])
            await s.flush()
            for idx, t in enumerate((t_same, t_grey_ok, t_grey_bad), 1):
                s.add(TrackFile(track_id=t.id, path=f"t{idx}.mp3", uid=f"uid-rec-{idx}", main=True))
            await s.flush()
            s.add(Lyrics(
                track_id=t_same.id, kind="plain", source="lrclib",
                plain="Где ты мой посланник солнечных миров\nРасскажи мне тайну самых светлых снов\nОтзовись скорее слышишь я кричу\nДолгий куплет и финал песни",
            ))
            s.add(Lyrics(
                track_id=t_grey_ok.id, kind="plain", source="lrclib",
                plain="Driving fast through midnight neon shadows\nKeep my engine roaring down the highway tonight\nNever looking back at yesterday",
            ))
            s.add(Lyrics(
                track_id=t_grey_bad.id, kind="plain", source="lrclib",
                plain="言えないことばかり増えてくから\n後悔多めの今日の数\nどうか触れちゃうなら抱きしめて",
            ))
            s.add(TrackAudioAnalysis(
                file_uid="uid-rec-1", track_id=t_same.id, vocal_ratio=0.4, lyrics_match_ratio=0.22,
                transcript_json=[
                    {"t": 0, "text": "Где ты мой посланник солнечных миров Расскажи мне тайну самых светлых снов Отзовись скорее"},
                ],
            ))
            s.add(TrackAudioAnalysis(
                file_uid="uid-rec-2", track_id=t_grey_ok.id, vocal_ratio=0.35, lyrics_match_ratio=0.18,
                transcript_json=[
                    {"t": 0, "text": "Driving through bright shadows engine burning on highway maybe looking for tomorrow something else"},
                ],
            ))
            s.add(TrackAudioAnalysis(
                file_uid="uid-rec-3", track_id=t_grey_bad.id, vocal_ratio=0.6, lyrics_match_ratio=0.0,
                transcript_json=[
                    {"t": 0, "text": "I didn't ask for much I just wanted to feel your touch when your eyes met mine tonight"},
                ],
            ))
            await s.flush()
            for t in (t_same, t_grey_ok, t_grey_bad):
                await kinds.offer(
                    s, kind="wrong_lyrics", subject_type="track", subject_id=t.id,
                    was={"hash": "h"}, to={"variant_id": 1}, show={"title": t.title},
                    by="rule", sure=False, why="old rule",
                )

            asked_ids: list[int] = []

            async def fake_ask(_s, _budget, task, questions):
                assert task == "vocal_lyrics"
                asked_ids.extend(q["id"] for q in questions)
                await ai.mark_asked(_s, task, questions)
                return [
                    {"id": t_grey_bad.id, "verdict": "wrong_song", "sure": False, "why": "В файле английский текст, а в базе японский"},
                ]

            monkeypatch.setattr(ai, "ask", fake_ask)
            created, dropped = await vocal_match.reconcile_wrong_lyrics(s, ai.Budget(0.0, 1.0))
            assert created == 0
            assert dropped == 2
            assert set(asked_ids) == {t_grey_ok.id, t_grey_bad.id}

            remaining = list((await s.execute(select(TidyProposal).where(TidyProposal.kind == "wrong_lyrics"))).scalars())
            assert len(remaining) == 1
            assert remaining[0].subject_id == t_grey_bad.id
            assert remaining[0].by == "ai"
            assert "японский" in remaining[0].why
    finally:
        await db.dispose()


async def test_uncensor_audio_records_candidate_checks_and_auto_replaces(hub_env, monkeypatch, tmp_path):
    """Auto-hunter evaluates candidates, saves verdicts in `candidate_checks`, deletes temp files, and auto-replaces
    on a verified clean match while moving the old censored file to `.trash`."""
    from sqlalchemy import select

    from app import db, uncensor_audio
    from app.library import probe, upgrade
    from app.library.layout import library_abs
    from app.mixes import embedder
    from app.models.accounts import User
    from app.models.library import Track, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.providers.base import Candidate, file_ref
    from app.security import encrypt
    from app.services import svc
    from app.tidy import kinds

    db.init_engine()
    try:
        async with db.session_scope() as s:
            admin = User(nd_username="admin", nd_password_enc=encrypt("x"), is_admin=True)
            s.add(admin)
            t = Track(artist="Artist", title="Разлука", duration_s=180, fingerprint="artist|разлука", explicit=True)
            s.add(t)
            await s.flush()
            rel = "Artist/Разлука.mp3"
            abs_p = library_abs(rel)
            abs_p.parent.mkdir(parents=True, exist_ok=True)
            abs_p.write_bytes(b"FAKE-OLD-AUDIO")
            f = TrackFile(track_id=t.id, path=rel, uid="uid-cens-1", codec="mp3", bitrate_kbps=320, main=True)
            s.add(f)
            s.add(Lyrics(track_id=t.id, kind="plain", source="lrclib", plain="слово мат текст песня строка еще"))
            await s.flush()
            await kinds.offer(
                s, kind="censored_audio", subject_type="track", subject_id=t.id,
                was={"file_uid": f.uid}, to={"action": "replace"}, show={"title": t.title},
                by="rule", sure=False, why="В вокальной дорожке обнаружена цензура: 0:42 («мат», тишина)",
            )
            prop = (await s.execute(select(TidyProposal).where(TidyProposal.kind == "censored_audio"))).scalar_one()
            prop_id, track_id = prop.id, t.id

        c_wrong = Candidate(provider="soundcloud", provider_id="wrong1", artist="Artist", title="Разлука", duration_s=180, page_url="https://sc/w")
        c_cens = Candidate(provider="soundcloud", provider_id="cens1", artist="Artist", title="Разлука", duration_s=180, page_url="https://sc/c")
        c_clean = Candidate(provider="soundcloud", provider_id="clean1", artist="Artist", title="Разлука", duration_s=180, page_url="https://sc/ok")

        class FakeProvider:
            name = "soundcloud"

            async def search(self, _q, limit=10):
                return [c_wrong, c_cens, c_clean][:limit]

            async def fetch(self, c, dest_dir, on_progress=None):
                p = dest_dir / f"{c.provider_id}.mp3"
                p.write_bytes(f"AUDIO-{c.provider_id}".encode())
                return p

        class FakeClient(embedder.EmbedderClient):
            def __init__(self):
                pass

            async def analyze_vocal_bytes(self, data: bytes, **_kwargs) -> embedder.VocalAnalysis:
                if b"cens1" in data:
                    return embedder.VocalAnalysis(
                        vocal_ratio=0.45,
                        language="ru",
                        words=[embedder.VocalWord(w=w, start_ms=i * 200, end_ms=i * 200 + 180)
                               for i, w in enumerate(["слово", "мат", "текст", "песня", "строка", "еще"] * 3)],
                        match_ratio=0.9,
                        censor_hits=[embedder.VocalCensorHit(at_ms=42000, end_ms=42400, word="мат", kind="mute", confidence=0.92)],
                    )
                return embedder.VocalAnalysis(
                    vocal_ratio=0.45,
                    language="ru",
                    words=[embedder.VocalWord(w=w, start_ms=i * 200, end_ms=i * 200 + 180)
                           for i, w in enumerate(["слово", "мат", "текст", "песня", "строка", "еще"] * 3)],
                    match_ratio=0.95,
                    censor_hits=[],
                )

        async def fake_probe(_path):
            return probe.ProbeInfo(codec="mp3", bitrate_kbps=320, duration_s=180.0, sample_rate=44100, channels=2)

        async def fake_likeness(_mine, other):
            return 0.25 if "wrong1" in other.name else 0.96

        replaced_calls: list[dict[str, object]] = []

        async def fake_take_picked(s, user_id, track, path, **kwargs):
            replaced_calls.append({"track_id": track.id, "provider": kwargs.get("provider"), "note": kwargs.get("note")})
            return None

        monkeypatch.setattr(svc, "reupload_providers", lambda: [FakeProvider()])
        monkeypatch.setattr(svc, "providers", {"soundcloud": FakeProvider()})
        monkeypatch.setattr(probe, "probe", fake_probe)
        monkeypatch.setattr(uncensor_audio, "_likeness", fake_likeness)
        monkeypatch.setattr(upgrade, "take_picked", fake_take_picked)

        checked, replaced = await uncensor_audio.check_track_proposal(prop_id, client=FakeClient())
        assert checked == 3
        assert replaced is True
        assert len(replaced_calls) == 1 and replaced_calls[0]["provider"] == "soundcloud"

        async with db.session_scope() as s:
            rows = {c.ref: c for c in await uncensor_audio.checks_for_track(s, track_id)}
            assert rows[file_ref("soundcloud", "wrong1")].verdict == "wrong_audio"
            assert rows[file_ref("soundcloud", "cens1")].verdict == "censored"
            assert rows[file_ref("soundcloud", "cens1")].censor_count == 1
            assert rows[file_ref("soundcloud", "clean1")].verdict == "clean"
            prop = await s.get(TidyProposal, prop_id)
            assert prop is not None and prop.state == "accepted" and prop.auto is True
    finally:
        await db.dispose()


async def test_vocal_process_batch_skips_missing_files_and_404(hub_env, monkeypatch):
    from app import db, vocal
    from app.library.layout import library_abs
    from app.mixes import embedder
    from app.models.library import Track, TrackAudioAnalysis, TrackFile

    called_paths: list[str] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def analyze_vocal(self, path: str, **_kwargs) -> embedder.VocalAnalysis:
            called_paths.append(path)
            if path == "vanished.mp3":
                raise embedder.EmbedderDown("/vocal/analyze: HTTP 404: audio file not found", status_code=404)
            return embedder.VocalAnalysis(vocal_ratio=0.5, language="en", words=[])

    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", FakeClient)

    db.init_engine()
    try:
        async with db.session_scope() as s:
            t_miss = Track(artist="A", title="Missing", fingerprint="a|missing")
            t_404 = Track(artist="B", title="Vanished", fingerprint="b|vanished")
            t_ok = Track(artist="C", title="Present", fingerprint="c|present")
            s.add_all([t_miss, t_404, t_ok])
            await s.flush()
            s.add_all([
                TrackFile(track_id=t_miss.id, path="missing.mp3", uid="uid-m-1", main=True),
                TrackFile(track_id=t_404.id, path="vanished.mp3", uid="uid-m-2", main=True),
                TrackFile(track_id=t_ok.id, path="present.mp3", uid="uid-m-3", main=True),
            ])
            await s.flush()

        for rel in ("vanished.mp3", "present.mp3"):
            p = library_abs(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"AUDIO")

        processed = await vocal.process_batch(limit=16)
        assert processed == 3
        assert "missing.mp3" not in called_paths
        assert set(called_paths) == {"vanished.mp3", "present.mp3"}

        async with db.session_scope() as s:
            r_miss = await s.get(TrackAudioAnalysis, "uid-m-1")
            r_404 = await s.get(TrackAudioAnalysis, "uid-m-2")
            r_ok = await s.get(TrackAudioAnalysis, "uid-m-3")
            assert r_miss is not None and r_miss.vocal_ratio is None
            assert r_404 is not None and r_404.vocal_ratio is None
            assert r_ok is not None and r_ok.vocal_ratio == 0.5

        # Sentinel rows keep missing files out of subsequent batches.
        assert await vocal.process_batch(limit=16) == 0
    finally:
        await db.dispose()


async def test_embedder_client_preserves_http_error_body_and_status(hub_env):
    import httpx
    import pytest

    from app.mixes import embedder

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            json={"detail": "vocal analysis unavailable: GPU used by other apps (2800 MB > 2500 MB): yielding to user"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = embedder.EmbedderClient(client=http)
        client.base_url = "http://embedder.test"
        with pytest.raises(embedder.EmbedderDown) as exc_info:
            await client.analyze_vocal("song.mp3")
        assert exc_info.value.status_code == 503
        assert "yielding to user" in str(exc_info.value)


def test_words_to_lines_preserves_word_spaces():
    from app import vocal
    from app.mixes.embedder import VocalWord

    lines = vocal.words_to_lines([
        VocalWord(w="even", start_ms=100, end_ms=300),
        VocalWord(w="like", start_ms=320, end_ms=520),
        VocalWord(w="you", start_ms=550, end_ms=800),
    ])
    assert len(lines) == 1
    assert lines[0]["text"] == "even like you"
    words = lines[0]["words"]
    assert isinstance(words, list)
    assert "".join(str(w["text"]) for w in words) == "even like you"
    assert [w["text"] for w in words] == ["even ", "like ", "you"]
