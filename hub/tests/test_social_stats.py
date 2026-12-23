"""Regression tests for social profile play aggregation parity (F-038)."""

from __future__ import annotations

from datetime import timedelta

from app import social
from app.db import session_scope
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import Track
from app.models.plays import PlayEvent
from tests.test_flow import env as env  # DB fixture
from tests.test_flow import src_mp3 as src_mp3  # required by env fixture


async def test_load_all_tastes_deduplicates_playback_checkpoints_and_superseded_scrobbles(env):
    now = utcnow()
    async with session_scope() as s:
        user = User(nd_username="stats_check_user", nd_password_enc="enc", is_admin=False)
        track = Track(title="Song", artist="Artist", duration_s=180, ref="dz:999111", fingerprint="fp-stats-1")
        s.add_all([user, track])
        await s.flush()
        uid, tid = user.id, track.id

        # One 180s playback reporting 6 cumulative progress checkpoints + finish (must count as 1 play, 180s).
        for step, ms in enumerate((30_000, 60_000, 90_000, 120_000, 150_000, 180_000)):
            s.add(PlayEvent(
                user_id=uid,
                track_id=tid,
                ref=track.ref,
                event_id=f"pb-{step}",
                kind="finish" if step == 5 else "progress",
                client="web",
                device_id="dev-1",
                playback_id="pb-1",
                listened_ms=ms,
                duration_s=180,
                ts=now - timedelta(minutes=10 - step),
            ))
        # Superseded Navidrome scrobble must be ignored.
        s.add(PlayEvent(
            user_id=uid,
            track_id=tid,
            ref=track.ref,
            event_id="sc-sup",
            kind="finish",
            client="navidrome",
            superseded_scrobble=True,
            duration_s=180,
            ts=now - timedelta(minutes=3),
        ))
        # Standalone Navidrome finish scrobble must count as +1 play, +180s.
        s.add(PlayEvent(
            user_id=uid,
            track_id=tid,
            ref=track.ref,
            event_id="sc-ok",
            kind="finish",
            client="navidrome",
            superseded_scrobble=False,
            duration_s=180,
            ts=now - timedelta(minutes=1),
        ))

    social.invalidate_taste_cache()
    async with session_scope() as s:
        snap = await social.load_all_tastes(s)
    ut = snap.users[uid]
    assert ut.plays_count == 2
    assert ut.listened_ms == 360_000
