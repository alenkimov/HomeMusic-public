"""Tests for Genius song facts, verified annotations, caching, and Russian LLM translation."""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app import config, song_facts
from app.api import song_facts as song_facts_api
from app.db import session_scope
from app.matching.normalize import fingerprint
from app.models.base import utcnow
from app.models.enrichment import SongFactsCache
from tests.support import app_client, filed_track, offline_respx


@pytest.fixture
async def facts_env(hub_env, monkeypatch):
    del hub_env
    song_facts._LOCKS.clear()
    song_facts._TRANSLATE_FAIL_UNTIL.clear()
    song_facts._DEAD_LLM_UNTIL.clear()
    monkeypatch.setattr(song_facts, "_GENIUS_LIMITER", SimpleNamespace(wait=AsyncMock()))

    from app import main as main_mod

    if song_facts_api.router not in main_mod.ROUTERS:
        monkeypatch.setattr(main_mod, "ROUTERS", (*main_mod.ROUTERS, song_facts_api.router))
    app = main_mod.create_app()

    def nd_handler(request: httpx.Request) -> httpx.Response:
        ok = {"status": "ok", "version": "1.16.1"}
        if request.url.path.endswith("getUser"):
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": True}}})
        return httpx.Response(200, json={"subsonic-response": ok})

    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd_handler)
            async with app_client(app) as client:
                async with session_scope() as s:
                    t_ru = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Noize MC/Vydyhaj.mp3",
                        nd_song_id="ndNoize",
                        artist="Noize MC, Монеточка",
                        title="Выдыхай",
                        duration_s=210,
                        ref="ym:11111",
                        fingerprint=fingerprint("Noize MC", "Выдыхай"),
                    )
                    t_en = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Eminem/Stan.mp3",
                        nd_song_id="ndStan",
                        artist="Eminem",
                        title="Stan",
                        duration_s=404,
                        ref="sp:stan123",
                        fingerprint=fingerprint("Eminem", "Stan"),
                    )
                    t_empty = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Unknown/Noise.mp3",
                        nd_song_id="ndEmpty",
                        artist="Obscure Artist",
                        title="Nothing Here",
                        duration_s=120,
                        ref="dz:99999",
                        fingerprint=fingerprint("Obscure Artist", "Nothing Here"),
                    )
                    s.add_all([t_ru, t_en, t_empty])
                    await s.flush()
                    t_ru_id, t_en_id, t_empty_id = t_ru.id, t_en.id, t_empty.id
                yield {
                    "client": client,
                    "mock": mock,
                    "t_ru": t_ru_id,
                    "t_en": t_en_id,
                    "t_empty": t_empty_id,
                }
    song_facts._LOCKS.clear()
    song_facts._TRANSLATE_FAIL_UNTIL.clear()
    song_facts._DEAD_LLM_UNTIL.clear()


async def test_russian_song_facts_cached_without_llm(facts_env, monkeypatch):
    c = facts_env["client"]
    mock = facts_env["mock"]

    monkeypatch.setenv("LLM_API_KEY", "sk-should-not-be-called")
    config.get_settings.cache_clear()

    search_route = mock.get("https://genius.com/api/search/song").respond(
        200,
        json={
            "response": {
                "sections": [
                    {
                        "hits": [
                            {
                                "type": "song",
                                "result": {
                                    "id": 77701,
                                    "title": "Выдыхай (Breathe Out)",
                                    "artist_names": "Noize MC",
                                    "primary_artist": {"name": "Noize MC"},
                                    "url": "https://genius.com/Noize-mc-vydyhaj-lyrics",
                                },
                            }
                        ]
                    }
                ]
            }
        },
    )
    song_route = mock.get("https://genius.com/api/songs/77701").respond(
        200,
        json={
            "response": {
                "song": {
                    "id": 77701,
                    "title": "Выдыхай",
                    "artist_names": "Noize MC",
                    "url": "https://genius.com/Noize-mc-vydyhaj-lyrics",
                    "language": "ru",
                    "description": {
                        "plain": "Трек рассказывает о попытке выдохнуть тревогу и выстоять в трудный момент."
                    },
                    "verified_annotations_by": [{"id": 5001, "name": "Noize MC"}],
                    "song_relationships": [
                        {
                            "relationship_type": "samples",
                            "songs": [
                                {
                                    "title": "Старый мотив",
                                    "artist_names": "Кино",
                                    "url": "https://genius.com/Kino-sample",
                                }
                            ],
                        },
                        {
                            "relationship_type": "sampled_in",
                            "songs": [{"title": "Трибьют 1"}, {"title": "Трибьют 2"}],
                        },
                    ],
                    "producer_artists": [{"name": "Noize MC"}],
                    "writer_artists": [{"name": "Иван Алексеев"}],
                    "recording_location": "Студия в Москве",
                    "release_date_for_display": "15 мая 2020",
                }
            }
        },
    )
    ref_route = mock.get("https://genius.com/api/referents").respond(
        200,
        json={
            "response": {
                "referents": [
                    {
                        "is_description": False,
                        "is_image": False,
                        "fragment": "Выдыхай, пока горит огонь",
                        "annotations": [
                            {
                                "body": {"plain": "Эта строчка отсылает к живому концертному исполнению в Москве."},
                                "verified": False,
                                "cosigned_by": [],
                                "votes_total": 12,
                                "authors": [{"user": {"id": 5001, "name": "Noize MC"}}],
                            }
                        ],
                    }
                ]
            }
        },
    )
    llm_route = mock.post("https://openrouter.ai/api/v1/chat/completions").respond(500)

    resp = await c.get("/api/song-facts", params={"track_id": facts_env["t_ru"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["found"] is True
    assert body["language"] == "ru"
    assert body["translated"] is False
    assert body["about"].startswith("Трек рассказывает")
    assert body["sampled_in_count"] == 2
    assert body["producers"] == ["Noize MC"]
    assert body["writers"] == ["Иван Алексеев"]
    assert body["recording_location"] == "Студия в Москве"
    assert body["release_date"] == "15 мая 2020"
    assert body["relations"] == [
        {
            "kind": "samples",
            "title": "Старый мотив",
            "artist": "Кино",
            "url": "https://genius.com/Kino-sample",
        }
    ]
    assert len(body["annotations"]) == 1
    assert body["annotations"][0]["verified"] is True
    assert body["annotations"][0]["author"] == "Noize MC"
    assert llm_route.call_count == 0
    assert search_route.call_count == 1
    assert song_route.call_count == 1
    assert ref_route.call_count == 1

    async with session_scope() as s:
        row = await s.get(SongFactsCache, "genius:noize mc|выдыхай")
        assert row is not None
        assert row.status == "found"
        assert row.source_lang == "ru"
        assert row.ru_json is None
        assert row.track_id == facts_env["t_ru"]

    # Second call uses DB cache without hitting Genius again.
    resp2 = await c.get("/api/song-facts", params={"nd_song_id": "ndNoize"})
    assert resp2.status_code == 200
    assert resp2.json()["about"] == body["about"]
    assert search_route.call_count == 1


async def test_english_song_verified_badge_and_llm_translation(facts_env, monkeypatch):
    c = facts_env["client"]
    mock = facts_env["mock"]

    monkeypatch.setenv("LLM_API_KEY", "sk-test-facts")
    config.get_settings.cache_clear()

    mock.get("https://genius.com/api/search/song").respond(
        200,
        json={
            "response": {
                "sections": [
                    {
                        "hits": [
                            {
                                "type": "song",
                                "result": {
                                    "id": 99999,
                                    "title": "Stan",
                                    "artist_names": "Genius Russian Translations",
                                    "primary_artist": {"name": "Genius Russian Translations"},
                                },
                            },
                            {
                                "type": "song",
                                "result": {
                                    "id": 2357,
                                    "title": "Stan",
                                    "artist_names": "Eminem",
                                    "primary_artist": {"name": "Eminem"},
                                    "url": "https://genius.com/Eminem-stan-lyrics",
                                },
                            },
                        ]
                    }
                ]
            }
        },
    )
    mock.get("https://genius.com/api/songs/2357").respond(
        200,
        json={
            "response": {
                "song": {
                    "id": 2357,
                    "title": "Stan",
                    "artist_names": "Eminem",
                    "url": "https://genius.com/Eminem-stan-lyrics",
                    "language": "en",
                    "description": {"plain": "?"},
                    "verified_annotations_by": [{"id": 9001, "name": "Eminem"}],
                    "song_relationships": [
                        {
                            "relationship_type": "samples",
                            "songs": [
                                {
                                    "title": "Thank You",
                                    "artist_names": "Dido",
                                    "url": "https://genius.com/Dido-thank-you-lyrics",
                                }
                            ],
                        }
                    ],
                    "producer_artists": [{"name": "The 45 King"}],
                    "writer_artists": [{"name": "Eminem"}, {"name": "Dido"}],
                }
            }
        },
    )
    long_essay = ("Eminem uses Stan as a cautionary story about parasocial obsession. " * 20).strip()
    mock.get("https://genius.com/api/referents").respond(
        200,
        json={
            "response": {
                "referents": [
                    {
                        "is_description": True,
                        "is_image": False,
                        "fragment": "Should be ignored as description",
                        "annotations": [{"body": {"plain": "Long enough description body that must be ignored."}, "votes_total": 99}],
                    },
                    {
                        "is_description": False,
                        "is_image": False,
                        "fragment": "Dear Slim, I wrote you, but you still ain't callin'",
                        "annotations": [
                            {
                                # Random user with role_for_display="verified_artist" on another profile: MUST NOT be marked verified!
                                "body": {"plain": "This opening line sets the obsessive epistolary tone of the track."},
                                "verified": False,
                                "cosigned_by": [],
                                "votes_total": 18,
                                "authors": [
                                    {
                                        "user": {
                                            "id": 44444,
                                            "name": "RandomVerifiedArtist",
                                            "role_for_display": "verified_artist",
                                        }
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "is_description": False,
                        "is_image": False,
                        "fragment": "My tea's gone cold, I'm wondering why",
                        "annotations": [
                            {
                                "body": {"plain": long_essay},
                                "verified": False,
                                "cosigned_by": [],
                                "votes_total": 5,
                                "authors": [{"user": {"id": 9001, "name": "Eminem"}}],
                            }
                        ],
                    },
                    {
                        "is_description": False,
                        "is_image": False,
                        "fragment": "Low-vote unverified lyric",
                        "annotations": [
                            {
                                "body": {"plain": "Not enough votes to qualify for the top facts list."},
                                "verified": False,
                                "cosigned_by": [],
                                "votes_total": 2,
                                "authors": [{"user": {"id": 123, "name": "Anon"}}],
                            }
                        ],
                    },
                ]
            }
        },
    )

    llm_route = mock.post("https://openrouter.ai/api/v1/chat/completions").respond(
        200,
        json={
            "id": "chatcmpl-1",
            "model": "anthropic/claude-haiku-5.5",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "save_russian_song_facts",
                                    "arguments": (
                                        '{"about": "", "annotations": ['
                                        '"Эминем объясняет, что образ Стэна стал предостережением о слепом фанатизме.", '
                                        '"Первая строчка сразу задаёт тревожный тон безответного письма."'
                                        "]}"
                                    ),
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 60},
        },
    )

    resp = await c.get("/api/song-facts", params={"track_id": facts_env["t_en"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["found"] is True
    assert body["about"] is None  # "?" ignored
    assert body["language"] == "en"
    assert body["translated"] is True
    assert llm_route.call_count == 1
    assert len(body["annotations"]) == 2
    # Verified artist note sorted first even with lower votes (5 vs 18).
    assert body["annotations"][0]["verified"] is True
    assert body["annotations"][0]["author"] == "Eminem"
    assert body["annotations"][0]["fragment"] == "My tea's gone cold, I'm wondering why"
    assert "Эминем объясняет" in body["annotations"][0]["body"]
    # False-positive role_for_display rejected.
    assert body["annotations"][1]["verified"] is False
    assert body["annotations"][1]["author"] is None
    assert "Первая строчка" in body["annotations"][1]["body"]

    async with session_scope() as s:
        row = await s.get(SongFactsCache, "genius:eminem|stan")
        assert row is not None
        assert row.status == "found"
        assert row.source_lang == "en"
        assert row.ru_json is not None
        assert row.translated_model == "anthropic/claude-haiku-5.5"
        anns = row.payload_json["annotations"]
        assert isinstance(anns, list) and isinstance(anns[0], dict)
        assert len(str(anns[0]["body"])) <= 850


async def test_empty_song_facts_and_read_time_translation_backfill(facts_env, monkeypatch):
    c = facts_env["client"]
    mock = facts_env["mock"]

    search_route = mock.get("https://genius.com/api/search/song").respond(
        200,
        json={"response": {"sections": [{"hits": []}]}},
    )

    resp = await c.get("/api/song-facts", params={"track_id": facts_env["t_empty"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["found"] is False
    assert search_route.call_count == 1

    async with session_scope() as s:
        row = await s.get(SongFactsCache, "genius:obscure artist|nothing here")
        assert row is not None
        assert row.status == "empty"

    # Negative cache prevents another Genius request.
    resp_cached = await c.get("/api/song-facts", params={"track_id": facts_env["t_empty"]})
    assert resp_cached.status_code == 200
    assert resp_cached.json()["found"] is False
    assert search_route.call_count == 1

    # Seed an untranslated English cache entry and verify read-time translation backfill when LLM becomes configured.
    async with session_scope() as s:
        now = utcnow()
        s.add(
            SongFactsCache(
                lookup_key="genius:doja cat|paint the town red",
                status="found",
                genius_song_id=8888,
                genius_url="https://genius.com/Doja-cat-paint-the-town-red-lyrics",
                source_lang="en",
                payload_json={
                    "title": "Paint the Town Red",
                    "artist": "Doja Cat",
                    "about": "Doja Cat addresses public scrutiny and her artistic reinvention on this single.",
                    "annotations": [],
                    "relations": [],
                    "sampled_in_count": 0,
                    "producers": ["Earl on the Beat"],
                    "writers": ["Doja Cat"],
                },
                ru_json=None,
                fetched_at=now - timedelta(days=1),
                updated_at=now - timedelta(days=1),
            )
        )
        await s.commit()

    monkeypatch.setenv("LLM_API_KEY", "sk-test-backfill")
    config.get_settings.cache_clear()

    llm_route = mock.post("https://openrouter.ai/api/v1/chat/completions").respond(
        200,
        json={
            "id": "chatcmpl-2",
            "model": "anthropic/claude-haiku-5.5",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_2",
                                "type": "function",
                                "function": {
                                    "name": "save_russian_song_facts",
                                    "arguments": (
                                        '{"about": "В этом сингле Doja Cat отвечает на волну критики и меняет звучание.", '
                                        '"annotations": []}'
                                    ),
                                },
                            }
                        ],
                    },
                }
            ],
        },
    )

    resp_bf = await c.get(
        "/api/song-facts",
        params={"artist": "Doja Cat", "title": "Paint the Town Red"},
    )
    assert resp_bf.status_code == 200, resp_bf.text
    bf = resp_bf.json()
    assert bf["found"] is True
    assert bf["translated"] is True
    assert bf["about"].startswith("В этом сингле Doja Cat")
    assert llm_route.call_count == 1

    async with session_scope() as s:
        rows = (await s.execute(select(SongFactsCache).where(SongFactsCache.lookup_key == "genius:doja cat|paint the town red"))).scalars().all()
        assert len(rows) == 1
        assert rows[0].ru_json is not None
        assert rows[0].translated_model == "anthropic/claude-haiku-5.5"


async def test_transliterated_hit_llm_fallback_force_and_missing_query(facts_env, monkeypatch):
    c = facts_env["client"]
    mock = facts_env["mock"]

    # Missing artist/title returns empty without calling Genius.
    r_none = await c.get("/api/song-facts")
    assert r_none.status_code == 200
    assert r_none.json()["found"] is False

    # LLM fails with 500 -> English facts still return gracefully without failing.
    monkeypatch.setenv("LLM_API_KEY", "sk-test-fail")
    config.get_settings.cache_clear()

    search_route = mock.get("https://genius.com/api/search/song").respond(
        200,
        json={
            "response": {
                "sections": [
                    {
                        "hits": [
                            {
                                "type": "song",
                                "result": {
                                    "id": 3001,
                                    "title": "Группа крови (Blood Type)",
                                    "artist_names": "КИНО (KINO)",
                                    "primary_artist": {"name": "КИНО (KINO)"},
                                    "url": "https://genius.com/Kino-gruppa-krovi-lyrics",
                                },
                            }
                        ]
                    }
                ]
            }
        },
    )
    mock.get("https://genius.com/api/songs/3001").respond(
        200,
        json={
            "response": {
                "song": {
                    "id": 3001,
                    "title": "Группа крови (Blood Type)",
                    "artist_names": "КИНО (KINO)",
                    "url": "https://genius.com/Kino-gruppa-krovi-lyrics",
                    "language": "en",
                    "description": {
                        "plain": "One of the most iconic post-punk anthems of Soviet late-1980s rock."
                    },
                    "song_relationships": [],
                    "producer_artists": [],
                    "writer_artists": [{"name": "Viktor Tsoi"}],
                }
            }
        },
    )
    mock.get("https://genius.com/api/referents").respond(200, json={"response": {"referents": []}})
    mock.post("https://openrouter.ai/api/v1/chat/completions").respond(500)

    r_kino = await c.get("/api/song-facts", params={"artist": "Кино", "title": "Группа крови"})
    assert r_kino.status_code == 200, r_kino.text
    body = r_kino.json()
    assert body["found"] is True
    assert body["translated"] is False
    assert body["language"] == "en"
    assert "post-punk anthems" in body["about"]
    assert search_route.call_count == 1

    # force=True bypasses cache and re-fetches from Genius.
    r_forced = await c.get(
        "/api/song-facts",
        params={"artist": "Кино", "title": "Группа крови", "force": "true"},
    )
    assert r_forced.status_code == 200
    assert r_forced.json()["found"] is True
    assert search_route.call_count == 2


async def test_helpers_non_ru_cyrillic_cooldown_and_admin_force_gate(facts_env, monkeypatch):
    from app.auth import current_user
    from app.models.accounts import User

    assert song_facts.make_lookup_key("", "Title") == ""
    assert song_facts.make_lookup_key("Noize MC, Монеточка", "Выдыхай") == "genius:noize mc|выдыхай"
    assert song_facts.sanitize_http_url("https://genius.com/test") == "https://genius.com/test"
    assert song_facts.sanitize_http_url("javascript:alert(1)") is None
    assert song_facts.sanitize_http_url("/relative/path") is None

    payload, lang, has_facts = song_facts._build_payload(
        {
            "title": "Обійми",
            "artist_names": "Океан Ельзи",
            "language": "en",
            "description": {"plain": "Ця пісня розповідає про світло та надію у темні часи."},
        },
        [],
        fallback_artist="Океан Ельзи",
        fallback_title="Обійми",
    )
    assert has_facts is True
    assert lang == "en"
    assert payload["title"] == "Обійми"

    # Negative cooldown prevents re-calling failing LLM on subsequent opens unless force=True.
    c = facts_env["client"]
    mock = facts_env["mock"]
    monkeypatch.setenv("LLM_API_KEY", "sk-test-cooldown")
    config.get_settings.cache_clear()

    async with session_scope() as s:
        now = utcnow()
        s.add(
            SongFactsCache(
                lookup_key="genius:okean elzy|obiimy",
                status="found",
                genius_song_id=5555,
                genius_url="https://genius.com/Okean-elzy-obiimy-lyrics",
                source_lang="en",
                payload_json=payload,
                ru_json=None,
                fetched_at=now - timedelta(hours=1),
                updated_at=now - timedelta(hours=1),
            )
        )

    llm_route = mock.post("https://openrouter.ai/api/v1/chat/completions").respond(400, json={"error": {"message": "bad"}})
    r1 = await c.get("/api/song-facts", params={"artist": "Okean Elzy", "title": "Obiimy"})
    assert r1.status_code == 200
    assert r1.json()["found"] is True
    assert r1.json()["translated"] is False
    calls_after_r1 = llm_route.call_count
    assert calls_after_r1 >= 1

    r2 = await c.get("/api/song-facts", params={"artist": "Okean Elzy", "title": "Obiimy"})
    assert r2.status_code == 200
    assert llm_route.call_count == calls_after_r1

    # Non-admin force=true must NOT bypass cache or cooldown.
    search_route = mock.get("https://genius.com/api/search/song").respond(200, json={"response": {"sections": []}})
    app = c._transport.app
    app.dependency_overrides[current_user] = lambda: User(id=99, nd_username="listener", nd_password_enc="", is_admin=False)
    try:
        r_non_admin = await c.get(
            "/api/song-facts",
            params={"artist": "Okean Elzy", "title": "Obiimy", "force": "true"},
        )
        assert r_non_admin.status_code == 200
        assert search_route.call_count == 0
        assert llm_route.call_count == calls_after_r1
    finally:
        app.dependency_overrides.pop(current_user, None)


async def test_cloud_403_falls_back_to_local_ollama_and_cools_down(facts_env, monkeypatch):
    import json

    c = facts_env["client"]
    mock = facts_env["mock"]

    monkeypatch.setenv("LLM_BASE_URL", "https://api.cloudflare.com/client/v4/accounts/acc1/ai/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-cf-test")
    monkeypatch.setenv("LLM_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.setenv("LYRICS_LLM_BASE_URL", "http://ollama:11434/v1")
    monkeypatch.setenv("LYRICS_LLM_MODEL", "gemma4:12b")
    config.get_settings.cache_clear()

    mock.get("https://genius.com/api/search/song").respond(
        200,
        json={
            "response": {
                "sections": [
                    {
                        "hits": [
                            {
                                "type": "song",
                                "result": {
                                    "id": 2357,
                                    "title": "Stan",
                                    "artist_names": "Eminem",
                                    "primary_artist": {"name": "Eminem"},
                                    "url": "https://genius.com/Eminem-stan-lyrics",
                                },
                            }
                        ]
                    }
                ]
            }
        },
    )
    mock.get("https://genius.com/api/songs/2357").respond(
        200,
        json={
            "response": {
                "song": {
                    "id": 2357,
                    "title": "Stan",
                    "artist_names": "Eminem",
                    "url": "https://genius.com/Eminem-stan-lyrics",
                    "language": "en",
                    "description": {"plain": "Eminem writes an unsettling cautionary tale about fan obsession."},
                    "song_relationships": [],
                    "producer_artists": [],
                    "writer_artists": [{"name": "Eminem"}],
                }
            }
        },
    )
    mock.get("https://genius.com/api/referents").respond(200, json={"response": {"referents": []}})

    cf_route = mock.post("https://api.cloudflare.com/client/v4/accounts/acc1/ai/v1/chat/completions").respond(
        403, json={"error": {"message": "Permission denied for model"}}
    )
    ollama_bodies: list[dict[str, object]] = []

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        ollama_bodies.append(json.loads(request.read().decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ollama",
                "model": "gemma4:12b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"about": "Эминем рассказывает мрачную историю о слепом фанатизме.", "annotations": []},
                                ensure_ascii=False,
                            ),
                        },
                    }
                ],
            },
        )

    ollama_route = mock.post("http://ollama:11434/v1/chat/completions").mock(side_effect=ollama_handler)

    r1 = await c.get("/api/song-facts", params={"track_id": facts_env["t_en"]})
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["found"] is True
    assert b1["translated"] is True
    assert b1["about"] == "Эминем рассказывает мрачную историю о слепом фанатизме."
    assert cf_route.call_count == 1
    assert ollama_route.call_count == 1
    assert ollama_bodies[0]["response_format"] == {"type": "json_object"}
    assert ollama_bodies[0]["reasoning_effort"] == "none"

    async with session_scope() as s:
        row = await s.get(SongFactsCache, "genius:eminem|stan")
        assert row is not None
        assert row.translated_model == "gemma4:12b"

    # Second force call within 30 min skips dead Cloudflare endpoint via _DEAD_LLM_UNTIL.
    r2 = await c.get("/api/song-facts", params={"track_id": facts_env["t_en"], "force": "true"})
    assert r2.status_code == 200
    assert r2.json()["translated"] is True
    assert cf_route.call_count == 1
    assert ollama_route.call_count == 2
