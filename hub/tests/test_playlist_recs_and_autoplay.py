"""Playlist bottom recommendations (`app.mixes.playlist_recs`) and continuous multi-seed autoplay (`app.mixes.wave`)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import respx
from sqlalchemy import select

from app import db, listen, playlists
from app.catalog.models import CatalogNotFound, CatalogTrack
from app.library import catalog_tracks
from app.main import create_app
from app.matching.normalize import fingerprint
from app.mixes import build, candidates, context_seed, playlist_recs, wave, wave_picking, wave_state
from app.models.downloads import DownloadItem
from app.models.mixes import SmartHidden
from app.models.playlists import PlaylistItem
from app.models.plays import PlayEvent
from app.services import svc
from tests.support import FakeDeezer, app_client, filed_track
from tests.test_mixes import ND, user_id


class _MapDeezer(FakeDeezer):
    """FakeDeezer serving an arbitrary dict of tracks by catalog id."""

    def __init__(self, tracks: dict[str, CatalogTrack]) -> None:
        super().__init__()
        self._tracks = tracks

    async def get_track(self, id_: str) -> CatalogTrack:
        if str(id_) in self._tracks:
            return self._tracks[str(id_)]
        raise CatalogNotFound(f"track/{id_}")


def _tr(n: int, artist: str | None = None, *, title: str | None = None) -> CatalogTrack:
    a = artist or f"Артист {n}"
    return CatalogTrack(
        ref=f"dz:{n}", source="dz", id=str(n), title=title or f"Песня {n}",
        artist=a, artists=[a], artist_ref=f"dz:a-{n}", duration_s=200,
        cover_url=f"https://cover/{n}.jpg",
    )


async def _async_empty_sim(
    _seed_keys: Sequence[str], candidate_keys: Sequence[str], **_kw: object,
) -> tuple[dict[str, float], set[str], None]:
    return {}, set(candidate_keys), None


@pytest.fixture
async def rec_env(hub_env: Path, monkeypatch: pytest.MonkeyPatch):
    prefetched: list[list[str]] = []
    monkeypatch.setattr("app.listen.ahead.prefetch", lambda _uid, refs: prefetched.append(list(refs)) or len(refs))
    monkeypatch.setattr(listen, "warm_light", lambda _refs: None)
    nd = ND()
    app = create_app()
    async with app.router.lifespan_context(app):
        with respx.mock(assert_all_called=False) as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd.handler)
            async with app_client(app) as client:
                yield {"client": client, "nd": nd, "admin": await user_id("admin"), "prefetched": prefetched}


async def test_playlist_recommendations_empty_nonempty_refresh_add_and_hide(
    rec_env: dict[str, object], monkeypatch: pytest.MonkeyPatch,
) -> None:
    playlist_recs.reset_cache()
    pool_tracks = [_tr(100 + i, f"Автор {i}") for i in range(18)]
    svc.deezer = _MapDeezer({t.id: t for t in pool_tracks})

    async def fake_run(_gens: dict[str, build.Gen]) -> list[build.GenResult]:
        return [build.GenResult("ytm_radio", tracks=list(pool_tracks))]

    monkeypatch.setattr(build, "run_generators", fake_run)
    monkeypatch.setattr(context_seed, "context_similarity", _async_empty_sim)

    client = rec_env["client"]
    uid = rec_env["admin"]
    assert isinstance(uid, int)

    # 1. Empty playlist: must return empty recommendations without calling generators.
    empty_pl = (await client.post("/api/playlists", json={"name": "Пустой"})).json()
    r_empty = await client.get(f"/api/playlists/{empty_pl['id']}/recommendations")
    assert r_empty.status_code == 200, r_empty.text
    assert r_empty.json() == {"tracks": [], "has_more": False}

    # 2. Seed a track into the playlist; now recommendations appear.
    async with db.session_scope() as s:
        seed_track = await catalog_tracks.of_catalog(s, _tr(1, "Кино", title="Звезда"), user_id=uid)
        p = await playlists.own(s, uid, int(empty_pl["id"]))
        assert p is not None
        await playlists.add(s, p, [seed_track.id])

    r1 = await client.get(f"/api/playlists/{empty_pl['id']}/recommendations?limit=5")
    assert r1.status_code == 200, r1.text
    first_batch = r1.json()
    first_refs = [t["ref"] for t in first_batch["tracks"]]
    assert len(first_refs) == 5
    assert first_batch["has_more"] is True
    assert "dz:1" not in first_refs

    # 3. Refresh returns a visibly new batch without repeating the first batch.
    r2 = await client.get(
        f"/api/playlists/{empty_pl['id']}/recommendations",
        params={"limit": 5, "refresh": "true", "exclude": first_refs},
    )
    assert r2.status_code == 200, r2.text
    second_refs = [t["ref"] for t in r2.json()["tracks"]]
    assert len(second_refs) == 5
    assert set(first_refs).isdisjoint(second_refs)

    # 4. Add a catalog-only recommendation directly into the playlist (no file download needed).
    pick_ref = first_refs[0]
    r_add = await client.post(
        f"/api/playlists/{empty_pl['id']}/recommendations/add",
        json={"ref": pick_ref},
    )
    assert r_add.status_code == 200, r_add.text
    added_body = r_add.json()
    assert added_body["added"] is True
    async with db.session_scope() as s:
        items = list((await s.scalars(
            select(PlaylistItem.track_id).where(PlaylistItem.playlist_id == int(empty_pl["id"]))
        )).all())
        assert added_body["track_id"] in items

    # 5. Hide another recommendation and ensure it stays excluded.
    hide_track = first_batch["tracks"][1]
    r_hide = await client.post(
        f"/api/playlists/{empty_pl['id']}/recommendations/hide",
        json={"ref": hide_track["ref"], "artist": hide_track["artist"], "title": hide_track["title"]},
    )
    assert r_hide.status_code == 200, r_hide.text
    async with db.session_scope() as s:
        hidden_rows = list((await s.scalars(select(SmartHidden.ref).where(
            SmartHidden.user_id == uid, SmartHidden.context == f"playlist:{empty_pl['id']}",
        ))).all())
        assert hide_track["ref"] in hidden_rows

    playlist_recs.reset_cache()
    r3 = await client.get(f"/api/playlists/{empty_pl['id']}/recommendations?limit=20")
    refs_after = {t["ref"] for t in r3.json()["tracks"]}
    assert pick_ref not in refs_after
    assert hide_track["ref"] not in refs_after


async def test_continuous_autoplay_multi_seed_excludes_list_and_never_downloads(
    rec_env: dict[str, object], monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_a = _tr(10, "Сид А", title="Финиш А")
    seed_b = _tr(11, "Сид Б", title="Финиш Б")
    rec_tracks = [_tr(200 + i, f"Похожий {i}") for i in range(10)]
    svc.deezer = _MapDeezer({t.id: t for t in [seed_a, seed_b, *rec_tracks]})

    async def fake_run(_gens: dict[str, build.Gen]) -> list[build.GenResult]:
        # Intentionally include seed_a in generator output to verify exclusion.
        return [build.GenResult("ytm_radio", tracks=[seed_a, *rec_tracks])]

    monkeypatch.setattr(build, "run_generators", fake_run)
    monkeypatch.setattr(context_seed, "context_similarity", _async_empty_sim)

    client = rec_env["client"]
    uid = rec_env["admin"]
    assert isinstance(uid, int)

    async with db.session_scope() as s:
        lib_song = filed_track(
            path="seed.mp3", nd_song_id="nd-seed", artist="Сид А", title="Финиш А",
            fingerprint=fingerprint("Сид А", "Финиш А"),
        )
        s.add(lib_song)
        await s.flush()

    res = await client.post("/api/wave/start", json={
        "seed": {
            "tracks": ["nd:nd-seed", seed_b.ref],
            "exclude": ["nd:nd-seed", seed_a.ref, seed_b.ref],
            "title": "Похожие на «Вечер»",
        },
        "autoplay": True,
        "origin": "autoplay",
        "client": "pwa",
    })
    assert res.status_code == 200, res.text
    body = res.json()
    sid = body["session_id"]
    assert body["title"] == "Похожие на «Вечер»"
    handed_refs = [t["ref"] for t in body["tracks"]]
    assert len(handed_refs) == 5
    assert seed_a.ref not in handed_refs
    assert seed_b.ref not in handed_refs

    # Clear in-memory runtime to verify reload from DB preserves download_finished=False & event_prefix="continuous".
    await wave.reset()

    finished_ref = handed_refs[0]
    nxt = await client.post(f"/api/wave/{sid}/next", json={
        "played": [{
            "event_id": str(uuid.uuid4()),
            "ts": datetime.now(UTC).isoformat(),
            "kind": "finish",
            "ref": finished_ref,
            "position_s": 200,
            "duration_s": 200,
            "client": "pwa",
        }],
        "queued": handed_refs[1:],
    })
    assert nxt.status_code == 200, nxt.text
    assert len(nxt.json()["tracks"]) == 5

    async with db.session_scope() as s:
        # Event stored under continuous:<sid> context.
        events = list((await s.scalars(select(PlayEvent).where(PlayEvent.user_id == uid))).all())
        assert any(e.context == f"continuous:{sid}" and e.ref == finished_ref for e in events)
        # Variant A: finished autoplay tracks MUST NEVER trigger automatic background downloads!
        downloads = list((await s.scalars(select(DownloadItem).where(DownloadItem.user_id == uid))).all())
        assert downloads == []


def test_mmr_select_balances_relevance_and_diversity() -> None:
    c1 = candidates.Cand(track=_tr(1, "Артист A"), gens={"ytm_radio": 0}, score=2.0)
    c2 = candidates.Cand(track=_tr(2, "Артист B"), gens={"ytm_radio": 1}, score=1.95)
    c3 = candidates.Cand(track=_tr(3, "Артист C"), gens={"ytm_radio": 2}, score=1.90)
    scores = {c1.track.ref: 2.0, c2.track.ref: 1.95, c3.track.ref: 1.90}
    # c2 is sonically identical to c1, while c3 is orthogonal -> MMR picks c3 before c2.
    vectors = {c1.key: [1.0, 0.0], c2.key: [1.0, 0.0], c3.key: [0.0, 1.0]}

    picked = context_seed.mmr_select([c1, c2, c3], scores, vectors, limit=2, max_per_artist=2)
    assert [c.track.ref for c in picked] == [c1.track.ref, c3.track.ref]


def test_wave_value_applies_context_psim_boost() -> None:
    st = wave_state.State()
    c_fit = candidates.Cand(track=_tr(1, "Подходящий"), gens={"ytm_radio": 0}, score=1.0)
    c_off = candidates.Cand(track=_tr(2, "Чужой"), gens={"ytm_radio": 0}, score=1.2)
    st.context_psim = {c_fit.key: 0.9, c_off.key: 0.0}

    assert wave_picking.value(c_fit, st, {}, None, None) > wave_picking.value(c_off, st, {}, None, None)
