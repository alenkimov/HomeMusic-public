"""Unit and integration tests for sub-word karaoke curves, rich TTML parsing, AMLL provider,
and 1-tap TrackReport lyric desync workflow."""

from __future__ import annotations

import uuid

import httpx
import pytest
import respx
from sqlalchemy import select

from app import reports, vocal
from app.api.lyrics import LyricsOut, LyricsWord, _source_title
from app.api.reports import REASON_LABELS, ReportIn
from app.lyrics import lab, lab_candidates, parse, providers, sources_extra, uncensor
from app.lyrics.base import Query
from app.models.tidy import TrackReport
from tests.support import app_client, filed_track, offline_respx


def test_parse_ttml_mixed_direct_text_and_group_agents():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
      <head><metadata>
        <ttm:agent type="person" xml:id="v1"/>
        <ttm:agent type="person" xml:id="v2"/>
        <ttm:agent type="group" xml:id="g1"/>
        <ttm:agent type="group" xml:id="v1000"/>
      </metadata></head>
      <body><div>
        <p begin="1.000" end="4.000" ttm:agent="v1">
          Hello <span begin="2.000" end="3.000">beautiful</span> world
        </p>
        <p begin="5.000" end="8.000" ttm:agent="v2">
          <span begin="5.000" end="6.000">Answer</span>
          <span ttm:role="x-bg" begin="6.000" end="8.000">(oh <span begin="6.500" end="7.500">yeah</span>!)</span>
        </p>
        <p begin="9.000" end="11.000" ttm:agent="g1">
          <span begin="9.000" end="10.000">All</span> <span begin="10.000" end="11.000">together</span>
        </p>
        <p begin="12.000" end="14.000" ttm:agent="v1000">
          <span begin="12.000" end="14.000">Chorus</span>
        </p>
      </div></body>
    </tt>"""
    lines = parse.parse_ttml(xml)
    assert len(lines) == 4

    assert lines[0]["text"] == "Hello beautiful world"
    assert not lines[0].get("opposite")
    assert [w["text"] for w in lines[0]["words"]] == ["Hello", "beautiful", "world"]

    assert lines[1]["opposite"] is True
    assert lines[1]["bg"] == [
        {
            "t": 6000,
            "end": 8000,
            "text": "(oh yeah!)",
            "words": [
                {"t": 6000, "end": 6500, "text": "(oh"},
                {"t": 6500, "end": 7500, "text": "yeah!)"},
            ],
        }
    ]

    assert not lines[2].get("opposite")
    assert not lines[3].get("opposite")


def test_graft_clean_words_preserves_and_drops_curve():
    timed: list[dict[str, object]] = [
        {
            "t": 0,
            "text": "Clean line",
            "words": [{"t": 0, "end": 500, "text": "Clean ", "curve": [[25, 10], [60, 80]]}],
        },
        {
            "t": 1000,
            "text": "Oh f*** yeah",
            "words": [
                {"t": 1000, "end": 1300, "text": "Oh ", "curve": [[50, 20]]},
                {"t": 1300, "end": 1900, "text": "f*** ", "curve": [[40, 15], [70, 85]]},
                {"t": 1900, "end": 2300, "text": "yeah"},
            ],
        },
        {
            "t": 3000,
            "text": "So f*** loud",
            "words": [
                {"t": 3000, "end": 3200, "text": "So "},
                {"t": 3200, "end": 3900, "text": "f*** ", "curve": [[40, 15], [70, 85]]},
                {"t": 3900, "end": 4300, "text": "loud"},
            ],
        },
    ]
    clean = ["Clean line", "Oh fuck yeah", "So fucking loud"]
    grafted = uncensor.graft_clean_words_onto_timing(timed, clean)

    assert grafted[0]["words"][0]["curve"] == [[25, 10], [60, 80]]
    # Same-line unmodified word preserves curve; same-length replacement preserves curve.
    assert grafted[1]["words"][0]["curve"] == [[50, 20]]
    assert grafted[1]["words"][1]["text"] == "fuck "
    assert grafted[1]["words"][1]["curve"] == [[40, 15], [70, 85]]
    # Length-changed replacement drops curve.
    assert grafted[2]["words"][1]["text"] == "fucking "
    assert "curve" not in grafted[2]["words"][1]


def test_lyrics_word_schema_and_source_labels():
    w = LyricsWord(t=100, end=700, text="love", curve=[(25, 10), (50, 80)])
    assert w.curve == [(25, 10), (50, 80)]
    out = LyricsOut(
        track_id=1,
        timing_id=42,
        kind="word",
        source="amll_ttml",
        lines=[{"t": 100, "text": "love", "words": [w]}],
    )
    dumped = out.model_dump()
    assert dumped["timing_id"] == 42
    assert dumped["lines"][0]["words"][0]["curve"] == [(25, 10), (50, 80)]
    assert _source_title("amll_ttml") == "AMLL TTML"
    assert lab_candidates.source_label("amll_ttml") == "AMLL TTML"
    assert vocal.CURRENT_ALIGNER_VER == 4
    assert REASON_LABELS["lyrics_desync"] == "Рассинхрон караоке"

    parsed = ReportIn(
        track_id=7,
        reason="lyrics_desync",
        context={"scope": "line", "line_index": 3, "line_text": "Test line", "line_ms": 12300, "audio_ms": 13100},
    )
    assert parsed.context is not None and parsed.context.line_ms == 12300
    assert providers.from_amll_ttml is sources_extra.from_amll_ttml


async def test_from_amll_ttml_success_404_and_isrc_mismatch():
    ttml = """<?xml version="1.0" encoding="UTF-8"?>
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:amll="http://www.example.com/amll">
      <head><metadata>
        <amll:meta key="isrc" value="USWD12329518"/>
      </metadata></head>
      <body><div>
        <p begin="1.0" end="2.5"><span begin="1.0" end="1.8">Hello</span> <span begin="1.8" end="2.5">world</span></p>
      </div></body>
    </tt>"""
    with offline_respx() as router:
        route = router.get(
            "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main/spotify-lyrics/abc123.ttml"
        ).mock(return_value=httpx.Response(200, text=ttml))
        router.get(
            "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main/spotify-lyrics/missing.ttml"
        ).mock(return_value=httpx.Response(404))

        # No spotify_id returns None without network call.
        assert await sources_extra.from_amll_ttml(Query(artist="A", title="B")) is None
        assert not route.called

        found = await sources_extra.from_amll_ttml(
            Query(artist="A", title="B", spotify_id="abc123", isrc="USWD12329518")
        )
        assert found is not None and found.source == "amll_ttml"
        assert found.lines is not None and found.lines[0]["text"] == "Hello world"

        assert await sources_extra.from_amll_ttml(
            Query(artist="A", title="B", spotify_id="abc123", isrc="WRONGISRC000")
        ) is None

        assert await sources_extra.from_amll_ttml(
            Query(artist="A", title="B", spotify_id="missing")
        ) is None


async def test_desync_report_upserts_queues_lab_and_auto_resolves(hub_env, monkeypatch: pytest.MonkeyPatch):
    from app.db import session_scope
    from app.matching.normalize import fingerprint
    from app.models.lyrics import LyricLabItem, Lyrics, LyricText, LyricTiming
    from app.models.system import Job

    monkeypatch.setattr(lab, "ensure_runner_awake", lambda: True)
    monkeypatch.setenv("EMBEDDER_URL", "http://embedder.local:8080")
    monkeypatch.setenv("EMBEDDER_TOKEN", "test-tok")
    from app.config import get_settings

    get_settings.cache_clear()
    from app.main import create_app

    def _subsonic(request: httpx.Request) -> httpx.Response:
        ep = request.url.path.rsplit("/", 1)[-1]
        if ep == "getUser":
            return httpx.Response(
                200,
                json={"subsonic-response": {"status": "ok", "version": "1.16.1", "user": {"username": "admin", "adminRole": True}}},
            )
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", "version": "1.16.1"}})

    app = create_app()
    try:
        async with app.router.lifespan_context(app):
            with respx.mock(assert_all_called=False) as net:
                net.route(host="navidrome.test", path__startswith="/rest/").mock(side_effect=_subsonic)
                async with app_client(app) as c:
                    async with session_scope() as s:
                        t = filed_track(
                            uid=str(uuid.uuid4()),
                            path="Artist/desync-test.mp3",
                            nd_song_id="nd-desync-1",
                            chroma=b"AQAA",
                            artist="Artist",
                            title="Desync Song",
                            duration_s=180,
                            fingerprint=fingerprint("Artist", "desync-test"),
                        )
                        s.add(t)
                        await s.flush()
                        tid = t.id
                        lt = LyricText(track_id=tid, norm_hash="h" * 32, lines_text=["Line 1", "Line 2"], sources=["lrclib"])
                        s.add(lt)
                        await s.flush()
                        tm = LyricTiming(
                            track_id=tid,
                            text_id=lt.id,
                            source="lrclib",
                            kind="word",
                            digest="d" * 64,
                            lines_json=[{"t": 1000, "end": 2000, "text": "Line 1"}, {"t": 5000, "end": 6000, "text": "Line 2"}],
                        )
                        s.add(tm)
                        await s.flush()
                        s.add(Lyrics(track_id=tid, text_id=lt.id, timing_id=tm.id, kind="word", source="lrclib", lines_json=tm.lines_json))
                        await s.flush()
                        tm_id = tm.id

                    # First 1-tap desync report with comment and line 1 context.
                    r1 = await c.post(
                        "/api/reports",
                        json={
                            "track_id": tid,
                            "reason": "lyrics_desync",
                            "comment": "Опаздывает на секунду",
                            "context": {
                                "scope": "line",
                                "line_index": 0,
                                "line_text": "Line 1",
                                "line_ms": 1000,
                                "audio_ms": 2100,
                                "source": "lrclib",
                                "timing_id": tm_id,
                                "offset_ms": 0,
                            },
                        },
                    )
                    assert r1.status_code == 200

                    # Second tap updates in place (no 409) and preserves earlier comment when blank.
                    r2 = await c.post(
                        "/api/reports",
                        json={
                            "track_id": tid,
                            "reason": "lyrics_desync",
                            "context": {"scope": "line", "line_index": 1, "line_text": "Line 2", "line_ms": 5000, "audio_ms": 6200},
                        },
                    )
                    assert r2.status_code == 200

                    async with session_scope() as s:
                        all_reps = list((await s.scalars(select(TrackReport).where(TrackReport.track_id == tid))).all())
                        assert len(all_reps) == 1
                        rep = all_reps[0]
                        assert rep.comment == "Опаздывает на секунду"
                        assert rep.context_json is not None and rep.context_json["line_index"] == 1
                        lab_item = await s.get(LyricLabItem, tid)
                        assert lab_item is not None and lab_item.bucket == "custom" and lab_item.status == "queued"
                        assert lab_item.preview_ms == 5000
                        jobs = list((await s.scalars(select(Job).where(Job.kind == "lyrics_vocal_align"))).all())
                        assert len(jobs) == 1

                    listed = await c.get("/api/reports?status=open")
                    assert listed.status_code == 200
                    payload = listed.json()
                    assert len(payload) == 1
                    assert payload[0]["reason_label"] == "Рассинхрон караоке"
                    assert payload[0]["context"]["line_text"] == "Line 2"

                    # Applying the LyricsLabItem auto-resolves the open desync report.
                    async with session_scope() as s:
                        lab_item = await s.get_one(LyricLabItem, tid)
                        lab_item.status = "ready"
                        lab_item.after_text_id = lt.id
                        lab_item.after_timing_id = tm_id
                        lab_item.after_kind = "word"
                        await lab.apply_item(s, tid)

                    async with session_scope() as s:
                        assert await reports.find_open_desync_report(s, tid, rep.user_id) is None
                        refreshed = await s.get_one(TrackReport, rep.id)
                        assert refreshed.status == "resolved"
                        assert refreshed.resolution_note == "Исправлено в Лаборатории текстов"
    finally:
        get_settings.cache_clear()
