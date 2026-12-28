"""Tests for Telegram profile photo fallback as the default user avatar."""

from __future__ import annotations

import httpx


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


async def test_telegram_avatar_fallback_override_delete_and_unlinked(hub_env):
    from app import admin_users, avatars, db
    from app.api.auth import me_out
    from app.main import create_app
    from app.models.accounts import User
    from app.models.integrations import TelegramAccount
    from tests.support import ND, app_client, offline_respx

    db.init_engine()
    try:
        async with db.session_scope() as s:
            linked = User(nd_username="tg_user", nd_password_enc="enc")
            unlinked = User(nd_username="unlinked_user", nd_password_enc="enc")
            s.add_all([linked, unlinked])
            await s.flush()

            s.add(TelegramAccount(
                user_id=linked.id,
                bot_id="bot1",
                telegram_id="12345",
                photo=b"jpeg-bytes",
                photo_key="uniq1",
            ))
            s.add(TelegramAccount(
                user_id=unlinked.id,
                bot_id="bot1",
                telegram_id=None,
                photo=b"stale-bytes",
                photo_key="stale1",
            ))
            linked_id = linked.id
            unlinked_id = unlinked.id

        # 1. Linked Telegram photo acts as default avatar across all serializers
        async with db.session_scope() as s:
            u = await s.get(User, linked_id)
            assert u is not None
            tg_key = await avatars.load_tg_photo_key(s, u.id)
            expected_tg_url = f"/api/users/{u.id}/avatar?v=tg_uniq1"
            assert tg_key == "uniq1"
            assert avatars.avatar_url(u, tg_key) == expected_tg_url
            assert (await me_out(u, s)).avatar_url == expected_tg_url
            stats = await admin_users.numbers(s, [u.id])
            row = admin_users.user_row(u, stats[u.id], None, (None, None))
            assert row["avatar_url"] == expected_tg_url
            assert "_tg_photo_key" not in row
            assert await avatars.resolve_avatar_bytes(s, u.id) == b"jpeg-bytes"

            # 4. Unlinked TelegramAccount never exposes a photo
            u_unlinked = await s.get(User, unlinked_id)
            assert u_unlinked is not None
            assert await avatars.load_tg_photo_key(s, u_unlinked.id) is None
            assert avatars.avatar_url(u_unlinked, None) is None
            assert (await me_out(u_unlinked, s)).avatar_url is None
            u_stats = await admin_users.numbers(s, [u_unlinked.id])
            u_row = admin_users.user_row(u_unlinked, u_stats[u_unlinked.id], None, (None, None))
            assert u_row["avatar_url"] is None
            assert "_tg_photo_key" not in u_row
            assert await avatars.resolve_avatar_bytes(s, u_unlinked.id) is None

        # 2. Custom avatar overrides the Telegram photo
        async with db.session_scope() as s:
            u = await s.get(User, linked_id)
            assert u is not None
            u.avatar_image = b"custom-bytes"
            u.avatar_key = "abc123def456"

        async with db.session_scope() as s:
            u = await s.get(User, linked_id)
            assert u is not None
            tg_key = await avatars.load_tg_photo_key(s, u.id)
            expected_custom_url = f"/api/users/{u.id}/avatar?v=abc123def456"
            assert avatars.avatar_url(u, tg_key) == expected_custom_url
            assert (await me_out(u, s)).avatar_url == expected_custom_url
            stats = await admin_users.numbers(s, [u.id])
            assert admin_users.user_row(u, stats[u.id], None, (None, None))["avatar_url"] == expected_custom_url
            assert await avatars.resolve_avatar_bytes(s, u.id) == b"custom-bytes"

        # 3. Deleting custom avatar falls back cleanly to Telegram photo
        async with db.session_scope() as s:
            u = await s.get(User, linked_id)
            assert u is not None
            u.avatar_image = None
            u.avatar_key = None

        async with db.session_scope() as s:
            u = await s.get(User, linked_id)
            assert u is not None
            tg_key = await avatars.load_tg_photo_key(s, u.id)
            expected_tg_url = f"/api/users/{u.id}/avatar?v=tg_uniq1"
            assert avatars.avatar_url(u, tg_key) == expected_tg_url
            assert (await me_out(u, s)).avatar_url == expected_tg_url
            assert await avatars.resolve_avatar_bytes(s, u.id) == b"jpeg-bytes"

        # HTTP endpoints serve the Telegram fallback avatar and list it in directory, profile, map & /me
        with offline_respx() as router:
            _mock_navidrome(router, ND)
            app = create_app()
            async with app_client(app, login=("tg_user", "pw")) as client:
                me_res = await client.get("/api/auth/me")
                assert me_res.status_code == 200
                expected_tg_url = f"/api/users/{linked_id}/avatar?v=tg_uniq1"
                assert me_res.json()["avatar_url"] == expected_tg_url

                profile_res = await client.get("/api/users/me")
                assert profile_res.status_code == 200
                assert profile_res.json()["avatar_url"] == expected_tg_url

                users_res = await client.get("/api/users")
                assert users_res.status_code == 200
                by_id = {row["id"]: row for row in users_res.json()}
                assert by_id[linked_id]["avatar_url"] == expected_tg_url
                assert by_id[unlinked_id]["avatar_url"] is None

                map_res = await client.get("/api/community/map")
                assert map_res.status_code == 200
                nodes = {node["id"]: node for node in map_res.json()["nodes"]}
                assert nodes[linked_id]["avatar_url"] == expected_tg_url
                assert nodes[unlinked_id]["avatar_url"] is None

                img_res = await client.get(expected_tg_url)
                assert img_res.status_code == 200
                assert img_res.content == b"jpeg-bytes"

                unlinked_img_res = await client.get(f"/api/users/{unlinked_id}/avatar")
                assert unlinked_img_res.status_code == 404
    finally:
        await db.dispose()
