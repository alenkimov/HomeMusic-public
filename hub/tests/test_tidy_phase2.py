"""Phase 2 Tidy Pipeline verification tests: precision guards, 100% reversibility (`undo_json`/`revert_run`),
real-time incremental indexes (`song_key`, `editions_dirty`, `TrackLyricSignature`, `acoustic.main_pairs_for`),
and micro-batch LLM queue (`tidy_ai_queue` + `ai_flush`)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from sqlalchemy import select

from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file
from tests.test_tidy import _add


async def test_censored_audio_codec_aware_and_full_revert_roundtrip(env, monkeypatch, src_mp3):
    """Codec-aware bitrate check (Opus/AAC + FLAC baseline cap), reconcile_cached_clean,
    and full `revert_run` restoring the original audio file from `.trash`."""
    from app import db, uncensor_audio
    from app.library.layout import library_abs
    from app.library.probe import ProbeInfo
    from app.mixes import embedder
    from app.models.accounts import User
    from app.models.library import CandidateCheck, TrackFile
    from app.models.tidy import TidyProposal, TidyRun
    from app.providers.base import Candidate
    from app.services import svc
    from app.tidy import areas, autopilot, kinds

    # 1. Codec-aware bitrate check unit assertions.
    f_mp3 = TrackFile(track_id=1, path="x.mp3", codec="mp3", bitrate_kbps=320, main=True)
    f_flac = TrackFile(track_id=1, path="x.flac", codec="flac", bitrate_kbps=950, main=True)
    assert uncensor_audio._bitrate_acceptable(f_mp3, "opus", 160) is True
    assert uncensor_audio._bitrate_acceptable(f_mp3, "aac", 192) is True
    assert uncensor_audio._bitrate_acceptable(f_flac, "mp3", 256) is True
    assert uncensor_audio._bitrate_acceptable(f_mp3, "mp3", 96) is False

    # 2. Cached-clean reconciliation + full revert_run roundtrip.
    track_id = await _add(artist="Censor Artist", title="Explicit Song", duration_s=180)
    orig_rel = "censor_orig.mp3"
    orig_abs = library_abs(orig_rel)
    orig_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_mp3, orig_abs)
    orig_bytes = orig_abs.read_bytes()
    clean_bytes = orig_bytes + b"CLEAN_MARKER_BYTES"

    class FakeProvider:
        name = "soundcloud"

        async def search(self, _query, limit=10):
            return [Candidate(
                provider="soundcloud", provider_id="clean123",
                title="Explicit Song", artist="Censor Artist", duration_s=180,
                bitrate_kbps=256, page_url="https://soundcloud.com/clean123",
            )]

        async def fetch(self, _cand, dest_dir: Path) -> Path:
            out = dest_dir / "clean123.mp3"
            out.write_bytes(clean_bytes)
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

    async def fake_likeness(_mine: Path, _other: Path) -> float:
        return 0.96

    monkeypatch.setattr(svc, "providers", {"soundcloud": FakeProvider()})
    monkeypatch.setattr(uncensor_audio.probe, "probe", fake_probe)
    monkeypatch.setattr(uncensor_audio, "_likeness", fake_likeness)

    async with db.session_scope() as s:
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(areas.AREAS, "auto")}))
        tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == track_id, TrackFile.main.is_(True)))
        assert tf is not None
        tf.path = orig_rel
        tf.codec = "flac"
        tf.bitrate_kbps = 950
        tf.source = "local"
        await s.flush()
        await kinds.offer(
            s, kind="censored_audio", subject_type="track", subject_id=track_id,
            was={"file_uid": tf.uid}, to={"replace_audio": True},
            show={"title": "Explicit Song"}, by="rule", sure=False, why="Заглушено 2 слова",
        )
        prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "censored_audio", TidyProposal.subject_id == track_id))
        assert prop is not None
        s.add(CandidateCheck(
            track_id=track_id, ref="file:soundcloud:clean123", provider="soundcloud",
            title="Explicit Song", artist="Censor Artist", duration_s=180,
            verdict="clean", likeness=0.96, bitrate_kbps=256, codec="mp3", censor_count=0,
        ))
        await s.flush()
        prop_id = prop.id
        orig_tf_id = tf.id

    replaced = await uncensor_audio.reconcile_cached_clean(limit=10, client=FakeClient())
    assert replaced == 1

    async with db.session_scope() as s:
        prop = await s.get(TidyProposal, prop_id)
        assert prop is not None
        assert prop.state == "accepted" and prop.auto is True
        assert prop.run_id is not None
        assert prop.undo_json and prop.undo_json.get("upgrade_id")
        run_id = prop.run_id
        new_tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == track_id, TrackFile.main.is_(True)))
        assert new_tf is not None and new_tf.id != orig_tf_id
        assert library_abs(new_tf.path).read_bytes().endswith(b"CLEAN_MARKER_BYTES")
        run = await s.get(TidyRun, run_id)
        assert run is not None and run.done == 1

    # Revert via autopilot.revert_run -> restores original file from .trash!
    async with db.session_scope() as s:
        admin = await s.scalar(select(User).where(User.is_admin).limit(1))
        assert admin is not None
        reverted, failed, _after = await autopilot.revert_run(s, admin, run_id)
        assert (reverted, failed) == (1, 0)

    async with db.session_scope() as s:
        prop = await s.get(TidyProposal, prop_id)
        assert prop is not None and prop.state == "reverted"
        restored_tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == track_id, TrackFile.main.is_(True)))
        assert restored_tf is not None
        assert not library_abs(restored_tf.path).read_bytes().endswith(b"CLEAN_MARKER_BYTES")
        assert restored_tf.id == orig_tf_id or restored_tf.uid == (prop.undo_json or {}).get("file_uid")


async def test_repair_falsely_trimmed_karaoke_preserves_real_cuts(env):
    """`vocal.repair_falsely_trimmed_karaoke` restores full parent lyrics and drops stale `truncated_audio`
    on full-length tracks (±8s), while leaving genuinely truncated tracks untouched."""
    from app import db, vocal
    from app.models.library import Track
    from app.models.lyrics import Lyrics, LyricsVariant
    from app.models.tidy import TidyProposal
    from app.tidy import kinds

    full_id = await _add(artist="Full Band", title="Normal Length Song", duration_s=210)
    cut_id = await _add(artist="Cut Band", title="Actually Cut Song", duration_s=110)

    async with db.session_scope() as s:
        t_full = await s.get(Track, full_id)
        t_cut = await s.get(Track, cut_id)
        assert t_full is not None and t_cut is not None
        t_full.catalog = {"duration_s": 212}
        t_cut.catalog = {"duration_s": 210}
        p_full = LyricsVariant(
            track_id=full_id, kind="synced", source="lrclib", digest="p_full",
            lines_json=[{"t": 1000, "text": "full lyrics line 1"}, {"t": 5000, "text": "full lyrics line 2"}],
            plain="full lyrics line 1\nfull lyrics line 2",
        )
        p_cut = LyricsVariant(
            track_id=cut_id, kind="synced", source="lrclib", digest="p_cut",
            lines_json=[{"t": 1000, "text": "full cut lyrics"}],
            plain="full cut lyrics",
        )
        s.add_all([p_full, p_cut])
        await s.flush()
        v_false = LyricsVariant(
            track_id=full_id, kind="karaoke", source="whisper", digest="d_false", parent_id=p_full.id,
            lines_json=[{"t": 1000, "text": "only chorus"}],
            details={"trimmed": True, "trimmed_start_lines": 10, "trimmed_end_lines": 0},
        )
        v_real = LyricsVariant(
            track_id=cut_id, kind="karaoke", source="whisper", digest="d_real", parent_id=p_cut.id,
            lines_json=[{"t": 1000, "text": "real trimmed slice"}],
            details={"trimmed": True, "trimmed_start_lines": 6, "trimmed_end_lines": 4},
        )
        s.add_all([v_false, v_real])
        await s.flush()
        s.add_all([
            Lyrics(track_id=full_id, kind="karaoke", source="whisper", variant_id=v_false.id, pinned=False,
                   lines_json=v_false.lines_json),
            Lyrics(track_id=cut_id, kind="karaoke", source="whisper", variant_id=v_real.id, pinned=False,
                   lines_json=v_real.lines_json),
        ])
        await kinds.offer(
            s, kind="truncated_audio", subject_type="track", subject_id=full_id,
            was={"file_uid": "u1"}, to={"replace_audio": True}, show={}, by="rule", sure=False, why="Обрезан",
        )
        await kinds.offer(
            s, kind="truncated_audio", subject_type="track", subject_id=cut_id,
            was={"file_uid": "u2"}, to={"replace_audio": True}, show={}, by="rule", sure=False, why="Обрезан",
        )
        await s.flush()
        p_full_id, v_real_id = p_full.id, v_real.id

    async with db.session_scope() as s:
        repaired, dropped = await vocal.repair_falsely_trimmed_karaoke(s)
        assert (repaired, dropped) == (1, 1)

    async with db.session_scope() as s:
        lyr_full = await s.get(Lyrics, full_id)
        lyr_cut = await s.get(Lyrics, cut_id)
        assert lyr_full is not None and lyr_full.variant_id == p_full_id
        assert lyr_cut is not None and lyr_cut.variant_id == v_real_id
        open_trunc = list(await s.scalars(select(TidyProposal.subject_id).where(
            TidyProposal.kind == "truncated_audio", TidyProposal.state == "open",
        )))
        assert open_trunc == [cut_id]


async def test_import_match_obvious_promotion_and_revert(env):
    """User-scoped `promote_obvious_matches` promotes unique high-confidence matches with full undo_json,
    skips ambiguous duplicates, and cleanly reverts via `kinds.revert`."""
    from app import db
    from app.imports import review
    from app.models.accounts import User
    from app.models.imports import Import, ImportCollection, ImportItem
    from app.models.tidy import TidyProposal
    from app.tidy import kinds

    t_unique = await _add(artist="Unique Artist", title="Clear Match Track", duration_s=200)
    t_amb1 = await _add(artist="Twin Band", title="Same Title Track", duration_s=180)
    await _add(artist="Twin Band", title="Same Title Track", duration_s=181)

    async with db.session_scope() as s:
        user = await s.scalar(select(User).limit(1))
        assert user is not None
        imp = Import(user_id=user.id, source="yandex", method="token", status="done")
        s.add(imp)
        await s.flush()
        coll = ImportCollection(import_id=imp.id, external_id="c1", kind="likes", title="Likes", selected=True)
        s.add(coll)
        await s.flush()
        it_ok = ImportItem(
            import_id=imp.id, collection_id=coll.id, external_id="ext_ok",
            track_id=t_unique, match="probable", status="done",
            raw_json={"title": "Clear Match Track", "artist": "Unique Artist", "duration_s": 201},
        )
        it_amb = ImportItem(
            import_id=imp.id, collection_id=coll.id, external_id="ext_amb",
            track_id=t_amb1, match="probable", status="done",
            raw_json={"title": "Same Title Track", "artist": "Twin Band", "duration_s": 180},
        )
        it_dur = ImportItem(
            import_id=imp.id, collection_id=coll.id, external_id="ext_dur",
            track_id=t_unique, match="probable", status="done",
            raw_json={"title": "Clear Match Track", "artist": "Unique Artist", "duration_s": 240},
        )
        s.add_all([it_ok, it_amb, it_dur])
        await s.flush()
        ok_id, amb_id, dur_id = it_ok.id, it_amb.id, it_dur.id
        uid = user.id

    async with db.session_scope() as s:
        promoted = await review.promote_obvious_matches(s, user_id=uid, run_id=None)
        assert promoted == 1

    async with db.session_scope() as s:
        user = await s.get(User, uid)
        assert user is not None
        ok_row = await s.get(ImportItem, ok_id)
        amb_row = await s.get(ImportItem, amb_id)
        dur_row = await s.get(ImportItem, dur_id)
        assert ok_row is not None and (ok_row.raw_json or {}).get("match_reviewed") is True
        assert amb_row is not None and not (amb_row.raw_json or {}).get("match_reviewed")
        assert dur_row is not None and not (dur_row.raw_json or {}).get("match_reviewed")
        prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "import_match", TidyProposal.state == "accepted"))
        assert prop is not None and prop.auto is True and (prop.undo_json or {}).get("promoted") is True
        await kinds.revert(s, user, prop)

    async with db.session_scope() as s:
        ok_row = await s.get(ImportItem, ok_id)
        assert ok_row is not None and ok_row.match == "probable"
        assert not (ok_row.raw_json or {}).get("match_reviewed")


async def test_acoustic_main_pairs_for_exactness(env):
    """`acoustic.main_pairs_for` returns 100% exact pairs: computes & persists on compared=False,
    uses RecordingLikeness O(1) on compared=True, and still compares newly added uncompared peers."""
    from app import db
    from app.library import acoustic
    from app.models.library import RecordingLikeness, TrackFile

    t1 = await _add(artist="Band A", title="Song One", duration_s=180)
    t2 = await _add(artist="Band B", title="Song Two", duration_s=180)
    t3 = await _add(artist="Band C", title="Song Three", duration_s=180)

    fp_same = acoustic.pack([0x55555555] * 220)
    fp_diff = acoustic.pack([0xAAAAAAAA ^ (i * 0x1234567) for i in range(220)])

    async with db.session_scope() as s:
        f1 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t1, TrackFile.main.is_(True)))
        f2 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t2, TrackFile.main.is_(True)))
        f3 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t3, TrackFile.main.is_(True)))
        assert f1 is not None and f2 is not None and f3 is not None
        f1.chroma, f1.compared = fp_same, False
        f2.chroma, f2.compared = fp_same, False
        f3.chroma, f3.compared = fp_diff, False
        await s.flush()
        f1_id, f2_id = f1.id, f2.id

    async with db.session_scope() as s:
        pairs = await acoustic.main_pairs_for(s, t1)
        key12 = (min(t1, t2), max(t1, t2))
        assert set(pairs) == {key12}
        assert pairs[key12].score >= 0.99
        tf1 = await s.get(TrackFile, f1_id)
        assert tf1 is not None and tf1.compared is True
        saved = await s.scalar(select(RecordingLikeness).where(
            RecordingLikeness.file_a == min(f1_id, f2_id),
            RecordingLikeness.file_b == max(f1_id, f2_id),
        ))
        assert saved is not None and saved.likeness >= 0.99

    t4 = await _add(artist="Band D", title="Song Four", duration_s=180)
    async with db.session_scope() as s:
        f4 = await s.scalar(select(TrackFile).where(TrackFile.track_id == t4, TrackFile.main.is_(True)))
        assert f4 is not None
        f4.chroma, f4.compared = fp_same, False

    async with db.session_scope() as s:
        pairs2 = await acoustic.main_pairs_for(s, t1)
        assert (min(t1, t2), max(t1, t2)) in pairs2
        assert (min(t1, t4), max(t1, t4)) in pairs2


async def test_ai_queue_micro_batch_and_telemetry(env, monkeypatch):
    """`ai_queue.enqueue` deduplicates items; `ai_flush.flush_all` dispatches a single batched LLM call
    and writes `AiUsage.task`/`batch_size` and `TidyAsked.task`."""
    from app import db
    from app.ai.llm import LLMClient, LLMUsage
    from app.models.accounts import AiUsage
    from app.models.tidy import TidyAiQueue, TidyAsked
    from app.tidy import ai, ai_flush, ai_queue

    t1 = await _add(artist="Кино", title="Gruppa Krovi")
    t2 = await _add(artist="Кино", title="Zvezda po imeni Solntse")

    batches_sent: list[int] = []

    async def fake_call_tool(self, *, user_content: str, **_kwargs):
        payload = json.loads(user_content.split("Items:\n", 1)[1])
        batches_sent.append(len(payload))
        items = [{"id": q["id"], "name": "Группа крови" if q["name"] == "Gruppa Krovi" else "Звезда по имени Солнце",
                  "sure": True, "why": "Русское название латиницей"} for q in payload]
        return {"items": items}, LLMUsage(tokens_in=20, tokens_out=10, cost_usd=0.0001)

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", fake_call_tool)

    async with db.session_scope() as s:
        added1 = await ai_queue.enqueue(s, "cyrillic", [
            ("track", t1, {"type": "track", "name": "Gruppa Krovi", "artist": "Кино"}, {}),
            ("track", t2, {"type": "track", "name": "Zvezda po imeni Solntse", "artist": "Кино"}, {}),
        ])
        added2 = await ai_queue.enqueue(s, "cyrillic", [
            ("track", t1, {"type": "track", "name": "Gruppa Krovi", "artist": "Кино"}, {}),
        ])
        assert added1 == 2 and added2 == 0

    dispatched = await ai_flush.flush_all(force=True)
    assert dispatched == 2
    assert batches_sent == [2]

    async with db.session_scope() as s:
        assert list(await s.scalars(select(TidyAiQueue))) == []
        asked_rows = list(await s.scalars(select(TidyAsked).where(TidyAsked.task == "cyrillic")))
        assert len(asked_rows) == 2
        usage_row = await s.scalar(select(AiUsage).where(AiUsage.task == "cyrillic"))
        assert usage_row is not None and usage_row.batch_size == 2


async def test_twins_lyrics_clue_no_crash_and_catalog_sql_overlap(env):
    """`twins.find` handles 'lyrics' clue without ValueError and detects catalog overlaps via indexed SQL."""
    from app import db
    from app.models.artists import Artist, ArtistRef
    from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
    from app.tidy import twins

    t1 = await _add(artist="Alter Ego One", title="Shared Lyric Song 1", duration_s=200)
    t2 = await _add(artist="Alter Ego Two", title="Shared Lyric Song 1", duration_s=201)
    t3 = await _add(artist="Alter Ego One", title="Shared Lyric Song 2", duration_s=195)
    t4 = await _add(artist="Alter Ego Two", title="Shared Lyric Song 2", duration_s=195)

    async with db.session_scope() as s:
        a1 = await s.scalar(select(Artist).where(Artist.name == "Alter Ego One"))
        a2 = await s.scalar(select(Artist).where(Artist.name == "Alter Ego Two"))
        assert a1 is not None and a2 is not None
        s.add_all([ArtistRef(ref="sp:ae1", artist_id=a1.id), ArtistRef(ref="dz:ae2", artist_id=a2.id)])
        r1, r2, r3, r4 = CatalogRelease(), CatalogRelease(), CatalogRelease(), CatalogRelease()
        s.add_all([r1, r2, r3, r4])
        await s.flush()
        s.add_all([
            CatalogReleaseRef(
                ref="sp:rel1", release_id=r1.id,
                album_json={"title": "Debut Album", "release_date": "2020-05-01", "artists": ["Alter Ego One"]},
            ),
            CatalogReleaseRef(
                ref="dz:rel2", release_id=r2.id,
                album_json={"title": "Debut Album", "release_date": "2020-05-01", "artists": ["Alter Ego Two"]},
            ),
            CatalogReleaseRef(
                ref="sp:rel3", release_id=r3.id,
                album_json={"title": "Second Album", "release_date": "2021-06-15", "artists": ["Alter Ego One"]},
            ),
            CatalogReleaseRef(
                ref="dz:rel4", release_id=r4.id,
                album_json={"title": "Second Album", "release_date": "2021-06-15", "artists": ["Alter Ego Two"]},
            ),
        ])
        await s.flush()
        s.add_all([
            ArtistCatalogRelease(profile_ref="sp:ae1", release_ref="sp:rel1"),
            ArtistCatalogRelease(profile_ref="dz:ae2", release_ref="dz:rel2"),
            ArtistCatalogRelease(profile_ref="sp:ae1", release_ref="sp:rel3"),
            ArtistCatalogRelease(profile_ref="dz:ae2", release_ref="dz:rel4"),
        ])
        await s.flush()

        cases = await twins.find(
            s, {}, music={a1.id: 2, a2.id: 2},
            lyric_pairs=[(t1, t2, 0.92), (t3, t4, 0.94)],
        )
        assert len(cases) == 1
        clue_kinds = {c["kind"] for c in cases[0]["clues"]}
        assert "lyrics" in clue_kinds
        assert "catalog" in clue_kinds


async def test_cross_versions_muq_veto_and_collab_not_cover(env, monkeypatch):
    """`scan_cross_versions` blocks text-LLM escalation when MuQ cosine < 0.72, and treats
    shared-credit collabs (`GONE.Fludd` vs `IROH, GONE.Fludd`) as NOT a cover."""
    from app import db
    from app.mixes import embedder
    from app.models.artists import Artist, TrackArtist
    from app.models.library import TrackFile
    from app.models.tidy import TidyProposal
    from app.tidy import ai, scan_cross_versions

    t_solo = await _add(artist="GONE.Fludd", title="Кубик льда", duration_s=175)
    t_collab = await _add(artist="IROH", title="Кубик льда", duration_s=175)
    t_x = await _add(artist="Artist Alpha", title="Unique MuQ Veto Title", duration_s=190)
    t_y = await _add(artist="Artist Beta", title="Unique MuQ Veto Title (Remix)", duration_s=190)

    ai_called: list[dict] = []

    async def fake_ask(_s, _b, task: str, questions: list[dict]):
        ai_called.extend(questions)
        return []

    async def fake_fetch_vectors(_nd_ids):
        return {
            embedder.song_key("nd_x"): [1.0] + [0.0] * 15,
            embedder.song_key("nd_y"): [0.0, 1.0] + [0.0] * 14,
        }

    monkeypatch.setattr(ai, "ask", fake_ask)
    monkeypatch.setattr(scan_cross_versions, "_fetch_vectors", fake_fetch_vectors)

    async with db.session_scope() as s:
        a_gone = await s.scalar(select(Artist).where(Artist.name == "GONE.Fludd"))
        assert a_gone is not None
        s.add(TrackArtist(track_id=t_collab, artist_id=a_gone.id, position=1))
        fx = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_x, TrackFile.main.is_(True)))
        fy = await s.scalar(select(TrackFile).where(TrackFile.track_id == t_y, TrackFile.main.is_(True)))
        assert fx is not None and fy is not None
        fx.nd_song_id, fy.nd_song_id = "nd_x", "nd_y"
        await s.flush()
        await scan_cross_versions.find(s, budget=ai.Budget(0.0, 100.0), lyric_pairs=[])
        props = list(await s.scalars(select(TidyProposal).where(TidyProposal.state == "open")))
        version_pairs = {(p.subject_id, p.to_json.get("of")) for p in props if p.kind == "version"}
        assert (t_solo, t_collab) not in version_pairs and (t_collab, t_solo) not in version_pairs
        assert (t_x, t_y) not in version_pairs and (t_y, t_x) not in version_pairs
        assert not ai_called


async def test_scan_names_official_latin_and_foreign_gate(env, monkeypatch):
    """`find_cyrillic` never converts official-Latin Yandex Music artists and never wastes LLM calls
    on foreign Latin artists with zero Russian signals."""
    from app import db
    from app.models.artists import Artist, ArtistRef
    from app.tidy import ai, scan_names

    await _add(artist="Noize MC", title="Выдыхай")
    await _add(artist="Linkin Park", title="Numb")

    asked_names: list[str] = []

    async def fake_ask(_s, _b, task: str, questions: list[dict]):
        if task == "cyrillic":
            asked_names.extend(q["name"] for q in questions)
        return []

    monkeypatch.setattr(ai, "ask", fake_ask)

    async with db.session_scope() as s:
        noize = await s.scalar(select(Artist).where(Artist.name == "Noize MC"))
        assert noize is not None
        s.add(ArtistRef(artist_id=noize.id, ref="ym:999", page_json={"artist": {"name": "Noize MC"}}))
        await s.flush()
        await scan_names.find_cyrillic(s, budget=ai.Budget(0.0, 100.0))

    assert "Noize MC" not in asked_names
    assert "Linkin Park" not in asked_names


async def test_editions_dirty_incremental_scan(env):
    """`editions.scan_chunked(only_dirty=True)` processes dirty catalog artists, clears `editions_dirty=False`,
    and skips clean artists on the next pass until `edition_recheck.request` marks them dirty again."""
    from app import db
    from app.models.artists import Artist, ArtistRef
    from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
    from app.tidy import edition_recheck, editions
    from app.tidy.edition_recheck import ReleaseChanges

    await _add(artist="Incremental Artist", title="Album Track One")
    async with db.session_scope() as s:
        art = await s.scalar(select(Artist).where(Artist.name == "Incremental Artist"))
        assert art is not None and art.editions_dirty is True
        aid = art.id
        s.add(ArtistRef(ref="sp:inc1", artist_id=aid))
        rel = CatalogRelease()
        s.add(rel)
        await s.flush()
        s.add(CatalogReleaseRef(ref="sp:inc_rel1", release_id=rel.id, album_json={"title": "Inc Album", "tracks": []}))
        await s.flush()
        s.add(ArtistCatalogRelease(profile_ref="sp:inc1", release_ref="sp:inc_rel1"))

    await editions.scan_chunked(only_dirty=True, batch_size=5)
    async with db.session_scope() as s:
        art = await s.get(Artist, aid)
        assert art is not None and art.editions_dirty is False
        assert art.editions_checked_at is not None

    async with db.session_scope() as s:
        await edition_recheck.request(s, aid, ReleaseChanges(refs={"sp:inc_rel1"}))
    async with db.session_scope() as s:
        art = await s.get(Artist, aid)
        assert art is not None and art.editions_dirty is True


async def test_with_open_proposal_kind_isolation(env):
    """`with_open_proposal(..., kind=...)` isolates kinds so an open title proposal does not block
    `wrong_lyrics` or `truncated_audio` on the same track."""
    from app import db
    from app.tidy import kinds
    from app.tidy.scan_subjects import with_open_proposal

    tid = await _add(artist="Iso Artist", title="Iso Song (Official Video)")
    async with db.session_scope() as s:
        await kinds.offer(
            s, kind="title", subject_type="track", subject_id=tid,
            was={"title": "Iso Song (Official Video)"}, to={"title": "Iso Song"},
            show={}, by="rule", sure=True, why="Мусор",
        )
        await s.flush()
        busy_title = await with_open_proposal(s, "names", kind="title")
        busy_lyrics = await with_open_proposal(s, "lyrics", kind="wrong_lyrics")
        busy_trunc = await with_open_proposal(s, "files", kind="truncated_audio")
        assert ("track", tid) in busy_title
        assert ("track", tid) not in busy_lyrics
        assert ("track", tid) not in busy_trunc
