"""Tests for Tier-1 human literary song translation (Amalgama-Lab & Genius) and Tier-2 upgrade integration."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from sqlalchemy import select

from app import db
from app.ai import llm as ai_llm
from app.lyrics import bg_translate, human_translate, translate, translations
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation, LyricsVariant


@pytest.fixture
async def isolated_db(hub_env, db_url):
    del hub_env
    bg_translate._skip_sigs.clear()
    bg_translate._amalgama_missed_sigs.clear()
    bg_translate._failed_until.clear()
    bg_translate._mismatch_cursor_id = 0
    translations._locks.clear()
    eng = db.init_engine(db_url)
    try:
        yield eng
    finally:
        await eng.dispose()
        db._engine = None
        db._sessionmaker = None
        bg_translate._skip_sigs.clear()
        bg_translate._amalgama_missed_sigs.clear()
        bg_translate._failed_until.clear()
        bg_translate._mismatch_cursor_id = 0
        translations._locks.clear()


def _amalgama_doc(rows: list[tuple[str, str]], *, extra_html: str = "") -> bytes:
    containers = "\n".join(
        f'<div class="string_container"><div class="original">{orig}</div><div class="translate">{ru}</div></div>'
        for orig, ru in rows
    )
    html_text = f'<html><body><div id="click_area">{containers}{extra_html}</div></body></html>'
    return html_text.encode("windows-1251")


def test_slug_variants_strip_editions_and_handle_punct():
    assert human_translate._strip_edition_suffixes("Won't Bite (feat. Smino)") == "Won't Bite"
    assert human_translate._strip_edition_suffixes("Bohemian Rhapsody - Remastered 2011") == "Bohemian Rhapsody"
    assert human_translate._strip_edition_suffixes("Bad Guy [Deluxe Edition]") == "Bad Guy"
    assert human_translate._slug_variants("Won't Bite (feat. Smino)") == ["won_t_bite", "wont_bite"]
    assert human_translate._slug_variants("P!nk") == ["pink", "p_nk"]
    assert human_translate._slug_variants("AC/DC") == ["ac_dc"]
    urls = human_translate._amalgama_urls("The Beatles", "Won't Bite (feat. Smino)")
    assert urls[0] == ("https://www.amalgama-lab.com/songs/t/the_beatles/won_t_bite.html", "the_beatles", "won_t_bite")
    assert len(urls) <= 3


def test_parse_amalgama_html_stops_at_secondary_variant_and_skips_row0_header():
    rows = [
        ("Bohemian Rhapsody", "Богемная Рапсодия"),
        ("Is this the real life?", "Это реальная жизнь?"),
        ("Is this just fantasy?", "Или это просто фантазия?"),
        ("Caught in a landslide", "Схваченный оползнем"),
        ("No escape from reality", "От реальности не сбежать"),
        ("Open your eyes", "Открой глаза"),
        ("Look up to the skies and see", "Посмотри на небо и увидишь"),
        ("Bohemian Rhapsody", "Богемная Рапсодия (перевод Ивана)"),
        ("Is this the real life?", "Второй вариант строки"),
    ]
    raw = _amalgama_doc(rows)
    parsed = human_translate.parse_amalgama_html(
        raw,
        title="Bohemian Rhapsody",
        source_lines=["Is this the real life?", "Is this just fantasy?"],
    )
    assert len(parsed) == 6
    assert parsed[0] == ("Is this the real life?", "Это реальная жизнь?")
    assert parsed[-1] == ("Look up to the skies and see", "Посмотри на небо и увидишь")


def test_parse_amalgama_html_stops_at_h2_variant_boundary():
    rows = [
        ("Line one here", "Первая строка здесь"),
        ("Line two here", "Вторая строка здесь"),
        ("Line three here", "Третья строка здесь"),
        ("Line four here", "Четвёртая строка здесь"),
        ("Line five here", "Пятая строка здесь"),
        ("Line six here", "Шестая строка здесь"),
    ]
    extra = (
        '<h2 class="translate">Второй вариант</h2>'
        '<div class="string_container"><div class="original">Line one here</div>'
        '<div class="translate">Другой перевод</div></div>'
    )
    parsed = human_translate.parse_amalgama_html(_amalgama_doc(rows, extra_html=extra), title="Some Song")
    assert len(parsed) == 6


def test_parse_amalgama_html_keeps_title_when_it_is_a_real_lyric_line():
    rows = [
        ("Hello", "Привет"),
        ("It's me", "Это я"),
        ("I was wondering if after all these years", "Я гадал, после всех этих лет"),
        ("You'd like to meet", "Захочешь ли ты встретиться"),
        ("To go over everything", "Чтобы всё обсудить"),
        ("They say that time's supposed to heal ya", "Говорят, время должно лечить"),
        ("Hello", "Привет"),
        ("Can you hear me?", "Ты слышишь меня?"),
    ]
    parsed = human_translate.parse_amalgama_html(
        _amalgama_doc(rows),
        title="Hello",
        source_lines=[orig for orig, _ in rows],
    )
    assert len(parsed) == 8
    assert parsed[6] == ("Hello", "Привет")


def test_align_amalgama_exact_preserves_blanks_and_repeated_choruses():
    src = [
        "Is this the real life?",
        "Is this just fantasy?",
        "",
        "Open your eyes",
        "Ooh, yeah",
        "Is this the real life?",
    ]
    pairs = [
        ("Is this the real life?", "Это и есть настоящая жизнь?"),
        ("Is this just fantasy?", "Или только фантазия?"),
        ("Open your eyes", "Открой же глаза"),
    ]
    aligned = human_translate.align_amalgama_exact(src, pairs, "ru")
    assert aligned == [
        "Это и есть настоящая жизнь?",
        "Или только фантазия?",
        "",
        "Открой же глаза",
        "Ooh, yeah",
        "Это и есть настоящая жизнь?",
    ]


def test_align_amalgama_exact_rejects_unmatched_foreign_sentence():
    src = [
        "Line one of the verse",
        "Line two of the verse",
        "Line three of the verse",
        "Completely missing sentence right here",
    ]
    pairs = [
        ("Line one of the verse", "Первая строка куплета"),
        ("Line two of the verse", "Вторая строка куплета"),
        ("Line three of the verse", "Третья строка куплета"),
    ]
    assert human_translate.align_amalgama_exact(src, pairs, "ru") is None


@pytest.mark.asyncio
async def test_fetch_genius_translation_follows_tr_id_and_fails_open():
    tr_html = (
        '<html><body><div data-lyrics-container="true">'
        "[Куплет 1]<br>Это и есть настоящая жизнь?<br>Или просто сон?</div></body></html>"
    )
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://genius.com/api/search/song").respond(
            200,
            json={
                "response": {
                    "sections": [{
                        "hits": [{
                            "type": "song",
                            "result": {
                                "id": 101,
                                "title": "Bohemian Rhapsody",
                                "artist_names": "Queen",
                                "primary_artist": {"name": "Queen"},
                            },
                        }],
                    }],
                },
            },
        )
        router.get("https://genius.com/api/songs/101").respond(
            200,
            json={
                "response": {
                    "song": {
                        "translation_songs": [{
                            "id": 999,
                            "language": "ru",
                            "lyrics_state": "complete",
                        }],
                    },
                },
            },
        )
        router.get("https://genius.com/api/songs/999").respond(
            200,
            json={"response": {"song": {"url": "https://genius.com/Queen-bohemian-rhapsody-ru-lyrics"}}},
        )
        router.get("https://genius.com/Queen-bohemian-rhapsody-ru-lyrics").respond(200, text=tr_html)

        with patch.object(human_translate, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock())):
            got = await human_translate.fetch_genius_translation("Queen", "Bohemian Rhapsody", "ru")
    assert got is not None
    text, tag = got
    assert tag == "genius:999"
    assert "Это и есть настоящая жизнь?" in text
    assert "[Куплет 1]" not in text

    # Fail-open on 429 / network error
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://genius.com/api/search/song").respond(429)
        with patch.object(human_translate, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock())):
            assert await human_translate.fetch_genius_translation("Queen", "Bohemian Rhapsody", "ru") is None
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://genius.com/api/search/song").mock(side_effect=httpx.ConnectError("down"))
        with patch.object(human_translate, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock())):
            assert await human_translate.fetch_genius_translation("Queen", "Bohemian Rhapsody", "ru") is None


@pytest.mark.asyncio
async def test_find_human_translation_uses_exact_amalgama_with_zero_llm():
    lines = ["Is this the real life?", "Is this just fantasy?"]
    pairs = [
        ("Is this the real life?", "Это реальная жизнь?"),
        ("Is this just fantasy?", "Или лишь фантазия?"),
    ]
    with (
        patch.object(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=(pairs, "queen/bohemian_rhapsody"))),
        patch.object(translate, "llm_with_model", AsyncMock()) as llm_mock,
    ):
        res = await human_translate.find_human_translation(
            lines, "ru", artist="Queen", title="Bohemian Rhapsody", prefer_cloud_llm=True,
        )
    assert res == (
        ["Это реальная жизнь?", "Или лишь фантазия?"],
        "amalgama",
        "amalgama:queen/bohemian_rhapsody",
    )
    assert llm_mock.await_count == 0


@pytest.mark.asyncio
async def test_find_human_translation_aligns_genius_via_llm():
    lines = ["I walked through the fire", "", "And came out alive"]
    with (
        patch.object(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None)),
        patch.object(
            human_translate,
            "fetch_genius_translation",
            AsyncMock(return_value=("Я прошёл сквозь огонь и вышел живым", "genius:77")),
        ),
        patch.object(
            translate,
            "llm_with_model",
            AsyncMock(return_value=(["Я прошёл сквозь огонь", "И вышел живым"], "anthropic/claude-haiku-5.5")),
        ) as llm_mock,
    ):
        res = await human_translate.find_human_translation(
            lines, "ru", artist="Artist", title="Song", prefer_cloud_llm=True,
        )
    assert res == (
        ["Я прошёл сквозь огонь", "", "И вышел живым"],
        "llm_human",
        "genius+anthropic/claude-haiku-5.5",
    )
    assert llm_mock.await_args is not None
    assert llm_mock.await_args.kwargs["prefer_cloud"] is True
    assert llm_mock.await_args.kwargs["stanza_breaks"] == frozenset({1})


@pytest.mark.asyncio
async def test_is_fresh_and_interactive_upgrade_preserves_edits_and_cleans_orphans(isolated_db):
    from app.db import session_scope

    amalgama_row = LyricsTranslation(provider="amalgama", model="amalgama:q/b", prompt_ver=1)
    genius_row = LyricsTranslation(provider="genius", model="genius:1", prompt_ver=1)
    human_llm_row = LyricsTranslation(provider="llm_human", model="genius+haiku", prompt_ver=3)
    cloud_v3 = LyricsTranslation(provider="llm", model="anthropic/claude-haiku-5.5", prompt_ver=3)
    local_v2 = LyricsTranslation(provider="llm", model="gemma4:12b", prompt_ver=2)
    legacy_google = LyricsTranslation(provider="google", model=None, prompt_ver=1)
    no_model_v3 = LyricsTranslation(provider="llm", model=None, prompt_ver=3)

    assert translations.is_fresh(amalgama_row, "gemma4:12b") is True
    assert translations.is_fresh(genius_row, "gemma4:12b") is True
    assert translations.is_fresh(human_llm_row, "gemma4:12b") is True
    assert translations.is_fresh(cloud_v3, "gemma4:12b") is True
    assert translations.is_fresh(local_v2, "gemma4:12b") is False
    assert translations.is_fresh(legacy_google, "gemma4:12b") is False
    assert translations.is_fresh(no_model_v3, "gemma4:12b") is False

    async with session_scope() as s:
        track = Track(
            title="Won't Bite",
            artist="Doja Cat",
            fingerprint="doja cat|won't bite",
            duration_s=195,
        )
        s.add(track)
        await s.flush()
        tid = track.id
        active_lines = ["First English line", "Second English line", "Third English line"]
        old_lines = ["Header line", *active_lines]
        active_sig = translations.sig_of(active_lines)
        old_sig = translations.sig_of(old_lines)

        s.add(Lyrics(
            track_id=tid,
            kind="plain",
            source="lrclib",
            plain="\n".join(active_lines),
            search_text="\n".join(active_lines).lower(),
        ))
        # Stale prompt_ver=2 row on active sig with one manual edit at index 1
        s.add(LyricsTranslation(
            track_id=tid,
            lang="ru",
            source_sig=active_sig,
            provider="llm",
            model="gemma4:12b",
            prompt_ver=2,
            lines_json=["Старая 1", "Ручная правка", "Старая 3"],
            edited_json=[1],
        ))
        # Unedited orphan row on old 4-line sig (should be deleted on save)
        s.add(LyricsTranslation(
            track_id=tid,
            lang="ru",
            source_sig=old_sig,
            provider="llm",
            model="anthropic/claude-haiku-5.5",
            prompt_ver=3,
            lines_json=["Шум", "Старая 1", "Старая 2", "Старая 3"],
            edited_json=[],
        ))
        await s.commit()

    # Interactive open failing offline returns cached stale row cleanly
    async with session_scope() as s:
        track = await s.get_one(Track, tid)
        with (
            patch.object(human_translate, "find_human_translation", AsyncMock(return_value=None)),
            patch.object(
                translate,
                "translate_with_model",
                AsyncMock(side_effect=translate.TranslateError("ИИ недоступен")),
            ),
            patch.object(ai_llm, "lyrics_configured", return_value=True),
            patch.object(ai_llm, "lyrics_config", return_value=("http://ollama:11434/v1", "", "gemma4:12b", 300.0)),
        ):
            res_offline = await translations.get(s, track, "ru")
    assert res_offline.status == "ready"
    assert res_offline.lines == ["Старая 1", "Ручная правка", "Старая 3"]

    # Successful interactive upgrade replaces stale row, preserves index 1 edit, and deletes unedited orphan
    async with session_scope() as s:
        track = await s.get_one(Track, tid)
        with (
            patch.object(
                human_translate,
                "find_human_translation",
                AsyncMock(return_value=(["Новая 1", "Новая 2", "Новая 3"], "amalgama", "amalgama:doja_cat/wont_bite")),
            ),
            patch.object(ai_llm, "lyrics_configured", return_value=True),
            patch.object(ai_llm, "lyrics_config", return_value=("http://ollama:11434/v1", "", "gemma4:12b", 300.0)),
        ):
            res_up = await translations.get(s, track, "ru")
    assert res_up.provider == "amalgama"
    assert res_up.lines == ["Новая 1", "Ручная правка", "Новая 3"]
    assert res_up.edited == [1]

    async with session_scope() as s:
        rows = (await s.scalars(select(LyricsTranslation).where(LyricsTranslation.track_id == tid))).all()
    assert len(rows) == 1
    assert rows[0].source_sig == active_sig


@pytest.mark.asyncio
async def test_bg_translate_picks_orphaned_source_sig_even_if_orphan_is_fresh(isolated_db):
    from app.db import session_scope

    async with session_scope() as s:
        track = Track(
            title="Won't Bite",
            artist="Doja Cat",
            fingerprint="doja cat|won't bite 2",
            duration_s=195,
        )
        s.add(track)
        await s.flush()
        tid = track.id
        active_lines = ["First English line", "Second English line"]
        orphan_lines = ["Songwriter: Foo", "First English line", "Second English line"]
        s.add(Lyrics(
            track_id=tid,
            kind="plain",
            source="lrclib",
            plain="\n".join(active_lines),
            search_text="\n".join(active_lines).lower(),
        ))
        # Orphaned fresh 3-line row must NOT mask the active 2-line lyrics!
        s.add(LyricsTranslation(
            track_id=tid,
            lang="ru",
            source_sig=translations.sig_of(orphan_lines),
            provider="llm",
            model="anthropic/claude-haiku-5.5",
            prompt_ver=3,
            lines_json=["Автор: Фу", "Первая", "Вторая"],
            edited_json=[],
        ))
        await s.commit()

    with patch.object(
        ai_llm,
        "lyrics_configured",
        return_value=True,
    ), patch.object(
        ai_llm,
        "lyrics_config",
        return_value=("http://ollama:11434/v1", "", "gemma4:12b", 300.0),
    ):
        async with session_scope() as s:
            picked = await bg_translate._pick_next(s, "ru", "gemma4:12b")
            snap = await bg_translate.snapshot(s)
    assert picked == (tid, False)
    assert snap.fresh == 0
    assert snap.outdated == 1


@pytest.mark.asyncio
async def test_bg_translate_keeps_fresh_cloud_v3_and_catches_same_count_orphan(isolated_db):
    from app.db import session_scope

    bg_translate._mismatch_cursor_id = 0
    async with session_scope() as s:
        cloud_track = Track(
            title="Cloud Song",
            artist="Artist A",
            fingerprint="artist a|cloud song",
            duration_s=200,
        )
        same_count_track = Track(
            title="Edited Song",
            artist="Artist B",
            fingerprint="artist b|edited song",
            duration_s=210,
        )
        s.add_all([cloud_track, same_count_track])
        await s.flush()

        cloud_lines = ["Line one in English", "Line two in English"]
        s.add(Lyrics(
            track_id=cloud_track.id,
            kind="plain",
            source="lrclib",
            plain="\n".join(cloud_lines),
            search_text="\n".join(cloud_lines).lower(),
        ))
        s.add(LyricsTranslation(
            track_id=cloud_track.id,
            lang="ru",
            source_sig=translations.sig_of(cloud_lines),
            provider="llm",
            model="anthropic/claude-haiku-5.5",
            prompt_ver=3,
            lines_json=["Первая строка", "Вторая строка"],
            edited_json=[],
        ))

        active_same = ["Clean word one", "Clean word two"]
        old_same = ["Dirty word one", "Clean word two"]
        s.add(Lyrics(
            track_id=same_count_track.id,
            kind="plain",
            source="lrclib",
            plain="\n".join(active_same),
            search_text="\n".join(active_same).lower(),
        ))
        s.add(LyricsTranslation(
            track_id=same_count_track.id,
            lang="ru",
            source_sig=translations.sig_of(old_same),
            provider="llm",
            model="anthropic/claude-haiku-5.5",
            prompt_ver=3,
            lines_json=["Старое слово", "Чистое слово"],
            edited_json=[],
        ))
        await s.commit()
        same_tid = same_count_track.id

    # Cloud v3 row matching active sig is skipped; same-line-count orphan is still caught via bounded sweep.
    async with session_scope() as s:
        picked = await bg_translate._pick_next(s, "ru", "gemma4:12b")
    assert picked == (same_tid, False)


@pytest.mark.asyncio
async def test_bg_translate_one_runs_tier1_human_and_forces_local_mode(isolated_db):
    from app.db import session_scope

    async with session_scope() as s:
        track = Track(
            title="Upgrade Song",
            artist="Queen",
            fingerprint="queen|upgrade song",
            duration_s=240,
        )
        s.add(track)
        await s.flush()
        tid = track.id
        lines = ["Is this the real life?", "Is this just fantasy?"]
        s.add(Lyrics(
            track_id=tid,
            kind="plain",
            source="lrclib",
            plain="\n".join(lines),
            search_text="\n".join(lines).lower(),
        ))
        s.add(LyricsTranslation(
            track_id=tid,
            lang="ru",
            source_sig=translations.sig_of(lines),
            provider="llm",
            model="gemma4:12b",
            prompt_ver=2,
            lines_json=["Старый 1", "Старый 2"],
            edited_json=[],
        ))
        await s.commit()

    with (
        patch.object(bg_translate, "set_live", AsyncMock()),
        patch.object(translations, "get", AsyncMock(return_value=translations.Result("ready", "ru", "en", "amalgama"))) as get_mock,
    ):
        ok = await bg_translate.translate_one(tid, "ru", is_upgrade=True)
    assert ok is True
    assert get_mock.await_args is not None
    assert get_mock.await_args.kwargs["provider"] is None
    assert get_mock.await_args.kwargs["background"] is True
    assert get_mock.await_args.kwargs["force"] is True


@pytest.mark.asyncio
async def test_save_and_clean_orphans_preserves_surviving_variant_translations(isolated_db):
    from app.db import session_scope

    async with session_scope() as s:
        track = Track(
            title="Variant Song",
            artist="Artist V",
            fingerprint="artist v|variant song",
            duration_s=180,
        )
        s.add(track)
        await s.flush()
        tid = track.id
        active_lines = ["Active line one", "Active line two"]
        alt_lines = ["Variant line one", "Variant line two"]
        stale_lines = ["Deleted header", "Active line one"]
        active_sig = translations.sig_of(active_lines)
        alt_sig = translations.sig_of(alt_lines)
        stale_sig = translations.sig_of(stale_lines)

        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="\n".join(active_lines)))
        s.add(LyricsVariant(track_id=tid, source="genius", kind="plain", digest="d-alt", plain="\n".join(alt_lines)))
        s.add_all([
            LyricsTranslation(
                track_id=tid, lang="ru", source_sig=alt_sig, provider="llm", model="gemma4:12b",
                prompt_ver=3, lines_json=["Вариант 1", "Вариант 2"], edited_json=[],
            ),
            LyricsTranslation(
                track_id=tid, lang="ru", source_sig=stale_sig, provider="llm", model="gemma4:12b",
                prompt_ver=3, lines_json=["Шум", "Строка 1"], edited_json=[],
            ),
        ])
        await s.commit()

        await translations._save_and_clean_orphans(
            s, track_id=tid, lang="ru", sig=active_sig, by="llm", used_model="gemma4:12b",
            prompt_ver=3, got=["Активная 1", "Активная 2"], edited=[], replace_existing=True, clean_orphans=True,
        )
        sigs = set((await s.scalars(select(LyricsTranslation.source_sig).where(LyricsTranslation.track_id == tid))).all())
        assert sigs == {active_sig, alt_sig}


@pytest.mark.asyncio
async def test_translate_guards_empty_choices_and_genius_malformed_json():
    assert translate.LLM_BATCH == 90

    empty_resp = SimpleNamespace(choices=[])
    create_mock = AsyncMock(return_value=empty_resp)

    class _FakeClient:
        model = "test-model"
        base_url = "https://openrouter.ai/api/v1"
        _client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_mock)))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    with (
        patch.object(translate, "_llm_candidates", return_value=[("https://openrouter.ai/api/v1", "sk", "m", 10.0)]),
        patch.object(ai_llm, "LLMClient", return_value=_FakeClient()),
        pytest.raises(translate.TranslateError, match="не столько строк"),
    ):
        await translate.llm_with_model(["One line"], "ru", artist="A", title="B", reference_text="x" * 9000)
    sent_messages = create_mock.await_args.kwargs["messages"]
    assert "x" * 8001 not in sent_messages[1]["content"]

    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://genius.com/api/search/song").respond(200, json={"response": {"sections": "bad-shape"}})
        with patch.object(human_translate, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock())):
            assert await human_translate.fetch_genius_translation("Queen", "Bohemian Rhapsody", "ru") is None
