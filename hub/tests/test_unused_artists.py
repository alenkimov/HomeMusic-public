"""Artists nothing is of any more are let go by the look-through (`artists.forget_unused`)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from tests.test_plays import env as env  # the fixture


async def test_an_artist_with_nothing_of_theirs_is_forgotten_and_the_rest_stay(env):
    from app.db import session_scope
    from app.library import artists
    from app.models.artists import Artist, ArtistRef
    from app.models.base import utcnow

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


async def test_a_catalog_page_of_an_artist_with_a_guest_is_the_two_of_them(env):
    """Yandex keeps «Flux Pavilion feat. Kata Kozma» as a page of its own: a track credited to it is Flux
    Pavilion's with Kata Kozma as the guest — the page is nobody here. One made before is put right."""
    from app.db import session_scope
    from app.library import artists
    from app.models.artists import Artist, ArtistRef, TrackArtist
    from app.models.base import utcnow
    from app.models.library import Track

    async with session_scope() as s:
        flux = await artists.who(s, "Flux Pavilion", "ym:111")
        _, theirs = await artists.credits(s, None, names=["Flux Pavilion feat. Kata Kozma"], profile_refs=["ym:999"])
        assert [a.name for a in theirs] == ["Flux Pavilion", "Kata Kozma"] and theirs[0].id == flux.id
        assert await artists.by_ref(s, "ym:999") is None  # the page is tied to nobody
        assert (await artists.who(s, "Flux Pavilion feat. Kata Kozma", "ym:998")).id == flux.id
        people = await artists.reader(s, ["Flux Pavilion feat. Kata Kozma"], ["ym:997"])
        assert people.who("Flux Pavilion feat. Kata Kozma", "ym:997") == f"artist:{flux.id}"

        # made as an artist of its own before: its track is credited anew, the page untied, the artist let go
        old = Artist(name="Flux Pavilion feat. Eli-Rose Sanford", created_at=utcnow() - timedelta(days=3))
        s.add(old)
        await s.flush()
        s.add(ArtistRef(ref="ym:8383635", artist_id=old.id))
        track = Track(title="Emotional", artist="Flux Pavilion feat. Eli-Rose Sanford", fingerprint="x",
                      catalog={"artists": ["Flux Pavilion feat. Eli-Rose Sanford"], "artist_refs": ["ym:8383635"]})
        s.add(track)
        await s.flush()
        s.add(TrackArtist(track_id=track.id, position=0, artist_id=old.id))
        await s.flush()
        assert await artists.split_composites(s) == ["Flux Pavilion feat. Eli-Rose Sanford"]
        credited = (await artists.track_credits(s, [track.id]))[track.id]
        assert [a.name for a in credited] == ["Flux Pavilion", "Eli-Rose Sanford"]
        assert "Flux Pavilion feat. Eli-Rose Sanford" in await artists.forget_unused(s)
