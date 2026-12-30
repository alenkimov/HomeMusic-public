"""Wave 1 optimizations: MMR diversity in wave_picking, album spacing, sumprod speedups, and friend collab signals."""

from __future__ import annotations

from datetime import datetime

import pytest

from app import social
from app.catalog.models import CatalogTrack
from app.mixes import build_order, candidates, wave_picking, wave_state
from app.mixes.taste import Profile

NOW = datetime(2026, 12, 30, 12, 0)


def _cand(n: int, artist: str, *, album: str | None = None, score: float = 1.0,
          library_track_id: int | None = None) -> candidates.Cand:
    t = CatalogTrack(
        ref=f"dz:{n}",
        source="dz",
        id=str(n),
        title=f"Track {n}",
        artist=artist,
        artists=[artist],
        album_title=album or f"Album {n}",
        duration_s=200,
    )
    return candidates.Cand(track=t, gens={"ytm_radio": 0}, score=score, library_track_id=library_track_id)


def test_cos_matches_dot_product_with_sumprod() -> None:
    assert build_order._cos([1.0, 2.0, -0.5], [0.5, -1.0, 4.0]) == pytest.approx(-3.5)
    assert build_order._cos([], [1.0]) == 0.0
    assert build_order._cos(None, [1.0]) == 0.0


def test_wave_pick_uses_mmr_to_avoid_sonically_identical_streaks() -> None:
    played = _cand(99, "Seed Artist")
    c_twin = _cand(1, "Artist B", score=1.95)
    c_fresh = _cand(2, "Artist C", score=1.90)
    st = wave_state.State()
    st.played.append(wave_picking._as_played(played))
    st.pool = {c_twin.track.ref: c_twin, c_fresh.track.ref: c_fresh}

    vectors = {
        played.key: [1.0, 0.0, 0.0],
        c_twin.key: [1.0, 0.0, 0.0],  # sonically identical to just-played track
        c_fresh.key: [0.0, 1.0, 0.0],  # orthogonal sound
    }
    picked = wave_picking.pick(st, Profile(user_id=1, now=NOW), "discover", vectors, n=2)
    assert [c.track.ref for c in picked] == ["dz:2", "dz:1"]


def test_wave_pick_spaces_same_album_tracks_when_alternatives_exist() -> None:
    c1 = _cand(1, "Artist A", album="Same Album", score=5.0)
    c2 = _cand(2, "Artist B", album="Same Album", score=4.9)
    c3 = _cand(3, "Artist C", album="Other Album", score=4.5)
    st = wave_state.State()
    st.pool = {c.track.ref: c for c in (c1, c2, c3)}

    picked = wave_picking.pick(st, Profile(user_id=1, now=NOW), "discover", {}, n=3)
    assert [c.track.ref for c in picked[:2]] == ["dz:1", "dz:3"]


def test_wave_pick_applies_collab_scores_boost() -> None:
    c1 = _cand(1, "Artist A", score=1.0, library_track_id=101)
    c2 = _cand(2, "Artist B", score=1.15, library_track_id=102)
    st = wave_state.State()
    st.pool = {c1.track.ref: c1, c2.track.ref: c2}

    # Without collab boost, c2 (1.15) beats c1 (1.0). With strong friend boost on 101, c1 wins.
    picked = wave_picking.pick(
        st, Profile(user_id=1, now=NOW), "discover", {}, n=2, collab_scores={101: 1.0},
    )
    assert [c.track.ref for c in picked] == ["dz:1", "dz:2"]


async def test_load_collab_scores_respects_similarity_and_privacy(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    me = social.UserTaste(user_id=1, track_weights={1: 2.0, 2: 2.0, 3: 2.0}, artist_weights={10: 5.0})
    friend_pub = social.UserTaste(
        user_id=2, track_weights={1: 2.0, 2: 2.0, 3: 2.0, 42: 3.0}, artist_weights={10: 5.0},
    )
    friend_priv = social.UserTaste(
        user_id=3, track_weights={1: 2.0, 2: 2.0, 3: 2.0, 99: 4.0}, artist_weights={10: 5.0},
    )
    snap = social.TasteSnapshot(
        loaded_at=0.0,
        users={1: me, 2: friend_pub, 3: friend_priv},
        artist_names={10: "Кино"},
        track_primary_artist={1: 10, 2: 10, 3: 10, 42: 10, 99: 10},
    )

    async def fake_users(_s):
        return [
            SimpleNamespace(id=1, show_stats=True),
            SimpleNamespace(id=2, show_stats=True),
            SimpleNamespace(id=3, show_stats=False),
        ]

    async def fake_snap(_s):
        return snap

    monkeypatch.setattr(social, "all_users", fake_users)
    monkeypatch.setattr(social, "load_all_tastes", fake_snap)

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(wave_picking, "session_scope", lambda: _DummySession())

    boosts = await wave_picking._load_collab_scores(1)
    assert 42 in boosts and boosts[42] > 0.0
    assert 99 not in boosts
    assert 1 not in boosts
