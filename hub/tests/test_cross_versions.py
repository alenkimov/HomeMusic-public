"""Tests for base-less same-artist version groups and cross-artist version discovery
(lyrics/Whisper similarity, MuQ-MuLan audio vectors, and AI arbitration for grey remixes)."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from tests.support import filed_track


async def _add_track(
    s,
    *,
    artist: str,
    title: str,
    album: str | None = None,
    spotify_plays: int | None = None,
    nd_song_id: str | None = None,
    with_file: bool = False,
):
    from app.library import artists
    from app.matching.normalize import fingerprint
    from app.models.library import Track

    if with_file:
        t = filed_track(
            uid=str(uuid.uuid4()),
            path=f"{artist}/{title}.mp3",
            nd_song_id=nd_song_id,
            artist=artist,
            title=title,
            album=album,
            duration_s=180,
            fingerprint=fingerprint(artist, title),
        )
    else:
        t = Track(
            artist=artist,
            title=title,
            album=album,
            duration_s=180,
            fingerprint=fingerprint(artist, title),
        )
    if spotify_plays is not None:
        t.catalog = {"spotify_plays": spotify_plays}
    s.add(t)
    await s.flush()
    await artists.credit_track(s, t)
    await s.flush()
    return t


async def test_same_artist_group_without_plain_original_anchors_on_demo(hub_env):
    """Frou Frou case: `A New Kind Of Love (Demo)` + remixes (no plain title) must link around `Demo`."""
    from app import db
    from app.models.tidy import TidyProposal
    from app.tidy import rules, scan_versions

    assert rules.song_key("A New Kind Of Love (Demo)") == rules.song_key("A New Kind Of Love (Hoodtrap)")
    assert rules.song_key("A New Kind Of Love (Demo)") == rules.song_key("a new kind of love - demo - breakcore")

    db.init_engine()
    try:
        async with db.session_scope() as s:
            demo = await _add_track(
                s, artist="Frou Frou", title="A New Kind Of Love (Demo)",
                spotify_plays=429_700_000, with_file=True, nd_song_id="nd-demo",
            )
            enkei = await _add_track(
                s, artist="Frou Frou", title="a new kind of love - Enkei Remix",
                spotify_plays=26_200_000,
            )
            hood = await _add_track(
                s, artist="Frou Frou", title="a new kind of love - Hoodtrap Remix",
                spotify_plays=6_100_000,
            )
            count = await scan_versions.find_versions(s, None)
            assert count == 2
            proposals = list((await s.execute(select(TidyProposal).where(TidyProposal.kind == "version"))).scalars())
            by_subject = {p.subject_id: p for p in proposals}
            assert set(by_subject) == {enkei.id, hood.id}
            assert all(p.to_json["of"] == demo.id and p.sure is True for p in proposals)
    finally:
        await db.dispose()


async def test_cross_artist_versions_by_whisper_lyrics_muq_and_ai(hub_env, monkeypatch):
    """Cross-artist version discovery via Whisper transcript, MuQ-MuLan cosine, AI grey remix, and divergent-lyrics guard."""
    from app import db
    from app.mixes import embedder
    from app.models.library import TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import ai, scan_versions

    shared_chorus = (
        "every single night we fall into a new kind of love "
        "spinning through the neon lights above the city streets "
        "holding onto every word we never dared to say aloud"
    )
    unrelated_a = (
        "walking down the empty highway underneath the winter moon "
        "counting all the broken shadows fading into morning rain "
        "nothing left inside the pockets only keys and paper planes"
    )
    unrelated_b = (
        "dancing by the golden ocean listening to summer drums "
        "painted sailboats on the harbor drifting toward the southern sun "
        "laughter echoes through the palm trees till the twilight comes"
    )

    db.init_engine()
    try:
        async with db.session_scope() as s:
            # 1. Cross-artist match via Lyrics (original) + Whisper transcript (fan remix with no Lyrics row)
            orig = await _add_track(
                s, artist="Frou Frou", title="A New Kind Of Love (Demo)",
                spotify_plays=429_700_000, with_file=True, nd_song_id="nd-orig",
            )
            s.add(Lyrics(track_id=orig.id, kind="plain", plain=shared_chorus, search_text=shared_chorus.casefold()))
            whisper_remix = await _add_track(
                s, artist="breakcore girl", title="a new kind of love - breakcore",
                spotify_plays=166_800, with_file=True, nd_song_id="nd-brk",
            )
            brk_file = (await s.execute(select(TrackFile).where(TrackFile.track_id == whisper_remix.id))).scalar_one()
            s.add(TrackAudioAnalysis(
                file_uid=brk_file.uid, track_id=whisper_remix.id, vocal_ratio=0.35,
                transcript_json=[{"t": 1000, "text": shared_chorus}],
            ))

            # 2. Grey cross-artist remix (no file, no lyrics) -> resolved by AI (`cross_version`)
            grey_hood = await _add_track(
                s, artist="neverbadagain", title="A New Kind Of Love (Hoodtrap)",
                spotify_plays=2_400_000, with_file=False,
            )

            # 3. Same-title instrumental cross-artist pair -> resolved by MuQ-MuLan cosine >= 0.80
            inst_a = await _add_track(
                s, artist="Composer One", title="Midnight Drift",
                spotify_plays=10_000_000, with_file=True, nd_song_id="nd-inst-a",
            )
            inst_b = await _add_track(
                s, artist="DJ Flip", title="Midnight Drift (Remix)",
                spotify_plays=50_000, with_file=True, nd_song_id="nd-inst-b",
            )

            # 4. Same-title unrelated songs with clearly different lyrics -> must NOT be linked or sent to AI
            stay_a = await _add_track(s, artist="Artist Alpha", title="Stay", spotify_plays=50_000_000)
            stay_b = await _add_track(s, artist="Artist Beta", title="Stay (Remix)", spotify_plays=100_000)
            s.add(Lyrics(track_id=stay_a.id, kind="plain", plain=unrelated_a, search_text=unrelated_a.casefold()))
            s.add(Lyrics(track_id=stay_b.id, kind="plain", plain=unrelated_b, search_text=unrelated_b.casefold()))

            # 5. Different-title cross-artist cover with identical lyrics -> caught by full-library lyric twins
            cover_other = await _add_track(s, artist="Acoustic Coverist", title="Brand New Love Acoustic", spotify_plays=12_000)
            s.add(Lyrics(track_id=cover_other.id, kind="plain", plain=shared_chorus, search_text=shared_chorus.casefold()))
            await s.flush()

            class FakeEmbedder:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc):
                    return None

                async def vectors(self, keys):
                    return {
                        "nd:nd-inst-a": [1.0, 0.0, 0.0],
                        "nd:nd-inst-b": [0.95, 0.31, 0.0],  # cosine ~= 0.95
                    }

            asked_tasks: list[tuple[str, list[dict]]] = []

            async def fake_ask(session, budget, task, questions):
                asked_tasks.append((task, list(questions)))
                if task == "cross_version":
                    return [{"id": 0, "label": "Hoodtrap", "sure": False, "why": "Фанатский hoodtrap-ремикс на Frou Frou"}]
                return []

            monkeypatch.setattr(embedder, "configured", lambda: True)
            monkeypatch.setattr(embedder, "EmbedderClient", FakeEmbedder)
            monkeypatch.setattr(ai, "available", lambda: True)
            monkeypatch.setattr(ai, "ask", fake_ask)

            found = await scan_versions.find_versions(s, ai.Budget(0.0, 1.0))
            assert found == 4

            proposals = {
                p.subject_id: p
                for p in (await s.execute(select(TidyProposal).where(TidyProposal.kind == "version"))).scalars()
            }
            # Whisper transcript match
            assert whisper_remix.id in proposals
            assert proposals[whisper_remix.id].to_json["of"] == orig.id
            assert proposals[whisper_remix.id].sure is False
            assert "текст" in proposals[whisper_remix.id].why.lower()

            # Grey remix via AI
            assert grey_hood.id in proposals
            assert proposals[grey_hood.id].to_json["of"] == orig.id
            assert proposals[grey_hood.id].sure is False
            assert proposals[grey_hood.id].by == "ai"

            # MuQ-MuLan audio similarity
            assert inst_b.id in proposals
            assert proposals[inst_b.id].to_json["of"] == inst_a.id
            assert proposals[inst_b.id].sure is False
            assert "аудио-модель" in proposals[inst_b.id].why.lower()

            # Different-title cover by lyrics
            assert cover_other.id in proposals
            assert proposals[cover_other.id].to_json["of"] == orig.id
            assert proposals[cover_other.id].sure is False

            # Divergent-lyrics "Stay" pair was NOT proposed and NOT even sent to AI
            assert stay_b.id not in proposals
            cross_qs = [q for task, qs in asked_tasks if task == "cross_version" for q in qs]
            assert len(cross_qs) == 1 and cross_qs[0]["other_artist"] == "neverbadagain"
    finally:
        await db.dispose()


async def test_same_version_label_pair_requires_manual_review(hub_env):
    """Two same-artist tracks with the same version label (`- Slowed` vs `(Slowed)`) must NOT auto-link (`sure=False`),
    while distinct labels (`Slowed` vs `Super Slowed`) still auto-link (`sure=True`)."""
    from app import db
    from app.models.tidy import TidyProposal
    from app.tidy import scan_versions

    db.init_engine()
    try:
        async with db.session_scope() as s:
            a = await _add_track(
                s, artist="Alximo", title="Paparazzi (Dubstep) - Slowed",
                spotify_plays=500_000, with_file=True, nd_song_id="nd-alx-1",
            )
            b = await _add_track(
                s, artist="Alximo", title="Paparazzi (Dubstep) (Slowed)",
                spotify_plays=100_000, with_file=True, nd_song_id="nd-alx-2",
            )
            c = await _add_track(
                s, artist="Alximo", title="Paparazzi (Dubstep) - Super Slowed",
                spotify_plays=50_000,
            )
            count = await scan_versions.find_versions(s, None)
            assert count == 2
            proposals = {
                p.subject_id: p
                for p in (await s.execute(select(TidyProposal).where(TidyProposal.kind == "version"))).scalars()
            }
            assert proposals[b.id].to_json["of"] == a.id
            assert proposals[b.id].sure is False
            assert "дубль" in proposals[b.id].why.lower()
            assert proposals[c.id].to_json["of"] == a.id
            assert proposals[c.id].sure is True
    finally:
        await db.dispose()
