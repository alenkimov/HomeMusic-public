from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from app import db
from app.models import Artist, ArtistRef, RecordingLikeness, TidyProposal, Track, TrackArtist, TrackFile
from app.tidy import scan
from tests.tidy_replay import compare, load_cases

CASES = load_cases()
BY_ID = {case["id"]: case for case in CASES}


@pytest.fixture
async def replay_db(hub_env):
    db.init_engine()
    try:
        yield
    finally:
        await db.dispose()


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_tidy_replay(case):
    _, candidate = await compare(case)
    assert candidate == case["expected"]


async def test_namesakes_from_distinct_spotify_profiles_are_not_automatically_joined(replay_db):
    case = BY_ID["bones-namesakes"]
    async with db.session_scope() as s:
        for i, profile in enumerate(case["artists"]):
            artist = Artist(name=profile["name"])
            track = Track(artist=artist.name, title=f"Track {i}", fingerprint=f"bones|track {i}")
            s.add_all([artist, track])
            await s.flush()
            s.add_all([ArtistRef(ref=profile["ref"], artist_id=artist.id),
                       TrackArtist(track_id=track.id, artist_id=artist.id, position=0)])
        await s.flush()
        await scan._artists(s, None)
        offers = list(await s.scalars(select(TidyProposal).where(TidyProposal.kind.in_(("artist", "twin")))))
        assert all(not proposal.sure for proposal in offers)


async def test_file_pair_with_unresolved_identity_is_not_an_automatic_merge(replay_db):
    case = BY_ID["site-wrong-file"]
    async with db.session_scope() as s:
        file_ids = []
        for i, raw in enumerate(case["tracks"]):
            track = Track(**raw, fingerprint=f"loliwz|{raw['title']}")
            track_file = TrackFile(uid=str(uuid4()), path=f"files/{i}.mp3", main=True)
            track.files = [track_file]
            s.add(track)
            await s.flush()
            file_ids.append(track_file.id)
        s.add(RecordingLikeness(file_a=file_ids[0], file_b=file_ids[1], likeness=case["likeness"]))
    async with db.session_scope() as s:
        await scan._listen(s)
        offer = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "listen"))
        assert offer is not None
        assert not offer.sure
