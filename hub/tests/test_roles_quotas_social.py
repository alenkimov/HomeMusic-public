"""Unit tests for roles, Telegram-style moderator permissions, quotas, compatibility, and 2D taste map MDS."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.permissions import (
    ALL_PERMS,
    DEFAULT_MODERATOR_PERMS,
    effective_permissions,
    effective_role,
    has_any_perm,
    has_perm,
    sanitize_permissions,
)
from app.quotas import limits_for
from app.social import (
    UserTaste,
    compute_compatibility,
    online_status,
    verdict_for,
)
from app.social_map import (
    genre_anchors_for_map,
    mds_2d,
)


def _user(
    *,
    id: int = 1,
    username: str = "u",
    role: str = "user",
    is_admin: bool = False,
    permissions: list[str] | None = None,
    last_seen_at: datetime | None = None,
    show_online: bool = True,
    quota_tracks: int | None = None,
    quota_download_gb: float | None = None,
    quota_upload_gb: float | None = None,
    quota_upload_files: int | None = None,
):
    return SimpleNamespace(
        id=id,
        username=username,
        role=role,
        is_admin=is_admin,
        permissions=permissions,
        last_seen_at=last_seen_at,
        show_online=show_online,
        quota_tracks=quota_tracks,
        quota_download_gb=quota_download_gb,
        quota_upload_gb=quota_upload_gb,
        quota_upload_files=quota_upload_files,
    )


def test_role_and_permissions():
    admin = _user(id=1, role="admin", is_admin=True)
    assert effective_role(admin) == "admin"
    for p in ALL_PERMS:
        assert has_perm(admin, p)

    # Legacy is_admin=True with default role="user" still resolves to admin
    legacy_admin = _user(id=2, role="user", is_admin=True)
    assert effective_role(legacy_admin) == "admin"
    assert has_perm(legacy_admin, "delete_files")

    # Regular user has zero staff permissions even if stale list exists
    regular = _user(id=3, role="user", permissions=["edit_metadata"])
    assert effective_role(regular) == "user"
    assert not has_perm(regular, "edit_metadata")
    assert not has_any_perm(regular, "manage_files", "manage_tidy")

    # Default moderator perms have delete_files & invite_users OFF, other 6 ON
    assert "manage_files" in DEFAULT_MODERATOR_PERMS
    assert "edit_lyrics" in DEFAULT_MODERATOR_PERMS
    assert "delete_files" not in DEFAULT_MODERATOR_PERMS
    assert "invite_users" not in DEFAULT_MODERATOR_PERMS

    mod_default = _user(id=4, role="moderator", permissions=list(DEFAULT_MODERATOR_PERMS))
    assert effective_role(mod_default) == "moderator"
    assert effective_permissions(mod_default) == DEFAULT_MODERATOR_PERMS
    assert has_perm(mod_default, "manage_files")
    assert not has_perm(mod_default, "delete_files")
    assert not has_perm(mod_default, "invite_users")

    # Moderator with explicit subset + unknown key filtered out
    clean = sanitize_permissions(["edit_lyrics", "unknown_key"])
    assert clean == ["edit_lyrics"]
    mod_custom = _user(id=5, role="moderator", permissions=clean)
    assert has_perm(mod_custom, "edit_lyrics")
    assert not has_perm(mod_custom, "manage_files")


def test_quotas_limits_and_overrides():
    u = _user(role="user")
    lim_u = limits_for(u)
    assert lim_u.tracks == 15_000
    assert lim_u.download_gb == 30.0
    assert lim_u.upload_gb == 2.0
    assert lim_u.upload_files == 200

    mod = _user(role="moderator")
    lim_m = limits_for(mod)
    assert lim_m.tracks == 0  # unlimited
    assert lim_m.download_gb == 60.0

    admin = _user(role="admin", is_admin=True)
    lim_a = limits_for(admin)
    assert lim_a.tracks == 0 and lim_a.download_gb == 0.0 and lim_a.upload_gb == 0.0 and lim_a.upload_files == 0

    # Override 0 disables a limit for a regular user
    u_over = _user(role="user", quota_tracks=0, quota_download_gb=100.0)
    lim_o = limits_for(u_over)
    assert lim_o.tracks == 0
    assert lim_o.download_gb == 100.0


def test_online_status_privacy():
    now = datetime(2026, 12, 17, 12, 0, 0)
    viewer = _user(id=10, role="user")
    admin = _user(id=1, role="admin", is_admin=True)

    active_user = _user(id=20, last_seen_at=now - timedelta(minutes=10), show_online=True)
    is_on, _, label = online_status(active_user, viewer, active_ids={20}, now=now)
    assert is_on is True
    assert label == "в сети"

    # Hidden online status returns neutral label to regular users, exact status to admin & self
    hidden_user = _user(id=21, last_seen_at=now - timedelta(minutes=5), show_online=False)
    is_on_v, seen_v, label_v = online_status(hidden_user, viewer, active_ids={21}, now=now)
    assert is_on_v is False
    assert seen_v is None
    assert label_v == "был(а) недавно"

    is_on_a, _, label_a = online_status(hidden_user, admin, active_ids={21}, now=now)
    assert is_on_a is True
    assert label_a == "в сети"


def test_taste_compatibility_and_discover():
    a = UserTaste(
        user_id=1,
        track_weights={1: 2.0, 2: 2.0, 3: 2.0, 4: 1.5},
        liked_tracks={1, 2, 3},
        artist_weights={10: 4.0, 20: 3.5},
        vibe_weights={"genre:rock": 5.0, "mood:dark": 3.0},
        genre_weights={"Rock": 5.0, "rock": 1.5, "Indie": 2.0},
    )
    b = UserTaste(
        user_id=2,
        track_weights={1: 2.0, 2: 2.0, 5: 3.0, 6: 2.5, 7: 2.0, 8: 2.0},
        liked_tracks={1, 5, 6, 7},
        artist_weights={10: 4.0, 30: 5.0},
        vibe_weights={"genre:rock": 4.0, "mood:dark": 2.0, "genre:electronic": 3.0},
        genre_weights={"rock": 4.0, "Electronic": 3.0},
    )
    primary_artist = {1: 10, 2: 10, 3: 20, 4: 20, 5: 30, 6: 30, 7: 30, 8: 40}
    comp = compute_compatibility(a, b, primary_artist)
    assert comp.score_pct is not None
    assert 35 <= comp.score_pct <= 95
    assert comp.shared_artist_ids == [10]
    assert comp.my_only_artist_ids == [20]
    assert comp.their_only_artist_ids == [30]
    assert comp.shared_genres == ["Rock"]
    assert comp.my_only_genres == ["Indie"]
    assert comp.their_only_genres == ["Electronic"]
    assert set(comp.shared_track_ids) == {1, 2}
    # Discover excludes already heard tracks (1,2) and caps max 2 tracks from artist 30
    assert all(tid not in a.track_weights for tid in comp.discover_track_ids)
    from_a30 = [tid for tid in comp.discover_track_ids if primary_artist[tid] == 30]
    assert len(from_a30) == 2
    assert 8 in comp.discover_track_ids
    assert verdict_for(85) == "Идеальное совпадение"
    assert verdict_for(None) == "Мало данных"

    # Missing/empty taste edge case still returns unique lists cleanly
    empty_comp = compute_compatibility(a, None, primary_artist)
    assert empty_comp.score_pct is None
    assert empty_comp.my_only_artist_ids == [10, 20]
    assert empty_comp.their_only_artist_ids == []
    assert empty_comp.shared_genres == []
    assert empty_comp.my_only_genres == ["Rock", "Indie"]


def test_mds_2d_and_genre_anchors():
    # Two clusters: (0, 1) very similar, (2, 3) very similar, cross-cluster dissimilar
    sim = [
        [1.0, 0.92, 0.05, 0.05],
        [0.92, 1.0, 0.05, 0.05],
        [0.05, 0.05, 1.0, 0.90],
        [0.05, 0.05, 0.90, 1.0],
    ]
    pts = mds_2d(sim)
    assert len(pts) == 4
    for x, y in pts:
        assert math.isfinite(x) and math.isfinite(y)
        assert math.hypot(x, y) <= 0.80
    d_same = math.hypot(pts[0][0] - pts[1][0], pts[0][1] - pts[1][1])
    d_diff = math.hypot(pts[0][0] - pts[2][0], pts[0][1] - pts[2][1])
    assert d_same < d_diff

    coords = {i + 1: pts[i] for i in range(4)}
    tastes = {
        1: UserTaste(user_id=1, genre_weights={"Rock": 10.0}),
        2: UserTaste(user_id=2, genre_weights={"Rock": 8.0}),
        3: UserTaste(user_id=3, genre_weights={"Pop": 9.0}),
        4: UserTaste(user_id=4, genre_weights={"Pop": 7.0}),
    }
    anchors = genre_anchors_for_map(coords, tastes)
    assert len(anchors) == 2
    assert {label for label, _, _ in anchors} == {"Rock", "Pop"}
