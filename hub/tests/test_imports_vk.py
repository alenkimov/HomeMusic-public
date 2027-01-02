"""Regression tests for VK Music import pagination across partial and empty pages."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.imports.sources import vk


def _audio(owner_id: int, track_id: int) -> dict[str, object]:
    return {
        "id": track_id,
        "owner_id": owner_id,
        "title": f"Track {track_id}",
        "artist": "Artist",
        "duration": 180,
    }


@respx.mock
async def test_vk_fetches_full_1447_library_with_partial_and_empty_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vk, "PAGE", 100)
    monkeypatch.setattr(vk, "PAUSE_S", 0)
    respx.get(vk.API + "users.get").mock(
        return_value=httpx.Response(200, json={"response": [{"id": 42, "first_name": "Тест"}]})
    )
    respx.get(vk.API + "audio.getPlaylists").mock(
        return_value=httpx.Response(200, json={"response": {"count": 0, "items": []}})
    )

    page_sizes = [100, 97, 98, 0, 89, 100, 95, 99, 0, 91, 96, 100, 94, 98, 47]
    assert len(page_sizes) == 15
    expected_total = sum(page_sizes)
    offsets_seen: list[int] = []
    next_id = 1
    pages: dict[int, list[dict[str, object]]] = {}
    for idx, size in enumerate(page_sizes):
        pages[idx * 100] = [_audio(42, next_id + k) for k in range(size)]
        next_id += size

    def audio_get(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        offsets_seen.append(offset)
        return httpx.Response(200, json={"response": {"count": 1447, "items": pages.get(offset, [])}})

    respx.get(vk.API + "audio.get").mock(side_effect=audio_get)

    snap = await vk.fetch("tok")
    assert offsets_seen == [i * 100 for i in range(15)]
    assert len(snap.collections) == 1
    assert len(snap.collections[0].items) == expected_total


@respx.mock
async def test_vk_stops_after_three_consecutive_empty_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vk, "PAGE", 100)
    monkeypatch.setattr(vk, "PAUSE_S", 0)
    respx.get(vk.API + "users.get").mock(
        return_value=httpx.Response(200, json={"response": [{"id": 42}]})
    )
    respx.get(vk.API + "audio.getPlaylists").mock(
        return_value=httpx.Response(200, json={"response": {"count": 0, "items": []}})
    )

    offsets_seen: list[int] = []

    def audio_get(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        offsets_seen.append(offset)
        items = [_audio(42, 1)] if offset == 0 else []
        return httpx.Response(200, json={"response": {"count": 1447, "items": items}})

    respx.get(vk.API + "audio.get").mock(side_effect=audio_get)

    snap = await vk.fetch("tok")
    assert offsets_seen == [0, 100, 200, 300]
    assert len(snap.collections[0].items) == 1


@respx.mock
async def test_vk_playlists_paginate_through_partial_and_empty_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vk, "PAGE", 100)
    monkeypatch.setattr(vk, "PAUSE_S", 0)
    respx.get(vk.API + "users.get").mock(
        return_value=httpx.Response(200, json={"response": [{"id": 42}]})
    )

    def audio_get(request: httpx.Request) -> httpx.Response:
        if "album_id" not in request.url.params:
            return httpx.Response(200, json={"response": {"count": 0, "items": []}})
        aid = int(request.url.params["album_id"])
        return httpx.Response(200, json={"response": {"count": 1, "items": [_audio(42, aid)]}})

    respx.get(vk.API + "audio.get").mock(side_effect=audio_get)

    pl_sizes = [95, 0, 92, 60]
    pl_offsets: list[int] = []
    pl_pages: dict[int, list[dict[str, object]]] = {}
    pid = 1
    for idx, size in enumerate(pl_sizes):
        pl_pages[idx * 100] = [{"id": pid + k, "owner_id": 42, "title": f"PL {pid + k}"} for k in range(size)]
        pid += size

    def get_playlists(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        pl_offsets.append(offset)
        return httpx.Response(200, json={"response": {"count": 350, "items": pl_pages.get(offset, [])}})

    respx.get(vk.API + "audio.getPlaylists").mock(side_effect=get_playlists)

    snap = await vk.fetch("tok")
    assert pl_offsets == [0, 100, 200, 300]
    assert len(snap.collections) == 1 + sum(pl_sizes)


@respx.mock
async def test_vk_zero_or_omitted_count_stops_on_short_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vk, "PAGE", 100)
    monkeypatch.setattr(vk, "PAUSE_S", 0)
    respx.get(vk.API + "users.get").mock(
        return_value=httpx.Response(200, json={"response": [{"id": 42}]})
    )
    respx.get(vk.API + "audio.getPlaylists").mock(
        return_value=httpx.Response(200, json={"response": {"items": []}})
    )

    offsets_seen: list[int] = []

    def audio_get(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        offsets_seen.append(offset)
        count = 100 if offset == 0 else 12
        items = [_audio(42, offset + k + 1) for k in range(count)]
        return httpx.Response(200, json={"response": {"items": items}})

    respx.get(vk.API + "audio.get").mock(side_effect=audio_get)

    snap = await vk.fetch("tok")
    assert offsets_seen == [0, 100]
    assert len(snap.collections[0].items) == 112
