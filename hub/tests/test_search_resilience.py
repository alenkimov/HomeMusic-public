"""Catalog search resilience when one external catalog service fails with an ExternalError (e.g. Apple Music 429)."""

from __future__ import annotations

from app import search
from app.catalog.apple_catalog import AppleMusicError
from app.catalog.models import CatalogTrack, SearchResults
from app.db import session_scope
from app.models.accounts import User
from app.search_schemas import SearchOut
from app.services import svc
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3


class _FailingApple:
    async def search(self, q: str, *, limit: int = 12) -> SearchResults:
        raise AppleMusicError("Apple Music HTTP 429")


class _AliveSpotify:
    async def search(self, q: str, *, limit: int = 25) -> SearchResults:
        return SearchResults(tracks=[
            CatalogTrack(ref="sp:alive1", source="sp", id="alive1", title="Alive Song", artist="Test Artist",
                         artists=["Test Artist"], duration_s=180),
        ])


async def test_catalog_search_survives_apple_music_429(env, monkeypatch) -> None:
    events: list[tuple[str, object]] = []

    async def fake_lib(q: str, user: User) -> SearchOut:
        return SearchOut()

    monkeypatch.setattr(search, "_library_results", fake_lib)
    monkeypatch.setattr(svc, "apple", _FailingApple())
    monkeypatch.setattr(svc, "spotify", _AliveSpotify())
    monkeypatch.setattr(svc, "yandex", None)
    monkeypatch.setattr(svc, "musicbrainz", None)
    monkeypatch.setattr(svc, "hitmoz_catalog", None)

    async with session_scope() as s:
        user = await s.get(User, 1)
        assert user is not None
        out = await search.catalog_search("alive", user, s, emit=lambda kind, data: events.append((kind, data)))

    assert any(t.title == "Alive Song" for t in out.tracks)
    assert ("source", {"service": "applemusic", "state": "error"}) in events
