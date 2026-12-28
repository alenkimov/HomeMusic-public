"""Tests for outbound Genius/Amalgama routing and `[HM-059]` taste exclusions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import events, outbound, social, stats, taste_exclusions
from app.api import taste_exclusions as taste_exclusions_api
from app.db import session_scope
from app.matching.normalize import fingerprint
from app.mixes import taste_build, taste_snapshot
from app.models.accounts import User
from app.models.enrichment import MusicVideoCache, SongFactsCache, TasteExclusion
from app.models.library import TrackCatalogRef, TrackLink
from app.models.playlists import Playlist, PlaylistItem, SavedPlaylist
from app.models.plays import ListenHistory, PlayEvent
from tests.support import app_client, filed_track, offline_respx


def test_outbound_registers_genius_http1_and_amalgama():
    assert outbound.service_of("genius.com") == "genius"
    assert outbound.service_of("api.genius.com") == "genius"
    assert outbound.service_of("docs.genius.com") == "genius"
    assert outbound.SERVICE_NAMES["genius"] == "Genius"
    assert "genius" in outbound._HTTP1_SERVICES
    assert "genius.com" in outbound._SERVICE_DOMAINS["genius"]
    assert "api.genius.com" in outbound._SERVICE_DOMAINS["genius"]
    assert outbound.service_of("www.amalgama-lab.com") == "lyrics"
    assert outbound.service_of("amalgama-lab.com") == "lyrics"
    assert "www.amalgama-lab.com" in outbound._SERVICE_DOMAINS["lyrics"]


@pytest.fixture
async def excl_env(hub_env):
    from app.main import create_app

    app = create_app()
    # Router wiring into core_routers happens in Stage B; prepend before the SPA GET catch-all to exercise HTTP contract.
    if not any(getattr(r, "path", None) == "/api/taste/exclusions" for r in app.routes):
        existing = len(app.router.routes)
        app.include_router(taste_exclusions_api.router)
        added = app.router.routes[existing:]
        app.router.routes = [*added, *app.router.routes[:existing]]

    def nd_handler(request: httpx.Request) -> httpx.Response:
        ok = {"status": "ok", "version": "1.16.1"}
        if request.url.path.endswith("getUser"):
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": True}}})
        return httpx.Response(200, json={"subsonic-response": ok})

    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd_handler)
            mock.route(host="api.deezer.com").mock(return_value=httpx.Response(404))
            async with app_client(app) as client:
                async with session_scope() as s:
                    user = (await s.execute(select(User).limit(1))).scalar_one()
                    other = User(nd_username="other-listener", nd_password_enc="enc", is_admin=False)
                    s.add(other)
                    t_music = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Artist/Main.mp3",
                        nd_song_id="ndMain",
                        artist="Кино",
                        title="Группа крови",
                        duration_s=240,
                        ref="dz:101",
                        fingerprint=fingerprint("Кино", "Группа крови"),
                    )
                    t_sleep = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Noise/Rain.mp3",
                        nd_song_id="ndRain",
                        artist="White Noise",
                        title="Heavy Rain 10h",
                        duration_s=300,
                        ref="dz:202",
                        fingerprint=fingerprint("White Noise", "Heavy Rain 10h"),
                    )
                    t_sleep2 = filed_track(
                        uid=str(uuid.uuid4()),
                        path="Noise/Ocean.mp3",
                        nd_song_id="ndOcean",
                        artist="White Noise",
                        title="Ocean Waves",
                        duration_s=260,
                        ref="dz:203",
                        fingerprint=fingerprint("White Noise", "Ocean Waves"),
                    )
                    s.add_all([t_music, t_sleep, t_sleep2])
                    await s.flush()
                    s.add(TrackCatalogRef(ref="sp:rain_alias", track_id=t_sleep.id))
                    s.add(TrackLink(track_id=t_sleep.id, service="spotify", external_id="rain_sp"))

                    pl_sleep = Playlist(user_id=user.id, kind="user", name="Для сна", is_public=False)
                    pl_liked = Playlist(user_id=user.id, kind="liked", name="Любимое", is_public=False)
                    pl_mix = Playlist(user_id=user.id, kind="mix", name="Микс дня", is_public=False)
                    pl_other_priv = Playlist(user_id=other.id, kind="user", name="Чужой приватный", is_public=False)
                    pl_other_pub = Playlist(user_id=other.id, kind="user", name="Чужой публичный", is_public=True)
                    pl_other_saved = Playlist(user_id=other.id, kind="user", name="Сохранённый", is_public=False)
                    s.add_all([pl_sleep, pl_liked, pl_mix, pl_other_priv, pl_other_pub, pl_other_saved])
                    await s.flush()
                    s.add(SavedPlaylist(user_id=user.id, playlist_id=pl_other_saved.id))
                    s.add(PlaylistItem(playlist_id=pl_sleep.id, track_id=t_sleep.id, position=0))
                    s.add(PlaylistItem(playlist_id=pl_liked.id, track_id=t_music.id, position=0))
                    s.add(PlaylistItem(playlist_id=pl_liked.id, track_id=t_sleep.id, position=1))

                    now = datetime.now(UTC).replace(tzinfo=None)
                    s.add_all([
                        PlayEvent(
                            user_id=user.id,
                            event_id="e-main-start",
                            ts=now - timedelta(hours=2),
                            kind="start",
                            ref="dz:101",
                            nd_song_id="ndMain",
                            track_id=t_music.id,
                            playback_id="pb-main",
                            device_id="dev-1",
                            listened_ms=0,
                            duration_s=240,
                            client="pwa",
                        ),
                        PlayEvent(
                            user_id=user.id,
                            event_id="e-main-fin",
                            ts=now - timedelta(hours=2) + timedelta(seconds=240),
                            kind="finish",
                            ref="dz:101",
                            nd_song_id="ndMain",
                            track_id=t_music.id,
                            playback_id="pb-main",
                            device_id="dev-1",
                            listened_ms=240_000,
                            duration_s=240,
                            client="pwa",
                        ),
                        PlayEvent(
                            user_id=user.id,
                            event_id="e-rain-like",
                            ts=now - timedelta(hours=3),
                            kind="like",
                            ref="dz:202",
                            nd_song_id="ndRain",
                            track_id=t_sleep.id,
                            client="pwa",
                        ),
                        # Navidrome scrobble without playback_id/device_id/page.
                        PlayEvent(
                            user_id=user.id,
                            event_id="e-rain-scrobble",
                            ts=now - timedelta(hours=1),
                            kind="finish",
                            ref=None,
                            nd_song_id="ndRain",
                            track_id=t_sleep.id,
                            duration_s=300,
                            client="navidrome",
                            page=None,
                        ),
                        ListenHistory(
                            user_id=user.id,
                            source="spotify",
                            ts=now - timedelta(days=2),
                            ms=180_000,
                            key="sp:rain_sp",
                            spotify_id="rain_sp",
                            title="Heavy Rain 10h",
                            artist="White Noise",
                        ),
                    ])
                    await s.flush()
                    fixture_data = {
                        "client": client,
                        "user_id": user.id,
                        "t_music": t_music.id,
                        "t_sleep": t_sleep.id,
                        "t_sleep2": t_sleep2.id,
                        "pl_sleep": pl_sleep.id,
                        "pl_liked": pl_liked.id,
                        "pl_mix": pl_mix.id,
                        "pl_other_priv": pl_other_priv.id,
                        "pl_other_pub": pl_other_pub.id,
                        "pl_other_saved": pl_other_saved.id,
                    }
                yield fixture_data


async def test_exclude_and_restore_single_track(excl_env):
    c = excl_env["client"]
    uid = excl_env["user_id"]
    t_sleep = excl_env["t_sleep"]
    t_music = excl_env["t_music"]
    published: list[tuple[int, str, dict[str, object]]] = []
    orig_publish = events.bus.publish
    events.bus.publish = lambda user_id, event, data: published.append((user_id, event, data))
    try:
        async with session_scope() as s:
            user = await s.get(User, uid)
            social.invalidate_taste_cache()
            taste_build.clear_profile_cache(uid)
            before_snap = await taste_snapshot.load_snapshot(s, uid, now=datetime.now(UTC))
            assert any(e.nd_song_id == "ndRain" for e in before_snap.events)
            before_v1, _ = await taste_build.build_cached_profile(s, user, model="v1")
            assert any(t.nd_song_id == "ndRain" for t in before_v1.tracks.values())
            before_stats = await stats.overview(s, uid, period="month")
            assert before_stats.summary.plays == 3
            before_counts = await stats.counts(s, uid)
            assert before_counts["ndRain"] == 2
            before_social = await social.load_all_tastes(s)
            assert t_sleep in before_social.users[uid].track_weights

        # Exclude using catalog alias to verify cross-alias resolution onto the Hub Track.
        resp = await c.put(
            "/api/taste/exclusions/track",
            json={"excluded": True, "ref": "sp:rain_alias"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert t_sleep in data["track_ids"]
        assert "ndRain" in data["nd_song_ids"]
        assert "dz:202" in data["refs"]
        assert "sp:rain_alias" in data["refs"]
        assert any(ev == (uid, "taste", {"exclusions_changed": True}) for ev in published)

        async with session_scope() as s:
            user = await s.get(User, uid)
            snap = await taste_snapshot.load_snapshot(s, uid, now=datetime.now(UTC))
            assert not any(e.nd_song_id == "ndRain" or e.ref == "dz:202" for e in snap.events)
            assert not any(m.nd_song_id == "ndRain" for m in snap.metadata)

            v1, _ = await taste_build.build_cached_profile(s, user, model="v1")
            assert not any(t.nd_song_id == "ndRain" for t in v1.tracks.values())
            assert any(t.nd_song_id == "ndMain" for t in v1.tracks.values())

            ov = await stats.overview(s, uid, period="month")
            assert ov.summary.plays == 1
            assert [it.nd_song_id for it in ov.tracks.items] == ["ndMain"]
            assert await stats.counts(s, uid) == {"ndMain": 1}
            assert [a.nd_song_id for a in await stats.auto(s, uid, "top-month")] == ["ndMain"]
            assert (await stats.track(s, uid, "ndRain")).plays == 0
            _, listened = await stats.listened(s, uid)
            assert all(p.track_id == t_music for p in listened)

            soc = await social.load_all_tastes(s)
            assert t_sleep not in soc.users[uid].track_weights
            assert t_sleep not in soc.users[uid].liked_tracks
            assert t_music in soc.users[uid].track_weights

        # Un-exclude by nd_song_id even though it was added via sp:rain_alias.
        restore = await c.put(
            "/api/taste/exclusions/track",
            json={"excluded": False, "nd_song_id": "ndRain"},
        )
        assert restore.status_code == 200, restore.text
        assert restore.json()["track_ids"] == []
        assert restore.json()["items"] == []

        async with session_scope() as s:
            after_snap = await taste_snapshot.load_snapshot(s, uid, now=datetime.now(UTC))
            assert any(e.nd_song_id == "ndRain" for e in after_snap.events)
            after_stats = await stats.overview(s, uid, period="month")
            assert after_stats.summary.plays == 3
    finally:
        events.bus.publish = orig_publish


async def test_exclude_playlist_covers_members_and_navidrome_scrobbles(excl_env):
    c = excl_env["client"]
    uid = excl_env["user_id"]
    pl_sleep = excl_env["pl_sleep"]
    t_sleep2 = excl_env["t_sleep2"]

    resp = await c.put(f"/api/taste/exclusions/playlist/{pl_sleep}", json={"excluded": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["playlist_ids"] == [pl_sleep]
    assert excl_env["t_sleep"] in body["track_ids"]
    assert "ndRain" in body["nd_song_ids"]
    assert body["items"][0]["target_type"] == "playlist"
    assert body["items"][0]["title"] == "Для сна"

    async with session_scope() as s:
        snap = await taste_snapshot.load_snapshot(s, uid, now=datetime.now(UTC))
        assert not any(e.nd_song_id == "ndRain" for e in snap.events)
        assert any(e.nd_song_id == "ndMain" for e in snap.events)

        ov = await stats.overview(s, uid, period="month")
        assert ov.summary.plays == 1
        assert [it.nd_song_id for it in ov.tracks.items] == ["ndMain"]
        assert [a.nd_song_id for a in await stats.auto(s, uid, "top-month")] == ["ndMain"]

        stamp_before = await taste_build._profile_stamp(s, uid)
        s.add(PlaylistItem(playlist_id=pl_sleep, track_id=t_sleep2, position=1))
        await s.flush()
        stamp_after = await taste_build._profile_stamp(s, uid)
        assert stamp_after != stamp_before

    listed_resp = await c.get("/api/taste/exclusions")
    assert listed_resp.status_code == 200, listed_resp.text
    listed = listed_resp.json()
    assert t_sleep2 in listed["track_ids"]

    un = await c.put(f"/api/taste/exclusions/playlist/{pl_sleep}", json={"excluded": False})
    assert un.status_code == 200, un.text
    assert un.json()["playlist_ids"] == []
    assert un.json()["track_ids"] == []

    async with session_scope() as s:
        ov = await stats.overview(s, uid, period="month")
        assert ov.summary.plays == 3


async def test_playlist_validation_and_enrichment_tables(excl_env):
    c = excl_env["client"]
    liked = await c.put(f"/api/taste/exclusions/playlist/{excl_env['pl_liked']}", json={"excluded": True})
    assert liked.status_code == 400
    assert liked.json()["detail"] == "Нельзя исключить весь список «Любимое» — отключите отдельные треки или плейлист"

    mix = await c.put(f"/api/taste/exclusions/playlist/{excl_env['pl_mix']}", json={"excluded": True})
    assert mix.status_code == 400

    priv = await c.put(f"/api/taste/exclusions/playlist/{excl_env['pl_other_priv']}", json={"excluded": True})
    assert priv.status_code == 404

    pub = await c.put(f"/api/taste/exclusions/playlist/{excl_env['pl_other_pub']}", json={"excluded": True})
    assert pub.status_code == 200

    saved = await c.put(f"/api/taste/exclusions/playlist/{excl_env['pl_other_saved']}", json={"excluded": True})
    assert saved.status_code == 200

    async with session_scope() as s:
        with pytest.raises(taste_exclusions.ValidationError, match="Любимое"):
            await taste_exclusions.set_playlist_excluded(
                s, excl_env["user_id"], playlist_id=excl_env["pl_liked"], excluded=True
            )
        s.add(SongFactsCache(lookup_key="test:1", track_id=excl_env["t_music"], status="found", payload_json={"a": 1}))
        s.add(MusicVideoCache(lookup_key="test:1", track_id=excl_env["t_music"], status="none"))
        await s.flush()
        assert await s.get(SongFactsCache, "test:1") is not None
        assert await s.get(MusicVideoCache, "test:1") is not None
        assert list((await s.scalars(select(TasteExclusion))).all())


async def test_personal_track_guard_and_unexclude_blocked_by_playlist(excl_env):
    c = excl_env["client"]
    uid = excl_env["user_id"]
    pl_sleep = excl_env["pl_sleep"]
    t_sleep = excl_env["t_sleep"]

    async with session_scope() as s:
        other = (await s.execute(select(User).where(User.id != uid))).scalar_one()
        personal = filed_track(
            uid=str(uuid.uuid4()),
            path="Personal/Secret.mp3",
            nd_song_id="ndSecret",
            artist="Secret",
            title="Track",
            duration_s=180,
            ref="dz:999",
            fingerprint=fingerprint("Secret", "Track"),
            personal_only=True,
            created_by=other.id,
        )
        s.add(personal)
        await s.flush()
        personal_id = personal.id

    denied = await c.put("/api/taste/exclusions/track", json={"excluded": True, "track_id": personal_id})
    assert denied.status_code == 404

    # Exclude track directly AND exclude playlist containing it; un-excluding track removes direct row then raises 400.
    r1 = await c.put("/api/taste/exclusions/track", json={"excluded": True, "track_id": t_sleep})
    assert r1.status_code == 200
    r2 = await c.put(f"/api/taste/exclusions/playlist/{pl_sleep}", json={"excluded": True})
    assert r2.status_code == 200

    blocked = await c.put("/api/taste/exclusions/track", json={"excluded": False, "track_id": t_sleep})
    assert blocked.status_code == 400
    assert "Для сна" in blocked.json()["detail"]

    async with session_scope() as s:
        direct_rows = (
            await s.scalars(
                select(TasteExclusion).where(
                    TasteExclusion.user_id == uid,
                    TasteExclusion.target_type == "track",
                    TasteExclusion.track_id == t_sleep,
                )
            )
        ).all()
        assert direct_rows == []
