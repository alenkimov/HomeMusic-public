"""Artists nothing is of any more are let go by the look-through (`artists.forget_unused`)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from tests.test_plays import env as env  # the fixture


async def test_an_artist_with_nothing_of_theirs_is_forgotten_and_the_rest_stay(env):
    from app.db import session_scope
    from app.library import artists
    from app.models import Artist, ArtistRef, utcnow

    old = utcnow() - timedelta(days=3)
    async with session_scope() as s:
        names = ["Shibayan feat.3L", "Followed", "Profile", "Joined into", "Merged", "Fresh"]
        made = {}
        for name in names:
            a = Artist(name=name, created_at=old)
            s.add(a)
            await s.flush()
            made[name] = a.id
        s.add(ArtistRef(ref="dz:777", artist_id=made["Profile"]))
        await s.execute(update(Artist).where(Artist.id == made["Merged"]).values(merged_into_id=made["Joined into"]))
        await s.execute(update(Artist).where(Artist.id == made["Fresh"]).values(created_at=utcnow()))
    c = env["client"]
    r = await c.post("/api/star", json={"targets": [{"target_type": "artist", "ref": f"artist:{made['Followed']}",
                                                      "target_data": {"name": "Followed"}}],
                                        "event_id": "follow-1", "unstar": False, "client": "pwa"})
    assert r.status_code == 200, r.text
    async with session_scope() as s:
        gone = await artists.forget_unused(s)
    assert gone == ["Shibayan feat.3L"]
    async with session_scope() as s:
        left = set((await s.execute(select(Artist.name))).scalars())
    assert {"Followed", "Profile", "Joined into", "Merged", "Fresh"} <= left
