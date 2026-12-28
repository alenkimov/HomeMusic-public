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
            }

            async with db.session_scope() as s:
                row = await s.get(AppSetting, f"appearance:{uid}")
                assert row is not None
                row.value_json = {
                    "accent": "not-valid",
                    "custom_accents": ["#abc", "bad", "#AABBCC"],
                    "icon": "custom:missing",
                    "custom_icons": [{"id": "bad", "data_url": "http://evil.test/x.png"}],
                }

            sanitized = await client.get("/api/auth/appearance")
            assert sanitized.status_code == 200
            assert sanitized.json() == {
                "accent": "green",
                "custom_accents": ["#aabbcc"],
                "icon": "plectrum",
                "custom_icons": [],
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
                }

                # Custom hex accent + palette + builtin icon
                put_res = await alice.put(
                    "/api/auth/appearance",
                    json={"accent": "#abc", "custom_accents": ["#abc", "#42D675"], "icon": "resonance"},
                )
                assert put_res.status_code == 200
                assert put_res.json() == {
                    "accent": "#aabbcc",
                    "custom_accents": ["#aabbcc", "#42d675"],
                    "icon": "resonance",
                    "custom_icons": [],
                }
                assert json.loads(alice_q.get_nowait()) == {"event": "appearance", "data": {}}
                assert bob_q.empty()

                # Invalid accent / icon / empty custom icon rejection
                assert (await alice.put("/api/auth/appearance", json={"accent": "invalid"})).status_code == 400
                assert (await alice.put("/api/auth/appearance", json={"icon": "custom:nope"})).status_code == 400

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
