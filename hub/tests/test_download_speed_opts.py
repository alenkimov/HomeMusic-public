"""Unit tests for the 5 download speed optimizations (no external network required)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from app import outbound
from app.catalog import ym
from app.config import HitmosFmCfg, HitmozCfg, YtdlpCfg
from app.jobs import downloads, source_search
from app.library import acoustic, importer, loudness, probe, verify
from app.providers import fkcensor, hitmos_fm, hitmoz, yandex, ytdlp, ytdlp_media
from app.providers.base import Candidate, ProgressCb, Provider, StreamSource, TrackQuery
from app.providers.reuploads import SoundcloudProvider, YtReuploadProvider
from app.services import Services

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ff = pytest.mark.skipif(FFMPEG is None or FFPROBE is None, reason="ffmpeg/ffprobe not installed")


def _ffmpeg(*args: str) -> None:
    assert FFMPEG is not None
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


# --------------------------------------------------------------------------- Opt 1: single ffmpeg pass & lock unblocking


def test_split_combined_silences_separates_filter_outputs() -> None:
    stderr = """
  Duration: 00:00:20.00, start: 0.000000, bitrate: 320 kb/s
[Parsed_silencedetect_3 @ 0x2] silence_start: 0.0
[Parsed_silencedetect_3 @ 0x2] silence_end: 0.8 | silence_duration: 0.8
[Parsed_silencedetect_1 @ 0x1] silence_start: 9.0
[Parsed_silencedetect_1 @ 0x1] silence_end: 10.5 | silence_duration: 1.5
[Parsed_ebur128_2 @ 0x3] Summary:
    I:         -9.5 LUFS
    Peak:      -0.4 dBFS
"""
    warn_text, loud_text = probe.split_combined_silences(stderr)
    assert probe.parse_silencedetect(warn_text) == [(9.0, 10.5)]
    loud = probe.parse_loudness_stderr(loud_text)
    assert loud.loudness_lufs == -9.5
    assert loud.music_start_ms == 800
    assert loud.music_end_ms == 20000


@needs_ff
async def test_postcheck_and_loudness_runs_single_ffmpeg_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav = tmp_path / "gap.flac"
    expr = "if(between(t,6,7.5),0,0.4*sin(2*PI*440*t))"
    _ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{expr}':s=44100:d=14", "-c:a", "flac", str(wav))

    calls: list[tuple[str, ...]] = []
    real_run = probe._run

    async def spy_run(*args: str, **kwargs: float) -> tuple[int, bytes, bytes]:
        calls.append(args)
        return await real_run(*args, timeout=kwargs["timeout"])

    monkeypatch.setattr(probe, "_run", spy_run)
    check, loud = await probe.postcheck_and_loudness(wav, expected_s=14, check_blown=False)
    assert check.ok is True
    assert len(check.silences) == 1
    assert loud.loudness_lufs is not None
    assert loud.sample_peak is not None
    assert loud.music_end_ms is not None
    ffmpeg_calls = [c for c in calls if Path(c[0]).name.startswith("ffmpeg")]
    assert len(ffmpeg_calls) == 1
    assert "-vn" in ffmpeg_calls[0] and "-sn" in ffmpeg_calls[0] and "-dn" in ffmpeg_calls[0]

    low_br, _ = await probe.postcheck_and_loudness(wav, expected_s=14, min_kbps=99999, check_blown=False)
    assert low_br.ok is False and "Низкий битрейт" in (low_br.reason or "")


async def test_prepare_staging_assets_runs_before_library_lock_and_reuses_precomputed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "song.mp3"
    src.write_bytes(b"ID3")
    order: list[str] = []

    async def fake_of_file(_p: Path) -> tuple[bytes, float]:
        order.append("fpcalc")
        return b"abcd", 120.0

    async def fake_analyze(_p: Path, *, duration_s: float | None = None) -> loudness.LoudnessInfo:
        order.append("loudness")
        return loudness.LoudnessInfo(loudness_lufs=-10.0, sample_peak=0.9, music_start_ms=0, music_end_ms=120000)

    monkeypatch.setattr(acoustic, "of_file", fake_of_file)
    monkeypatch.setattr(loudness, "analyze", fake_analyze)

    spec_pre = importer.ImportSpec(
        artist="A",
        title="B",
        chroma=b"pre",
        loudness_info=loudness.LoudnessInfo(loudness_lufs=-8.0, sample_peak=0.8, music_start_ms=10, music_end_ms=100000),
    )
    _, _, _, chroma, loud = await importer._prepare_staging_assets(src, spec_pre, read_embedded=False)
    assert order == []
    assert chroma == b"pre" and loud is not None and loud.loudness_lufs == -8.0

    spec_compute = importer.ImportSpec(artist="A", title="B")
    _, _, _, chroma2, loud2 = await importer._prepare_staging_assets(src, spec_compute, read_embedded=False)
    assert order == ["fpcalc", "loudness"]
    assert chroma2 == b"abcd" and loud2 is not None and loud2.loudness_lufs == -10.0


async def test_preview_likeness_with_chroma_runs_fpcalc_once_and_reuses_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "a.mp3"
    p.write_bytes(b"x")
    calls = 0

    async def fake_of_whole(_path: Path) -> tuple[list[int], float]:
        nonlocal calls
        calls += 1
        return [i for i in range(200)], 25.0

    monkeypatch.setattr(acoustic, "of_whole", fake_of_whole)
    ref = verify.PreviewRef(chroma=[i for i in range(20, 120)], duration_s=12.0, source="apple", url="https://x/p.m4a")
    sim, packed = await verify.preview_likeness_with_chroma(p, ref)
    assert calls == 1
    assert sim is not None and sim > 0.99
    assert packed == acoustic.pack([i for i in range(200)])

    c1 = verify._http()
    c2 = verify._http()
    assert c1 is c2
    await verify.aclose()


async def test_routing_transport_configures_keepalive_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_limits: list[httpx.Limits] = []
    real_transport = httpx.AsyncHTTPTransport

    def spy_transport(
        *, proxy: str | None = None, http2: bool = False, limits: httpx.Limits | None = None
    ) -> httpx.AsyncHTTPTransport:
        if limits is not None:
            seen_limits.append(limits)
        return real_transport(proxy=proxy, http2=http2, limits=limits or httpx.Limits())

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", spy_transport)
    transport = outbound.RoutingTransport(http2=True)
    try:
        transport._transport(None)
        assert len(seen_limits) == 1
        assert seen_limits[0].max_connections == 100
        assert seen_limits[0].max_keepalive_connections == 30
        assert seen_limits[0].keepalive_expiry == 60.0
    finally:
        await transport.aclose()


# --------------------------------------------------------------------------- Opt 2: proxy bypass, CDN limiters, cache reuse


def test_ytdlp_media_skips_direct_probes_when_proxy_set_and_filters_video_formats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gv = "https://rr1---sn-a.googlevideo.com/videoplayback?mn=sn-a%2Csn-b&fvip=1"
    monkeypatch.setattr(outbound, "proxy_url", lambda service, connection_id=None: (1, "http://proxy:8080"))
    probed: list[str] = []
    monkeypatch.setattr(ytdlp_media, "_media_host_answers", lambda host: probed.append(host) or False)

    info = {"formats": [{"format_id": "251", "acodec": "opus", "vcodec": "none", "url": gv}]}
    assert ytdlp_media.answering_url(gv) == gv
    assert ytdlp_media.on_answering_servers(info) is info
    assert probed == []

    monkeypatch.setattr(outbound, "proxy_url", lambda service, connection_id=None: (None, None))
    video_gv = gv.replace("rr1---sn-a", "rr2---video")
    mixed = {
        "formats": [
            {"format_id": "137", "acodec": "none", "vcodec": "avc1", "url": video_gv},
            {"format_id": "251", "acodec": "opus", "vcodec": "none", "url": gv},
        ]
    }
    ytdlp_media.on_answering_servers(mixed)
    assert "rr1---sn-a.googlevideo.com" in probed
    assert "rr2---video.googlevideo.com" not in probed


@respx.mock
async def test_hitmoz_and_hitmos_fm_split_limiters_and_skip_unneeded_enrich() -> None:
    p_hm = hitmoz.HitmozProvider(HitmozCfg(rate_per_sec=1.0))
    p_fm = hitmos_fm.HitmosFmProvider(HitmosFmCfg(rate_per_sec=1.0))
    try:
        assert p_hm.download_limiter is not p_hm.limiter
        assert p_hm.download_limiter.interval == pytest.approx(0.25)
        assert p_hm.download_sem._value == 4
        assert p_fm.download_limiter is not p_fm.limiter
        assert p_fm.download_limiter.interval == pytest.approx(0.25)
        assert p_fm.download_sem._value == 4

        song_route = respx.get("https://ru.hitmoz.org/song/79436285").mock(return_value=httpx.Response(500))
        cand = Candidate(
            provider="hitmoz",
            provider_id="79436285",
            artist="Кино",
            title="Группа крови",
            page_url="https://ru.hitmoz.org/song/79436285",
            download_url="https://ru.hitmoz.org/get/music/20250814/kino.mp3",
            upload_date=date(2025, 8, 14),
        )
        enriched = await p_hm.enrich(cand)
        assert enriched.enriched is True
        assert not song_route.called
    finally:
        await p_hm.aclose()
        await p_fm.aclose()


async def test_source_search_skips_redundant_enrich_and_requests_explicit_only_when_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Candidate] = []

    class FakeHitmoz:
        name = "hitmoz"

        async def search(self, _q: TrackQuery, limit: int = 15) -> list[Candidate]:
            return [
                Candidate(
                    provider="hitmoz",
                    provider_id="1",
                    artist="Скриптонит",
                    title="Тест",
                    duration_s=180,
                    page_url="https://ru.hitmoz.org/song/1",
                    download_url="https://ru.hitmoz.org/get/music/20260601/t.mp3",
                    upload_date=date(2026, 6, 1),
                ),
                Candidate(
                    provider="hitmoz",
                    provider_id="2",
                    artist="Скриптонит",
                    title="Тест",
                    duration_s=180,
                    page_url="https://ru.hitmoz.org/song/2",
                    download_url="https://ru.hitmoz.org/get/music/20250101/t2.mp3",
                    upload_date=date(2025, 1, 1),
                    enriched=True,
                ),
            ]

        async def enrich(self, c: Candidate) -> Candidate:
            calls.append(c)
            return c.model_copy(update={"enriched": True})

    q = TrackQuery(artist="Скриптонит", title="Тест", duration_s=180, explicit=True)
    res, err = await source_search.search_provider(FakeHitmoz(), q, item_id=1)
    assert err is None and len(res) == 2
    assert [c.provider_id for c in calls] == ["1"]
    assert calls[0].extra.get("need_explicit") is True


async def test_ytdlp_fetch_reuses_cached_metadata_and_falls_back_on_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []

    class CachedYDL:
        def __init__(self, _opts: dict) -> None:
            self.opts = _opts

        def __enter__(self) -> CachedYDL:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def extract_info(self, url: str, download: bool = False, process: bool = True) -> dict:
            events.append("extract")
            return {"id": "vid1", "formats": [{"format_id": "251", "url": "https://audio.test/fresh"}]}

        def process_ie_result(self, info: dict, download: bool = False) -> dict:
            url = info["formats"][0]["url"]
            events.append(f"process:{url}")
            if "stale" in url:
                raise ytdlp.DownloadError("HTTP Error 410: Gone")
            out = Path(self.opts["outtmpl"].replace("%(ext)s", "opus"))
            out.write_bytes(b"OggS")
            return {"id": "vid1", "requested_downloads": [{"filepath": str(out)}]}

    monkeypatch.setattr(ytdlp.yt_dlp, "YoutubeDL", CachedYDL)
    monkeypatch.setattr(ytdlp_media, "_media_host_answers", lambda _h: True)
    access = ytdlp.YoutubeAccess(YtdlpCfg())
    p = ytdlp.YtdlpProvider(YtdlpCfg(), access=access)
    cand = Candidate(provider="ytdlp", provider_id="vid1", artist="A", title="B", page_url="https://youtu.be/vid1")

    access.metadata["vid1"] = (access.clock(), {"id": "vid1", "formats": [{"format_id": "251", "url": "https://audio.test/ok"}]})
    path = await p.fetch(cand, tmp_path)
    assert path.is_file()
    assert events == ["process:https://audio.test/ok"]

    events.clear()
    access.metadata["vid1"] = (access.clock(), {"id": "vid1", "formats": [{"format_id": "251", "url": "https://audio.test/stale"}]})
    path2 = await p.fetch(cand, tmp_path)
    assert path2.is_file()
    assert events == ["process:https://audio.test/stale", "extract", "process:https://audio.test/fresh"]


# --------------------------------------------------------------------------- Opt 3: HLS, chunking & slots


async def test_config_defaults_and_provider_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    ycfg = YtdlpCfg()
    hcfg = HitmozCfg()
    assert ycfg.max_parallel == 3
    assert ycfg.sleep_requests_s == 0.35
    assert ycfg.sleep_downloads_s == 1.2
    assert hcfg.max_parallel_downloads == 4

    sc = SoundcloudProvider(ycfg)
    assert sc._sem.value == 3 and sc._sem.reserve == 1
    sc_opts = sc._base_opts()
    assert sc_opts["concurrent_fragment_downloads"] == 8
    assert sc_opts["fragment_retries"] == 3

    yt = ytdlp.YtdlpProvider(ycfg)
    yt_opts = yt._base_opts()
    assert yt_opts["concurrent_fragment_downloads"] == 4
    assert yt_opts["http_chunk_size"] == 10 * 1024 * 1024
    assert yt_opts["throttledratelimit"] == 100 * 1024

    monkeypatch.setattr(ytdlp, "detect_js_runtimes", lambda: {"node": {"path": "node"}})
    s = Services()
    s.start()
    try:
        reupload_inner = getattr(s.providers["yt_reupload"], "inner", s.providers["yt_reupload"])
        assert isinstance(reupload_inner, YtReuploadProvider)
        assert reupload_inner._sem.value == 3
    finally:
        await s.stop()


# --------------------------------------------------------------------------- Opt 4: cookie cache, off-loop writes, yandex GAP_S


def test_cookie_cache_clones_and_reloads_on_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfile = tmp_path / "cookies.txt"
    cfile.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tone\n", encoding="utf-8")
    load_calls = 0
    real_load = ytdlp.MozillaCookieJar.load

    def spy_load(self, filename=None, ignore_discard=False, ignore_expires=False):
        nonlocal load_calls
        load_calls += 1
        return real_load(self, filename, ignore_discard=ignore_discard, ignore_expires=ignore_expires)

    monkeypatch.setattr(ytdlp.MozillaCookieJar, "load", spy_load)
    first = ytdlp._load_youtube_cookies(str(cfile))
    second = ytdlp._load_youtube_cookies(str(cfile))
    assert load_calls == 1
    assert first[0].value == "one" and second[0].value == "one"
    assert first[0] is not second[0]
    first[0].value = "mutated"
    assert ytdlp._load_youtube_cookies(str(cfile))[0].value == "one"

    cfile.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\ttwo_longer\n", encoding="utf-8")
    third = ytdlp._load_youtube_cookies(str(cfile))
    assert load_calls == 2
    assert third[0].value == "two_longer"


async def test_ym_and_fkcensor_buffer_writes_off_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"ID3\x04\x00" + b"a" * (600 * 1024)
    written_sizes: list[int] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "write" and args and isinstance(args[0], (bytes, bytearray)):
            written_sizes.append(len(args[0]))
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)

    with respx.mock:
        respx.get("https://storage.yandex.net/file.mp3").mock(
            return_value=httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})
        )
        ym_client = ym.YandexMusic()
        ym_dest = tmp_path / "ym.mp3"
        try:
            assert await ym_client.download("https://storage.yandex.net/file.mp3", ym_dest) == len(payload)
            assert ym_dest.stat().st_size == len(payload)
            assert written_sizes and written_sizes[0] >= 512 * 1024
        finally:
            await ym.aclose()

        written_sizes.clear()
        respx.get("https://raw.githubusercontent.com/example/1.mp3").mock(
            return_value=httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})
        )
        fk = fkcensor.FkCensorProvider()
        try:
            cand = Candidate(
                provider="fkcensor",
                provider_id="1",
                artist="A",
                title="B",
                page_url="https://music.yandex.ru/track/1",
                download_url="https://raw.githubusercontent.com/example/1.mp3",
            )
            out = await fk.fetch(cand, tmp_path)
            assert out.stat().st_size == len(payload)
            assert written_sizes and written_sizes[0] >= 512 * 1024
        finally:
            await fk.aclose()

    assert yandex.GAP_S == 0.8
    assert yandex.YandexProvider()._gap.interval == pytest.approx(0.8)


# --------------------------------------------------------------------------- Opt 5: hedged fast-provider search


class _StubProvider:
    def __init__(self, name: str) -> None:
        self.name = name

    async def search(self, q: TrackQuery, limit: int = 10) -> list[Candidate]:
        return []

    async def enrich(self, c: Candidate) -> Candidate:
        return c

    async def fetch(self, c: Candidate, dest_dir: Path, on_progress: ProgressCb | None = None) -> Path:
        raise NotImplementedError

    async def stream(self, c: Candidate) -> StreamSource:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


async def test_hedged_search_starts_next_fast_provider_and_never_heavy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloads, "HEDGE_DELAY_S", 0.05)
    monkeypatch.setattr(downloads, "update_item", lambda *_a, **_kw: asyncio.sleep(0))
    started: list[str] = []
    release_first = asyncio.Event()

    async def fake_search_provider(p: Provider, _q: TrackQuery, _item_id: int) -> tuple[list[Candidate], str | None]:
        started.append(p.name)
        if p.name == "yandex":
            await release_first.wait()
            return [], "yandex timeout"
        if p.name == "hitmoz":
            return [Candidate(provider="hitmoz", provider_id="7", artist="A", title="B", page_url="https://x/7")], None
        if p.name == "ytdlp":
            await release_first.wait()
            return [], None
        return [], None

    monkeypatch.setattr(downloads, "search_provider", fake_search_provider)
    q = TrackQuery(artist="A", title="B")
    states: dict = {}
    hedged: dict = {}
    lock = asyncio.Lock()
    providers: list[Provider] = [_StubProvider("yandex"), _StubProvider("hitmoz"), _StubProvider("ytdlp")]

    task0 = asyncio.create_task(downloads._search_with_hedge(providers, 0, q, 1, states, hedged, lock))
    await asyncio.sleep(0.12)
    assert started == ["yandex", "hitmoz"]
    assert "hitmoz" in hedged
    release_first.set()
    cands0, err0 = await task0
    assert cands0 == [] and err0 == "yandex timeout"

    cands1, err1 = await downloads._search_with_hedge(providers, 1, q, 1, states, hedged, lock)
    assert err1 is None and len(cands1) == 1 and started == ["yandex", "hitmoz"]

    # Heavy provider after fast provider must never start speculatively.
    started.clear()
    release_first.clear()
    providers_heavy: list[Provider] = [_StubProvider("hitmoz"), _StubProvider("ytdlp")]

    async def slow_hitmoz(p, _q: TrackQuery, _item_id: int) -> tuple[list[Candidate], str | None]:
        started.append(p.name)
        await asyncio.sleep(0.1)
        return [], None

    monkeypatch.setattr(downloads, "search_provider", slow_hitmoz)
    await downloads._search_with_hedge(providers_heavy, 0, q, 1, {}, {}, lock)
    assert started == ["hitmoz"]
