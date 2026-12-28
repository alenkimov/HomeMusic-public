"""Tests for profile stats access control, period date mapping, and `/api/stats/listening`."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi import HTTPException

from app import stats
from app.api import stats as stats_api
from app.insights import analytics
from app.models.accounts import User


class _FakeSession:
    def __init__(self, users: dict[int, User]) -> None:
        self._users = users

    async def get(self, model: type[User], key: int) -> User | None:
        assert model is User
        return self._users.get(key)


def _user(uid: int, *, show_stats: bool = True, is_admin: bool = False) -> User:
    return User(id=uid, nd_username=f"user{uid}", nd_password_enc="enc", show_stats=show_stats, is_admin=is_admin)


@pytest.mark.parametrize(
    ("period", "expected_span"),
    [
        ("week", 6),
        ("month", 29),
        ("halfyear", 181),
        ("year", 364),
        ("all", 3 * 365),
    ],
)
def test_period_dates_spans_and_analytics_limit(period: stats.StatsPeriod, expected_span: int) -> None:
    now = datetime(2026, 5, 10, 22, 30, 0)  # 2026-05-11 01:30 in Europe/Moscow
    start, end, zone_name = stats.period_dates(period, "Europe/Moscow", now)

    assert zone_name == "Europe/Moscow"
    assert end == date(2026, 5, 11)
    assert (end - start).days == expected_span
    assert (end - start).days < analytics.MAX_DAYS


def test_period_dates_invalid_timezone_falls_back_to_utc() -> None:
    now = datetime(2026, 5, 10, 22, 30, 0)
    start, end, zone_name = stats.period_dates("week", "Bad/Zone", now)

    assert zone_name == "UTC"
    assert end == date(2026, 5, 10)
    assert (end - start).days == 6


async def test_resolve_target_user_self_succeeds_even_when_hidden() -> None:
    viewer = _user(1, show_stats=False, is_admin=False)
    session = _FakeSession({})

    assert await stats.resolve_target_user(session, viewer, None) is viewer
    assert await stats.resolve_target_user(session, viewer, 1) is viewer


async def test_resolve_target_user_other_user_visibility_and_admin_override() -> None:
    viewer = _user(1, show_stats=True, is_admin=False)
    admin = _user(2, show_stats=False, is_admin=True)
    public_other = _user(3, show_stats=True)
    private_other = _user(4, show_stats=False)
    session = _FakeSession({3: public_other, 4: private_other})

    assert await stats.resolve_target_user(session, viewer, 3) is public_other

    with pytest.raises(stats.StatsAccessError) as exc_info:
        await stats.resolve_target_user(session, viewer, 4)
    assert exc_info.value.status_code == 403

    assert await stats.resolve_target_user(session, admin, 4) is private_other


async def test_resolve_target_user_missing_raises_404() -> None:
    viewer = _user(1)
    session = _FakeSession({})

    with pytest.raises(stats.StatsAccessError) as exc_info:
        await stats.resolve_target_user(session, viewer, 999)
    assert exc_info.value.status_code == 404


async def test_router_target_maps_access_error_to_http_exception() -> None:
    viewer = _user(1, is_admin=False)
    private_other = _user(2, show_stats=False)
    session = _FakeSession({2: private_other})

    with pytest.raises(HTTPException) as exc_info:
        await stats_api._target(session, viewer, 2)
    assert exc_info.value.status_code == 403
