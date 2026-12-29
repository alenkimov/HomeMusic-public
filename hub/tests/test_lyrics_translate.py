"""Unit and integration tests for cloud-only LLM translation, legacy purge, and Amalgama-Lab collector."""

from __future__ import annotations

from types import SimpleNamespace

import httpx2
import openai
import pytest
from sqlalchemy import select

from app import db
from app.ai import llm as ai_llm
from app.config import Settings
from app.lyrics import bg_translate, translate
from app.models.enrichment import SongFactsCache
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.system import AppSetting


@pytest.fixture(autouse=True)
def _clear_dead_cloud_cooldown():
    translate._DEAD_CLOUD_UNTIL.clear()
    yield
    translate._DEAD_CLOUD_UNTIL.clear()


def test_cloud_configured_rejects_local_and_missing_fields():
    cloud = Settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_api_key="sk-test",
        llm_model="anthropic/claude-haiku-5.5",
    )
    assert ai_llm.cloud_configured(cloud) is True

    local = Settings(
        llm_base_url="http://ollama:11434/v1",
        llm_api_key="ollama",
        llm_model="gemma4:12b",
    )
    assert ai_llm.cloud_configured(local) is False

    missing_key = Settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_api_key="",
        llm_model="anthropic/claude-haiku-5.5",
    )
    assert ai_llm.cloud_configured(missing_key) is False


def test_pretty_provider_title_formats_sources_and_models():
    assert translate.pretty_provider_title("amalgama", "amalgama:q/b") == "Amalgama-Lab (перевод человека)"
    assert translate.pretty_provider_title("genius", "genius:123") == "Genius (перевод человека)"
    assert translate.pretty_provider_title("llm_human", "amalgama+helium") == "Amalgama-Lab · караоке (Helium)"
    assert (
        translate.pretty_provider_title("llm_human", "genius+anthropic/claude-haiku-5.5")
        == "Genius · караоке (Claude Haiku 5.5)"
    )
    assert translate.pretty_provider_title("llm_human", "custom") == "Литературный перевод"
    assert translate.pretty_provider_title("llm", "helium") == "Helium"
    assert translate.pretty_provider_title("llm", "anthropic/claude-haiku-5.5") == "Claude Haiku 5.5"
    assert translate.pretty_provider_title("llm", "openai/gpt-5-mini") == "gpt-5-mini"
    assert translate.pretty_provider_title("llm", None) == "ИИ Хаба"


def test_needs_retranslate_catches_missed_english_lines_only():
    assert translate._needs_retranslate(
        "Just promise me that it won't be slow",
        "Just promise me that it won't be slow",
        "ru",
    ) is True
    assert translate._needs_retranslate(
        "Just promise me that it won't be slow",
        "Просто пообещай, что это не затянется",
        "ru",
    ) is False
    assert translate._needs_retranslate("Ooh, yeah, oh, la la la", "Ooh, yeah, oh, la la la", "ru") is False
    assert translate._needs_retranslate("Louis Vuitton", "Louis Vuitton", "ru") is False
    assert translate._needs_retranslate("Just promise me that it won't be slow", "Just promise me that it won't be slow", "en") is False
    assert translate._needs_retranslate("溺れそうな夜も一人じゃないから", "溺れそうな夜も一人じゃないから", "ru") is True
    assert translate._needs_retranslate("溺れそうな夜も一人じゃないから", "Даже в ночь, когда тонешь, ты не один", "ru") is False


def test_strip_untranslated_blanks_echoed_foreign_lines_but_keeps_edits():
    src = ["溺れそうな夜も一人じゃないから", "Just be by your side", "Ooh, yeah"]
    dst = ["溺れそうな夜も一人じゃないから", "Just be by your side", "Ooh, yeah"]
    assert translate.strip_untranslated(src, dst, "ru") == ["", "", "Ooh, yeah"]
    assert translate.strip_untranslated(src, dst, "ru", edited=frozenset({1})) == ["", "Just be by your side", "Ooh, yeah"]


@pytest.mark.asyncio
async def test_llm_retries_missed_untranslated_line(monkeypatch):
    calls: list[str] = []

    class FakeCompletions:
        async def create(self, **kwargs):
            user_msg = kwargs["messages"][1]["content"]
            calls.append(user_msg)
            if len(calls) == 1:
                content = '{"lines": ["Я пытался быть сильным", "Just promise me that it won\'t be slow", "Но я снова падаю"]}'
            else:
                content = '{"lines": ["Просто пообещай, что это не будет мучительно долго"]}'
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    class FakeClient:
        def __init__(self, **_kwargs):
            self.base_url = "https://openrouter.ai/api/v1"
            self.model = "anthropic/claude-haiku-5.5"
            self._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    cloud = Settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_api_key="sk-cloud",
        llm_model="anthropic/claude-haiku-5.5",
    )
    monkeypatch.setattr(translate, "get_settings", lambda: cloud)
    monkeypatch.setattr(ai_llm, "LLMClient", FakeClient)

    out = await translate.llm(
        ["I tried to be strong", "Just promise me that it won't be slow", "But I am falling again"],
        "ru",
        artist="The Weeknd",
        title="The Abyss",
    )
    assert len(calls) == 2
    assert out == [
        "Я пытался быть сильным",
        "Просто пообещай, что это не будет мучительно долго",
        "Но я снова падаю",
    ]


@pytest.fixture
async def isolated_db(hub_env, db_url):
    del hub_env
    bg_translate._skip_sigs.clear()
    bg_translate._amalgama_missed_sigs.clear()
    bg_translate._probed_track_ids.clear()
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


@pytest.mark.asyncio
async def test_bg_translate_pick_next_compiles(isolated_db):
    del isolated_db
    async with db.session_scope() as s:
        picked = await bg_translate._pick_next(s, "ru")
    assert picked is None


@pytest.mark.asyncio
async def test_translate_v3_preserves_order_stanza_breaks_without_local_extra_body(monkeypatch):
    captured_extra: list[object] = []
    captured_user: list[str] = []

    class FakeCompletions:
        async def create(self, **kwargs):
            captured_extra.append(kwargs.get("extra_body"))
            captured_user.append(str(kwargs["messages"][1]["content"]))
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content='{"tone": "male narrator, informal", "lines": ["Привет", "Снова привет", "Привет"]}'
                        )
                    )
                ]
            )

    class FakeClient:
        def __init__(self, **_kwargs):
            self.base_url = "https://openrouter.ai/api/v1"
            self.model = "anthropic/claude-haiku-5.5"
            self._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    cloud = Settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_api_key="sk-cloud",
        llm_model="anthropic/claude-haiku-5.5",
    )
    monkeypatch.setattr(translate, "get_settings", lambda: cloud)
    monkeypatch.setattr(ai_llm, "LLMClient", FakeClient)

    out, provider, model = await translate.translate_with_model(
        ["Hello", "", "Hello again", "Hello"],
        "ru",
        artist="Artist",
        title="Song",
    )
    assert provider == "llm"
    assert model == "anthropic/claude-haiku-5.5"
    assert out == ["Привет", "", "Снова привет", "Привет"]
    assert captured_extra == [None]
    assert "1. Hello\n\n2. Hello again\n3. Hello" in captured_user[0]
    assert translate.PROMPT_VERSION == 3
    assert translate.LLM_BATCH == 90


@pytest.mark.asyncio
async def test_cloud_only_rejects_local_and_cools_down_on_403(monkeypatch):
    local_only = Settings(
        llm_base_url="http://ollama:11434/v1",
        llm_api_key="ollama",
        llm_model="gemma4:12b",
    )
    monkeypatch.setattr(translate, "get_settings", lambda: local_only)
    with pytest.raises(translate.TranslateError, match="Облачный ИИ"):
        await translate.llm_with_model(["One line"], "ru", artist="A", title="B")

    calls = 0

    class FakeCompletions:
        async def create(self, **kwargs):
            nonlocal calls
            calls += 1
            req = httpx2.Request("POST", "https://api.cloudflare.com/ai/v1/chat/completions")
            resp = httpx2.Response(403, request=req)
            raise openai.PermissionDeniedError("denied", response=resp, body={"error": {"message": "denied"}})

    class FakeClient:
        def __init__(self, *, base_url: str, model: str, **_kwargs):
            self.base_url = base_url
            self.model = model
            self._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    cloud = Settings(
        llm_base_url="https://api.cloudflare.com/ai/v1",
        llm_api_key="sk-cf",
        llm_model="anthropic/claude-haiku-5.5",
    )
    monkeypatch.setattr(translate, "get_settings", lambda: cloud)
    monkeypatch.setattr(ai_llm, "LLMClient", FakeClient)

    with pytest.raises(translate.TranslateError, match="PermissionDeniedError"):
        await translate.llm_with_model(["One line"], "ru", artist="A", title="B")
    assert calls == 1

    # Second call during cooldown raises cleanly without hammering the dead cloud endpoint.
    with pytest.raises(translate.TranslateError, match="временно недоступен"):
        await translate.llm_with_model(["One line"], "ru", artist="A", title="B")
    assert calls == 1


@pytest.mark.asyncio
async def test_purge_legacy_translations_and_snapshot_buckets(isolated_db):
    del isolated_db
    async with db.session_scope() as s:
        specs = [
            ("Amalgama Track", "amalgama", "amalgama:a/b", 1),
            ("Amalgama Helium", "llm_human", "amalgama+helium", 3),
            ("Genius Track", "genius", "genius:123", 1),
            ("Helium Track", "llm", "helium", 3),
            ("Cloud Track", "llm", "anthropic/claude-haiku-5.5", 3),
            ("Legacy Google", "google", None, 1),
            ("Legacy MyMemory", "mymemory", None, 1),
            ("Legacy Null Model", "llm", None, 3),
            ("Legacy Gemma", "llm", "gemma4:12b", 3),
            ("Legacy Amalgama Gemma", "llm_human", "amalgama+gemma4:12b", 3),
            ("Legacy Prompt v2", "llm", "anthropic/claude-haiku-5.5", 2),
        ]
        tids: dict[str, int] = {}
        for title, provider, model, prompt_ver in specs:
            tr = Track(title=title, artist="Test Artist", fingerprint=f"test artist|{title.lower()}", duration_s=180)
            s.add(tr)
            await s.flush()
            tids[title] = tr.id
            plain = "Hello world\nSecond English line"
            s.add(Lyrics(track_id=tr.id, kind="plain", source="lrclib", plain=plain, search_text=plain.lower()))
            s.add(LyricsTranslation(
                track_id=tr.id,
                lang="ru",
                source_sig="sig_" + str(tr.id),
                provider=provider,
                model=model,
                prompt_ver=prompt_ver,
                lines_json=["Привет мир", "Вторая строка"],
                edited_json=[],
            ))

        s.add_all([
            SongFactsCache(
                lookup_key="genius:a|gemma",
                status="found",
                source_lang="en",
                payload_json={"about": "About"},
                ru_json={"about": "Старый перевод"},
                translated_model="gemma4:12b",
            ),
            SongFactsCache(
                lookup_key="genius:a|helium",
                status="found",
                source_lang="en",
                payload_json={"about": "About"},
                ru_json={"about": "Чистый перевод"},
                translated_model="helium",
            ),
            AppSetting(key="lyrics_translate", value_json={"providers": [{"id": "llm", "on": True}]}),
            AppSetting(key=bg_translate.BG_LIVE_KEY, value_json={"state": "idle", "note": "Тихий режим до 01:00"}),
        ])
        await s.commit()

    async with db.session_scope() as s:
        summary = await bg_translate.purge_legacy_translations(s)
        await s.commit()
    assert summary == {"lyrics_translations": 6, "song_facts": 1, "settings": 2}

    async with db.session_scope() as s:
        remaining = {
            r.track_id for r in (await s.scalars(select(LyricsTranslation))).all()
        }
        assert remaining == {
            tids["Amalgama Track"],
            tids["Amalgama Helium"],
            tids["Genius Track"],
            tids["Helium Track"],
            tids["Cloud Track"],
        }
        gemma_fact = await s.get(SongFactsCache, "genius:a|gemma")
        helium_fact = await s.get(SongFactsCache, "genius:a|helium")
        assert gemma_fact is not None and gemma_fact.ru_json is None and gemma_fact.translated_model is None
        assert helium_fact is not None and helium_fact.ru_json == {"about": "Чистый перевод"}
        assert await s.get(AppSetting, "lyrics_translate") is None
        assert await s.get(AppSetting, bg_translate.BG_LIVE_KEY) is None

        snap = await bg_translate.snapshot(s)
        assert snap.configured is True
        assert snap.fresh == 5
        assert snap.human_amalgama == 2
        assert snap.human_genius == 1
        assert snap.helium == 1
        assert snap.cloud == 1
        assert snap.untranslated == 6
        assert snap.total == 11


@pytest.mark.asyncio
async def test_pick_next_advances_past_120_probed_misses(isolated_db):
    del isolated_db
    created_ids: list[int] = []
    async with db.session_scope() as s:
        for i in range(125):
            tr = Track(title=f"Track {i}", artist="Artist", fingerprint=f"artist|track {i}", duration_s=180)
            s.add(tr)
            await s.flush()
            plain = f"Hello English world line {i}\nSecond English line {i}"
            s.add(Lyrics(track_id=tr.id, kind="plain", source="lrclib", plain=plain, search_text=plain.lower()))
            created_ids.append(tr.id)
        await s.commit()

    # Descending Track.id order: probing the newest 120 must still yield track #121+ from SQL.
    newest_120 = sorted(created_ids, reverse=True)[:120]
    remaining_5 = set(created_ids) - set(newest_120)
    bg_translate._probed_track_ids.update(newest_120)

    async with db.session_scope() as s:
        picked = await bg_translate._pick_next(s, "ru")
    assert picked is not None
    assert picked[0] in remaining_5
