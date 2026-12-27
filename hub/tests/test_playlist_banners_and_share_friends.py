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


async def test_share_friends_for_track_artist_and_ambient_specialist_math(hub_env):
    from app import db, playlists, social
    from app.main import create_app
    from app.models.accounts import User
    from app.models.artists import Artist, TrackArtist
    from app.models.library import Track, TrackCatalogRef
    from app.models.tags import Tag, TrackTag
    from tests.support import ND, app_client, offline_respx

    with offline_respx() as router:
        _mock_navidrome_users(router, ND)

        app = create_app()
        db.init_engine()
        try:
            for uname in ("viewer", "dieforwin", "mimo", "newbie", "metalhead"):
                async with app_client(app, login=(uname, f"{uname}pw")):
                    pass

            async with db.session_scope() as s:
                users = {u.nd_username: u for u in (await s.scalars(select(User))).all()}
                antent = Artist(name="Antent")
                ambient_other = Artist(name="Øneheart")
                rock_other = Artist(name="PopArtist")
                metal_artist = Artist(name="Slayer")
                s.add_all([antent, ambient_other, rock_other, metal_artist])
                await s.flush()

                # Tags: 5 tags on Antent - October (2 genres + 3 moods/contexts)
                g_emb = Tag(group="genre", name="Эмбиент")
                g_elec = Tag(group="genre", name="Электроника")
                m_calm = Tag(group="mood", name="Спокойное")
                m_sad = Tag(group="mood", name="Грустное")
                m_dark = Tag(group="mood", name="Мрачное")
                g_metal = Tag(group="genre", name="Метал")
                g_pop = Tag(group="genre", name="Поп")
                m_agg = Tag(group="mood", name="Агрессивное")
                s.add_all([g_emb, g_elec, m_calm, m_sad, m_dark, g_metal, g_pop, m_agg])
                await s.flush()

                october = Track(title="October", artist="Antent", ref="sp:october", fingerprint="antent|october")
                s.add(october)
                await s.flush()
                s.add(TrackCatalogRef(ref="am:october_alias", track_id=october.id))
                s.add(TrackArtist(track_id=october.id, artist_id=antent.id, position=0))
                s.add_all([
                    TrackTag(track_id=october.id, tag_id=g_emb.id),
                    TrackTag(track_id=october.id, tag_id=g_elec.id),
                    TrackTag(track_id=october.id, tag_id=m_calm.id),
                    TrackTag(track_id=october.id, tag_id=m_sad.id),
                    TrackTag(track_id=october.id, tag_id=m_dark.id),
                ])

                # Antent catalog tracks listened to by dieforwin (~6 tracks = weight 12 vs huge max_aw)
                antent_tracks: list[Track] = []
                for idx in range(6):
                    tr = Track(title=f"Antent Track {idx}", artist="Antent", ref=f"sp:ant{idx}", fingerprint=f"antent|t{idx}")
                    antent_tracks.append(tr)
                pop_tracks: list[Track] = []
                for idx in range(125):
                    tr = Track(title=f"Pop Track {idx}", artist="PopArtist", ref=f"sp:pop{idx}", fingerprint=f"pop|t{idx}")
                    pop_tracks.append(tr)
                amb_tracks: list[Track] = []
                for idx in range(15):
                    tr = Track(title=f"Amb Track {idx}", artist="Øneheart", ref=f"sp:amb{idx}", fingerprint=f"oneheart|t{idx}")
                    amb_tracks.append(tr)
                metal_tracks: list[Track] = []
                for idx in range(10):
                    tr = Track(title=f"Metal Track {idx}", artist="Slayer", ref=f"sp:met{idx}", fingerprint=f"slayer|t{idx}")
                    metal_tracks.append(tr)
                dance_id3 = Track(title="Dance ID3", artist="PopArtist", ref="sp:dance1", genre="Dance", fingerprint="popartist|dance id3")
                s.add_all([*antent_tracks, *pop_tracks, *amb_tracks, *metal_tracks, dance_id3])
                await s.flush()

                for tr in antent_tracks:
                    s.add(TrackArtist(track_id=tr.id, artist_id=antent.id, position=0))
                    s.add_all([TrackTag(track_id=tr.id, tag_id=g_emb.id), TrackTag(track_id=tr.id, tag_id=m_calm.id)])
                for tr in pop_tracks:
                    s.add(TrackArtist(track_id=tr.id, artist_id=rock_other.id, position=0))
                    s.add(TrackTag(track_id=tr.id, tag_id=g_pop.id))
                for tr in amb_tracks:
                    s.add(TrackArtist(track_id=tr.id, artist_id=ambient_other.id, position=0))
                    s.add_all([TrackTag(track_id=tr.id, tag_id=g_emb.id), TrackTag(track_id=tr.id, tag_id=m_calm.id)])
                for tr in metal_tracks:
                    s.add(TrackArtist(track_id=tr.id, artist_id=metal_artist.id, position=0))
                    s.add_all([TrackTag(track_id=tr.id, tag_id=g_metal.id), TrackTag(track_id=tr.id, tag_id=m_agg.id)])

                # Viewer: omnivorous metal + pop listener (low overall compat with ambient specialist)
                v_liked = await playlists.liked(s, users["viewer"].id)
                await playlists.add(s, v_liked, [t.id for t in [*metal_tracks, *pop_tracks[:20]]])

                # Dieforwin: listens to PopArtist (125 tracks -> max_aw=250) AND Antent (6 tracks -> w=12) + Ambient
                d_liked = await playlists.liked(s, users["dieforwin"].id)
                await playlists.add(s, d_liked, [t.id for t in [*pop_tracks, *antent_tracks]])

                # Mimo: ambient specialist (15 ambient tracks, 0 Antent, low compat with viewer)
                m_liked = await playlists.liked(s, users["mimo"].id)
                await playlists.add(s, m_liked, [t.id for t in amb_tracks])

                # Newbie: only 2 ambient tracks (< 5 tracks, doesn't listen to Antent) -> excluded
                n_liked = await playlists.liked(s, users["newbie"].id)
                await playlists.add(s, n_liked, [t.id for t in amb_tracks[:2]])

                # Metalhead: only metal -> excluded for ambient track
                mh_liked = await playlists.liked(s, users["metalhead"].id)
                await playlists.add(s, mh_liked, [t.id for t in metal_tracks])

                await s.commit()
                october_id = october.id

            social.invalidate_taste_cache()

            async with app_client(app, login=("viewer", "viewerpw")) as client:
                # Resolve via TrackCatalogRef alias without track_id
                res = await client.get("/api/links/share-friends", params={"ref": "am:october_alias"})
                assert res.status_code == 200, res.text
                may_like = {row["username"]: row["match_pct"] for row in res.json()["may_like"]}
                assert "dieforwin" in may_like and may_like["dieforwin"] >= 54
                assert "mimo" in may_like and may_like["mimo"] >= 54
                assert "newbie" not in may_like
                assert "metalhead" not in may_like

                # Resolve via artist + title when track_id and ref are absent
                res_by_name = await client.get(
                    "/api/links/share-friends",
                    params={"artist": "Antent", "title": "October"},
                )
                assert res_by_name.status_code == 200
                assert {r["username"] for r in res_by_name.json()["may_like"]} >= {"dieforwin", "mimo"}

                # English Track.genre ("Dance") mapped via tag_taxonomy matches dieforwin's Pop/Dance taste or mood
                async with db.session_scope() as s:
                    viewer_user = (await s.scalars(select(User).where(User.nd_username == "viewer"))).one()
                    dance_row = await s.get(Track, dance_id3.id)
                    assert dance_row is not None
                    # Verify taxonomy fallback adds canonical genres/moods
                    genres, moods = social.social_share.map_track_genre_fallback(dance_row.genre)
                    assert "genre:dance" in genres and "mood:танцевальное" in moods
                    edm_genres, edm_moods = social.social_share.map_track_genre_fallback("Dance/EDM")
                    assert "genre:электроника" in edm_genres and "mood:танцевальное" in edm_moods
                    # Sanity check direct call with track_id
                    has_rows, like_rows = await social.share_friends_for_track(s, viewer_user, track=await s.get(Track, october_id))
                    assert has_rows == []
                    assert {r.username for r in like_rows} >= {"dieforwin", "mimo"}
        finally:
            social.invalidate_taste_cache()
            await db.dispose()
