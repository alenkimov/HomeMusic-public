"""Provider file search: title relevance filtering, append-only streaming order, and ProviderError isolation."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from app import search as search_domain
from app.providers.base import Candidate, ProviderError, TrackQuery
from app.search_schemas import ProviderSearchOut
from app.services import svc


@pytest.fixture(autouse=True)
def _stub_remember_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_domain.state, "remember_files", AsyncMock())


class _StubProvider:
    def __init__(self, name: str, items: list[Candidate] | Exception, gate: asyncio.Event | None = None):
        self.name = name
        self._items = items
        self._gate = gate

    async def search(self, q: TrackQuery, limit: int = 15) -> list[Candidate]:
        if self._gate is not None:
            await self._gate.wait()
        if isinstance(self._items, Exception):
            raise self._items
        return self._items[:limit]


def _cand(provider: str, pid: str, artist: str, title: str, *, extra: dict[str, object] | None = None) -> Candidate:
    return Candidate(
        provider=provider,
        provider_id=pid,
        artist=artist,
        title=title,
        page_url=f"https://{provider}.test/{pid}",
        extra=extra or {},
    )


async def test_provider_results_drops_unrelated_same_artist_and_raw_garbage(monkeypatch: pytest.MonkeyPatch):
    hm = _StubProvider(
        "hitmos_fm",
        [
            _cand("hitmos_fm", "g1", "Nю", "Жить жизнь"),
            _cand("hitmos_fm", "g2", "Zen", "Скучно Жить"),
            _cand("hitmos_fm", "g3", "Мари Краймбрери", "Океан"),
        ],
    )
    ym = _StubProvider(
        "yandex",
        [
            _cand("yandex", "ok1", "ЛСП, Oxxxymiron", "Мне скучно жить"),
            _cand("yandex", "bad1", "ЛСП", "Дружить"),
            _cand("yandex", "bad2", "ЛСП", "Конец света"),
            _cand("yandex", "bad3", "ЛСП", "Тело"),
        ],
    )
    monkeypatch.setattr(svc, "providers", {"hitmos_fm": hm, "yandex": ym})

    events: list[tuple[str, object]] = []
    res = await search_domain.provider_results(
        "ЛСП - Мне скучно жить",
        ["hitmos_fm", "yandex"],
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    assert [(c.provider, c.provider_id) for c in res.candidates] == [("yandex", "ok1")]
    states = {
        payload["service"]: payload["state"]
        for kind, payload in events
        if kind == "source" and isinstance(payload, dict)
    }
    assert states == {"hitmos_fm": "empty", "yandex": "ready"}


async def test_provider_results_keeps_channel_reupload_and_transliterated_artist(monkeypatch: pytest.MonkeyPatch):
    reup = _StubProvider(
        "yt_reupload",
        [
            _cand("yt_reupload", "r1", "ArchiveChannel", "ЛСП - Мне скучно жить (без цензуры)"),
            _cand("yt_reupload", "r2", "OtherGuy", "Мне скучно жить"),
        ],
    )
    ym = _StubProvider("yandex", [_cand("yandex", "y1", "Оксимирон", "Горгород")])
    monkeypatch.setattr(svc, "providers", {"yt_reupload": reup, "yandex": ym})

    res1 = await search_domain.provider_results("ЛСП - Мне скучно жить", ["yt_reupload"])
    assert [c.provider_id for c in res1.candidates] == ["r1"]

    res2 = await search_domain.provider_results("Oxxxymiron - Горгород", ["yandex"])
    assert [c.provider_id for c in res2.candidates] == ["y1"]


async def test_provider_results_streaming_appends_slow_provider_without_prepending(monkeypatch: pytest.MonkeyPatch):
    slow_gate = asyncio.Event()
    slow_first = _StubProvider("hitmoz", [_cand("hitmoz", "h1", "Кино", "Группа крови")], gate=slow_gate)
    fast_last = _StubProvider("yandex", [_cand("yandex", "y1", "Кино", "Группа крови")])
    monkeypatch.setattr(svc, "providers", {"hitmoz": slow_first, "yandex": fast_last})

    partials: list[list[tuple[str, str]]] = []

    def emit(kind: str, payload: object) -> None:
        if kind == "partial" and isinstance(payload, ProviderSearchOut):
            partials.append([(c.provider, c.provider_id) for c in payload.candidates])
            slow_gate.set()

    res = await search_domain.provider_results("Кино - Группа крови", ["hitmoz", "yandex"], emit=emit)

    assert partials == [[("yandex", "y1")]]
    # Fast provider stays first; slow provider appends below instead of shifting existing rows down.
    assert [(c.provider, c.provider_id) for c in res.candidates] == [("yandex", "y1"), ("hitmoz", "h1")]


async def test_provider_results_isolates_provider_error_and_preserves_free_text(monkeypatch: pytest.MonkeyPatch):
    broken = _StubProvider("ytdlp", ProviderError("yt-dlp reset"))
    ok = _StubProvider(
        "yandex",
        [
            _cand("yandex", "y1", "ЛСП", "Дружить"),
            _cand("yandex", "y2", "ЛСП", "Мне скучно жить"),
        ],
    )
    monkeypatch.setattr(svc, "providers", {"ytdlp": broken, "yandex": ok})

    events: list[tuple[str, object]] = []
    res = await search_domain.provider_results(
        "ЛСП - Мне скучно жить",
        ["ytdlp", "yandex"],
        emit=lambda kind, payload: events.append((kind, payload)),
    )
    assert [c.provider_id for c in res.candidates] == ["y2"]
    assert len(res.errors) == 1 and "ytdlp" in res.errors[0]
    assert ("source", {"service": "ytdlp", "state": "error"}) in events

    # Free-text query (no " - ") keeps all raw results in provider order.
    free = await search_domain.provider_results("ЛСП", ["yandex"])
    assert [c.provider_id for c in free.candidates] == ["y1", "y2"]
