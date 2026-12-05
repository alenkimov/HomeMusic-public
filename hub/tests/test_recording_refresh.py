import asyncio

from sqlalchemy import select

from app.db import session_scope
from app.jobs import queue
from app.library import acoustic, files, versions
from app.models.base import utcnow
from app.models.catalog import CatalogCorrection
from app.models.library import Track, TrackFile
from app.models.lyrics import Lyrics
from app.models.system import Job
from app.models.tidy import TidyProposal
from app.tidy import ai, recheck, recordings, scan
from tests.test_acoustic import db as db


def _picture(seed: int) -> bytes:
    return acoustic.pack([(i * 2654435761 + seed) & 0xFFFFFFFF for i in range(400)])


async def test_refresh_coalesces_and_rechecks_after_a_file_is_replaced(db, monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: False)
    monkeypatch.setattr(acoustic, "likeness", lambda a, b: 0.99 if a == b else 0.50)

    async def create(s, title, number, length=200):
        track = Track(title=title, artist="Example", fingerprint=f"example|{title}", ref=f"sp:test-{number}",
                      duration_s=length)
        s.add(track)
        await s.flush()
        s.add(Lyrics(track_id=track.id, kind="plain", plain="First line\nhttps://example.com/song\nSecond line"))
        return TrackFile(track_id=track.id, uid=f"file-{number}", path=f"example/{number}.mp3", chroma=_picture(0), main=True)

    async def schedule(track_id):
        async with session_scope() as s:
            await recheck.request(s, {track_id})

    async def claim():
        async with session_scope() as s:
            tasks = await s.scalars(select(Job).where(Job.kind == recheck.JOB, Job.status == "queued"))
            for task in tasks:
                task.run_after = utcnow()
        return await queue._claim("tidy-recording-test")

    async with session_scope() as s:
        wanted = await create(s, "Wanderlust", 1)
        peer = await create(s, "Wanderlust", 2)
        elsewhere = await create(s, "Elsewhere", 3, 300)
        correction = CatalogCorrection(ref="sp:test-2", field="track_title", before="Wanderlust",
                                       value="Wanderlust (Pharrell Remix)", reason="Matched release positions",
                                       source="musicbrainz", url="https://musicbrainz.org")
        s.add_all([peer, elsewhere, correction])
        await s.flush()
        track_id, peer_id, unrelated_id = wanted.track_id, peer.track_id, elsewhere.track_id
        await versions.link(s, None, await s.get_one(Track, track_id), await s.get_one(Track, peer_id))
        await files.added(s, wanted, why="upload", user_id=None)

    await asyncio.gather(schedule(track_id), schedule(track_id))
    first = await claim()
    assert first.kind == recheck.JOB and first.payload_json == {"track_id": track_id}
    await recordings.check_recording(first)
    async with session_scope() as s:
        [proposal] = list(await s.scalars(select(TidyProposal)))
        assert proposal.kind == "listen" and proposal.sure is False
        assert "разные версии" in proposal.why
        assert {proposal.subject_id, proposal.to_json["keep"]} == {track_id, peer_id}
        old_proposal_id = proposal.id
        current = await files.main_of(s, track_id)
        await files.trash(s, current, why="replace", promote=False)
        await files.added(s, TrackFile(track_id=track_id, uid="new", path=current.path, chroma=_picture(1)),
                          why="replace", user_id=None)
    assert await claim() is None
    await queue._finish(first.id, ok=True)
    next_job = await claim()
    assert next_job.id != first.id
    await recordings.check_recording(next_job)
    async with session_scope() as s:
        assert await s.get(TidyProposal, old_proposal_id) is None
        proposals = {p.subject_id: p for p in await s.scalars(select(TidyProposal))}
        assert set(proposals) == {track_id, peer_id} and unrelated_id not in proposals
        assert all(p.kind == "lyrics" and p.state == "open" for p in proposals.values())
        assert proposals[track_id].was_json["recording"]["file_uid"] == "new"
        assert "https://" in (await s.get_one(Lyrics, track_id)).plain


async def test_nightly_and_recording_jobs_do_not_overlap(db):
    async with session_scope() as s:
        track = Track(title="Wanderlust", artist="The Weeknd", fingerprint="the weeknd|wanderlust")
        s.add(track)
        await s.flush()
        track_id = track.id
        await recheck.request(s, {track_id})
        await scan.request(s)
        task = await s.scalar(select(Job).where(Job.kind == recheck.JOB))
        task.run_after = utcnow()

    recording = await queue._claim("tidy-test")
    assert recording.kind == recheck.JOB
    assert await queue._claim("tidy-test") is None
    await queue._finish(recording.id, ok=True)
    nightly = await queue._claim("tidy-test")
    assert nightly.kind == scan.JOB
    async with session_scope() as s:
        await recheck.request(s, {track_id})
        task = await s.scalar(select(Job).where(Job.kind == recheck.JOB, Job.status == "queued"))
        task.run_after = utcnow()
    assert await queue._claim("tidy-test") is None
    await queue._finish(nightly.id, ok=True)
    assert (await queue._claim("tidy-test")).kind == recheck.JOB
