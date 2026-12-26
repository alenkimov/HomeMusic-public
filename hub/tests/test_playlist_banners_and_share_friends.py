"""Tests for custom wide playlist banners (#F-022) and ShareSheet friend suggestions (#F-003)."""

from __future__ import annotations

import io

import httpx
from PIL import Image
from sqlalchemy import select


def _make_png(width: int = 1600, height: int = 600, color: tuple[int, int, int] = (32, 160, 96)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _mock_navidrome_users(router, nd_base: str) -> None:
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


async def test_playlist_banner_upload_serve_permissions_and_delete(hub_env):
    from app import db
    from app.main import create_app
    from tests.support import ND, app_client, offline_respx

    with offline_respx() as router:
        _mock_navidrome_users(router, ND)

        app = create_app()
        db.init_engine()
        try:
            async with app_client(app, login=("admin", "adminpw")) as owner_client:
                create_res = await owner_client.post("/api/playlists", json={"name": "Ночной драйв"})
                assert create_res.status_code == 200, create_res.text
                pl = create_res.json()
                pid = pl["id"]
                assert pl["banner_url"] is None

                png_bytes = _make_png(1800, 700)
                put_res = await owner_client.put(
                    f"/api/playlists/{pid}/banner",
                    files={"file": ("banner.png", png_bytes, "image/png")},
                )
                assert put_res.status_code == 200, put_res.text
                updated = put_res.json()
                assert updated["banner_url"] is not None
                assert updated["banner_url"].startswith(f"/api/playlists/{pid}/banner?v=")

                img_res = await owner_client.get(updated["banner_url"])
                assert img_res.status_code == 200
                assert img_res.headers["content-type"] == "image/jpeg"
                decoded = Image.open(io.BytesIO(img_res.content))
                assert decoded.size == (1280, 400)

                page_res = await owner_client.get(f"/api/playlists/{pid}")
                assert page_res.status_code == 200
                assert page_res.json()["banner_url"] == updated["banner_url"]

            async with app_client(app, login=("friend1", "friend1pw")) as friend_client:
                view_res = await friend_client.get(f"/api/playlists/{pid}/banner")
                assert view_res.status_code == 200

                forbid_put = await friend_client.put(
                    f"/api/playlists/{pid}/banner",
                    files={"file": ("hack.png", _make_png(800, 300), "image/png")},
                )
                assert forbid_put.status_code == 404

                forbid_del = await friend_client.delete(f"/api/playlists/{pid}/banner")
                assert forbid_del.status_code == 404

            async with app_client(app, login=("admin", "adminpw")) as owner_client:
                del_res = await owner_client.delete(f"/api/playlists/{pid}/banner")
                assert del_res.status_code == 200
                assert del_res.json()["banner_url"] is None

                gone_res = await owner_client.get(f"/api/playlists/{pid}/banner")
                assert gone_res.status_code == 404
        finally:
            await db.dispose()


async def test_share_friends_recommendations_and_privacy(hub_env):
    from app import db, playlists, social
    from app.main import create_app
    from app.models.accounts import User
    from app.models.artists import Artist, TrackArtist
    from app.models.library import Track
    from tests.support import ND, app_client, offline_respx

    with offline_respx() as router:
        _mock_navidrome_users(router, ND)

        app = create_app()
        db.init_engine()
        try:
            # Provision users via real login flow + one direct user with privacy opt-out
            async with app_client(app, login=("admin", "adminpw")):
                pass
            async with app_client(app, login=("alice", "alicepw")):
                pass
            async with app_client(app, login=("bob", "bobpw")):
                pass
            async with app_client(app, login=("ghost", "ghostpw")):
                pass

            async with db.session_scope() as s:
                users_by_name = {
                    u.nd_username: u
                    for u in (await s.scalars(select(User))).all()
                }
                admin = users_by_name["admin"]
                alice = users_by_name["alice"]
                bob = users_by_name["bob"]
                ghost = users_by_name["ghost"]
                ghost.show_stats = False

                artist = Artist(name="Kino")
                other_artist = Artist(name="Bi-2")
                s.add_all([artist, other_artist])
                await s.flush()

                t1 = Track(title="Группа крови", artist="Kino", ref="dz:9001", genre="Рок", fingerprint="kino|группа крови")
                t2 = Track(title="Звезда по имени Солнце", artist="Kino", ref="dz:9002", genre="Рок", fingerprint="kino|звезда")
                t3 = Track(title="Пачка сигарет", artist="Kino", ref="dz:9003", genre="Рок", fingerprint="kino|пачка")
                t4 = Track(title="Полковнику никто не пишет", artist="Bi-2", ref="dz:9004", genre="Рок", fingerprint="bi2|полковнику")
                s.add_all([t1, t2, t3, t4])
                await s.flush()

                s.add_all([
                    TrackArtist(track_id=t1.id, artist_id=artist.id, position=0),
                    TrackArtist(track_id=t2.id, artist_id=artist.id, position=0),
                    TrackArtist(track_id=t3.id, artist_id=artist.id, position=0),
                    TrackArtist(track_id=t4.id, artist_id=other_artist.id, position=0),
                ])

                admin_liked = await playlists.liked(s, admin.id)
                await playlists.add(s, admin_liked, [t1.id, t2.id, t3.id])

                alice_liked = await playlists.liked(s, alice.id)
                await playlists.add(s, alice_liked, [t1.id, t2.id, t4.id])

                bob_liked = await playlists.liked(s, bob.id)
                await playlists.add(s, bob_liked, [t2.id, t3.id, t4.id])

                ghost_liked = await playlists.liked(s, ghost.id)
                await playlists.add(s, ghost_liked, [t1.id, t2.id, t3.id])

                await s.commit()
                t1_id = t1.id

            social.invalidate_taste_cache()

            async with app_client(app, login=("admin", "adminpw")) as client:
                res = await client.get("/api/links/share-friends", params={"track_id": t1_id, "ref": "dz:9001"})
                assert res.status_code == 200, res.text
                payload = res.json()

                has_names = [u["username"] for u in payload["has_track"]]
                like_names = [u["username"] for u in payload["may_like"]]

                assert "alice" in has_names
                assert payload["has_track"][0]["liked"] is True
                assert "bob" in like_names
                assert "ghost" not in has_names
                assert "ghost" not in like_names
                assert "admin" not in has_names
                assert "admin" not in like_names
        finally:
            social.invalidate_taste_cache()
            await db.dispose()
