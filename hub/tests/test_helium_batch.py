"""Tests for Helium (`flash_lite`) safe batch export/apply of lyrics and Genius song facts."""

from __future__ import annotations

import io
import json
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import db, song_facts
from app.lyrics import helium_batch, human_translate, translate, translations
from app.matching.normalize import fingerprint
from app.models.accounts import User
from app.models.enrichment import SongFactsCache
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from tests.support import filed_track


@pytest.fixture
async def batch_db(hub_env, db_url):
    del hub_env
    eng = db.init_engine(db_url)
    try:
        yield eng
    finally:
        await eng.dispose()
        db._engine = None
        db._sessionmaker = None


def _make_track(artist: str, title: str, *, suffix: str = "") -> Track:
    uid = str(uuid.uuid4())
    return filed_track(
        uid=uid,
        path=f"{artist}/{title}{suffix}_{uid[:6]}.mp3",
        nd_song_id=f"nd_{uid[:10]}",
        artist=artist,
        title=title,
        duration_s=200,
        fingerprint=fingerprint(artist, title),
    )


async def test_export_priority_filtering_human_save_and_facts(batch_db, monkeypatch) -> None:
    del batch_db
    monkeypatch.setattr(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None))
    monkeypatch.setattr(human_translate, "fetch_genius_translation", AsyncMock(return_value=None))

    async with db.session_scope() as s:
        user = User(nd_username="helium_user", nd_password_enc="enc")
        s.add(user)
        await s.flush()

        t_liked = _make_track("The Weeknd", "Blinding Lights")
        t_pl = _make_track("Daft Punk", "Instant Crush")
        t_played_hi = _make_track("Radiohead", "Creep")
        t_played_lo = _make_track("Muse", "Starlight")
        t_other = _make_track("Coldplay", "Yellow")
        t_ru = _make_track("Кино", "Группа крови")
        t_uk = _make_track("Океан Ельзи", "Обійми")
        t_already_helium = _make_track("Eminem", "Lose Yourself")
        t_stale_gemma = _make_track("Nirvana", "Smells Like Teen Spirit")
        t_short = _make_track("Short", "Intro")
        t_none = _make_track("Instrumental", "Theme")
        t_amalgama_exact = _make_track("Queen", "Show Must Go On")
        t_amalgama_ref = _make_track("Adele", "Hello")
        t_genius_ref = _make_track("Kendrick Lamar", "HUMBLE.")
        t_facts_probe = _make_track("Billie Eilish", "Bad Guy")

        all_tracks = [
            t_liked, t_pl, t_played_hi, t_played_lo, t_other,
            t_ru, t_uk, t_already_helium, t_stale_gemma, t_short,
            t_none, t_amalgama_exact, t_amalgama_ref, t_genius_ref, t_facts_probe,
        ]
        s.add_all(all_tracks)
        await s.flush()

        pl_liked = Playlist(user_id=user.id, kind="liked", name="Любимое")
        pl_user = Playlist(user_id=user.id, kind="user", name="Mix")
        s.add_all([pl_liked, pl_user])
        await s.flush()

        s.add_all([
            PlaylistItem(playlist_id=pl_liked.id, track_id=t_liked.id, position=0),
            PlaylistItem(playlist_id=pl_liked.id, track_id=t_amalgama_exact.id, position=1),
            PlaylistItem(playlist_id=pl_liked.id, track_id=t_facts_probe.id, position=2),
            PlaylistItem(playlist_id=pl_user.id, track_id=t_pl.id, position=0),
            PlaylistItem(playlist_id=pl_user.id, track_id=t_amalgama_ref.id, position=1),
            PlaylistItem(playlist_id=pl_user.id, track_id=t_genius_ref.id, position=2),
        ])

        for i in range(3):
            s.add(PlayEvent(user_id=user.id, event_id=f"hi_{i}", ts=t_liked.created_at, kind="finish", track_id=t_played_hi.id, client="pwa"))
        s.add(PlayEvent(user_id=user.id, event_id="lo_0", ts=t_liked.created_at, kind="start", track_id=t_played_lo.id, client="pwa"))

        lyrics_defs = [
            (t_liked, "plain", "I been tryna call\n\nI been on my own for long enough"),
            (t_pl, "plain", "I didn't want to be the one to forget\nI thought of everything I'd never regret"),
            (t_played_hi, "plain", "When you were here before\nCouldn't look you in the eye"),
            (t_played_lo, "plain", "Far away\nThis ship is taking me far away"),
            (t_other, "plain", "Look at the stars\nLook how they shine for you"),
            (t_ru, "plain", "Тёплое место, но улицы ждут\nОтпечатков наших ног"),
            (t_uk, "plain", "Коли настане день\nЗакінчиться війна і ми підемо далі"),
            (t_already_helium, "plain", "Look, if you had one shot\nOr one opportunity"),
            (t_stale_gemma, "plain", "Load up on guns\nBring your friends"),
            (t_short, "plain", "Only one line here"),
            (t_none, "none", None),
            (t_amalgama_exact, "plain", "Empty spaces what are we living for\nAbandoned places I guess we know the score"),
            (t_amalgama_ref, "plain", "Hello from the other side\nI must have called a thousand times"),
            (t_genius_ref, "plain", "Nobody pray for me\nIt been that day for me"),
        ]
        for tr, kind, plain in lyrics_defs:
            s.add(Lyrics(track_id=tr.id, kind=kind, source="lrclib" if kind != "none" else None, plain=plain))
        await s.flush()

        sig_helium = translations.sig_of(["Look, if you had one shot", "Or one opportunity"])
        s.add(LyricsTranslation(
            track_id=t_already_helium.id,
            lang="ru",
            source_sig=sig_helium,
            provider="llm",
            model="helium",
            prompt_ver=translate.PROMPT_VERSION,
            lines_json=["Слушай, если бы у тебя был один шанс", "Или одна возможность"],
            edited_json=[],
        ))

        sig_gemma = translations.sig_of(["Load up on guns", "Bring your friends"])
        s.add(LyricsTranslation(
            track_id=t_stale_gemma.id,
            lang="ru",
            source_sig=sig_gemma,
            provider="llm",
            model="gemma4:12b",
            prompt_ver=translate.PROMPT_VERSION,
            lines_json=["Заряжай ружья", "Зови друзей"],
            edited_json=[],
        ))

        exact_lines = ["Empty spaces what are we living for", "Abandoned places I guess we know the score"]
        sig_exact = translations.sig_of(exact_lines)
        s.add(LyricsTranslation(
            track_id=t_amalgama_exact.id,
            lang="ru",
            source_sig=sig_exact,
            provider="google",
            model=None,
            prompt_ver=1,
            lines_json=["Старая строка", "Моя ручная правка"],
            edited_json=[1],
        ))

        # Cached facts: 1 needing helium translation (liked), 1 already translated by helium, 1 Russian (skip)
        lk_cached = song_facts.make_lookup_key(t_liked.artist, t_liked.title)
        lk_done = song_facts.make_lookup_key(t_other.artist, t_other.title)
        lk_ru = song_facts.make_lookup_key(t_ru.artist, t_ru.title)
        s.add_all([
            SongFactsCache(
                lookup_key=lk_cached,
                track_id=t_liked.id,
                status="found",
                source_lang="en",
                payload_json={
                    "artist": "The Weeknd",
                    "title": "Blinding Lights",
                    "about": "Written about driving through Las Vegas at night.",
                    "annotations": [{"fragment": "I been tryna call", "body": "Refers to calling an ex late at night."}],
                },
                ru_json={"about": "Старый перевод", "annotations": ["Старая аннотация"]},
                translated_model="gemma4:12b",
            ),
            SongFactsCache(
                lookup_key=lk_done,
                track_id=t_other.id,
                status="found",
                source_lang="en",
                payload_json={"artist": "Coldplay", "title": "Yellow", "about": "About unrequited love.", "annotations": []},
                ru_json={"about": "О безответной любви.", "annotations": []},
                translated_model="helium",
            ),
            SongFactsCache(
                lookup_key=lk_ru,
                track_id=t_ru.id,
                status="found",
                source_lang="ru",
                payload_json={"artist": "Кино", "title": "Группа крови", "about": "Культовая песня.", "annotations": []},
            ),
        ])
        await s.commit()

        async def _fake_amalgama(artist: str, title: str, *, source_lines: list[str] | None = None):
            assert source_lines is not None and len(source_lines) >= 2
            if "Show Must Go On" in title:
                return (
                    [
                        ("Empty spaces what are we living for", "Пустые пространства — ради чего мы живём?"),
                        ("Abandoned places I guess we know the score", "Заброшенные места — мы знаем счёт"),
                    ],
                    "queen/show_must_go_on",
                )
            if "Hello" in title:
                return (
                    [
                        ("Different intro", "Другое вступление"),
                        ("Line two", "Вторая строка"),
                        ("Line three", "Третья строка"),
                        ("Line four", "Четвёртая строка"),
                        ("Line five", "Пятая строка"),
                    ],
                    "adele/hello",
                )
            return None

        async def _fake_genius_tr(artist: str, title: str, lang: str):
            if "HUMBLE." in title and lang == "ru":
                return ("Никто не молится за меня\nНастал мой день", "genius:999")
            return None

        async def _fake_genius_facts(artist: str, title: str):
            if "Bad Guy" in title:
                return song_facts._FetchedFacts(
                    genius_song_id=555,
                    genius_url="https://genius.com/Billie-eilish-bad-guy-lyrics",
                    source_lang="en",
                    has_facts=True,
                    payload={
                        "artist": artist,
                        "title": title,
                        "about": "Billie mocks machismo.",
                        "annotations": [{"fragment": "Duh", "body": "Sarcastic punchline."}],
                    },
                )
            return None

        monkeypatch.setattr(human_translate, "fetch_amalgama_pairs", _fake_amalgama)
        monkeypatch.setattr(human_translate, "fetch_genius_translation", _fake_genius_tr)
        monkeypatch.setattr(song_facts, "_fetch_genius_facts", _fake_genius_facts)

        packet = await helium_batch.export_batch(s, lyrics_limit=12, facts_limit=4, probe_genius_facts=True)

        assert packet["version"] == 1
        assert packet["direct_human_saved"] == 1

        lyrics_items = packet["lyrics"]
        assert isinstance(lyrics_items, list)
        exported_ids = [item["track_id"] for item in lyrics_items]

        # Excluded: t_ru, t_already_helium, t_short, t_none, t_amalgama_exact (saved directly!)
        assert t_ru.id not in exported_ids
        assert t_already_helium.id not in exported_ids
        assert t_short.id not in exported_ids
        assert t_none.id not in exported_ids
        assert t_amalgama_exact.id not in exported_ids

        # Included: t_liked, t_pl, t_amalgama_ref, t_genius_ref, t_played_hi, t_played_lo, t_stale_gemma, t_uk, t_other
        assert t_uk.id in exported_ids
        assert t_stale_gemma.id in exported_ids
        assert exported_ids.index(t_liked.id) < exported_ids.index(t_pl.id)
        assert exported_ids.index(t_pl.id) < exported_ids.index(t_played_hi.id)
        assert exported_ids.index(t_played_hi.id) < exported_ids.index(t_played_lo.id)
        assert exported_ids.index(t_played_lo.id) < exported_ids.index(t_other.id)

        # Verify stanza_break and total_lines on t_liked (has blank line in the middle)
        liked_pkt = next(it for it in lyrics_items if it["track_id"] == t_liked.id)
        assert liked_pkt["total_lines"] == 3
        assert liked_pkt["numbered_lines"] == [
            {"n": 1, "idx": 0, "text": "I been tryna call", "stanza_break": False},
            {"n": 2, "idx": 2, "text": "I been on my own for long enough", "stanza_break": True},
        ]

        # Verify human_source/human_reference attached for non-exact Amalgama and Genius
        amalgama_pkt = next(it for it in lyrics_items if it["track_id"] == t_amalgama_ref.id)
        assert amalgama_pkt["human_source"] == "amalgama"
        assert "Different intro => Другое вступление" in str(amalgama_pkt["human_reference"])

        genius_pkt = next(it for it in lyrics_items if it["track_id"] == t_genius_ref.id)
        assert genius_pkt["human_source"] == "genius"
        assert "Никто не молится за меня" in str(genius_pkt["human_reference"])

        # Direct Amalgama exact save does NOT carry over edited_json from a legacy google row.
        saved_exact = await s.get(LyricsTranslation, (t_amalgama_exact.id, "ru", sig_exact), populate_existing=True)
        assert saved_exact is not None
        assert saved_exact.provider == "amalgama"
        assert saved_exact.model == "amalgama:queen/show_must_go_on"
        assert saved_exact.edited_json == []
        assert saved_exact.lines_json == [
            "Пустые пространства — ради чего мы живём?",
            "Заброшенные места — мы знаем счёт",
        ]

        # Facts: cached stale item + freshly probed Billie Eilish track (cached in SongFactsCache)
        facts_items = packet["facts"]
        assert isinstance(facts_items, list)
        fact_keys = {it["lookup_key"] for it in facts_items}
        assert lk_cached in fact_keys
        lk_bad_guy = song_facts.make_lookup_key(t_facts_probe.artist, t_facts_probe.title)
        assert lk_bad_guy in fact_keys
        assert lk_done not in fact_keys
        assert lk_ru not in fact_keys
        cached_bad_guy = await s.get(SongFactsCache, lk_bad_guy)
        assert cached_bad_guy is not None
        assert cached_bad_guy.status == "found"
        assert cached_bad_guy.ru_json is None


async def test_apply_batch_formats_quality_edits_and_security(batch_db, monkeypatch) -> None:
    del batch_db
    monkeypatch.setattr(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None))
    monkeypatch.setattr(human_translate, "fetch_genius_translation", AsyncMock(return_value=None))

    async with db.session_scope() as s:
        t1 = _make_track("Artist One", "Dict Song")
        t2 = _make_track("Artist Two", "List Song")
        t3 = _make_track("Artist Three", "Full Lines Song")
        t4 = _make_track("Artist Four", "Bad Quality Song")
        t5 = _make_track("Artist Five", "Changed Lyrics Song")
        s.add_all([t1, t2, t3, t4, t5])
        await s.flush()

        s.add_all([
            Lyrics(track_id=t1.id, kind="plain", source="lrclib", plain="First line of the song\n\nSecond line of the song\nThird line of the song"),
            Lyrics(track_id=t2.id, kind="plain", source="lrclib", plain="Walk down the street\nLook at the neon lights"),
            Lyrics(track_id=t3.id, kind="plain", source="lrclib", plain="Hold my hand tonight\n\nNever let me go"),
            Lyrics(track_id=t4.id, kind="plain", source="lrclib", plain="One long English line\nTwo long English lines\nThree long English lines\nFour long English lines"),
            Lyrics(track_id=t5.id, kind="plain", source="lrclib", plain="Original text line one\nOriginal text line two"),
        ])
        await s.flush()

        sig1 = translations.sig_of(["First line of the song", "", "Second line of the song", "Third line of the song"])
        s.add(LyricsTranslation(
            track_id=t1.id,
            lang="ru",
            source_sig=sig1,
            provider="llm",
            model="gemma4:12b",
            prompt_ver=2,
            lines_json=["Старая 1", "", "Ручная строка 2", "Старая 3"],
            edited_json=[2],
        ))

        lk_fact = song_facts.make_lookup_key(t1.artist, t1.title)
        lk_bad_fact = song_facts.make_lookup_key(t2.artist, t2.title)
        s.add_all([
            SongFactsCache(
                lookup_key=lk_fact,
                track_id=t1.id,
                status="found",
                source_lang="en",
                payload_json={
                    "artist": t1.artist,
                    "title": t1.title,
                    "about": "Recorded in Berlin.",
                    "annotations": [{"fragment": "First line", "body": "Opening verse."}],
                },
            ),
            SongFactsCache(
                lookup_key=lk_bad_fact,
                track_id=t2.id,
                status="found",
                source_lang="en",
                payload_json={
                    "artist": t2.artist,
                    "title": t2.title,
                    "about": "Recorded in London.",
                    "annotations": [{"fragment": "Walk", "body": "Night walk."}],
                },
            ),
        ])
        await s.commit()

        packet = await helium_batch.export_batch(s, lyrics_limit=10, facts_limit=5, probe_genius_facts=False)
        # Simulate t5 lyrics changing between export and apply
        lyr5 = await s.get(Lyrics, t5.id)
        assert lyr5 is not None
        lyr5.plain = "Completely different lyrics now\nChanged line two"
        await s.commit()

        # Mark t2 as having a human_source in packet to verify llm_human + amalgama+helium
        pkt_lyrics = packet["lyrics"]
        assert isinstance(pkt_lyrics, list)
        for pkt_item in pkt_lyrics:
            if isinstance(pkt_item, dict) and pkt_item.get("track_id") == t2.id:
                pkt_item["human_source"] = "amalgama"

        sig2 = translations.sig_of(["Walk down the street", "Look at the neon lights"])
        sig3 = translations.sig_of(["Hold my hand tonight", "", "Never let me go"])
        sig4 = translations.sig_of(["One long English line", "Two long English lines", "Three long English lines", "Four long English lines"])
        sig5 = translations.sig_of(["Original text line one", "Original text line two"])

        result: dict[str, object] = {
            "lyrics": [
                {
                    "track_id": t1.id,
                    "source_sig": sig1,
                    "translations": {
                        "1": "1. Первая строка песни",
                        "2": "Должно остаться ручным",
                        "3": "Третья строка песни",
                    },
                },
                {
                    "track_id": t2.id,
                    "source_sig": sig2,
                    "translations": ["Иду по улице", "Смотрю на неоновые огни"],
                },
                {
                    "track_id": t3.id,
                    "source_sig": sig3,
                    "lines": ["Держи мою руку сегодня ночью", "", "Никогда не отпускай меня"],
                },
                {
                    # Echoed untranslated English -> stripped -> fails 60% quality gate
                    "track_id": t4.id,
                    "source_sig": sig4,
                    "translations": {
                        "1": "One long English line",
                        "2": "Two long English lines",
                        "3": "Three long English lines",
                        "4": "Четыре длинные строки",
                    },
                },
                {
                    # Source lyrics changed after export -> rejected
                    "track_id": t5.id,
                    "source_sig": sig5,
                    "translations": {"1": "Новая 1", "2": "Новая 2"},
                },
                {
                    # Untrusted track_id not in packet -> rejected
                    "track_id": 999999,
                    "source_sig": "deadbeef",
                    "translations": {"1": "Хак", "2": "Хак"},
                },
            ],
            "facts": [
                {
                    "lookup_key": lk_fact,
                    "about": "Записано в Берлине.",
                    "annotations": ["Открывающий куплет."],
                },
                {
                    # Wrong annotation count -> rejected
                    "lookup_key": lk_bad_fact,
                    "about": "Записано в Лондоне.",
                    "annotations": [],
                },
                {
                    # Untrusted lookup_key not in packet -> rejected
                    "lookup_key": "genius:untrusted|key",
                    "about": "Подделка.",
                    "annotations": [],
                },
            ],
        }

        summary = await helium_batch.apply_batch(s, packet, result)
        assert summary == {
            "applied_lyrics": 3,
            "rejected_lyrics": 3,
            "applied_facts": 1,
            "rejected_facts": 2,
            "applied_track_ids": [t1.id, t2.id, t3.id],
            "applied_fact_keys": [lk_fact],
        }

        tr1 = await s.get(LyricsTranslation, (t1.id, "ru", sig1), populate_existing=True)
        assert tr1 is not None
        assert tr1.provider == "llm"
        assert tr1.model == "helium"
        assert tr1.prompt_ver == translate.PROMPT_VERSION
        assert tr1.edited_json == []
        assert tr1.lines_json == ["Первая строка песни", "", "Должно остаться ручным", "Третья строка песни"]

        tr2 = await s.get(LyricsTranslation, (t2.id, "ru", sig2), populate_existing=True)
        assert tr2 is not None
        assert tr2.provider == "llm_human"
        assert tr2.model == "amalgama+helium"
        assert tr2.lines_json == ["Иду по улице", "Смотрю на неоновые огни"]

        tr3 = await s.get(LyricsTranslation, (t3.id, "ru", sig3), populate_existing=True)
        assert tr3 is not None
        assert tr3.lines_json == ["Держи мою руку сегодня ночью", "", "Никогда не отпускай меня"]

        assert await s.get(LyricsTranslation, (t4.id, "ru", sig4), populate_existing=True) is None
        assert await s.get(LyricsTranslation, (t5.id, "ru", sig5), populate_existing=True) is None

        fact1 = await s.get(SongFactsCache, lk_fact, populate_existing=True)
        assert fact1 is not None
        assert fact1.translated_model == "helium"
        assert fact1.ru_json == {"about": "Записано в Берлине.", "annotations": ["Открывающий куплет."]}

        fact_bad = await s.get(SongFactsCache, lk_bad_fact, populate_existing=True)
        assert fact_bad is not None
        assert fact_bad.ru_json is None


def test_cli_export_and_apply_entrypoints(tmp_path: Path, monkeypatch, capsys) -> None:
    sample_packet: dict[str, object] = {"version": 1, "direct_human_saved": 0, "lyrics": [], "facts": []}
    sample_result: dict[str, object] = {"lyrics": [], "facts": []}
    sample_summary = {
        "applied_lyrics": 1,
        "rejected_lyrics": 0,
        "applied_facts": 0,
        "rejected_facts": 0,
        "applied_track_ids": [1],
        "applied_fact_keys": [],
    }

    run_export_mock = AsyncMock(return_value=sample_packet)
    run_apply_mock = AsyncMock(return_value=sample_summary)
    monkeypatch.setattr(helium_batch, "_run_export", run_export_mock)
    monkeypatch.setattr(helium_batch, "_run_apply", run_apply_mock)

    monkeypatch.setattr(sys, "argv", ["helium_batch", "export", "--lyrics-limit", "5", "--facts-limit", "2", "--no-probe-facts"])
    helium_batch.main()
    out_export = json.loads(capsys.readouterr().out)
    assert out_export == sample_packet
    run_export_mock.assert_awaited_once_with(
        5, 2, False, exclude_track_ids=frozenset(), exclude_fact_keys=frozenset(),
    )

    run_export_mock.reset_mock()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "helium_batch", "export",
            "--exclude-tracks", "12, 45",
            "--exclude-facts-json", '["genius:a|b"]',
        ],
    )
    helium_batch.main()
    assert json.loads(capsys.readouterr().out) == sample_packet
    run_export_mock.assert_awaited_once_with(
        12, 4, True, exclude_track_ids=frozenset({12, 45}), exclude_fact_keys=frozenset({"genius:a|b"}),
    )

    # Stdin apply mode
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"packet": sample_packet, "result": sample_result})))
    monkeypatch.setattr(sys, "argv", ["helium_batch", "apply"])
    helium_batch.main()
    out_apply = json.loads(capsys.readouterr().out)
    assert out_apply == sample_summary
    run_apply_mock.assert_awaited_with(sample_packet, sample_result)

    # File apply mode (--packet / --result)
    pkt_file = tmp_path / "packet.json"
    res_file = tmp_path / "result.json"
    pkt_file.write_text(json.dumps(sample_packet), encoding="utf-8")
    res_file.write_text(json.dumps(sample_result), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["helium_batch", "apply", "--packet", str(pkt_file), "--result", str(res_file)])
    helium_batch.main()
    out_apply_files = json.loads(capsys.readouterr().out)
    assert out_apply_files == sample_summary


async def test_export_batch_excludes_quarantined_tracks_and_fact_keys(batch_db, monkeypatch) -> None:
    del batch_db
    monkeypatch.setattr(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None))
    monkeypatch.setattr(human_translate, "fetch_genius_translation", AsyncMock(return_value=None))

    async with db.session_scope() as s:
        user = User(nd_username="quarantine_user", nd_password_enc="enc")
        s.add(user)
        await s.flush()

        t_quarantined = _make_track("Artist Q", "Quarantined Track")
        t_keep = _make_track("Artist K", "Keep Track")
        t_probe_skip = _make_track("Artist P", "Quarantined Probe")
        t_probe_ok = _make_track("Artist G", "Allowed Probe")
        s.add_all([t_quarantined, t_keep, t_probe_skip, t_probe_ok])
        await s.flush()

        pl_liked = Playlist(user_id=user.id, kind="liked", name="Любимое")
        s.add(pl_liked)
        await s.flush()
        s.add_all([
            PlaylistItem(playlist_id=pl_liked.id, track_id=t_probe_skip.id, position=0),
            PlaylistItem(playlist_id=pl_liked.id, track_id=t_probe_ok.id, position=1),
        ])

        s.add_all([
            Lyrics(track_id=t_quarantined.id, kind="plain", source="lrclib", plain="Quarantine line one\nQuarantine line two"),
            Lyrics(track_id=t_keep.id, kind="plain", source="lrclib", plain="Keep line one\nKeep line two"),
        ])

        lk_cached_skip = song_facts.make_lookup_key(t_quarantined.artist, t_quarantined.title)
        lk_cached_keep = song_facts.make_lookup_key(t_keep.artist, t_keep.title)
        lk_probe_skip = song_facts.make_lookup_key(t_probe_skip.artist, t_probe_skip.title)
        s.add_all([
            SongFactsCache(
                lookup_key=lk_cached_skip,
                track_id=t_quarantined.id,
                status="found",
                source_lang="en",
                payload_json={"artist": t_quarantined.artist, "title": t_quarantined.title, "about": "Skipped fact.", "annotations": []},
            ),
            SongFactsCache(
                lookup_key=lk_cached_keep,
                track_id=t_keep.id,
                status="found",
                source_lang="en",
                payload_json={"artist": t_keep.artist, "title": t_keep.title, "about": "Kept fact.", "annotations": []},
            ),
        ])
        await s.commit()

        probed_titles: list[str] = []

        async def _fake_genius_facts(artist: str, title: str):
            probed_titles.append(title)
            return song_facts._FetchedFacts(
                genius_song_id=777,
                genius_url="https://genius.com/test",
                source_lang="en",
                has_facts=True,
                payload={"artist": artist, "title": title, "about": f"About {title}.", "annotations": []},
            )

        monkeypatch.setattr(song_facts, "_fetch_genius_facts", _fake_genius_facts)

        packet = await helium_batch.export_batch(
            s,
            lyrics_limit=10,
            facts_limit=5,
            probe_genius_facts=True,
            exclude_track_ids=frozenset({t_quarantined.id}),
            exclude_fact_keys=frozenset({lk_cached_skip, lk_probe_skip}),
        )
        pkt_lyrics_list = packet["lyrics"]
        assert isinstance(pkt_lyrics_list, list)
        exported_track_ids = {it["track_id"] for it in pkt_lyrics_list if isinstance(it, dict)}
        assert t_quarantined.id not in exported_track_ids
        assert t_keep.id in exported_track_ids

        pkt_facts_list = packet["facts"]
        assert isinstance(pkt_facts_list, list)
        exported_fact_keys = {it["lookup_key"] for it in pkt_facts_list if isinstance(it, dict)}
        assert lk_cached_skip not in exported_fact_keys
        assert lk_probe_skip not in exported_fact_keys
        assert lk_cached_keep in exported_fact_keys
        assert t_probe_skip.title not in probed_titles
        assert t_probe_ok.title in probed_titles


async def test_apply_batch_dedup_race_guards_and_ru_fact_validation(batch_db, monkeypatch) -> None:
    del batch_db
    monkeypatch.setattr(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None))
    monkeypatch.setattr(human_translate, "fetch_genius_translation", AsyncMock(return_value=None))

    async with db.session_scope() as s:
        t_dup = _make_track("Dup Artist", "Dup Song")
        t_race = _make_track("Race Artist", "Race Amalgama Song")
        t_fact_ok = _make_track("Fact Ok", "Fact Ok Song")
        t_fact_en = _make_track("Fact En", "Fact English Echo")
        t_fact_long = _make_track("Fact Long", "Fact Oversized")
        t_fact_shape = _make_track("Fact Shape", "Fact Shape Changed")
        t_fact_ru = _make_track("Fact Ru", "Fact Became Russian")
        s.add_all([t_dup, t_race, t_fact_ok, t_fact_en, t_fact_long, t_fact_shape, t_fact_ru])
        await s.flush()

        s.add_all([
            Lyrics(track_id=t_dup.id, kind="plain", source="lrclib", plain="Line one\nLine two"),
            Lyrics(track_id=t_race.id, kind="plain", source="lrclib", plain="Race line one\nRace line two"),
        ])

        lk_ok = song_facts.make_lookup_key(t_fact_ok.artist, t_fact_ok.title)
        lk_en = song_facts.make_lookup_key(t_fact_en.artist, t_fact_en.title)
        lk_long = song_facts.make_lookup_key(t_fact_long.artist, t_fact_long.title)
        lk_shape = song_facts.make_lookup_key(t_fact_shape.artist, t_fact_shape.title)
        lk_ru = song_facts.make_lookup_key(t_fact_ru.artist, t_fact_ru.title)
        s.add_all([
            SongFactsCache(
                lookup_key=lk_ok, track_id=t_fact_ok.id, status="found", source_lang="en",
                payload_json={"artist": t_fact_ok.artist, "title": t_fact_ok.title, "about": "About ok.", "annotations": [{"fragment": "A", "body": "Body"}]},
            ),
            SongFactsCache(
                lookup_key=lk_en, track_id=t_fact_en.id, status="found", source_lang="en",
                payload_json={"artist": t_fact_en.artist, "title": t_fact_en.title, "about": "About en.", "annotations": []},
            ),
            SongFactsCache(
                lookup_key=lk_long, track_id=t_fact_long.id, status="found", source_lang="en",
                payload_json={"artist": t_fact_long.artist, "title": t_fact_long.title, "about": "About long.", "annotations": []},
            ),
            SongFactsCache(
                lookup_key=lk_shape, track_id=t_fact_shape.id, status="found", source_lang="en",
                payload_json={"artist": t_fact_shape.artist, "title": t_fact_shape.title, "about": "About shape.", "annotations": [{"fragment": "F", "body": "B"}]},
            ),
            SongFactsCache(
                lookup_key=lk_ru, track_id=t_fact_ru.id, status="found", source_lang="en",
                payload_json={"artist": t_fact_ru.artist, "title": t_fact_ru.title, "about": "About ru.", "annotations": []},
            ),
        ])
        await s.commit()

        packet = await helium_batch.export_batch(s, lyrics_limit=10, facts_limit=10, probe_genius_facts=False)

        # Simulate concurrent human Amalgama translation + facts cache mutations between export and apply
        sig_race = translations.sig_of(["Race line one", "Race line two"])
        s.add(LyricsTranslation(
            track_id=t_race.id, lang="ru", source_sig=sig_race, provider="amalgama",
            model="amalgama:race/song", prompt_ver=1, lines_json=["Строка 1", "Строка 2"], edited_json=[],
        ))
        shape_row = await s.get(SongFactsCache, lk_shape)
        assert shape_row is not None
        shape_row.payload_json = {"artist": t_fact_shape.artist, "title": t_fact_shape.title, "about": "About shape.", "annotations": []}
        ru_row = await s.get(SongFactsCache, lk_ru)
        assert ru_row is not None
        ru_row.source_lang = "ru"
        await s.commit()

        sig_dup = translations.sig_of(["Line one", "Line two"])
        result: dict[str, object] = {
            "lyrics": [
                {"track_id": t_dup.id, "source_sig": sig_dup, "translations": ["Первая строка", "Вторая строка"]},
                {"track_id": t_dup.id, "source_sig": sig_dup, "translations": ["Дубль один", "Дубль два"]},
                {"track_id": t_race.id, "source_sig": sig_race, "translations": ["Перезапись 1", "Перезапись 2"]},
            ],
            "facts": [
                {"lookup_key": lk_ok, "about": "Хороший перевод.", "annotations": ["Аннотация на русском."]},
                {"lookup_key": lk_ok, "about": "Дубликат перевода.", "annotations": ["Дубликат аннотации."]},
                {"lookup_key": lk_en, "about": "Echoed English text without Cyrillic", "annotations": []},
                {"lookup_key": lk_long, "about": "А" * 4001, "annotations": []},
                {"lookup_key": lk_shape, "about": "Перевод формы.", "annotations": ["Лишняя аннотация."]},
                {"lookup_key": lk_ru, "about": "Русский источник.", "annotations": []},
            ],
        }

        summary = await helium_batch.apply_batch(s, packet, result)
        assert summary == {
            "applied_lyrics": 1,
            "rejected_lyrics": 1,
            "applied_facts": 1,
            "rejected_facts": 4,
            "applied_track_ids": [t_dup.id],
            "applied_fact_keys": [lk_ok],
        }

        kept_dup = await s.get(LyricsTranslation, (t_dup.id, "ru", sig_dup), populate_existing=True)
        assert kept_dup is not None
        assert kept_dup.lines_json == ["Первая строка", "Вторая строка"]

        kept_race = await s.get(LyricsTranslation, (t_race.id, "ru", sig_race), populate_existing=True)
        assert kept_race is not None
        assert kept_race.provider == "amalgama"
        assert kept_race.lines_json == ["Строка 1", "Строка 2"]

        kept_ok = await s.get(SongFactsCache, lk_ok, populate_existing=True)
        assert kept_ok is not None
        assert kept_ok.ru_json == {"about": "Хороший перевод.", "annotations": ["Аннотация на русском."]}

        for rejected_key in (lk_en, lk_long, lk_shape, lk_ru):
            row = await s.get(SongFactsCache, rejected_key, populate_existing=True)
            assert row is not None
            assert row.ru_json is None


def test_should_skip_existing_uses_clean_translation_predicate() -> None:
    assert helium_batch._should_skip_existing(None) is False
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="amalgama", model="amalgama:q/b", prompt_ver=1)) is True
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="genius", model="genius:1", prompt_ver=1)) is True
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="llm_human", model="amalgama+helium", prompt_ver=3)) is True
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="llm", model="helium", prompt_ver=3)) is True
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="llm", model="anthropic/claude-haiku-5.5", prompt_ver=3)) is True
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="llm_human", model="amalgama+gemma4:12b", prompt_ver=3)) is False
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="llm", model="gemma4:12b", prompt_ver=3)) is False
    assert helium_batch._should_skip_existing(LyricsTranslation(provider="google", model=None, prompt_ver=1)) is False
