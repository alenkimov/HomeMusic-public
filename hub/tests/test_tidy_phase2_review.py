"""Targeted regression tests for review-found Phase 2 bugs:
- `vocal.apply_vocal_result` full-length trim fall-through & `expected_duration_ms` / `vocal_ratio` forwarding
- `ai_flush` multi-line uncensor merging, bleep guard, artist/track isolation, contradictory `why`, and full drain
- `uncensor_audio.reconcile_cached_clean` stale `file_uid`, dead-candidate cooldown (anti-starvation), wrong_lyrics guard
- `scan_reconcile.reconcile_open` deterministic reconciliation of superseded `listen` and Phase-2 rule violations
- `artists.merge` / `unmerge` / `profile_apply` `editions_dirty` invalidation
- `lyrics.service` write-path `TrackLyricSignature` sync & overlap ranking in `find_lyric_twin_pairs`
"""

from __future__ import annotations

import shutil
from pathlib import Path

from sqlalchemy import select

from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file
from tests.test_tidy import _add


async def test_vocal_full_length_never_overwrites_with_trimmed_and_forwards_vocal_ratio(env):
    """Full-length track receiving `res.trimmed=True` MUST NOT fall through to 3a/3b/3c and overwrite lyrics;
    `prepare_vocal_request` must carry `expected_duration_ms`; low `vocal_ratio` (<0.12) must not trigger `wrong_lyrics`."""
    from app import db, vocal
    from app.mixes import embedder
    from app.models.library import Track, TrackFile
    from app.models.lyrics import Lyrics, LyricsVariant
    from app.models.tidy import TidyProposal

    tid = await _add(artist="FullLen Artist", title="FullLen Song", duration_s=210)
    async with db.session_scope() as s:
        track = await s.get(Track, tid)
        tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
        assert track is not None and tf is not None
        track.catalog = {"duration_s": 212}
        full_lines: list[dict[str, object]] = [{"t": i * 3000, "text": f"Full original lyric line number {i}"} for i in range(12)]
        plain = "\n".join(str(x["text"]) for x in full_lines)
        v0 = LyricsVariant(track_id=tid, kind="synced", source="lrclib", digest="orig_full", lines_json=full_lines, plain=plain)
        s.add(v0)
        await s.flush()
        s.add(Lyrics(track_id=tid, kind="synced", source="lrclib", variant_id=v0.id, lines_json=full_lines, plain=plain, pinned=False))
        await s.flush()
        orig_vid = v0.id

        req = await vocal.prepare_vocal_request(s, track, tf)
        assert req.expected_duration_ms == 212_000

        # Case 1: embedder returns `trimmed=True` with truncated `aligned_lines` on a full-length track.
        res_trimmed = embedder.VocalAnalysis(
            vocal_ratio=0.5,
            language="en",
            words=[embedder.VocalWord(w="full", start_ms=1000, end_ms=1500)] * 25,
            match_ratio=0.85,
            aligned_lines=[{"t": 1000, "text": "Only chorus", "words": [{"t": 1000, "end": 1500, "text": "Only chorus"}]}],
            trimmed=True,
            kept_lines=1,
            total_lines=12,
            trimmed_start_lines=6,
            trimmed_end_lines=5,
        )
        await vocal.apply_vocal_result(s, track, tf, req, res_trimmed)

        lyr = await s.get(Lyrics, tid)
        assert lyr is not None and lyr.variant_id == orig_vid, "full-length lyrics must NOT be overwritten by trimmed alignment!"
        assert len(lyr.lines_json or []) == 12

        # Case 2: low vocal_ratio (0.09 < MIN_VOCAL_RATIO_WRONG=0.12) with mismatched words must NOT open `wrong_lyrics`.
        res_low_vr = embedder.VocalAnalysis(
            vocal_ratio=0.09,
            language="en",
            words=[
                embedder.VocalWord(w=f"unrelated{i}", start_ms=i * 400, end_ms=i * 400 + 300)
                for i in range(18)
            ],
            match_ratio=0.05,
        )
        await vocal.apply_vocal_result(s, track, tf, req, res_low_vr)
        wrong_props = list(await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "wrong_lyrics", TidyProposal.subject_id == tid,
        )))
        assert wrong_props == []


async def test_ai_flush_multiline_uncensor_bleep_guard_and_full_drain(env, monkeypatch):
    """`ai_flush` groups multi-line `uncensor` rows per track, rejects literal `beep`/`bleep`, ignores non-track
    `cyrillic` rows instead of corrupting a track, and drains >1 batch when `force=True`."""
    from app import db
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyAiQueue, TidyProposal
    from app.tidy import ai, ai_flush, ai_queue

    tid = await _add(artist="Flush Artist", title="Flush Song", duration_s=180)
    t2 = await _add(artist="Flush Artist 2", title="Song Two (Night)", duration_s=180)
    t3 = await _add(artist="Flush Artist 3", title="Song Three (Day)", duration_s=180)
    t4 = await _add(artist="Flush Artist 4", title="Song Four (Dawn)", duration_s=180)

    monkeypatch.setattr(ai, "available", lambda: True)

    async def fake_ask(s, _budget, task: str, questions: list[dict]):
        await ai.mark_asked(s, task, questions)
        if task == "uncensor":
            out = []
            for q in questions:
                if "f**k" in q["line"]:
                    out.append({"id": q["id"], "words": ["fuck"], "sure": True})
                elif "sh*t" in q["line"]:
                    out.append({"id": q["id"], "words": ["shit"], "sure": True})
                else:
                    out.append({"id": q["id"], "words": ["beep"], "sure": True})
            return out
        if task == "cyrillic":
            return [{"id": q["id"], "name": "Флаш Сонг", "sure": True, "why": "Русское"} for q in questions]
        if task == "vtail":
            return [{"id": q["id"], "version": True, "sure": True, "why": "Версия"} for q in questions]
        return []

    monkeypatch.setattr(ai, "ask", fake_ask)

    async with db.session_scope() as s:
        lines = ["What the f**k is going on", "This sh*t is crazy", "Oh **** no"]
        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="\n".join(lines), search_text="\n".join(lines)))
        await s.flush()
        state = {"text": "h1", "variant_id": None, "recording": {}}
        await ai_queue.enqueue(s, "uncensor", [
            ("track", tid, {"line": lines[0], "masks": ["f**k"]}, {"line_idx": 0, "state": state}),
            ("track", tid, {"line": lines[1], "masks": ["sh*t"]}, {"line_idx": 1, "state": state}),
            ("track", tid, {"line": lines[2], "masks": ["****"]}, {"line_idx": 2, "state": state}),
        ])
        # Enqueue a non-track cyrillic row with subject_id == tid -> must NEVER touch Track(tid)!
        await ai_queue.enqueue(s, "cyrillic", [
            ("artist", tid, {"type": "artist", "name": "Flush Song"}, {"was": "Flush Song"}),
        ])
        # Enqueue 3 vtail items and force flush with max_batch=2 to verify multi-batch full drain!
        await ai_queue.enqueue(s, "vtail", [
            ("track", t2, {"title": "Song Two (Night)", "tail": "Night"}, {"tail": "Night"}),
            ("track", t3, {"title": "Song Three (Day)", "tail": "Day"}, {"tail": "Day"}),
            ("track", t4, {"title": "Song Four (Dawn)", "tail": "Dawn"}, {"tail": "Dawn"}),
        ])

    monkeypatch.setattr(ai, "BATCH", 2)
    await ai_flush.flush_all(force=True)

    async with db.session_scope() as s:
        remaining = list(await s.scalars(select(TidyAiQueue)))
        assert remaining == [], "flush_all(force=True) must drain all batches, not just the first!"
        unc_props = list(await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "uncensor", TidyProposal.subject_id == tid,
        )))
        assert len(unc_props) == 1
        assert unc_props[0].to_json["replace"] == {"0": ["fuck"], "1": ["shit"]}
        assert "2" not in unc_props[0].to_json["replace"], "literal 'beep' must be rejected!"
        cyr_props = list(await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "cyrillic", TidyProposal.subject_id == tid,
        )))
        assert cyr_props == [], "artist cyrillic row must never create a track proposal!"
        vtail_props = list(await s.scalars(select(TidyProposal).where(TidyProposal.kind == "vtail")))
        assert len(vtail_props) == 3


async def test_reconcile_cached_clean_stale_uid_and_anti_starvation(env, monkeypatch, src_mp3):
    """`reconcile_cached_clean` skips stale `was_json.file_uid`, puts dead candidates on cooldown so they never
    starve healthy proposals on the next call, and rejects wrong-lyrics audio."""
    from app import db, uncensor_audio
    from app.library.layout import library_abs
    from app.library.probe import ProbeInfo
    from app.mixes import embedder
    from app.models.library import CandidateCheck, TrackFile
    from app.models.tidy import TidyProposal
    from app.providers.base import Candidate
    from app.services import svc
    from app.tidy import areas, autopilot, kinds

    uncensor_audio._reconcile_skip.clear()
    t_dead = await _add(artist="Dead Artist", title="Dead Song", duration_s=180)
    t_good = await _add(artist="Good Artist", title="Good Song", duration_s=180)
    t_stale = await _add(artist="Stale Artist", title="Stale Song", duration_s=180)

    for rel in ("rec_dead.mp3", "rec_good.mp3", "rec_stale.mp3"):
        p = library_abs(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_mp3, p)
    good_bytes = library_abs("rec_good.mp3").read_bytes() + b"GOOD_CLEAN"

    class FakeProvider:
        name = "soundcloud"

        async def search(self, query, limit=10):
            if query.title == "Dead Song":
                return []  # dead/rotated candidate
            if query.title == "Good Song":
                return [Candidate(
                    provider="soundcloud", provider_id="good99",
                    title="Good Song", artist="Good Artist", duration_s=180, bitrate_kbps=256,
                    page_url="https://soundcloud.com/good99",
                )]
            return [Candidate(
                provider="soundcloud", provider_id="stale99",
                title="Stale Song", artist="Stale Artist", duration_s=180, bitrate_kbps=256,
                page_url="https://soundcloud.com/stale99",
            )]

        async def fetch(self, _cand, dest_dir: Path) -> Path:
            out = dest_dir / "good99.mp3"
            out.write_bytes(good_bytes)
            return out

    class FakeClient(embedder.EmbedderClient):
        def __init__(self):
            pass

        async def analyze_vocal_bytes(self, data: bytes, **_kwargs) -> embedder.VocalAnalysis:
            return embedder.VocalAnalysis(
                vocal_ratio=0.45, language="en",
                words=[embedder.VocalWord(w="word", start_ms=i * 300, end_ms=i * 300 + 200) for i in range(15)],
                match_ratio=0.95, censor_hits=[],
            )

    async def fake_probe(_path: Path) -> ProbeInfo:
        return ProbeInfo(codec="mp3", bitrate_kbps=256, duration_s=180.0, sample_rate=44100, channels=2)

    async def fake_likeness(_a: Path, _b: Path) -> float:
        return 0.96

    monkeypatch.setattr(svc, "providers", {"soundcloud": FakeProvider()})
    monkeypatch.setattr(uncensor_audio.probe, "probe", fake_probe)
    monkeypatch.setattr(uncensor_audio, "_likeness", fake_likeness)

    async with db.session_scope() as s:
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(areas.AREAS, "auto")}))
        for tid, rel, ref, lk, uid_override in (
            (t_dead, "rec_dead.mp3", "file:soundcloud:dead99", 0.99, None),
            (t_good, "rec_good.mp3", "file:soundcloud:good99", 0.95, None),
            (t_stale, "rec_stale.mp3", "file:soundcloud:stale99", 0.98, "OLD_REPLACED_UID"),
        ):
            tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
            assert tf is not None
            tf.path = rel
            tf.codec = "mp3"
            tf.bitrate_kbps = 320
            await s.flush()
            await kinds.offer(
                s, kind="censored_audio", subject_type="track", subject_id=tid,
                was={"file_uid": uid_override or tf.uid}, to={"action": "replace"},
                show={}, by="rule", sure=False, why="Цензура",
            )
            s.add(CandidateCheck(
                track_id=tid, ref=ref, provider="soundcloud", title="X", artist="Y",
                duration_s=180, verdict="clean", likeness=lk, bitrate_kbps=256, codec="mp3",
            ))

    # Pass 1 with limit=1: skips t_stale (stale uid), picks t_dead (0.99), fails search -> puts t_dead on cooldown.
    assert await uncensor_audio.reconcile_cached_clean(limit=1, client=FakeClient()) == 0
    # Pass 2 with limit=1: t_dead is on cooldown, so t_good (0.95) is NOT starved and gets replaced!
    assert await uncensor_audio.reconcile_cached_clean(limit=1, client=FakeClient()) == 1

    async with db.session_scope() as s:
        p_good = await s.scalar(select(TidyProposal).where(TidyProposal.subject_id == t_good, TidyProposal.kind == "censored_audio"))
        p_stale = await s.scalar(select(TidyProposal).where(TidyProposal.subject_id == t_stale, TidyProposal.kind == "censored_audio"))
        assert p_good is not None and p_good.state == "accepted"
        assert p_stale is not None and p_stale.state == "open"


async def test_reconcile_legacy_open_and_editions_dirty_triggers(env):
    """`scan_reconcile.reconcile_open` drops contradictory AI proposals, generic/collab/inverted cross-versions,
    and superseded `listen` proposals while preserving real conflicts; `artists.merge` marks `editions_dirty=True`."""
    from app import db
    from app.library import acoustic, artists
    from app.models.artists import Artist, ArtistRef, TrackArtist
    from app.models.library import Track, TrackFile
    from app.models.tidy import TidyProposal
    from app.tidy import kinds, scan_reconcile

    t_base = await _add(artist="Kanye West", title="Stay", duration_s=200)
    t_other = await _add(artist="Random DJ", title="Stay (Remix)", duration_s=205)
    t_dup1 = await _add(artist="Same Band", title="Hit Song", duration_s=190)
    t_dup2 = await _add(artist="Same Band", title="Hit Song (From \"Movie\")", duration_s=190)

    async with db.session_scope() as s:
        a1 = Artist(name="HUTS", editions_dirty=False)
        a2 = Artist(name="Hurts", editions_dirty=False)
        a_ym = Artist(name="FEDUK", editions_dirty=False)
        s.add_all([a1, a2, a_ym])
        await s.flush()
        s.add(ArtistRef(ref="ym:feduk", artist_id=a_ym.id, page_json={"artist": {"name": "FEDUK"}}))
        await s.flush()
        a1_id, a2_id = a1.id, a2.id

        # Contradictory artist AI proposal -> dropped
        await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a1.id,
            was={"apart": True}, to={"into": a2.id}, show={}, by="ai", sure=False,
            why="HUTS и Hurts: разные группы по трекам, однофамильцы. Но в каталоге это два разных профиля",
        )
        # Genuine catalog-split artist AI proposal -> MUST be preserved!
        a_keep_split = Artist(name="TheFatRat", editions_dirty=False)
        a_other_split = Artist(name="The FatRat", editions_dirty=False)
        s.add_all([a_keep_split, a_other_split])
        await s.flush()
        await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a_other_split.id,
            was={"apart": True}, to={"into": a_keep_split.id}, show={}, by="ai", sure=False,
            why="TheFatRat и The FatRat: один исполнитель, пробел в написании. Но в каталоге это два разных профиля",
        )
        # Official Latin YM artist cyrillic AI proposal
        await kinds.offer(
            s, kind="cyrillic", subject_type="artist", subject_id=a_ym.id,
            was={"name": "FEDUK"}, to={"name": "Федук"}, show={}, by="ai", sure=False,
            why="Русский исполнитель",
        )
        # Generic title cross-artist AI version proposal
        await kinds.offer(
            s, kind="version", subject_type="track", subject_id=t_other,
            was={"together": False}, to={"of": t_base, "label": "Remix"}, show={}, by="ai", sure=False,
            why="Remix of Stay",
        )
        # Superseded listen proposal with identical audio + benign OST tail -> duplicate_confirmed=True
        fp = acoustic.pack([0x12345678] * 220)
        f1 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_dup1, TrackFile.main.is_(True)))
        f2 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_dup2, TrackFile.main.is_(True)))
        assert f1 is not None and f2 is not None
        f1.chroma = fp
        f2.chroma = fp
        await s.flush()
        await kinds.offer(
            s, kind="listen", subject_type="track", subject_id=t_dup2,
            was={"files": [f2.uid, f1.uid]}, to={"keep": t_dup1}, show={}, by="rule", sure=False,
            why="Звучат одинаково, но нужно сверить названия",
        )

        # Ensure artists.merge sets editions_dirty=True on target artist
        a_keep = Artist(name="KeepEditions", editions_dirty=False)
        a_drop = Artist(name="DropEditions", editions_dirty=False)
        s.add_all([a_keep, a_drop])
        await s.flush()
        await artists.merge(s, None, a_keep, a_drop)
        assert a_keep.editions_dirty is True

    async with db.session_scope() as s:
        dropped = await scan_reconcile.reconcile_open(s)
        assert dropped == 4
        remaining = list(await s.scalars(select(TidyProposal).where(TidyProposal.state == "open")))
        assert len(remaining) == 1 and remaining[0].kind == "artist"
        assert "TheFatRat" in (remaining[0].why or "")
        # Verify TrackArtist exists cleanly (sanity)
        assert await s.scalar(select(TrackArtist.artist_id).where(TrackArtist.track_id == t_base).limit(1)) is not None
        assert await s.get(Artist, a1_id) is not None and await s.get(Artist, a2_id) is not None
        assert await s.get(Track, t_dup1) is not None


async def test_collab_artists_not_same_artist_and_cross_version_gates(env, monkeypatch):
    """Co-credited collaborators on a single track (`NЮ` + `Nebezao`) are NEVER sent as same-artist or
    corroborated `sure=True` by `find_artists`, and `reconcile_open` drops legacy collab AI artist proposals,
    third-party official remix AI versions, and script-mismatched AI versions while promoting curated-lyric covers."""
    from app import db
    from app.models.artists import Artist, TrackArtist
    from app.models.library import Track
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import ai, kinds, scan_artists, scan_cross_versions, scan_reconcile

    t_collab = await _add(artist="NЮ", title="Если бы не ты", duration_s=195)
    t_orig = await _add(artist="Weezer", title="Island In The Sun", duration_s=200)
    t_cover = await _add(artist="Halfday", title="Island in the Sun", duration_s=202)
    t_base_rem = await _add(artist="Plum Shed", title="AFTER HOURS", duration_s=180)
    t_3p_rem = await _add(artist="The Weeknd", title="After Hours - The Blaze Remix", duration_s=240)
    t_ru = await _add(artist="MiyaGi", title="Море", duration_s=210)
    t_en = await _add(artist="Jan Blomqvist", title="More - Zerb Remix", duration_s=210)

    full_lyrics = (
        "hip hip when you are on a holiday you cannot find the words to say "
        "all the things that come to you and i want to feel it too "
        "on an island in the sun we will be playing and having fun "
        "and it makes me feel so fine i cannot control my brain"
    )

    asked_artists: list[dict] = []

    async def fake_ask(_s, _b, task: str, questions: list[dict]):
        if task == "artist":
            asked_artists.extend(questions)
        return []

    monkeypatch.setattr(ai, "ask", fake_ask)

    async with db.session_scope() as s:
        a_nyu = await s.scalar(select(Artist).where(Artist.name == "NЮ"))
        assert a_nyu is not None
        a_neb = Artist(name="Nebezao")
        s.add(a_neb)
        await s.flush()
        s.add(TrackArtist(track_id=t_collab, artist_id=a_neb.id, position=1))
        await s.flush()

        await scan_artists.find_artists(s, budget=ai.Budget(0.0, 100.0))
        assert not any({q["a"], q["b"]} == {"NЮ", "Nebezao"} for q in asked_artists)

        # Legacy open proposals violating new rules
        await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a_neb.id,
            was={"apart": True}, to={"into": a_nyu.id}, show={}, by="ai", sure=False,
            why="NЮ и Nebezao — одинаковый трек Если бы не ты",
        )
        await kinds.offer(
            s, kind="version", subject_type="track", subject_id=t_3p_rem,
            was={"together": False}, to={"of": t_base_rem, "label": "Remix"}, show={}, by="ai", sure=False,
            why="The Blaze remix песни After Hours",
        )
        await kinds.offer(
            s, kind="version", subject_type="track", subject_id=t_en,
            was={"together": False}, to={"of": t_ru, "label": "Remix"}, show={}, by="ai", sure=False,
            why="Zerb remix песни Море",
        )
        # Curated-lyrics same-title cover with clear popularity/year anchor -> promoted to sure=True!
        tr_orig = await s.get(Track, t_orig)
        tr_cov = await s.get(Track, t_cover)
        assert tr_orig is not None and tr_cov is not None
        tr_orig.year, tr_cov.year = 2001, 2022
        s.add_all([
            Lyrics(track_id=t_orig, kind="plain", source="lrclib", plain=full_lyrics, search_text=full_lyrics),
            Lyrics(track_id=t_cover, kind="plain", source="lrclib", plain=full_lyrics, search_text=full_lyrics),
        ])
        await kinds.offer(
            s, kind="version", subject_type="track", subject_id=t_cover,
            was={"together": False}, to={"of": t_orig, "label": "Кавер"}, show={}, by="rule", sure=False,
            why="Совпадает текст песни (100%) и название",
        )
        await s.flush()

        dropped = await scan_reconcile.reconcile_open(s)
        assert dropped == 3
        rem = list(await s.scalars(select(TidyProposal).where(TidyProposal.state == "open")))
        assert len(rem) == 1
        assert rem[0].kind == "version" and rem[0].subject_id == t_cover and rem[0].sure is True
        assert scan_cross_versions.eligible_for_text_ai(tr_orig, tr_cov, "island in the sun") is False


async def test_import_collab_promotion_and_wrong_lyrics_reconcile(env):
    """`promote_obvious_matches` promotes exact multi-artist collab imports while rejecting `Various Artists`,
    and `vocal_match.reconcile_wrong_lyrics` drops contradictory AI `wrong_lyrics` proposals."""
    from app import db
    from app.imports import review
    from app.models.accounts import User
    from app.models.imports import Import, ImportCollection, ImportItem
    from app.models.library import TrackAudioAnalysis, TrackFile
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import kinds, vocal_match

    t_collab = await _add(artist="OHILO", title="Hard to Love", duration_s=182)
    t_va = await _add(artist="Various Artists", title="Collisions", duration_s=147)
    t_jp = await _add(artist="Mikazuki BIGWAVE", title="Aquarium Night", duration_s=210)

    async with db.session_scope() as s:
        user = await s.scalar(select(User).limit(1))
        assert user is not None
        imp = Import(user_id=user.id, source="spotify", method="token", status="done")
        s.add(imp)
        await s.flush()
        coll = ImportCollection(import_id=imp.id, external_id="c2", kind="likes", title="Likes", selected=True)
        s.add(coll)
        await s.flush()
        s.add_all([
            ImportItem(
                import_id=imp.id, collection_id=coll.id, external_id="ext_collab",
                track_id=t_collab, match="probable", status="done",
                raw_json={"title": "Hard to Love", "artist": "Emilia Ali, OHILO", "artists": ["Emilia Ali", "OHILO"], "duration_s": 182},
            ),
            ImportItem(
                import_id=imp.id, collection_id=coll.id, external_id="ext_va",
                track_id=t_va, match="probable", status="done",
                raw_json={"title": "Collisions", "artist": "DROELOE", "artists": ["DROELOE"], "duration_s": 147},
            ),
        ])
        tf_jp = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_jp, TrackFile.main.is_(True)))
        assert tf_jp is not None
        s.add(Lyrics(track_id=t_jp, kind="plain", source="lrclib", plain="夜に駆ける 沈むように", search_text="夜に駆ける 沈むように"))
        s.add(TrackAudioAnalysis(
            file_uid=tf_jp.uid, track_id=t_jp, vocal_ratio=0.35,
            transcript_json=[{"t": 1000, "text": "チャンネル登録よろしくお願いします"}],
        ))
        await kinds.offer(
            s, kind="wrong_lyrics", subject_type="track", subject_id=t_jp,
            was={"hash": "h", "variant_id": None}, to={"variant_id": 1}, show={}, by="ai", sure=False,
            why="В тексте посторонний мусор/реклама: в конце Whisper звучит реклама «チャンネル登録よろしくお願いします»",
        )
        await s.flush()

        promoted = await review.promote_obvious_matches(s, user_id=user.id)
        assert promoted == 1
        _created, dropped = await vocal_match.reconcile_wrong_lyrics(s, None)
        assert dropped == 1
        rem_wl = list(await s.scalars(select(TidyProposal).where(TidyProposal.kind == "wrong_lyrics", TidyProposal.state == "open")))
        assert rem_wl == []


async def test_neutral_cross_version_and_trashed_song_filter(env):
    """Same-song cross-artist pairs without a proven original link neutrally (no `preferred_track_id`, no fake `Кавер`
    label) and revert cleanly; `playlists.trashed_song_ids` suppresses replaced Navidrome stars."""
    from app import audit, db, playlists
    from app.library import versions
    from app.models.accounts import User
    from app.models.library import Song, SongTrack, Track
    from app.models.lyrics import Lyrics
    from app.models.tidy import TidyProposal
    from app.tidy import kind_versions, scan_cross_versions
    from app.tidy.outcome import After

    shared_lyrics = (
        "земля в иллюминаторе земля в иллюминаторе видна как сын грустит о матери как сын грустит о матери "
        "грустим мы о земле она одна а звезды тем не менее а звезды тем не менее чуть ближе но все так же холодны "
        "и снится нам не рокот космодрома не эта ледяная синева а снится нам трава трава у дома зеленая трава"
    )
    t_cover_band = await _add(artist="Приключения Электроников", title="Трава у дома", year=2006)
    t_real_orig = await _add(artist="Земляне", title="Трава у дома", year=2010)

    async with db.session_scope() as s:
        s.add_all([
            Lyrics(track_id=t_cover_band, kind="plain", source="lrclib", plain=shared_lyrics, search_text=shared_lyrics),
            Lyrics(track_id=t_real_orig, kind="plain", source="lrclib", plain=shared_lyrics, search_text=shared_lyrics),
        ])
        await s.flush()

        offered = await scan_cross_versions.find(s, None)
        assert offered == 1
        prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "version", TidyProposal.state == "open"))
        assert prop is not None
        assert prop.sure is True
        assert prop.to_json.get("neutral") is True
        assert prop.to_json.get("label") is None

        user = await s.scalar(select(User).limit(1))
        assert user is not None
        after = After(rewrite=set())
        await kind_versions.version_apply(s, user, prop, after, frozenset())
        rows = {
            st.track_id: st
            for st in await s.scalars(select(SongTrack).where(SongTrack.track_id.in_((t_cover_band, t_real_orig))))
        }
        assert len(rows) == 2 and rows[t_cover_band].song_id == rows[t_real_orig].song_id
        assert rows[t_cover_band].label is None and rows[t_real_orig].label is None
        song = await s.get(Song, rows[t_real_orig].song_id)
        assert song is not None and song.preferred_track_id is None

        tr = await s.get(Track, t_real_orig)
        assert tr is not None
        card = await versions.card(s, tr)
        assert all(v["preferred"] is False for v in card["versions"])

        await kind_versions.version_revert(s, user, prop, after)
        assert await s.get(Song, song.id) is None

        # Verify replaced Navidrome song ids are caught by `playlists.trashed_song_ids`.
        audit.record(
            s, "track", t_real_orig, category="file", kind="file.trashed",
            meta={"file": {"nd_song_id": "stale-nd-1"}}, star_from="stale-nd-2",
        )
        await s.flush()
        superseded = await playlists.trashed_song_ids(s, ["stale-nd-1", "stale-nd-2", "fresh-nd-3"])
        assert superseded == {"stale-nd-1", "stale-nd-2"}
