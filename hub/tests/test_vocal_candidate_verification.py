"""Tests for GPU vocal-vs-lyrics candidate verification, cluster deduplication, and consensus wrong-file detection."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from sqlalchemy import select

from app import db, vocal
from app.library import acoustic, verify, vocal_candidates
from app.library.layout import library_abs
from app.library.probe import ProbeInfo
from app.mixes import embedder
from app.models.library import CandidateCheck, Track, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics, LyricsVariant, LyricText
from app.models.tidy import TidyProposal
from app.providers.base import Candidate
from app.services import svc
from app.tidy import areas, auto_replace_audio, autopilot, kind_common, kinds, scan_wrong_audio, vocal_match
from tests.test_flow import src_mp3 as src_mp3  # pytest fixture
from tests.test_plays import env as env  # pytest fixture

_YKWIM_LINES = [
    "Hey",
    "It's not like you've ever tried to stay",
    "Sometimes it seems like I'm in your way",
    "You know what I mean",
    "And I know you think that it's a dream",
    "But it's all just living in the screen",
]
_YKWIM_WORDS = [
    embedder.VocalWord(w=tok, start_ms=i * 300, end_ms=i * 300 + 250)
    for i, tok in enumerate(
        "Hey it's not like you've ever tried to stay sometimes it seems like I'm in your way "
        "you know what I mean and I know you think that it's a dream".split()
    )
]
_WRONG_SONG_WORDS = [
    embedder.VocalWord(w=tok, start_ms=i * 300, end_ms=i * 300 + 250)
    for i, tok in enumerate(
        "Yeah but I knew I didn't talk about it walking down another empty avenue "
        "counting yellow lanterns burning bright beside the wooden bridge tonight".split()
    )
]
_WRONG_TRANSCRIPT = (
    "Yeah but I knew I didn't talk about it walking down another empty avenue "
    "counting yellow lanterns burning bright beside the wooden bridge tonight"
)


def _target(title: str = "YKWIM?", ext_count: int = 4, *, is_manual: bool = False) -> vocal_candidates.LyricsTarget:
    return vocal_candidates.LyricsTarget(
        track_id=5623,
        lines=list(_YKWIM_LINES),
        ext_source_count=ext_count,
        is_consensus=(ext_count >= 2 or is_manual),
        is_manual=is_manual,
        is_instrumental_title="instrumental" in title.lower(),
        title=title,
        norm_hash="ykwim-hash",
    )


class _StubEmbedder:
    def __init__(self, responses: dict[bytes, embedder.VocalAnalysis]):
        self.responses = responses
        self.calls: list[bytes] = []

    async def __aenter__(self) -> _StubEmbedder:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def analyze_vocal_bytes(self, data: bytes, **_kwargs: object) -> embedder.VocalAnalysis:
        self.calls.append(data)
        return self.responses[data]


async def test_probe_clusters_deduplicates_and_promotes_ykwim_match(monkeypatch, tmp_path: Path):
    vocal_candidates._sha_cache.clear()
    a1 = tmp_path / "a1.mp3"
    a2 = tmp_path / "a2.mp3"
    b1 = tmp_path / "b1.mp3"
    b2 = tmp_path / "b2.mp3"
    a1.write_bytes(b"WRONG_CLUSTER_BYTES_1")
    a2.write_bytes(b"WRONG_CLUSTER_BYTES_2")
    b1.write_bytes(b"RIGHT_CLUSTER_BYTES_1")
    b2.write_bytes(b"RIGHT_CLUSTER_BYTES_2")

    client = _StubEmbedder({
        b"WRONG_CLUSTER_BYTES_1": embedder.VocalAnalysis(vocal_ratio=0.48, language="en", words=_WRONG_SONG_WORDS),
        b"WRONG_CLUSTER_BYTES_2": embedder.VocalAnalysis(vocal_ratio=0.48, language="en", words=_WRONG_SONG_WORDS),
        b"RIGHT_CLUSTER_BYTES_1": embedder.VocalAnalysis(vocal_ratio=0.51, language="en", words=_YKWIM_WORDS),
        b"RIGHT_CLUSTER_BYTES_2": embedder.VocalAnalysis(vocal_ratio=0.51, language="en", words=_YKWIM_WORDS),
    })
    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", lambda: client)

    verified = [
        verify.VerifiedCandidate("a1", "A", 2, True, None, None, 0.96, "same", 0, "группа A · 2 похожих"),
        verify.VerifiedCandidate("a2", "A", 2, False, None, None, 0.95, "same", 0, "группа A · 2 похожих"),
        verify.VerifiedCandidate("b1", "B", 2, False, None, None, 0.12, "other", 0, "группа B · 2 похожих"),
        verify.VerifiedCandidate("b2", "B", 2, False, None, None, 0.11, "other", 0, "группа B · 2 похожих"),
    ]
    samples = [
        verify.CandidateSample("a1", a1, bitrate_kbps=320, codec="flac", meta_score=0.95),
        verify.CandidateSample("a2", a2, bitrate_kbps=256, codec="mp3", meta_score=0.90),
        verify.CandidateSample("b1", b1, bitrate_kbps=192, codec="mp3", meta_score=0.80),
        verify.CandidateSample("b2", b2, bitrate_kbps=320, codec="flac", meta_score=0.85),
    ]
    paths = {s.key: s.path for s in samples}
    target = _target()

    probes = await vocal_candidates.probe_clusters_against_lyrics(verified, paths, target)
    assert len(client.calls) == 2
    assert probes["a1"].lyrics_verdict == "mismatch"
    assert probes["a2"].lyrics_verdict == "mismatch"
    assert probes["b1"].lyrics_verdict == "match"
    assert probes["b2"].lyrics_verdict == "match"

    ranked = {
        v.key: v
        for v in vocal_candidates.apply_lyrics_probes(verified, samples, probes, has_preview=False)
    }
    assert ranked["a1"].recommended is False
    assert ranked["a2"].recommended is False
    assert ranked["b2"].recommended is True
    assert ranked["b1"].recommended is False
    assert "не тот текст" in ranked["a1"].note
    assert "поёт этот текст" in ranked["b2"].note

    # Second call with same bytes hits in-memory SHA cache (0 new GPU calls).
    await vocal_candidates.probe_clusters_against_lyrics(verified, paths, target)
    assert len(client.calls) == 2


def test_instrumental_upload_disqualified_unless_instrumental_title():
    vocal_target = _target("YKWIM?")
    inst_target = _target("YKWIM? (Instrumental)")
    silent = embedder.VocalAnalysis(vocal_ratio=0.01, language=None, words=[])

    p_vocal = vocal_candidates.evaluate_vocal_against_lyrics(vocal_target, silent)
    assert p_vocal.lyrics_verdict == "instrumental"

    p_inst = vocal_candidates.evaluate_vocal_against_lyrics(inst_target, silent)
    assert p_inst.lyrics_verdict != "instrumental"

    verified = [verify.VerifiedCandidate("i1", "A", 1, True, None, None, None, None, 0, "")]
    samples = [verify.CandidateSample("i1", Path("i1.mp3"), bitrate_kbps=320, codec="mp3")]
    ranked = vocal_candidates.apply_lyrics_probes(
        verified, samples, {"i1": p_vocal}, has_preview=False,
    )
    assert ranked[0].recommended is False
    assert "без вокала" in ranked[0].note


def test_cross_script_auto_translation_and_low_vocal_guardrails():
    # Japanese Romaji lyrics vs Japanese Kanji/Kana Whisper -> never falsely flags wrong_file.
    jp_target = vocal_candidates.LyricsTarget(
        track_id=10,
        lines=["yoru ni kakeru shizumu you ni", "tokete yuku you ni futari dake no sora", "kono mama zutto soba ni ite"],
        ext_source_count=3,
        is_consensus=True,
        is_manual=False,
        is_instrumental_title=False,
        title="Racing Into The Night",
        norm_hash="jp-hash",
    )
    jp_whisper = ["夜に駆ける 沈むように 溶けてゆくように 二人だけの空 このまま ずっと そばにいて ください 明日も"]
    assert vocal_candidates.evaluate_consensus_mismatch(jp_target, jp_whisper, vocal_ratio=0.45) is None

    # Cyrillic lyrics vs English Whisper auto-translation -> never falsely flags wrong_file.
    ru_target = vocal_candidates.LyricsTarget(
        track_id=11,
        lines=[
            "Ночной город спит под холодным дождем",
            "Мы идем по мосту среди тихих огней",
            "Только ветер уносит последние слова любви",
        ],
        ext_source_count=3,
        is_consensus=True,
        is_manual=False,
        is_instrumental_title=False,
        title="Ночной город",
        norm_hash="ru-hash",
    )
    en_auto = ["the night city sleeps under the cold rain and we will just walk across that bridge with silent lights"]
    assert vocal_candidates.evaluate_consensus_mismatch(ru_target, en_auto, vocal_ratio=0.50) is None

    # Low vocal ratio (< 0.12) -> never flags wrong_file.
    assert vocal_candidates.evaluate_consensus_mismatch(_target(), [_WRONG_TRANSCRIPT], vocal_ratio=0.09) is None


async def test_consensus_no_preview_flags_wrong_file_and_gpu_replaces(env, monkeypatch, tmp_path: Path, src_mp3: Path):
    base_mp3 = await asyncio.to_thread(src_mp3.read_bytes)
    good_src = tmp_path / "good.mp3"
    bad_src = tmp_path / "bad.mp3"
    await asyncio.to_thread(good_src.write_bytes, base_mp3 + b"GOOD_YKWIM_AUDIO_BYTES")
    await asyncio.to_thread(bad_src.write_bytes, base_mp3 + b"WRONG_YKWIM_AUDIO_BYTES")

    async with db.session_scope() as s:
        tr = Track(artist="Yot Club", title="YKWIM?", fingerprint="yot club|ykwim", duration_s=212, ref=None, isrc=None)
        s.add(tr)
        await s.flush()
        tid = tr.id
        rel = "yot_bad.mp3"
        abs_bad = library_abs(rel)
        abs_bad.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bad_src, abs_bad)
        tf = TrackFile(track_id=tid, uid="b5ddcc1e-ykwim", path=rel, codec="mp3", bitrate_kbps=192, main=True)
        s.add(tf)
        lt = LyricText(
            track_id=tid,
            norm_hash="ykwim-norm-1",
            lines_text=_YKWIM_LINES,
            sources=["lrclib", "lrcred", "lyricsplus", "yandex"],
            vocal_match=0.04,
        )
        s.add(lt)
        await s.flush()
        v1 = LyricsVariant(track_id=tid, kind="plain", source="lrclib", digest="yc1", plain="\n".join(_YKWIM_LINES))
        s.add(v1)
        await s.flush()
        lyr = Lyrics(
            track_id=tid, kind="plain", source="lrclib", variant_id=v1.id, text_id=lt.id,
            plain="\n".join(_YKWIM_LINES), search_text="\n".join(_YKWIM_LINES),
        )
        s.add(lyr)
        s.add(TrackAudioAnalysis(
            file_uid=tf.uid, track_id=tid, vocal_ratio=0.45,
            transcript_json=[{"t": 1000, "text": _WRONG_TRANSCRIPT}],
            lyrics_match_ratio=0.04,
        ))
        await s.flush()

        # 1. `scan_lyrics_mismatch` flags `wrong_file` with no preview reference.
        offered = await scan_wrong_audio.scan_lyrics_mismatch(s, limit=10)
        assert offered == 1
        prop = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "wrong_file", TidyProposal.subject_id == tid))
        assert prop is not None and prop.state == "open"
        assert "4 источниками" in prop.why
        assert (prop.show_json or {}).get("preview_sim") is None
        await s.delete(prop)
        await s.flush()

        # 2. `reconcile_wrong_lyrics` converts open `wrong_lyrics` -> `wrong_file` without preview.
        await kinds.offer(
            s, kind="wrong_lyrics", subject_type="track", subject_id=tid,
            was={"hash": kind_common.text_hash(lyr), "variant_id": v1.id, "file_uid": tf.uid},
            to={"clear": True}, show={}, by="rule", sure=False, why="Не совпадает",
        )
        await s.flush()
        created, dropped = await vocal_match.reconcile_wrong_lyrics(s, None)
        assert (created, dropped) == (1, 1)
        lyr_after = await s.get(Lyrics, tid)
        assert lyr_after is not None and lyr_after.kind == "plain"
        prop2 = await s.scalar(select(TidyProposal).where(TidyProposal.kind == "wrong_file", TidyProposal.subject_id == tid))
        assert prop2 is not None and prop2.state == "open"
        await s.delete(prop2)
        await s.flush()

        # 3. `vocal.apply_vocal_result` flags `wrong_file` instead of `wrong_lyrics` for consensus lyrics.
        req = await vocal.prepare_vocal_request(s, tr, tf)
        await vocal.apply_vocal_result(
            s, tr, tf, req,
            embedder.VocalAnalysis(vocal_ratio=0.45, language="en", words=_WRONG_SONG_WORDS, match_ratio=0.05),
        )
        wf_list = list(await s.scalars(select(TidyProposal).where(TidyProposal.kind == "wrong_file", TidyProposal.subject_id == tid)))
        wl_list = list(await s.scalars(select(TidyProposal).where(TidyProposal.kind == "wrong_lyrics", TidyProposal.subject_id == tid)))
        assert len(wf_list) == 1 and len(wl_list) == 0
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(areas.AREAS, "auto")}))

    # 4. `auto_replace_audio` rejects wrong candidate and accepts matching candidate via GPU without preview.
    class _FakeProvider:
        name = "hitmoz"

        async def search(self, _q, limit=5):
            return [
                Candidate(provider="hitmoz", provider_id="bad_1", title="YKWIM?", artist="Yot Club", duration_s=212, bitrate_kbps=320, page_url=""),
                Candidate(provider="hitmoz", provider_id="good_1", title="YKWIM?", artist="Yot Club", duration_s=212, bitrate_kbps=320, page_url=""),
            ]

        async def fetch(self, cand, dest_dir: Path) -> Path:
            out = dest_dir / f"{cand.provider_id}.mp3"
            await asyncio.to_thread(out.write_bytes, bad_src.read_bytes() if cand.provider_id == "bad_1" else good_src.read_bytes())
            return out

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def analyze_vocal_bytes(self, data: bytes, **_kwargs: object) -> embedder.VocalAnalysis:
            if data == bad_src.read_bytes():
                return embedder.VocalAnalysis(vocal_ratio=0.48, language="en", words=_WRONG_SONG_WORDS)
            return embedder.VocalAnalysis(vocal_ratio=0.52, language="en", words=_YKWIM_WORDS)

    async def fake_probe(_path: Path) -> ProbeInfo:
        return ProbeInfo(codec="mp3", bitrate_kbps=320, duration_s=212.0, sample_rate=44100, channels=2)

    monkeypatch.setattr(acoustic, "available", lambda: False)
    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(embedder, "EmbedderClient", _FakeClient)
    monkeypatch.setattr(auto_replace_audio.probe, "probe", fake_probe)
    monkeypatch.setattr(svc, "providers", {"hitmoz": _FakeProvider()})

    replaced = await auto_replace_audio.replace_confirmed_bad_files(limit=5)
    assert replaced == 1

    async with db.session_scope() as s:
        checks = {
            c.ref: vocal_candidates.parse_check_vocal(c)
            for c in await s.scalars(select(CandidateCheck).where(CandidateCheck.track_id == tid))
        }
        assert checks["file:hitmoz:bad_1"].lyrics_verdict == "mismatch"
        assert checks["file:hitmoz:good_1"].lyrics_verdict == "match"
        new_tf = await s.scalar(select(TrackFile).where(TrackFile.track_id == tid, TrackFile.main.is_(True)))
        assert new_tf is not None and library_abs(new_tf.path).read_bytes().endswith(b"GOOD_YKWIM_AUDIO_BYTES")
