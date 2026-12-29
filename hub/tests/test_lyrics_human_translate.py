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
    bg_translate._probed_track_ids.clear()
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
        bg_translate._probed_track_ids.clear()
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
        patch.object(ai_llm, "cloud_configured", return_value=True),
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

    # Without cloud LLM configured, Genius is not scraped after an Amalgama exact miss.
    with (
        patch.object(ai_llm, "cloud_configured", return_value=False),
        patch.object(human_translate, "fetch_amalgama_pairs", AsyncMock(return_value=None)),
        patch.object(human_translate, "fetch_genius_translation", AsyncMock()) as genius_mock,
    ):
        assert await human_translate.find_human_translation(lines, "ru", artist="A", title="B", prefer_cloud_llm=True) is None
        assert genius_mock.await_count == 0


@pytest.mark.asyncio
async def test_is_clean_translation_and_dirty_row_purged_instead_of_served(isolated_db):
    from app.db import session_scope

    amalgama_row = LyricsTranslation(provider="amalgama", model="amalgama:q/b", prompt_ver=1)
    genius_row = LyricsTranslation(provider="genius", model="genius:1", prompt_ver=1)
    human_helium = LyricsTranslation(provider="llm_human", model="amalgama+helium", prompt_ver=3)
    human_gemma = LyricsTranslation(provider="llm_human", model="amalgama+gemma4:12b", prompt_ver=3)
    cloud_v3 = LyricsTranslation(provider="llm", model="anthropic/claude-haiku-5.5", prompt_ver=3)
    local_v2 = LyricsTranslation(provider="llm", model="gemma4:12b", prompt_ver=2)
    local_v3 = LyricsTranslation(provider="llm", model="gemma4:12b", prompt_ver=3)
    legacy_google = LyricsTranslation(provider="google", model=None, prompt_ver=1)
    legacy_mymemory = LyricsTranslation(provider="mymemory", model=None, prompt_ver=1)
    no_model_v3 = LyricsTranslation(provider="llm", model=None, prompt_ver=3)

    assert translations.is_clean_translation(amalgama_row) is True
    assert translations.is_clean_translation(genius_row) is True
    assert translations.is_clean_translation(human_helium) is True
    assert translations.is_clean_translation(cloud_v3) is True
    assert translations.is_clean_translation(human_gemma) is False
    assert translations.is_clean_translation(local_v2) is False
    assert translations.is_clean_translation(local_v3) is False
    assert translations.is_clean_translation(legacy_google) is False
    assert translations.is_clean_translation(legacy_mymemory) is False
    assert translations.is_clean_translation(no_model_v3) is False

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
        # Dirty Gemma row on active sig (old edits must NOT carry over and row must NOT be served on failure)
        s.add(LyricsTranslation(
            track_id=tid,
            lang="ru",
            source_sig=active_sig,
            provider="llm",
            model="gemma4:12b",
            prompt_ver=2,
            lines_json=["Старая 1", "Грязная правка", "Старая 3"],
            edited_json=[1],
        ))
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

    # On failure, dirty row is deleted and TranslateError propagates honestly (no dirty fallback!).
    async with session_scope() as s:
        track = await s.get_one(Track, tid)
        with (
            patch.object(human_translate, "find_human_translation", AsyncMock(return_value=None)),
            patch.object(
                translate,
                "translate_with_model",
                AsyncMock(side_effect=translate.TranslateError("ИИ недоступен")),
            ),
            pytest.raises(translate.TranslateError, match="ИИ недоступен"),
        ):
            await translations.get(s, track, "ru")

    async with session_scope() as s:
        assert await s.get(LyricsTranslation, (tid, "ru", active_sig)) is None

    # Successful human fetch saves clean row and deletes unedited orphan.
    async with session_scope() as s:
        track = await s.get_one(Track, tid)
        with patch.object(
            human_translate,
            "find_human_translation",
            AsyncMock(return_value=(["Новая 1", "Новая 2", "Новая 3"], "amalgama", "amalgama:doja_cat/wont_bite")),
        ):
            res_up = await translations.get(s, track, "ru")
    assert res_up.provider == "amalgama"
    assert res_up.lines == ["Новая 1", "Новая 2", "Новая 3"]
    assert res_up.edited == []

    # Hand edit on a CLEAN row survives force=True re-translation.
    async with session_scope() as s:
        await translations.edit(s, tid, "ru", 1, "Чистая правка")
    async with session_scope() as s:
        track = await s.get_one(Track, tid)
        with patch.object(
            human_translate,
            "find_human_translation",
            AsyncMock(return_value=(["Ещё 1", "Ещё 2", "Ещё 3"], "amalgama", "amalgama:doja_cat/wont_bite")),
        ):
            res_force = await translations.get(s, track, "ru", force=True)
    assert res_force.lines == ["Ещё 1", "Чистая правка", "Ещё 3"]
    assert res_force.edited == [1]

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

    async with session_scope() as s:
        picked = await bg_translate._pick_next(s, "ru")
        snap = await bg_translate.snapshot(s)
    assert picked == (tid, "Doja Cat", "Won't Bite")
    assert snap.fresh == 0
    assert snap.untranslated == 1
    assert snap.total == 1


@pytest.mark.asyncio
async def test_bg_translate_skips_clean_cloud_v3_and_try_amalgama_only_saves_clean(isolated_db):
    from app.db import session_scope

    async with session_scope() as s:
        cloud_track = Track(
            title="Cloud Song",
            artist="Artist A",
            fingerprint="artist a|cloud song",
            duration_s=200,
        )
        amalgama_track = Track(
            title="Bohemian Rhapsody",
            artist="Queen",
            fingerprint="queen|bohemian rhapsody",
            duration_s=240,
        )
        s.add_all([cloud_track, amalgama_track])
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

        ama_lines = ["Is this the real life?", "Is this just fantasy?"]
        s.add(Lyrics(
            track_id=amalgama_track.id,
            kind="plain",
            source="lrclib",
            plain="\n".join(ama_lines),
            search_text="\n".join(ama_lines).lower(),
        ))
        await s.commit()
        ama_tid = amalgama_track.id

    async with session_scope() as s:
        picked = await bg_translate._pick_next(s, "ru")
    assert picked == (ama_tid, "Queen", "Bohemian Rhapsody")

    with patch.object(
        human_translate,
        "find_amalgama_exact",
        AsyncMock(return_value=(["Реальная жизнь?", "Просто фантазия?"], "amalgama", "amalgama:queen/bohemian_rhapsody")),
    ):
        assert await bg_translate.try_amalgama_only(ama_tid, "ru") is True

    async with session_scope() as s:
        saved = await s.get(LyricsTranslation, (ama_tid, "ru", translations.sig_of(ama_lines)))
        assert saved is not None and saved.provider == "amalgama"
        assert await bg_translate._pick_next(s, "ru") is None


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
                track_id=tid, lang="ru", source_sig=alt_sig, provider="llm", model="anthropic/claude-haiku-5.5",
                prompt_ver=3, lines_json=["Вариант 1", "Вариант 2"], edited_json=[],
            ),
            LyricsTranslation(
                track_id=tid, lang="ru", source_sig=stale_sig, provider="llm", model="anthropic/claude-haiku-5.5",
                prompt_ver=3, lines_json=["Шум", "Строка 1"], edited_json=[],
            ),
        ])
        await s.commit()

        await translations._save_and_clean_orphans(
            s, track_id=tid, lang="ru", sig=active_sig, by="llm", used_model="anthropic/claude-haiku-5.5",
            prompt_ver=3, got=["Активная 1", "Активная 2"], edited=[], replace_existing=True, preserve_edits=True,
            clean_orphans=True,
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
        patch.object(translate, "_cloud_config", return_value=("https://openrouter.ai/api/v1", "sk", "m", 10.0)),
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
