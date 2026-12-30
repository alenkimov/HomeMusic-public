"""Tests for per-account appearance, custom accent colors, custom icon upload/delete, and SSE sync."""

from __future__ import annotations

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app import appearance, db, events
from app.main import create_app
from app.models.system import AppSetting
from tests.support import ND, app_client, offline_respx

_DEFAULT_UI_PREFS: dict[str, object] = {
    "beat_icon": True,
    "player_card_style": "solid",
    "player_card_unified": False,
    "for_you_style": "cards",
    "seek_preview_style": "tape",
    "dock_lyric": False,
    "pill_wave": False,
    "filter_bar_style": "ribbon",
    "queue_swipe_style": "fly",
    "list_rail_style": "tracks",
    "ui_prefs_synced": False,
}


def _mock_navidrome(router, nd_base: str) -> None:
    router.get(f"{nd_base}/rest/ping").mock(
        return_value=httpx.Response(200, json={"subsonic-response": {"status": "ok"}})
    )

    def _get_user(request: httpx.Request) -> httpx.Response:
        uname = request.url.params.get("u", "admin")
        return httpx.Response(
            200,
            json={"subsonic-response": {"status": "ok", "user": {"username": uname, "adminRole": uname == "admin"}}},
        )

    router.get(f"{nd_base}/rest/getUser").mock(side_effect=_get_user)


def _image_bytes(width: int, height: int, *, fmt: str = "PNG", mode: str = "RGBA", color=(66, 214, 117, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (width, height), color).save(buf, format=fmt)
    return buf.getvalue()


def test_hex_and_accent_normalization_and_limits() -> None:
    assert appearance.normalize_hex_color(" #AbC ") == "#aabbcc"
    assert appearance.normalize_hex_color("#42D675") == "#42d675"
    assert appearance.normalize_accent(" blue ") == "blue"
    assert appearance.normalize_accent("#0f8") == "#00ff88"

    for bad in ("", "red", "42d675", "#12", "#12345", "#1234567", "#gggggg"):
        with pytest.raises(ValueError, match="Некорректный HEX-цвет"):
            appearance.normalize_hex_color(bad)

    deduped = appearance.normalize_custom_accents(["#abc", "#AABBCC", "#42d675", "#000"])
    assert deduped == ["#aabbcc", "#42d675", "#000000"]

    twelve = [f"#{i:02x}0000" for i in range(12)]
    assert len(appearance.normalize_custom_accents([*twelve, "#000000"])) == 12
    assert len(appearance.normalize_custom_accents([*twelve, "#000"])) == 12
    with pytest.raises(ValueError, match="не более 12"):
        appearance.normalize_custom_accents([*twelve, "#112233"])


def test_prepare_custom_icon_data_url_normalization_and_rejection() -> None:
    wide_jpg = _image_bytes(400, 200, fmt="JPEG", mode="RGB", color=(10, 120, 200))
    data_url = appearance.prepare_custom_icon_data_url(wide_jpg)
    assert data_url.startswith("data:image/png;base64,")
    raw_png = base64.b64decode(data_url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw_png)) as rendered:
        assert rendered.format == "PNG"
        assert rendered.mode == "RGBA"
        assert rendered.size == (256, 256)

    sq_png = _image_bytes(64, 64, fmt="PNG", mode="RGBA")
    sq_url = appearance.prepare_custom_icon_data_url(sq_png)
    with Image.open(io.BytesIO(base64.b64decode(sq_url.split(",", 1)[1]))) as rendered:
        assert rendered.size == (256, 256)
        assert rendered.mode == "RGBA"

    tiny_png = _image_bytes(15, 32, fmt="PNG")
    with pytest.raises(ValueError, match="от 16×16 до 4096×4096"):
        appearance.prepare_custom_icon_data_url(tiny_png)

    with pytest.raises(OSError):
        appearance.prepare_custom_icon_data_url(b"not-an-image")


def test_translate_normalization_and_legacy_sanitize_state() -> None:
    assert appearance.normalize_translate_lang(" RU ") == "ru"
    assert appearance.normalize_translate_lang("en-US") == "en-us"
    for bad_lang in ("", "1", "r", "russian_long", "ru!"):
        with pytest.raises(ValueError, match="Некорректный код языка"):
            appearance.normalize_translate_lang(bad_lang)

    assert appearance.normalize_translate_mode(" BELOW ") == "below"
    assert appearance.normalize_translate_mode("Replace") == "replace"
    with pytest.raises(ValueError, match="Режим перевода"):
        appearance.normalize_translate_mode("overlay")

    assert appearance.normalize_translate_skip(["JA", "en-US", "ja"]) == ["ja", "en-us"]
    with pytest.raises(ValueError, match="не более 16"):
        appearance.normalize_translate_skip([f"l{chr(97 + i)}" for i in range(17)])

    # Legacy DB rows without translate_lyrics or with non-bool must upgrade to True
    assert appearance._sanitize_state(None) == {
        "accent": "green",
        "custom_accents": [],
        "icon": "plectrum",
        "custom_icons": [],
        "translate_lyrics": True,
        "translate_lang": "ru",
        "translate_mode": "below",
        "translate_skip": [],
        **_DEFAULT_UI_PREFS,
    }
    assert appearance._sanitize_state({"icon": "resonance"})["icon"] == "plectrum"
    assert appearance._sanitize_state({"icon": "overlap"})["icon"] == "plectrum"
    assert appearance._sanitize_state({"accent": "blue", "translate_lyrics": "false"})["translate_lyrics"] is True
    assert appearance._sanitize_state({"translate_lyrics": False})["translate_lyrics"] is False


def test_ui_prefs_normalization_and_sanitize() -> None:
    assert appearance.normalize_player_card_style(" LIQUID ") == "liquid"
    assert appearance.normalize_player_card_style("smoked") == "smoked"
    with pytest.raises(ValueError, match="Стиль карточки плеера"):
        appearance.normalize_player_card_style("glass")

    assert appearance.normalize_for_you_style(" SLEEVES ") == "sleeves"
    with pytest.raises(ValueError, match="Стиль блока «Для вас»"):
        appearance.normalize_for_you_style("grid")

    assert appearance.normalize_seek_preview_style(" DRUM ") == "drum"
    with pytest.raises(ValueError, match="Стиль предпросмотра перемотки"):
        appearance.normalize_seek_preview_style("slider")

    assert appearance.normalize_filter_bar_style(" ICON ") == "icon"
    with pytest.raises(ValueError, match="Стиль панели фильтров"):
        appearance.normalize_filter_bar_style("chips")

    assert appearance.normalize_queue_swipe_style(" STACK ") == "stack"
    assert appearance.normalize_queue_swipe_style("Undo") == "undo"
    for bad_swipe in (None, "bounce"):
        with pytest.raises(ValueError, match="Неизвестный стиль анимации свайпа в очередь"):
            appearance.normalize_queue_swipe_style(bad_swipe)

    assert appearance.normalize_list_rail_style(" OFF ") == "off"
    assert appearance.normalize_list_rail_style("Labels") == "labels"
    assert appearance.normalize_list_rail_style("tracks") == "tracks"
    for bad_rail in (None, "dots"):
        with pytest.raises(ValueError, match="Стиль правой шкалы"):
            appearance.normalize_list_rail_style(bad_rail)

    # Legacy DB row with one UI pref (even without explicit ui_prefs_synced key) counts as synced
    partial = appearance._sanitize_state({"player_card_style": "SMOKED", "beat_icon": False})
    assert partial["player_card_style"] == "smoked"
    assert partial["beat_icon"] is False
    assert partial["ui_prefs_synced"] is True

    # Corrupt UI pref values fall back to defaults without failing
    corrupt = appearance._sanitize_state({
        "beat_icon": "no",
        "player_card_style": "neon",
        "player_card_unified": 1,
        "for_you_style": 42,
        "seek_preview_style": "wave",
        "dock_lyric": "true",
        "pill_wave": None,
        "filter_bar_style": "bad",
        "queue_swipe_style": "bad",
        "list_rail_style": "bad",
        "ui_prefs_synced": "yes",
    })
    assert corrupt["beat_icon"] is True
    assert corrupt["player_card_style"] == "solid"
    assert corrupt["player_card_unified"] is False
    assert corrupt["for_you_style"] == "cards"
    assert corrupt["seek_preview_style"] == "tape"
    assert corrupt["dock_lyric"] is False
    assert corrupt["pill_wave"] is False
    assert corrupt["filter_bar_style"] == "ribbon"
    assert corrupt["queue_swipe_style"] == "fly"
    assert corrupt["list_rail_style"] == "tracks"
    assert corrupt["ui_prefs_synced"] is True

    assert appearance._sanitize_state({"accent": "blue", "ui_prefs_synced": False, "beat_icon": True})["ui_prefs_synced"] is False


@pytest.fixture
async def db_env(hub_env):
    db.init_engine()
    try:
        yield hub_env
    finally:
        await db.dispose()


async def test_legacy_row_compatibility_and_sanitization(db_env) -> None:
    with offline_respx() as router:
        _mock_navidrome(router, ND)
        app = create_app()
        async with app_client(app, login=("legacy_user", "pw")) as client:
            uid = (await client.get("/api/auth/me")).json()["id"]
            async with db.session_scope() as s:
                s.add(AppSetting(key=f"appearance:{uid}", value_json={"accent": "blue"}))

            res = await client.get("/api/auth/appearance")
            assert res.status_code == 200
            assert res.json() == {
                "accent": "blue",
                "custom_accents": [],
                "icon": "plectrum",
                "custom_icons": [],
                "translate_lyrics": True,
                "translate_lang": "ru",
                "translate_mode": "below",
                "translate_skip": [],
                **_DEFAULT_UI_PREFS,
            }

            async with db.session_scope() as s:
                row = await s.get(AppSetting, f"appearance:{uid}")
                assert row is not None
                row.value_json = {
                    "accent": "not-valid",
                    "custom_accents": ["#abc", "bad", "#AABBCC"],
                    "icon": "custom:missing",
                    "custom_icons": [{"id": "bad", "data_url": "http://evil.test/x.png"}],
                    "translate_lyrics": "false",
                    "translate_lang": "123!",
                    "translate_mode": "sideways",
                    "translate_skip": ["JA", "bad!", "en-US", "ja"],
                    "beat_icon": "invalid",
                    "player_card_style": "glass",
                    "player_card_unified": "invalid",
                    "for_you_style": "unknown",
                    "seek_preview_style": "unknown",
                    "dock_lyric": "invalid",
                    "pill_wave": "invalid",
                    "filter_bar_style": "unknown",
                    "ui_prefs_synced": "corrupt",
                }

            sanitized = await client.get("/api/auth/appearance")
            assert sanitized.status_code == 200
            assert sanitized.json() == {
                "accent": "green",
                "custom_accents": ["#aabbcc"],
                "icon": "plectrum",
                "custom_icons": [],
                "translate_lyrics": True,
                "translate_lang": "ru",
                "translate_mode": "below",
                "translate_skip": ["ja", "en-us"],
                **_DEFAULT_UI_PREFS,
                "ui_prefs_synced": True,
            }


async def test_appearance_endpoints_per_account_isolation_and_sse(db_env, monkeypatch) -> None:
    with offline_respx() as router:
        _mock_navidrome(router, ND)
        app = create_app()
        async with (
            app_client(app, login=("alice", "pw")) as alice,
            app_client(app, login=("bob", "pw")) as bob,
        ):
            alice_id = (await alice.get("/api/auth/me")).json()["id"]
            bob_id = (await bob.get("/api/auth/me")).json()["id"]
            alice_q = events.bus.subscribe(alice_id)
            bob_q = events.bus.subscribe(bob_id)
            try:
                assert (await alice.get("/api/auth/appearance")).json() == {
                    "accent": "green",
                    "custom_accents": [],
                    "icon": "plectrum",
                    "custom_icons": [],
                    "translate_lyrics": True,
                    "translate_lang": "ru",
                    "translate_mode": "below",
                    "translate_skip": [],
                    **_DEFAULT_UI_PREFS,
                }

                # Custom hex accent + palette + builtin icon
                put_res = await alice.put(
                    "/api/auth/appearance",
                    json={"accent": "#abc", "custom_accents": ["#abc", "#42D675"], "icon": "crystal"},
                )
                assert put_res.status_code == 200
                assert put_res.json() == {
                    "accent": "#aabbcc",
                    "custom_accents": ["#aabbcc", "#42d675"],
                    "icon": "crystal",
                    "custom_icons": [],
                    "translate_lyrics": True,
                    "translate_lang": "ru",
                    "translate_mode": "below",
                    "translate_skip": [],
                    **_DEFAULT_UI_PREFS,
                }
                assert json.loads(alice_q.get_nowait()) == {"event": "appearance", "data": {}}
                assert bob_q.empty()

                # Invalid accent / icon / removed builtin / empty custom icon rejection
                assert (await alice.put("/api/auth/appearance", json={"accent": "invalid"})).status_code == 400
                assert (await alice.put("/api/auth/appearance", json={"icon": "custom:nope"})).status_code == 400
                assert (await alice.put("/api/auth/appearance", json={"icon": "resonance"})).status_code == 400
                assert (await alice.put("/api/auth/appearance", json={"icon": "overlap"})).status_code == 400

                # Upload invalid / empty / too small / oversized custom icon
                empty_res = await alice.post("/api/auth/appearance/icons", files={"file": ("empty.png", b"", "image/png")})
                assert empty_res.status_code == 400
                bad_res = await alice.post("/api/auth/appearance/icons", files={"file": ("bad.png", b"1234", "image/png")})
                assert bad_res.status_code == 400
                small_res = await alice.post(
                    "/api/auth/appearance/icons",
                    files={"file": ("small.png", _image_bytes(12, 12), "image/png")},
                )
                assert small_res.status_code == 400

                monkeypatch.setattr(appearance, "ICON_UPLOAD_MAX_BYTES", 32)
                big_res = await alice.post(
                    "/api/auth/appearance/icons",
                    files={"file": ("big.png", _image_bytes(64, 64), "image/png")},
                )
                assert big_res.status_code == 413
                monkeypatch.undo()

                # Valid upload (400x200 JPEG -> 256x256 PNG data_url)
                upload_res = await alice.post(
                    "/api/auth/appearance/icons",
                    files={"file": ("logo.jpg", _image_bytes(400, 200, fmt="JPEG", mode="RGB"), "image/jpeg")},
                    data={"label": "  Мой значок  ", "tint": "true"},
                )
                assert upload_res.status_code == 200
                uploaded_body = upload_res.json()
                assert len(uploaded_body["custom_icons"]) == 1
                icon_item = uploaded_body["custom_icons"][0]
                assert icon_item["label"] == "Мой значок"
                assert icon_item["tint"] is True
                assert icon_item["data_url"].startswith("data:image/png;base64,")
                assert uploaded_body["icon"] == f"custom:{icon_item['id']}"
                assert json.loads(alice_q.get_nowait()) == {"event": "appearance", "data": {}}

                # Bob stays completely unaffected
                assert (await bob.get("/api/auth/appearance")).json() == {
                    "accent": "green",
                    "custom_accents": [],
                    "icon": "plectrum",
                    "custom_icons": [],
                    "translate_lyrics": True,
                    "translate_lang": "ru",
                    "translate_mode": "below",
                    "translate_skip": [],
                    **_DEFAULT_UI_PREFS,
                }
                assert bob_q.empty()

                # Deleting active custom icon falls back to plectrum and emits SSE
                del_res = await alice.delete(f"/api/auth/appearance/icons/{icon_item['id']}")
                assert del_res.status_code == 200
                assert del_res.json() == {
                    "accent": "#aabbcc",
                    "custom_accents": ["#aabbcc", "#42d675"],
                    "icon": "plectrum",
                    "custom_icons": [],
                    "translate_lyrics": True,
                    "translate_lang": "ru",
                    "translate_mode": "below",
                    "translate_skip": [],
                    **_DEFAULT_UI_PREFS,
                }
                assert json.loads(alice_q.get_nowait()) == {"event": "appearance", "data": {}}
            finally:
                events.bus.unsubscribe(alice_id, alice_q)
                events.bus.unsubscribe(bob_id, bob_q)


async def test_custom_icon_limit_8(db_env) -> None:
    with offline_respx() as router:
        _mock_navidrome(router, ND)
        app = create_app()
        async with app_client(app, login=("icon_user", "pw")) as client:
            png = _image_bytes(32, 32)
            for idx in range(8):
                res = await client.post(
                    "/api/auth/appearance/icons",
                    files={"file": (f"i{idx}.png", png, "image/png")},
                    data={"label": f"Icon {idx}"},
                )
                assert res.status_code == 200

            ninth = await client.post(
                "/api/auth/appearance/icons",
                files={"file": ("i8.png", png, "image/png")},
                data={"label": "Icon 8"},
            )
            assert ninth.status_code == 400
            assert "до 8 своих иконок" in ninth.json()["detail"]


async def test_translate_lyrics_account_persistence_and_validation(db_env) -> None:
    with offline_respx() as router:
        _mock_navidrome(router, ND)
        app = create_app()
        async with (
            app_client(app, login=("tr_alice", "pw")) as alice,
            app_client(app, login=("tr_bob", "pw")) as bob,
        ):
            alice_id = (await alice.get("/api/auth/me")).json()["id"]
            alice_q = events.bus.subscribe(alice_id)
            try:
                initial = await alice.get("/api/auth/appearance")
                assert initial.status_code == 200
                assert initial.json()["translate_lyrics"] is True
                assert initial.json()["translate_lang"] == "ru"
                assert initial.json()["translate_mode"] == "below"
                assert initial.json()["translate_skip"] == []

                updated = await alice.put(
                    "/api/auth/appearance",
                    json={
                        "translate_lyrics": False,
                        "translate_lang": " EN ",
                        "translate_mode": "replace",
                        "translate_skip": ["JA", "en-US", "ja"],
                    },
                )
                assert updated.status_code == 200
                assert updated.json()["translate_lyrics"] is False
                assert updated.json()["translate_lang"] == "en"
                assert updated.json()["translate_mode"] == "replace"
                assert updated.json()["translate_skip"] == ["ja", "en-us"]
                assert json.loads(alice_q.get_nowait()) == {"event": "appearance", "data": {}}

                reloaded = await alice.get("/api/auth/appearance")
                assert reloaded.status_code == 200
                assert reloaded.json()["translate_lyrics"] is False
                assert reloaded.json()["translate_lang"] == "en"
                assert reloaded.json()["translate_mode"] == "replace"
                assert reloaded.json()["translate_skip"] == ["ja", "en-us"]

                # Bob still defaults to Russian translation ON
                bob_res = await bob.get("/api/auth/appearance")
                assert bob_res.status_code == 200
                assert bob_res.json()["translate_lyrics"] is True
                assert bob_res.json()["translate_lang"] == "ru"

                # Invalid translation values are rejected
                assert (await alice.put("/api/auth/appearance", json={"translate_lang": "bad!"})).status_code == 400
                assert (await alice.put("/api/auth/appearance", json={"translate_mode": "bad"})).status_code == 422
                too_many = [f"l{chr(97 + i)}" for i in range(17)]
                assert (await alice.put("/api/auth/appearance", json={"translate_skip": too_many})).status_code == 400
            finally:
                events.bus.unsubscribe(alice_id, alice_q)


async def test_ui_prefs_sync_lifecycle_and_validation(db_env) -> None:
    with offline_respx() as router:
        _mock_navidrome(router, ND)
        app = create_app()
        async with (
            app_client(app, login=("ui_alice", "pw")) as alice,
            app_client(app, login=("ui_bob", "pw")) as bob,
        ):
            alice_id = (await alice.get("/api/auth/me")).json()["id"]

            # Changing only accent keeps ui_prefs_synced=False until UI prefs are uploaded
            accent_only = await alice.put("/api/auth/appearance", json={"accent": "blue"})
            assert accent_only.status_code == 200
            assert accent_only.json()["ui_prefs_synced"] is False

            # Uploading an icon before UI prefs still keeps ui_prefs_synced=False
            icon_res = await alice.post(
                "/api/auth/appearance/icons",
                files={"file": ("i.png", _image_bytes(32, 32), "image/png")},
                data={"label": "Custom"},
            )
            assert icon_res.status_code == 200
            assert icon_res.json()["ui_prefs_synced"] is False

            # Uploading any of the 9 UI fields flips ui_prefs_synced=True
            sync_res = await alice.put(
                "/api/auth/appearance",
                json={
                    "beat_icon": False,
                    "player_card_style": "liquid",
                    "player_card_unified": True,
                    "for_you_style": "sleeves",
                    "seek_preview_style": "drum",
                    "dock_lyric": True,
                    "pill_wave": True,
                    "filter_bar_style": "icon",
                    "queue_swipe_style": "stack",
                    "list_rail_style": "labels",
                },
            )
            assert sync_res.status_code == 200
            body = sync_res.json()
            assert body["ui_prefs_synced"] is True
            assert body["beat_icon"] is False
            assert body["player_card_style"] == "liquid"
            assert body["player_card_unified"] is True
            assert body["for_you_style"] == "sleeves"
            assert body["seek_preview_style"] == "drum"
            assert body["dock_lyric"] is True
            assert body["pill_wave"] is True
            assert body["filter_bar_style"] == "icon"
            assert body["queue_swipe_style"] == "stack"
            assert body["list_rail_style"] == "labels"

            # Persists on reload and stays isolated from bob
            reloaded = (await alice.get("/api/auth/appearance")).json()
            assert reloaded == body
            bob_body = (await bob.get("/api/auth/appearance")).json()
            assert bob_body["ui_prefs_synced"] is False
            assert bob_body["player_card_style"] == "solid"
            assert bob_body["queue_swipe_style"] == "fly"

            # Updating queue_swipe_style to "undo" persists on reload and keeps bob at "fly"
            undo_res = await alice.put("/api/auth/appearance", json={"queue_swipe_style": "undo"})
            assert undo_res.status_code == 200
            assert undo_res.json()["queue_swipe_style"] == "undo"
            assert (await alice.get("/api/auth/appearance")).json()["queue_swipe_style"] == "undo"
            assert (await bob.get("/api/auth/appearance")).json()["queue_swipe_style"] == "fly"

            # Direct domain validation raises Russian ValueError on invalid enums
            async with db.session_scope() as s:
                for call in (
                    lambda: appearance.update_appearance(s, alice_id, player_card_style="bad"),
                    lambda: appearance.update_appearance(s, alice_id, for_you_style="bad"),
                    lambda: appearance.update_appearance(s, alice_id, seek_preview_style="bad"),
                    lambda: appearance.update_appearance(s, alice_id, filter_bar_style="bad"),
                    lambda: appearance.update_appearance(s, alice_id, queue_swipe_style="bad"),
                    lambda: appearance.update_appearance(s, alice_id, list_rail_style="bad"),
                ):
                    with pytest.raises(ValueError):
                        await call()

            # Schema rejects invalid enum strings on PUT with 422
            for field in (
                "player_card_style",
                "for_you_style",
                "seek_preview_style",
                "filter_bar_style",
                "queue_swipe_style",
                "list_rail_style",
            ):
                assert (await alice.put("/api/auth/appearance", json={field: "bad"})).status_code == 422
