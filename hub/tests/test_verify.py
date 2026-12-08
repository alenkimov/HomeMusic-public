"""Tests for Block A: preview subsequence matching, multi-source consensus clustering, grey-track autofill,
and tidy wrong-file audio audit."""

from __future__ import annotations

import random
from pathlib import Path


def test_acoustic_contains_finds_mid_track_preview():
    from app.library import acoustic

    rng = random.Random(42)
    full = [rng.getrandbits(32) for _ in range(1200)]
    # Preview starts ~50s into the track (frame 400..640) with minor bit noise (1 flipped bit per frame).
    clip = [full[400 + i] ^ (1 << (i % 32)) for i in range(240)]
    other = [rng.getrandbits(32) for _ in range(240)]

    assert acoustic.contains(full, clip) > 0.95
    assert acoustic.contains(full, other) < 0.62


async def test_analyze_candidates_clusters_and_prefers_uncensored(monkeypatch, tmp_path: Path):
    from app.library import acoustic, verify

    rng = random.Random(7)
    base = [rng.getrandbits(32) for _ in range(800)]
    preview_clip = [base[300 + i] ^ 1 for i in range(220)]
    # Candidate A: censored copy of base (very high likeness to base, but has quiet gaps)
    # Candidate B: clean copy of base (no quiet gaps)
    # Candidate C: completely unrelated recording
    cand_a_fp = [w ^ (1 if i % 4 == 0 else 0) for i, w in enumerate(base)]
    cand_b_fp = [w ^ (2 if i % 5 == 0 else 0) for i, w in enumerate(base)]
    cand_c_fp = [rng.getrandbits(32) for _ in range(800)]

    pa = tmp_path / "a.mp3"
    pb = tmp_path / "b.mp3"
    pc = tmp_path / "c.mp3"
    for p in (pa, pb, pc):
        p.write_bytes(b"fake")

    fp_map = {pa: (cand_a_fp, 180.0), pb: (cand_b_fp, 180.0), pc: (cand_c_fp, 180.0)}

    async def fake_of_whole(path: Path):
        return fp_map.get(path)

    async def fake_differences(mine: Path, other: Path):
        if mine == pa and other == pb:
            return [
                acoustic.FileGap(at=42.0, to=43.5, other_at=42.0, other_to=43.5, depth=0.62, quieter="mine"),
                acoustic.FileGap(at=98.0, to=99.2, other_at=98.0, other_to=99.2, depth=0.64, quieter="mine"),
            ]
        if mine == pb and other == pa:
            return [
                acoustic.FileGap(at=42.0, to=43.5, other_at=42.0, other_to=43.5, depth=0.62, quieter="other"),
            ]
        return []

    monkeypatch.setattr(acoustic, "of_whole", fake_of_whole)
    monkeypatch.setattr(acoustic, "differences", fake_differences)

    preview = verify.PreviewRef(chroma=preview_clip, duration_s=30.0, source="deezer", url="https://example/p.mp3")
    samples = [
        verify.CandidateSample(key="a", path=pa, bitrate_kbps=320, codec="mp3", meta_score=0.95),
        verify.CandidateSample(key="b", path=pb, bitrate_kbps=256, codec="mp3", meta_score=0.88),
        verify.CandidateSample(key="c", path=pc, bitrate_kbps=320, codec="flac", meta_score=0.99),
    ]
    results = {r.key: r for r in await verify.analyze_candidates(samples, preview=preview, guard_uncensored=True)}

    assert results["a"].cluster == results["b"].cluster == "A"
    assert results["a"].cluster_size == 2 and results["b"].cluster_size == 2
    assert results["c"].cluster == "B" and results["c"].cluster_size == 1
    assert results["a"].matches_preview is True and results["b"].matches_preview is True
    assert results["c"].matches_preview is False
    assert results["a"].censored_gaps == 2 and results["b"].censored_gaps == 0
    # Uncensored copy B beats higher-bitrate censored copy A and unrelated FLAC C.
    assert results["b"].recommended is True
    assert results["a"].recommended is False and results["c"].recommended is False

    # When preview matches none of the candidates, nothing is recommended.
    unrelated_only = await verify.analyze_candidates([samples[2]], preview=preview)
    assert unrelated_only[0].recommended is False and unrelated_only[0].matches_preview is False


async def test_grey_tracks_queue_batch_prioritizes_playlists(hub_env, monkeypatch):
    from sqlalchemy import select

    from app import db, grey_tracks
    from app.library import acoustic
    from app.models.accounts import User
    from app.models.downloads import DownloadBatch, DownloadItem
    from app.models.library import Track, TrackFile
    from app.models.playlists import Playlist, PlaylistItem
    from app.security import encrypt

    monkeypatch.setattr(acoustic, "available", lambda: True)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            user = User(nd_username="admin", nd_password_enc=encrypt("x"), is_admin=True)
            s.add(user)
            await s.flush()
            pl = Playlist(user_id=user.id, kind="user", name="Favs")
            s.add(pl)
            t_filed = Track(artist="A", title="Has File", fingerprint="a|has file", ref="dz:1")
            t_grey_plain = Track(artist="B", title="Grey Plain", fingerprint="b|grey plain", ref="dz:2")
            t_grey_pl = Track(artist="C", title="Grey Playlist", fingerprint="c|grey playlist", ref="dz:3")
            s.add_all([t_filed, t_grey_plain, t_grey_pl])
            await s.flush()
            s.add(TrackFile(track_id=t_filed.id, path="a.mp3", uid="u-filed-1", main=True))
            s.add(PlaylistItem(playlist_id=pl.id, track_id=t_grey_pl.id, position=0))
            await s.flush()
            t_pl_id = t_grey_pl.id

        queued = await grey_tracks.queue_batch(limit=1)
        assert queued == 1

        async with db.session_scope() as s:
            items = list((await s.execute(select(DownloadItem))).scalars())
            assert len(items) == 1
            assert items[0].track_id == t_pl_id
            assert items[0].query_json.get("verify_strict") is True
            assert items[0].query_json.get("quiet") is True
            batch = await s.get(DownloadBatch, items[0].batch_id)
            assert batch is not None and batch.origin == "grey"
            refreshed = await s.get(Track, t_pl_id)
            assert refreshed is not None and refreshed.grey_checked_at is not None
    finally:
        await db.dispose()


async def test_wrong_file_audit_flags_mismatch_and_resolves(hub_env, monkeypatch):
    from sqlalchemy import select

    from app import db
    from app.library import acoustic, verify
    from app.library.layout import library_abs
    from app.models.accounts import User
    from app.models.library import Track, TrackFile
    from app.models.tidy import TidyProposal
    from app.security import encrypt
    from app.tidy import kind_files, outcome, scan_wrong_audio

    monkeypatch.setattr(acoustic, "available", lambda: True)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            user = User(nd_username="auditor", nd_password_enc=encrypt("x"), is_admin=True)
            s.add(user)
            t_ok = Track(artist="Good", title="Match", fingerprint="good|match", ref="dz:100")
            t_bad = Track(artist="Bad", title="Wrong Audio", fingerprint="bad|wrong audio", ref="dz:200")
            s.add_all([t_ok, t_bad])
            await s.flush()
            f_ok = TrackFile(track_id=t_ok.id, path="ok.mp3", uid="uid-ok-1", main=True, source="ytdlp")
            f_bad = TrackFile(track_id=t_bad.id, path="bad.mp3", uid="uid-bad-1", main=True, source="ytdlp")
            s.add_all([f_ok, f_bad])
            await s.flush()
            for rel in ("ok.mp3", "bad.mp3"):
                p = library_abs(rel)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"audio")

            async def fake_preview(*, ref=None, **_kwargs):
                return verify.PreviewRef(chroma=[1] * 80, duration_s=30.0, source="deezer", url=f"https://e/{ref}")

            async def fake_sim(path: Path, preview: verify.PreviewRef):
                return 0.94 if path.name == "ok.mp3" else 0.51

            monkeypatch.setattr(verify, "fetch_preview_ref", fake_preview)
            monkeypatch.setattr(verify, "preview_likeness", fake_sim)

            offered = await scan_wrong_audio.scan(s, limit=10)
            assert offered == 1
            proposals = list((await s.execute(select(TidyProposal).where(TidyProposal.kind == "wrong_file"))).scalars())
            assert len(proposals) == 1
            prop = proposals[0]
            assert prop.subject_id == t_bad.id and prop.section == "files"
            assert await kind_files.wrong_file_now(s, prop) == {"file_uid": "uid-bad-1"}

            # Confirming as right recording sets preview_likeness = 1.0
            await kind_files.wrong_file_apply(s, user, prop, outcome.After(set()), frozenset())
            await s.refresh(f_bad)
            assert f_bad.preview_likeness == 1.0

            # Replacing main file invalidates the proposal
            f_bad.main = False
            s.add(TrackFile(track_id=t_bad.id, path="bad_fixed.mp3", uid="uid-bad-2", main=True, source="hitmos_fm"))
            await s.flush()
            assert await kind_files.wrong_file_now(s, prop) is None
    finally:
        await db.dispose()
